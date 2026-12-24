"""交易任务登记和运行前的人工绑定。由业务库持久化后再派发。"""

import json
from datetime import datetime
from sqlite3 import Connection
from uuid import uuid4

from ..adapters.records import (
    Data,
    candidates,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    task_record,
    trade_groups,
)
from ..agent.trade_method import load_trade_method
from ..domain.market import CN
from ..domain.plans import Query, RecordError, Search
from ..domain.trades import Answer, TradeFollow, TradeReviewSpec
from ..settings import Settings
from ..workflows.state import WORKFLOWS, workflow_for
from .trade_context import freeze
from .trades import require_schema, save_evidence


def _bind(
    db: Connection, owner: str, now: str, task: Data, plan: str | None, reason: str
) -> None:
    scope = task["filters"]["scope_ref"]
    ref = evidence_record(db, owner, scope)
    if (
        ref["task_id"] != task["id"]
        or ref["quality"] != "TRADE_SCOPE"
        or ref["content"]["trade_version_id"] != task["trade_version_id"]
    ):
        raise RecordError("FROZEN_INPUT_CONFLICT")
    if plan and (
        plan not in ref["content"]["candidates"]
        or not db.execute(
            "SELECT 1 FROM plan_version WHERE id=? AND owner_id=?", (plan, owner)
        ).fetchone()
    ):
        raise RecordError("NOT_A_CANDIDATE", 403)
    db.execute(
        """INSERT INTO trade_binding(task_id,trade_version_id,plan_version_id,
               selection_reason,scope_ref,bound_at) VALUES(?,?,?,?,?,?)""",
        (task["id"], task["trade_version_id"], plan, reason, scope, now),
    )


def _ask_group(db: Connection, owner: str, tid: str, now: str) -> None:
    """先冻结选择，再进入运行队列，等待期间不消耗执行预算。"""
    task = task_record(db, owner, tid)
    scope = task["binding"]["scope_ref"]
    data = evidence_record(db, owner, scope)["content"]
    options = trade_groups(db, owner, task, data)
    if not options or task["parent_task_id"]:
        return
    spec = json.loads(
        db.execute("SELECT spec_json FROM workflow_run WHERE task_id=?", (tid,)).fetchone()[0]
    )
    if spec.get("group"):
        if spec["group"] not in options.values():
            raise RecordError("NOT_A_CANDIDATE", 403)
    elif len(options) > 1:
        db.execute(
            """INSERT INTO task_wait(wait_id,task_id,kind,options_ref,issued_revision)
                    VALUES(?,?,'GROUP_SELECTION',?,?)""",
            (str(uuid4()), tid, scope, task["revision"] + 1),
        )
        record_event(db, tid, "WAITING", "select_group", now, "GROUP_SELECTION")


