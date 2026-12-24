"""核对任务的登记、候选确认和追问。"""

import sqlite3
from datetime import datetime
from uuid import uuid4

from ..adapters.records import Data, encode, record_event, stamp, task_record
from ..domain.plans import Choose, FollowUp, RecordError, Search, TaskRequest
from ..tools.find_research import resolve


def register_task(db: sqlite3.Connection, owner: str, now: str, request: TaskRequest) -> Data:
    """冻结可见范围。有歧义或无原件时保存等待项，不擅自绑定版本。"""
    cutoff = datetime.fromisoformat(now)
    if request.mode == "ADOPTED":
        if request.decision_at is None or request.decision_at > cutoff:
            raise RecordError("INVALID_DECISION_TIME", 422)
        cutoff = request.decision_at
    lookup = resolve(
        db, owner, Search(filters=request.filters, as_of=cutoff, mode=request.mode)
    )
    options = [item["plan_version_id"] for item in lookup["candidates"]]
    chosen = options[0] if len(options) == 1 else None
    conversation_id = str(uuid4())
    db.execute(
        "INSERT INTO conversation(id,owner_id,title,created_at) VALUES(?,?,?,?)",
        (conversation_id, owner, request.question, now),
    )
    return _insert(db, owner, now, request, conversation_id, options, chosen, None)


def _insert(
    db: sqlite3.Connection,
    owner: str,
    now: str,
    request: TaskRequest,
    conversation_id: str,
    options: list[str],
    chosen: str | None,
    parent_id: str | None,
) -> Data:
    task_id = str(uuid4())
    db.execute(
        """INSERT INTO task
        (id,conversation_id,parent_task_id,thread_id,question,decision_at,evaluation_at,mode,
         query_json,plan_version_id,status,wait_id,candidates_json,created_at)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            task_id,
            conversation_id,
            parent_id,
            str(uuid4()),
            request.question,
            stamp(request.decision_at) if request.decision_at else None,
            stamp(request.evaluation_at),
            request.mode,
            request.filters.model_dump_json(),
            chosen,
            "QUEUED" if chosen else "WAITING",
            None if chosen else str(uuid4()),
            encode(options),
            now,
        ),
    )
    return task_record(db, owner, task_id)


def choose_version(db: sqlite3.Connection, owner: str, cmd: Choose, now: str) -> Data:
    """只能选择冻结候选，过期等待项和跨任务引用均拒绝。"""
    task = task_record(db, owner, cmd.task_id)
    if (
        task["kind"] != "PLAN_REVIEW"
        or task["status"] != "WAITING"
        or task["wait_id"] != cmd.wait_id
        or task["revision"] != cmd.expected_revision
    ):
        raise RecordError("WAIT_CONFLICT")
    if cmd.plan_version_id not in task["candidates"]:
        raise RecordError("NOT_A_CANDIDATE", 403)
    db.execute(
        """UPDATE task SET plan_version_id=?,wait_id=NULL,status='QUEUED',
        revision=revision+? WHERE id=?""",
        (cmd.plan_version_id, int("graph_version" not in task), cmd.task_id),
    )
    if "graph_version" in task:
        record_event(db, cmd.task_id, "QUEUED", "selected", now)
    return task_record(db, owner, cmd.task_id)


def follow_up(
    db: sqlite3.Connection, owner: str, now: str, cmd: FollowUp, *, question: str | None = None
) -> Data:
    """冻结原计划，变更评价时点时分配独立任务和执行线程。"""
    parent = task_record(db, owner, cmd.parent_task_id)
    if not parent["plan_version_id"]:
        raise RecordError("UNRESOLVED_PARENT")
    request = TaskRequest.model_validate_json(
        encode(
            {
                "question": question or parent["question"],
                "filters": parent["filters"],
                "mode": parent["mode"],
                "decision_at": parent["decision_at"],
                "evaluation_at": stamp(cmd.evaluation_at),
            }
        )
    )
    return _insert(
        db,
        owner,
        now,
        request,
        parent["conversation_id"],
        parent["candidates"],
        parent["plan_version_id"],
        cmd.parent_task_id,
    )
