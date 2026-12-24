"""预案版本、原始证据、成员与用户决定的原子写入。"""

import json
import sqlite3
from uuid import uuid4

from ..adapters.records import Data, digest, encode, evidence_record, task_record, versions
from ..domain.plans import Change, Create, Plan, RecordError


def _append_version(
    db: sqlite3.Connection,
    owner: str,
    now: str,
    card: Plan,
    *,
    origin: str,
    source: str,
    task_id: str | None = None,
    parent: Data | None = None,
    reason: str | None = None,
    version: int = 1,
) -> Data:
    vid, eid = str(uuid4()), str(uuid4())
    pid = parent["plan_id"] if parent else str(uuid4())
    content = card.model_dump(mode="json")
    snapshot = encode(content)
    historical = origin == "RECONSTRUCTION"
    db.execute(
        """INSERT INTO evidence
        (id,owner_id,task_id,locator_json,content_json,digest,visibility,quality,created_at)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            eid,
            owner,
            task_id,
            encode({"source": source, "plan_version_id": vid}),
            snapshot,
            digest(snapshot),
            "RETROSPECTIVE" if historical else "LOCAL",
            origin,
            now,
        ),
    )
    if parent:
        db.execute(
            "INSERT INTO evidence_edge(child_id,parent_id) VALUES(?,?)",
            (eid, parent["evidence_id"]),
        )
    db.execute(
        """INSERT INTO plan_version
        (id,plan_id,owner_id,version,parent_version_id,source_task_id,origin,trade_date,
         topic,thesis,original_text,trigger_json,invalidate_json,observe_window,rule_version,
         change_reason,evidence_id,created_at)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            vid,
            pid,
            owner,
            version,
            parent["id"] if parent else None,
            task_id,
            origin,
            card.trade_date.isoformat(),
            card.topic,
            card.thesis,
            card.original_text,
            encode(content["trigger"]) if card.trigger else None,
            encode(content["invalidate"]) if card.invalidate else None,
            card.observe_window,
            card.rule_version,
            reason,
            eid,
            now,
        ),
    )
    db.executemany(
        """INSERT INTO plan_member
        (plan_version_id,symbol,group_key,position,inclusion_reason,source_evidence_id)
        VALUES(?,?,?,?,?,?)""",
        [
            (vid, m.symbol, m.group_key, i, m.inclusion_reason, eid)
            for i, m in enumerate(card.members)
        ],
    )
    return {
        "plan_id": pid,
        "plan_version_id": vid,
        "version": version,
        "state": "RECONSTRUCTION" if historical else "DRAFT",
        "evidence_id": eid,
    }


def create_plan(db: sqlite3.Connection, owner: str, now: str, entry: Create) -> Data:
    """带来源的历史材料永久标为重建，不能指定采纳时间。"""
    if entry.source_task_id:
        task_record(db, owner, entry.source_task_id)
    if entry.source_refs:
        # 只把本任务正式结果已引用的证据连接到新卡，不能指定内部草稿或其他任务。
        row = db.execute(
            "SELECT verification_json FROM result WHERE task_id=?", (entry.source_task_id,)
        ).fetchone()
        if not row or not set(entry.source_refs) <= set(
            json.loads(row[0])["references"].values()
        ):
            raise RecordError("REFERENCE_SCOPE_MISMATCH", 403)
        for ref in entry.source_refs:
            evidence_record(db, owner, ref)
    origin = (
        "RECONSTRUCTION" if entry.source else "SYSTEM" if entry.source_task_id else "MANUAL"
    )
    draft = _append_version(
        db,
        owner,
        now,
        entry.plan,
        origin=origin,
        source=entry.source or origin,
        task_id=entry.source_task_id,
    )
    db.executemany(
        "INSERT INTO evidence_edge(child_id,parent_id) VALUES(?,?)",
        [(draft["evidence_id"], ref) for ref in dict.fromkeys(entry.source_refs)],
    )
    return draft


def _event(
    db: sqlite3.Connection,
    owner: str,
    now: str,
    vid: str,
    action: str,
    successor: str | None = None,
) -> str:
    operation_id = str(uuid4())
    db.execute(
        """INSERT INTO plan_action
        (id,plan_version_id,action,actor_id,occurred_at,operation_id,successor_id)
        VALUES(?,?,?,?,?,?,?)""",
        (str(uuid4()), vid, action, owner, now, operation_id, successor),
    )
    return operation_id


def change_plan(db: sqlite3.Connection, owner: str, now: str, cmd: Change) -> Data:
    """校验预案头版本和目标状态，采纳时同时记录原版的退出事件。"""
    rows = versions(db, owner, cmd.plan_id, now)
    head = rows[-1]
    if head["version"] != cmd.expected_version or cmd.target_version > head["version"]:
        raise RecordError("VERSION_CONFLICT")
    if db.execute(
        """SELECT 1 FROM plan_version v LEFT JOIN plan_action a ON v.id=a.plan_version_id
            WHERE v.plan_id=? AND (v.created_at>? OR a.occurred_at>?)""",
        (cmd.plan_id, now, now),
    ).fetchone():
        raise RecordError("CLOCK_REGRESSION")
    target = rows[cmd.target_version - 1]
    if target["origin"] == "RECONSTRUCTION":
        raise RecordError("RETROSPECTIVE_ONLY", 403)
    if target["state"] in ("DISCARDED", "REPLACED", "SUPERSEDED"):
        raise RecordError("INACTIVE_VERSION")
    if cmd.action == "REVISE":
        if target != head and head["state"] != "DISCARDED":
            raise RecordError("VERSION_CONFLICT")
        if cmd.changes is None:
            raise RecordError("MISSING_CHANGES", 422)
        return _append_version(
            db,
            owner,
            now,
            cmd.changes,
            origin="MANUAL",
            source="REVISION",
            parent=target,
            reason=cmd.reason,
            version=head["version"] + 1,
        )
    vid = target["id"]
    if target["state"] == "ADOPTED":
        if cmd.action != "ADOPT":
            raise RecordError("CANNOT_DISCARD_ADOPTED")
        operation_id = db.execute(
            """SELECT operation_id FROM plan_action
            WHERE plan_version_id=? AND action='ADOPT'""",
            (vid,),
        ).fetchone()[0]
        now = target["adopted_at"]
    else:
        if target != head:
            raise RecordError("VERSION_CONFLICT")
        if cmd.action == "ADOPT":
            for active in rows:
                if active["state"] == "ADOPTED":
                    _event(db, owner, now, active["id"], "REPLACE", vid)
        operation_id = _event(db, owner, now, vid, cmd.action)
    return {
        "plan_id": cmd.plan_id,
        "version": target["version"],
        "plan_version_id": vid,
        "state": "ADOPTED" if cmd.action == "ADOPT" else "DISCARDED",
        "operation_id": operation_id,
        "occurred_at": now,
    }