def register_review(
    db: Connection,
    owner: str,
    now: str,
    spec: TradeReviewSpec,
    settings: Settings,
    parent: Data | None = None,
) -> Data:
    """原子冻结交易、当时的候选与本地授权，等待项在图执行前即可恢复。"""
    require_schema(db)
    row = db.execute(
        "SELECT * FROM trade_version WHERE owner_id=? AND id=?", (owner, spec.trade_version_id)
    ).fetchone()
    if not row:
        raise RecordError("TRADE_NOT_FOUND", 404)
    original = evidence_record(db, owner, row["evidence_id"])
    if original["digest"] != row["input_digest"] or original["quality"] != "TRADE_VERSION":
        raise RecordError("EVIDENCE_CHANGED")
    at = spec.decision_at
    if at and stamp(at) > now:
        raise RecordError("INVALID_DECISION_TIME", 422)
    if at and any(
        e["event_type"] == "FILL" and datetime.fromisoformat(e["occurred_at"]) < at
        for e in original["content"]["events"]
    ):
        raise RecordError("INVALID_DECISION_TIME", 422)
    choices = []
    if parent:
        chosen = parent["binding"]["plan_version_id"]
        choices = [chosen] if chosen else []
    elif at:
        lookup = Search(filters=Query(symbols=[row["symbol"]]), as_of=at)
        choices = [
            p["plan_version_id"]
            for p in candidates(db, owner, lookup)
            if p["trade_date"] <= at.astimezone(CN).date().isoformat()
        ]
    cid, tid, thread, scope = (str(uuid4()) for _ in range(4))
    route = WORKFLOWS[spec.kind]
    frozen = spec.model_dump_json()
    graph = "trade-review-v1" if spec.engine == "fixed" else route.version
    limits = settings.limits.model_dump()
    for key, value in spec.budget.model_dump(exclude_none=True).items():
        limits[key] = min(value, limits[key])
    if parent:
        cid = parent["conversation_id"]
    else:
        db.execute("INSERT INTO conversation VALUES(?,?,?,?)", (cid, owner, spec.question, now))
    db.execute(
        """INSERT INTO task(id,conversation_id,thread_id,kind,question,decision_at,
      evaluation_at,mode,query_json,status,candidates_json,created_at,trade_version_id,registered_graph)
      VALUES(?,?,?,?,?,?,?,'TRADE',?,'QUEUED',?,?,?,?)""",
        (
            tid,
            cid,
            thread,
            spec.kind,
            spec.question,
            stamp(at) if at else None,
            stamp(spec.evaluation_at),
            encode({"scope_ref": scope}),
            encode(choices),
            now,
            row["id"],
            graph,
        ),
    )
    if parent:
        db.execute("UPDATE task SET parent_task_id=? WHERE id=?", (parent["id"], tid))
    inputs = None
    if parent:
        prior = db.execute(
            "SELECT evidence_id FROM trade_context WHERE task_id=?", (parent["id"],)
        ).fetchone()
        if prior:
            old = evidence_record(db, owner, prior[0])["content"]
            report = json.loads(
                db.execute(
                    "SELECT verification_json FROM result WHERE task_id=?", (parent["id"],)
                ).fetchone()[0]
            )
            old["parent_decision_ref"] = report["references"]["decision"]
            if parent["evaluation_at"] != stamp(spec.evaluation_at):
                inputs = freeze(db, owner, settings, spec, original["content"], choices)
                old["quotes"]["evaluation"] = inputs["quotes"]["evaluation"]
                old["fees"] = inputs["fees"]
                old["exits"] = inputs["exits"]
            inputs = old
    if inputs is None:
        inputs = freeze(db, owner, settings, spec, original["content"], choices)
    details = save_evidence(db, owner, now, "TRADE_CONTEXT", inputs, task_id=tid)
    db.execute(
        "INSERT INTO trade_context VALUES(?,?,?,?)",
        (tid, details, inputs["constraint_ref"], encode(limits)),
    )
    context = {
        "context_ref": details,
        "trade_version_id": row["id"],
        "symbol": row["symbol"],
        "candidates": choices,
        "allow_skip": True,
        "decision_at": stamp(at) if at else None,
        "evaluation_at": stamp(spec.evaluation_at),
        "dataset": spec.dataset,
        "source_digest": row["input_digest"],
        "rules_version": graph,
    }
    save_evidence(
        db,
        owner,
        now,
        "TRADE_SCOPE",
        context,
        task_id=tid,
        parents=(row["evidence_id"],),
        eid=scope,
    )
    db.execute(
        """INSERT INTO agent_request(task_id,spec_json,method_digest,provider,keywords_json,policy_digest)
               VALUES(?,?,?,?,'[]',?)""",
        (
            tid,
            frozen,
            load_trade_method().fingerprint,
            settings.agent.provider if spec.engine == "model" else "off",
            digest(encode(limits)),
        ),
    )
    db.execute(
        """INSERT INTO workflow_run(task_id,status,graph_version,spec_json,input_digest,stage,created_at)
               VALUES(?,'QUEUED',?,?,?,'registered',?)""",
        (tid, graph, frozen, digest(encode([graph, tid, thread, context, frozen])), now),
    )
    record_event(db, tid, "QUEUED", "registered", now)
    task = task_record(db, owner, tid)
    if len(choices) > 1:
        db.execute(
            """INSERT INTO task_wait(wait_id,task_id,kind,options_ref,issued_revision)
                   VALUES(?,?,'PLAN_SELECTION',?,?)""",
            (str(uuid4()), tid, scope, task["revision"] + 1),
        )
        record_event(db, tid, "WAITING", "select_plan", now, "AMBIGUOUS")
    else:
        reason = "UNIQUE" if choices else "NO_ORIGINAL" if at else "NO_DECISION_TIME"
        _bind(
            db,
            owner,
            now,
            task,
            choices[0] if choices else None,
            parent["binding"]["selection_reason"] if parent else reason,
        )
        _ask_group(db, owner, tid, now)
    return {**task_record(db, owner, tid), "limits": limits}


