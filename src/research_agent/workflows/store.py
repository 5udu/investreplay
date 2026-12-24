"""业务执行权、步骤预留与确定性回执。检查点无需持有数据库连接。"""

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    task_record,
    transaction,
)
from ..clock import Clock
from ..domain.plans import RecordError
from ..settings import Settings
from .state import TERMINAL, PendingSelection, ReviewSpec, workflow_for


def _require_schema(db: sqlite3.Connection) -> None:
    if not db.execute("SELECT 1 FROM schema_migrations WHERE version=4").fetchone():
        raise RecordError("INIT_REQUIRED", 503)


def _release(db: sqlite3.Connection, task_id: str) -> None:
    db.execute(
        "UPDATE workflow_run SET lease_token=NULL,lease_until=NULL WHERE task_id=?", (task_id,)
    )


def _close_attempts(db: sqlite3.Connection, task_id: str, code: str, now: str) -> None:
    db.execute(
        """UPDATE step_run SET status='ERROR',error_code=?,ended_at=?
        WHERE task_id=? AND status='RESERVED'""",
        (code, now, task_id),
    )


class RunStore:
    """一个执行实例仅服务一个任务。新实例恢复时使用新的租约。"""

    def __init__(
        self, home: Path, owner: str, clock: Clock, settings: Settings, task_id: str
    ) -> None:
        self.home = home
        self.owner = owner
        self.clock = clock
        self.settings = settings
        self.id = task_id
        self.token = str(uuid4())

    def status(self, after: int = 0) -> Data:
        """读取可见状态、增量事件、用量和正式结果引用。"""
        with transaction(self.home) as db:
            _require_schema(db)
            task = task_record(db, self.owner, self.id)
            events = [
                dict(r)
                for r in db.execute(
                    "SELECT seq,status,stage,code,occurred_at FROM task_event WHERE task_id=? AND seq>? ORDER BY seq",
                    (self.id, after),
                )
            ]
            result = db.execute(
                "SELECT id,next_draft_id FROM result WHERE task_id=?", (self.id,)
            ).fetchone()
            if task["kind"] == "TRADE_REVIEW":
                steps = {
                    r["tool"]: dict(r)
                    for r in db.execute(
                        "SELECT tool,phase,round_no FROM investigation_step WHERE task_id=?",
                        (self.id,),
                    )
                }
                for event in events:
                    if event["stage"].startswith("check_"):
                        event["stage"] = "investigation"
                    elif event["stage"] in steps:
                        event.update(steps[event["stage"]])
                task["stage"] = events[-1]["stage"] if events else task.get("stage")
            usage = {
                "steps": task.get("steps_used", 0),
                "model_calls": 0,
                "tokens": 0,
                "cost_fen": 0,
            }
            if db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone():
                calls = db.execute(
                    "SELECT status,tokens,cost_fen,duration_ms FROM model_call WHERE task_id=?",
                    (self.id,),
                ).fetchall()
                if calls:
                    unknown = [r for r in calls if r["status"] in ("RESERVED", "UNKNOWN")]
                    usage.update(
                        model_calls=len(calls),
                        tokens=sum(r["tokens"] for r in calls if r not in unknown),
                        cost_fen=sum(r["cost_fen"] for r in calls if r not in unknown),
                        reserved_tokens=sum(r["tokens"] for r in unknown),
                        reserved_fen=sum(r["cost_fen"] for r in unknown),
                        unknown_calls=len(unknown),
                        model_ms=sum(r["duration_ms"] or 0 for r in calls),
                    )
            return {
                **task,
                "events": events,
                "result": dict(result) if result else None,
                "usage": usage,
            }

    def report(self) -> str:
        """读取保存在业务库内的正式 Markdown，校验内容指纹。"""
        with transaction(self.home) as db:
            _require_schema(db)
            task_record(db, self.owner, self.id)
            row = db.execute(
                "SELECT report,report_digest FROM result WHERE task_id=?", (self.id,)
            ).fetchone()
            if not row:
                raise RecordError("NO_REPORT", 404)
            if digest(row["report"]) != row["report_digest"]:
                raise RecordError("REPORT_CHANGED")
            return row["report"]

    def cancel(
        self, expected_revision: int | None = None, *, request_id: str | None = None
    ) -> Data:
        """立即撤销执行权。取消与最终报告事务按先后生效。"""
        with transaction(self.home, write=True) as db:
            _require_schema(db)
            task = task_record(db, self.owner, self.id)
            fingerprint = digest(encode([self.id, expected_revision]))
            if request_id:
                prior = db.execute(
                    "SELECT * FROM command_receipt WHERE owner_id=? AND request_id=?",
                    (self.owner, request_id),
                ).fetchone()
                if prior:
                    if prior["operation"] != "cancel" or prior["payload_digest"] != fingerprint:
                        raise RecordError("IDEMPOTENCY_CONFLICT")
                    return json.loads(prior["result_json"])
            if task["status"] not in TERMINAL:
                if expected_revision is not None and task["revision"] != expected_revision:
                    raise RecordError("VERSION_CONFLICT")
                now = stamp(self.clock.now())
                db.execute(
                    """INSERT INTO workflow_run(task_id,status,graph_version,spec_json,input_digest,stage,created_at)
                    VALUES(?,'CANCELLED',?,'{}','','cancel',?) ON CONFLICT(task_id) DO NOTHING""",
                    (self.id, workflow_for(task).version, now),
                )
                _release(db, self.id)
                _close_attempts(db, self.id, "CANCELLED", now)
                record_event(db, self.id, "CANCELLED", "cancel", now, "USER_CANCELLED")
            if request_id:
                task = task_record(db, self.owner, self.id)
                receipt = {
                    "task_id": self.id,
                    "status": task["status"],
                    "revision": task["revision"],
                }
                db.execute(
                    "INSERT INTO command_receipt VALUES(?,?,?,?,?,?)",
                    (
                        self.owner,
                        request_id,
                        "cancel",
                        fingerprint,
                        encode(receipt),
                        stamp(self.clock.now()),
                    ),
                )
                return receipt
        return self.status()

    def claim(self, spec: ReviewSpec | None, *, runner: str = "plan") -> bool:
        """领取或恢复同一个线程。终态及仍在等待答案的任务不会重跑。"""
        with transaction(self.home, write=True) as db:
            _require_schema(db)
            task = task_record(db, self.owner, self.id)
            run = db.execute(
                "SELECT * FROM workflow_run WHERE task_id=?", (self.id,)
            ).fetchone()
            now = self.clock.now()
            if run and run["status"] == "CANCELLED":
                return False
            route = workflow_for(task, runnable=True)
            if route.runner != runner:
                raise RecordError("WORKFLOW_NOT_READY")
            self.version = route.version
            if db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone():
                binding = db.execute(
                    "SELECT spec_json FROM agent_request WHERE task_id=?", (self.id,)
                ).fetchone()
                if binding:
                    if "groups_by_version" in json.loads(binding[0]):
                        selection = PendingSelection.model_validate_json(binding[0])
                        if set(task["candidates"]) != set(selection.groups_by_version):
                            raise RecordError("FROZEN_INPUT_CONFLICT")
                        if not task["plan_version_id"]:
                            return False
                        if task["plan_version_id"] not in selection.groups_by_version:
                            raise RecordError("NOT_A_CANDIDATE", 403)
                        bound = selection.select(task["plan_version_id"])
                    else:
                        bound = route.spec.model_validate_json(binding[0])
                    if spec is not None and bound != spec:
                        raise RecordError("FROZEN_INPUT_CONFLICT")
                    spec = bound
            if run:
                saved = route.spec.model_validate_json(run["spec_json"])
                if spec is not None and spec != saved:
                    raise RecordError("FROZEN_INPUT_CONFLICT")
                spec = saved
            if spec is None:
                raise RecordError("SPEC_REQUIRED", 422)
            self.spec = spec
            self.thread_id = task["thread_id"]
            self.fingerprint = digest(
                encode(
                    [
                        route.version,
                        self.id,
                        self.thread_id,
                        task["decision_at"],
                        task["evaluation_at"],
                        task["mode"],
                        task["candidates"],
                        spec.model_dump(mode="json"),
                    ]
                )
            )
            if runner == "experiment":
                if (
                    not run
                    or not binding
                    or task["experiment_version_id"] != spec.experiment_version_id
                ):
                    raise RecordError("FROZEN_INPUT_CONFLICT")
                self.fingerprint = digest(
                    encode(
                        [self.owner, route.version, self.id, self.thread_id, run["spec_json"]]
                    )
                )
                caps = spec.budget.model_dump()
                limits = self.settings.limits
                self.settings = self.settings.model_copy(
                    update={
                        "limits": limits.model_copy(
                            update={k: min(v, caps[k]) for k, v in limits.model_dump().items()}
                        )
                    }
                )
            if runner == "trade":
                scope = evidence_record(db, self.owner, task["filters"]["scope_ref"])
                if (
                    not run
                    or scope["task_id"] != self.id
                    or scope["content"]["trade_version_id"] != spec.trade_version_id
                ):
                    raise RecordError("FROZEN_INPUT_CONFLICT")
                self.fingerprint = digest(
                    encode(
                        [
                            route.version,
                            self.id,
                            self.thread_id,
                            scope["content"],
                            run["spec_json"],
                        ]
                    )
                )
                row = db.execute(
                    "SELECT limits_json FROM trade_context WHERE task_id=?", (self.id,)
                ).fetchone()
                if row:
                    caps = json.loads(row[0])
                    current = self.settings.limits
                    self.settings = self.settings.model_copy(
                        update={
                            "limits": current.model_copy(
                                update={
                                    k: min(value, caps[k])
                                    for k, value in current.model_dump().items()
                                }
                            )
                        }
                    )
            if run:
                if run["input_digest"] != self.fingerprint:
                    raise RecordError("VERSION_CONFLICT")
                if run["status"] in TERMINAL or run["status"] == "WAITING":
                    return False
                if run["lease_token"] and run["lease_until"] > stamp(now):
                    raise RecordError("TASK_BUSY")
                _close_attempts(db, self.id, "INTERRUPTED", stamp(now))
            elif task["status"] == "WAITING" and not task["candidates"]:
                # 无原件时保留 D02 的缺失提示，不创建无法回答的图中断。
                return False
            else:
                db.execute(
                    """INSERT INTO workflow_run(task_id,status,graph_version,spec_json,input_digest,stage,created_at)
                    VALUES(?,'QUEUED',?,?,?,'bind',?)""",
                    (
                        self.id,
                        route.version,
                        spec.model_dump_json(),
                        self.fingerprint,
                        stamp(now),
                    ),
                )
            limits = self.settings.limits
            requested = spec.budget if runner in ("trade", "experiment") else spec
            self.max_steps = min(requested.max_steps or limits.max_steps, limits.max_steps)
            timeout = min(
                requested.timeout_seconds or limits.timeout_seconds, limits.timeout_seconds
            )
            deadline = now + timedelta(seconds=timeout)
            if run and run["deadline"]:
                deadline = min(deadline, datetime.fromisoformat(run["deadline"]))
            self.deadline = deadline
            db.execute(
                """UPDATE workflow_run SET lease_token=?,lease_until=?,deadline=?
                WHERE task_id=?""",
                (self.token, stamp(now + timedelta(seconds=30)), stamp(deadline), self.id),
            )
            record_event(db, self.id, "PLANNING", "bind", stamp(now))
            return True

    def guard(self, db: sqlite3.Connection) -> sqlite3.Row:
        """在每次业务提交前校验租约，过期或取消时拒绝迟到写入。"""
        row = db.execute("SELECT * FROM workflow_run WHERE task_id=?", (self.id,)).fetchone()
        now = self.clock.now()
        if not row or row["lease_token"] != self.token or row["lease_until"] <= stamp(now):
            raise RecordError("LEASE_LOST")
        db.execute(
            "UPDATE workflow_run SET lease_until=? WHERE task_id=?",
            (stamp(now + timedelta(seconds=30)), self.id),
        )
        return row

    def renew(self) -> None:
        """长时间读取时续租，不能让已失效的执行者重新取得写权限。"""
        with transaction(self.home, write=True) as db:
            self.guard(db)

    def release(self, status: str, stage: str, code: str | None = None) -> None:
        """释放执行权，保留可恢复的步骤回执。"""
        with transaction(self.home, write=True) as db:
            row = db.execute(
                "SELECT lease_token FROM workflow_run WHERE task_id=?", (self.id,)
            ).fetchone()
            if not row or row[0] != self.token:
                return
            now = stamp(self.clock.now())
            _close_attempts(db, self.id, code or status, now)
            if status == "WAITING":
                db.execute("UPDATE workflow_run SET deadline=NULL WHERE task_id=?", (self.id,))
            record_event(db, self.id, status, stage, now, code)
            _release(db, self.id)

    def reserve(self, step: str) -> tuple[str | None, int]:
        """先复用已成功的回执，再按总预算预留一次工具调用。"""
        with transaction(self.home, write=True) as db:
            run = self.guard(db)
            prior = db.execute(
                """SELECT * FROM step_run WHERE task_id=? AND step_key=?
                ORDER BY attempt DESC LIMIT 1""",
                (self.id, step),
            ).fetchone()
            if prior and prior["status"] == "DONE":
                return prior["output_ref"], prior["attempt"]
            if prior and prior["error_code"] not in ("INTERRUPTED", "SOURCE_UNAVAILABLE"):
                raise RecordError(prior["error_code"] or "RETRY_BLOCKED")
            now = self.clock.now()
            if run["steps_used"] >= self.max_steps or now >= self.deadline:
                raise RecordError("BUDGET_EXHAUSTED")
            attempt = prior["attempt"] + 1 if prior else 1
            if attempt > 2:
                raise RecordError(prior["error_code"] or "RETRY_LIMIT")
            op = digest(encode([self.fingerprint, step]))
            db.execute(
                """INSERT INTO step_run(task_id,step_key,attempt,operation_id,status,started_at)
                VALUES(?,?,?,?,'RESERVED',?)""",
                (self.id, step, attempt, op, stamp(now)),
            )
            db.execute(
                "UPDATE workflow_run SET steps_used=steps_used+1 WHERE task_id=?", (self.id,)
            )
            record_event(db, self.id, "RUNNING", step, stamp(now))
            return None, attempt

    def receipt(self, db: sqlite3.Connection, step: str, attempt: int, ref: str) -> None:
        """与工具证据在同一事务内提交，避免崩溃后重新读取已变动的行情。"""
        self.guard(db)
        now = self.clock.now()
        if now >= self.deadline:
            raise RecordError("BUDGET_EXHAUSTED")
        changed = db.execute(
            """UPDATE step_run SET status='DONE',output_ref=?,ended_at=?
            WHERE task_id=? AND step_key=? AND attempt=? AND status='RESERVED'""",
            (ref, stamp(now), self.id, step, attempt),
        )
        if changed.rowcount != 1:
            raise RecordError("STALE_ATTEMPT")
        record_event(db, self.id, "RUNNING", step, stamp(now), "DONE")

    def error(self, step: str, attempt: int, code: str) -> str | None:
        """超时与提交并发时，已提交回执优先，其他尝试保持失败记录。"""
        with transaction(self.home, write=True) as db:
            self.guard(db)
            now = stamp(self.clock.now())
            row = db.execute(
                "SELECT output_ref FROM step_run WHERE task_id=? AND step_key=? AND attempt=?",
                (self.id, step, attempt),
            ).fetchone()
            if row and row[0]:
                return row[0]
            _close_attempts(db, self.id, code, now)
            record_event(db, self.id, "RUNNING", step, now, code)
            return None
