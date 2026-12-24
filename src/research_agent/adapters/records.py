"""SQLite 记录读取与回执。所有查询先约束归属和可见时点。"""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..domain.plans import RecordError, Search
from ..storage import connect, local_path

Data = dict[str, Any]


def stamp(value: datetime) -> str:
    """规范为可按字典序比较的 UTC 时间。"""
    if value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def encode(data: Any) -> str:
    """输出稳定 JSON，禁止非有限数值。"""
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(text: str) -> str:
    """生成输入内容指纹，用于复核和同键异参检查。"""
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def transaction(home: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """使用同一事务读取主体、事件和成员，写入先取得写锁。"""
    path = local_path(home, Path("research.sqlite"))
    if not path.is_file():
        raise RecordError("INIT_REQUIRED", 503)
    with connect(path, readonly=not write) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        with db:
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=2").fetchone():
                raise RecordError("INIT_REQUIRED", 503)
            yield db


def trade_groups(db: sqlite3.Connection, owner: str, task: Data, scope: Data) -> dict[str, str]:
    """编号只对应登记时冻结的原预案分组。"""
    ref = scope.get("context_ref")
    if not ref or not task["binding"]:
        return {}
    plan = task["binding"]["plan_version_id"]
    ctx = evidence_record(db, owner, ref)["content"]
    groups = ctx["plans"].get(plan, {}).get("groups", {})
    return {f"group_{i}": key for i, key in enumerate(sorted(groups))}


def task_record(db: sqlite3.Connection, owner: str, task_id: str) -> Data:
    """读取当前任务及冻结的候选集合，跨用户请求统一返回不可见。"""
    row = db.execute(
        """SELECT t.* FROM task t JOIN conversation c ON c.id=t.conversation_id
        WHERE c.owner_id=? AND t.id=?""",
        (owner, task_id),
    ).fetchone()
    if not row:
        raise RecordError("TASK_NOT_FOUND", 404)
    task = dict(row)
    if task["kind"] != "EXPERIMENT":
        task.pop("experiment_version_id", None)
    task["filters"] = json.loads(task.pop("query_json"))
    task["candidates"] = json.loads(task.pop("candidates_json"))
    if task["kind"] == "PLAN_REVIEW":
        task.pop("trade_version_id", None)
        if task.get("registered_graph") is None:
            task.pop("registered_graph", None)
    if task["kind"] == "TRADE_REVIEW":
        binding = db.execute(
            "SELECT plan_version_id,selection_reason,scope_ref,bound_at FROM trade_binding WHERE task_id=?",
            (task_id,),
        ).fetchone()
        task["binding"] = dict(binding) if binding else None
        waiting = db.execute(
            "SELECT * FROM task_wait WHERE task_id=? AND answer_ref IS NULL", (task_id,)
        ).fetchone()
        if waiting:
            scope = evidence_record(db, owner, waiting["options_ref"])
            if (
                scope["task_id"] != task_id
                or scope["quality"] != "TRADE_SCOPE"
                or scope["content"]["candidates"] != task["candidates"]
                or waiting["options_ref"] != task["filters"]["scope_ref"]
            ):
                raise RecordError("FROZEN_INPUT_CONFLICT")
            task.update(wait_id=waiting["wait_id"], allow_skip=scope["content"]["allow_skip"])
            if waiting["kind"] == "GROUP_SELECTION":
                task["wait_reason"] = "GROUP_SELECTION"
                task["choices"] = [
                    {"plan_version_id": key, "topic": name, "thesis": "按该组的原始名单核对"}
                    for key, name in trade_groups(db, owner, task, scope["content"]).items()
                ]
    if (task["status"] == "WAITING" or task["wait_id"]) and not task.get("choices"):
        task["wait_reason"] = "AMBIGUOUS" if task["candidates"] else "MISSING_ORIGINAL"
        # 只展示冻结时的版本摘要，避免选择时混入后来采纳的其他计划。
        task["choices"] = [
            dict(option)
            for option in db.execute(
                """SELECT id AS plan_version_id,version,topic,thesis,trade_date,evidence_id
                   FROM plan_version WHERE owner_id=? AND id IN (SELECT value FROM json_each(?))
                   ORDER BY trade_date DESC,plan_id,version""",
                (owner, encode(task["candidates"])),
            )
        ]
    if db.execute("SELECT 1 FROM schema_migrations WHERE version=4").fetchone():
        run = db.execute(
            """SELECT status,stage,stop_reason,steps_used,graph_version
                 FROM workflow_run WHERE task_id=?""",
            (task_id,),
        ).fetchone()
        if run:
            task.update(dict(run))
            if task["status"] == "CANCELLED":
                task["wait_id"] = None
                task.pop("choices", None)
                task.pop("wait_reason", None)
                task.pop("allow_skip", None)
    return task


def record_event(
    db: sqlite3.Connection,
    task_id: str,
    status: str,
    stage: str,
    now: str,
    code: str | None = None,
) -> None:
    """与业务写入共用事务，顺序号可作为页面断线后的游标。"""
    db.execute(
        "UPDATE workflow_run SET status=?,stage=?,stop_reason=? WHERE task_id=?",
        (status, stage, code, task_id),
    )
    db.execute("UPDATE task SET revision=revision+1 WHERE id=?", (task_id,))
    db.execute(
        """INSERT INTO task_event(task_id,seq,status,stage,code,occurred_at)
        SELECT ?,coalesce(max(seq),0)+1,?,?,?,? FROM task_event WHERE task_id=?""",
        (task_id, status, stage, code, now, task_id),
    )


def evidence_record(db: sqlite3.Connection, owner: str, evidence_id: str) -> Data:
    """校验输入快照指纹，返回原文和上游证据引用。"""
    row = db.execute(
        "SELECT * FROM evidence WHERE owner_id=? AND id=?", (owner, evidence_id)
    ).fetchone()
    if not row:
        raise RecordError("EVIDENCE_NOT_FOUND", 404)
    result = dict(row)
    if digest(result["content_json"]) != result["digest"]:
        raise RecordError("EVIDENCE_CHANGED")
    result["content"] = json.loads(result.pop("content_json"))
    result["locator"] = json.loads(result.pop("locator_json"))
    result["parents"] = [
        r[0]
        for r in db.execute(
            """SELECT parent_id FROM evidence_edge JOIN evidence ON evidence.id=parent_id
        WHERE child_id=? AND owner_id=? ORDER BY parent_id""",
            (evidence_id, owner),
        )
    ]
    return result


# 先从当时已发生的事件推导每个版本的状态，再过滤主题和成分。
_VERSIONS = """
WITH visible AS (
    SELECT v.*, a.occurred_at adopted_at, d.occurred_at discarded_at,
           r.occurred_at replaced_at, r.successor_id,
           CASE WHEN v.origin='RECONSTRUCTION' THEN 'RECONSTRUCTION'
                WHEN r.id IS NOT NULL THEN 'REPLACED'
                WHEN d.id IS NOT NULL THEN 'DISCARDED'
                WHEN a.id IS NOT NULL THEN 'ADOPTED'
                WHEN EXISTS (SELECT 1 FROM plan_version later WHERE later.plan_id=v.plan_id
                     AND later.version>v.version AND later.created_at<=:cut) THEN 'SUPERSEDED'
                ELSE 'DRAFT' END state
    FROM plan_version v
    LEFT JOIN plan_action a ON a.plan_version_id=v.id AND a.action='ADOPT' AND a.occurred_at<=:cut
    LEFT JOIN plan_action d ON d.plan_version_id=v.id AND d.action='DISCARD' AND d.occurred_at<=:cut
    LEFT JOIN plan_action r ON r.plan_version_id=v.id AND r.action='REPLACE' AND r.occurred_at<=:cut
    WHERE v.owner_id=:owner AND v.created_at<=:cut
)
"""


def versions(db: sqlite3.Connection, owner: str, plan_id: str, cutoff: str) -> list[Data]:
    """按截止时点读取所有可见版本及固定名单。"""
    rows = db.execute(
        _VERSIONS + "SELECT * FROM visible WHERE plan_id=:plan ORDER BY version",
        {"owner": owner, "cut": cutoff, "plan": plan_id},
    ).fetchall()
    if not rows:
        raise RecordError("PLAN_NOT_FOUND", 404)
    result = []
    for row in rows:
        item = dict(row)
        item["actions"] = [
            dict(event)
            for event in db.execute(
                """SELECT action,actor_id,operation_id,occurred_at,successor_id
                   FROM plan_action WHERE plan_version_id=? AND occurred_at<=?
                   ORDER BY occurred_at,rowid""",
                (row["id"], cutoff),
            )
        ]
        item["members"] = [
            dict(m)
            for m in db.execute(
                """SELECT symbol,group_key,inclusion_reason,source_evidence_id FROM plan_member
            WHERE plan_version_id=? ORDER BY position""",
                (row["id"],),
            )
        ]
        for key in ("trigger", "invalidate"):
            item[key] = json.loads(item.pop(key + "_json") or "null")
        result.append(item)
    return result


def candidates(db: sqlite3.Connection, owner: str, search: Search) -> list[Data]:
    """T01 候选摘要。明确版本优先，仍需满足时点、权限和用途。"""
    q = search.filters
    params: Data = {"cut": stamp(search.as_of), "owner": owner, "mode": search.mode}
    clauses = ["v.state=:mode"]
    if q.plan_version_id:
        clauses.append("v.id=:version_id")
        params["version_id"] = q.plan_version_id
    else:
        if q.trade_date:
            clauses.append("v.trade_date=:day")
            params["day"] = q.trade_date.isoformat()
        if q.topic:
            clauses.append("v.topic=:topic")
            params["topic"] = q.topic
        if q.query.strip():
            clauses.append(
                "(instr(v.topic,:q)>0 OR instr(v.thesis,:q)>0 OR instr(v.original_text,:q)>0)"
            )
            params["q"] = q.query.strip()
        if q.symbols:
            clauses.append("""EXISTS(SELECT 1 FROM plan_member m WHERE m.plan_version_id=v.id
                AND m.symbol IN (SELECT value FROM json_each(:symbols)))""")
            params["symbols"] = encode(q.symbols)
    sql = (
        _VERSIONS
        + """
        SELECT v.id plan_version_id,v.plan_id,v.version,v.topic,v.thesis,v.trade_date,
               v.origin,v.state,v.adopted_at,v.evidence_id,e.locator_json
        FROM visible v JOIN evidence e ON v.evidence_id=e.id AND e.owner_id=:owner
        WHERE """
        + " AND ".join(clauses)
        + " ORDER BY v.trade_date DESC,v.plan_id,v.version"
    )
    result = []
    for row in db.execute(sql, params):
        item = dict(row)
        item["locator"] = json.loads(item.pop("locator_json"))
        result.append(item)
    return result