def follow_review(
    db: Connection, owner: str, now: str, cmd: TradeFollow, settings: Settings
) -> Data:
    """派生任务保持原交易、候选和决策视图，评价变化才重取评价资料。"""
    parent = task_record(db, owner, cmd.parent_task_id)
    if parent["kind"] != "TRADE_REVIEW" or parent["status"] not in ("COMPLETED", "PARTIAL"):
        raise RecordError("UNRESOLVED_PARENT")
    raw = db.execute(
        "SELECT spec_json FROM workflow_run WHERE task_id=?", (parent["id"],)
    ).fetchone()[0]
    data = json.loads(raw)
    field = "evaluation_at" if cmd.evaluation_at else "alternative"
    data[field] = cmd.model_dump(mode="json")[field]
    data.update(
        question="变更评价时点" if cmd.evaluation_at else "查看假设对照", share_aggregates=False
    )
    if data.get("engine") == "model":
        data["engine"] = "rule"
    return register_review(
        db, owner, now, TradeReviewSpec.model_validate_json(encode(data)), settings, parent
    )


def answer_review(db: Connection, owner: str, now: str, answer: Answer) -> Data:
    """在同一写锁内核对等待版本、记录不可变回答并绑定或跳过。"""
    require_schema(db)
    task = task_record(db, owner, answer.task_id)
    if (
        task["kind"] != "TRADE_REVIEW"
        or task["status"] != "WAITING"
        or task["wait_id"] != answer.wait_id
        or task["revision"] != answer.expected_revision
    ):
        raise RecordError("WAIT_CONFLICT")
    workflow_for(task)
    if answer.skip and not task["allow_skip"]:
        raise RecordError("NOT_A_CANDIDATE", 403)
    group_wait = task["wait_reason"] == "GROUP_SELECTION"
    data = answer.model_dump(mode="json")
    if group_wait:
        groups = {c["plan_version_id"]: c["topic"] for c in task["choices"]}
        if not answer.skip and answer.plan_version_id not in groups:
            raise RecordError("NOT_A_CANDIDATE", 403)
        data["selected_group"] = groups.get(answer.plan_version_id)
    else:
        _bind(
            db,
            owner,
            now,
            task,
            answer.plan_version_id,
            "SKIPPED" if answer.skip else "SELECTED",
        )
    ref = save_evidence(
        db,
        owner,
        now,
        "TRADE_ANSWER",
        data,
        task_id=answer.task_id,
        parents=(task["filters"]["scope_ref"],),
    )
    changed = db.execute(
        """UPDATE task_wait SET answer_ref=?,resolved_at=? WHERE task_id=? AND wait_id=?
        AND issued_revision=? AND answer_ref IS NULL AND options_ref=?""",
        (
            ref,
            now,
            answer.task_id,
            answer.wait_id,
            answer.expected_revision,
            task["filters"]["scope_ref"],
        ),
    )
    if changed.rowcount != 1:
        raise RecordError("WAIT_CONFLICT")
    record_event(db, answer.task_id, "QUEUED", "bound", now)
    if not group_wait:
        _ask_group(db, owner, answer.task_id, now)
    return task_record(db, owner, answer.task_id)
