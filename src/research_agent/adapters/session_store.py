"""研究会话、执行租约、工具回执及模型费用的持久化。"""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..clock import Clock
from ..domain.plans import RecordError
from .records import Data, digest, encode, stamp, transaction

TERMINAL = {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}


class SessionStore:
    """全部读取约束所有者，运行期更新由租约校验。"""

    def __init__(self, home: Path, owner: str, clock: Clock) -> None:
        self.home, self.owner, self.clock = home, owner, clock

    @contextmanager
    def db(self, *, write: bool = False) -> Iterator[Connection]:
        """在已初始化的研究库中打开短事务。"""
        with transaction(self.home, write=write) as db:
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=11").fetchone():
                raise RecordError("RESEARCH_SCHEMA_REQUIRED", 503)
            yield db

    def create(self, key: str, title: str) -> Data:
        """同键同标题复用会话。"""
        sid = digest(encode([self.owner, key]))[:32]
        with self.db(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO research_session VALUES (?,?,?,?)",
                (sid, self.owner, title, stamp(self.clock.now())),
            )
            row = self._session(db, sid)
            if row["title"] != title:
                raise RecordError("IDEMPOTENCY_CONFLICT")
            return row

    def list(self) -> list[Data]:
        """列出当前工作区的会话。"""
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,title,created_at FROM research_session WHERE owner_id=? "
                    "ORDER BY created_at DESC,rowid DESC LIMIT 100",
                    (self.owner,),
                )
            ]

    def _session(self, db: Connection, sid: str) -> Data:
        row = db.execute(
            "SELECT id,title,created_at FROM research_session WHERE id=? AND owner_id=?",
            (sid, self.owner),
        ).fetchone()
        if not row:
            raise RecordError("SESSION_NOT_FOUND", 404)
        return dict(row)

    @staticmethod
    def _public(row: Data) -> Data:
        return {
            **{
                key: row[key] for key in ("id", "session_id", "question", "state", "created_at")
            },
            "result": json.loads(row["output_json"]) if row["output_json"] else None,
        }

    def session(self, sid: str) -> Data:
        """读取会话及已登记轮次。"""
        with self.db() as db:
            out = self._session(db, sid)
            out["runs"] = [
                self._public(dict(row))
                for row in db.execute(
                    "SELECT * FROM research_run WHERE session_id=? ORDER BY rowid DESC LIMIT 100",
                    (sid,),
                )
            ][::-1]
            return out

    def _event(self, db: Connection, run: str, kind: str, payload: Data) -> None:
        db.execute(
            "INSERT INTO research_run_event(run_id,kind,payload_json,created_at) VALUES (?,?,?,?)",
            (run, kind, encode(payload), stamp(self.clock.now())),
        )

    def submit(self, sid: str, key: str, question: str, request: Data, scope: Data) -> Data:
        """登记轮次、冻结继承对象并原子创建排队事件。"""
        fingerprint = digest(encode([question, request]))
        with self.db(write=True) as db:
            self._session(db, sid)
            row = db.execute(
                "SELECT * FROM research_run WHERE session_id=? AND request_key=?", (sid, key)
            ).fetchone()
            if row:
                if row["request_digest"] != fingerprint:
                    raise RecordError("IDEMPOTENCY_CONFLICT")
                return self._public(dict(row))
            if db.execute(
                "SELECT 1 FROM research_run WHERE session_id=? AND state IN ('QUEUED','RUNNING')",
                (sid,),
            ).fetchone():
                raise RecordError("RESEARCH_SESSION_BUSY")
            if not scope.get("result_id"):
                previous = db.execute(
                    """SELECT json_extract(output_json,'$.result_id')
                    FROM research_run WHERE session_id=? AND state IN ('COMPLETED','PARTIAL')
                    AND json_extract(output_json,'$.result_id') IS NOT NULL AND created_at<=?
                    ORDER BY rowid DESC LIMIT 1""",
                    (sid, stamp(datetime.fromisoformat(scope["as_of"]))),
                ).fetchone()
                if previous:
                    scope = {**scope, "result_id": previous[0]}
            run = uuid4().hex
            db.execute(
                """INSERT INTO research_run
                (id,session_id,request_key,request_digest,question,scope_json,state,created_at)
                VALUES (?,?,?,?,?,?,'QUEUED',?)""",
                (run, sid, key, fingerprint, question, encode(scope), stamp(self.clock.now())),
            )
            self._event(db, run, "QUEUED", {})
            return self._public(self._run(db, run))

    def _run(self, db: Connection, run: str) -> Data:
        row = db.execute(
            """SELECT r.* FROM research_run r JOIN research_session s ON s.id=r.session_id
            WHERE r.id=? AND s.owner_id=?""",
            (run, self.owner),
        ).fetchone()
        if not row:
            raise RecordError("RESEARCH_RUN_NOT_FOUND", 404)
        return dict(row)

    def status(self, run: str, after: int = 0) -> Data:
        """返回公开状态和游标后的事件。"""
        with self.db() as db:
            public = self._public(self._run(db, run))
            counts = db.execute(
                """SELECT count(*) AS calls,coalesce(sum(tokens),0) AS tokens,
                coalesce(sum(cost_fen),0) AS estimated_fen,
                count(*) FILTER (WHERE state<>'DONE') AS unsettled_calls
                FROM research_model_call WHERE run_id=?""",
                (run,),
            ).fetchone()
            return {
                **public,
                "usage": dict(counts),
                "events": [
                    {
                        "seq": row["seq"],
                        "kind": row["kind"],
                        "payload": json.loads(row["payload_json"]),
                        "created_at": row["created_at"],
                    }
                    for row in db.execute(
                        """SELECT * FROM research_run_event
                        WHERE run_id=? AND seq>? ORDER BY seq""",
                        (run, after),
                    )
                ],
            }

    def claim(self, seconds: int) -> Data | None:
        """领取排队或租约失效的研究轮次。"""
        now = self.clock.now()
        with self.db(write=True) as db:
            row = db.execute(
                """SELECT r.id,r.state FROM research_run r JOIN research_session s ON s.id=r.session_id
                WHERE s.owner_id=? AND (r.state='QUEUED' OR
                (r.state='RUNNING' AND r.lease_until<=?)) ORDER BY r.rowid LIMIT 1""",
                (self.owner, stamp(now)),
            ).fetchone()
            if not row:
                return None
            run, token = row[0], uuid4().hex
            db.execute(
                """UPDATE research_run SET state='RUNNING', lease_token=?, lease_until=?
                WHERE id=?""",
                (token, stamp(now + timedelta(seconds=seconds)), run),
            )
            self._event(db, run, "RUNNING", {"recovered": row["state"] == "RUNNING"})
            return self._run(db, run)

    def guard(self, db: Connection, run: Data) -> None:
        """拒绝已取消或失去租约的执行者提交。"""
        row = self._run(db, run["id"])
        if (
            row["state"] != "RUNNING"
            or row["lease_token"] != run["lease_token"]
            or row["lease_until"] <= stamp(self.clock.now())
        ):
            raise RecordError("RESEARCH_LEASE_LOST")

    def observe(self, run: Data, step: int, action: Data, execute: Callable[[], Data]) -> Data:
        """恢复仅使用已提交工具结果，读工具可在失去回执时安全重试。"""
        kind = f"TOOL_{step}"
        with self.db() as db:
            self.guard(db, run)
            prior = db.execute(
                "SELECT payload_json FROM research_run_event WHERE run_id=? AND kind=?",
                (run["id"], kind),
            ).fetchone()
        if prior:
            value = json.loads(prior[0])
            if value["action"] != action:
                raise RecordError("RESEARCH_INPUT_CHANGED")
            return value["result"]
        result = execute()
        with self.db(write=True) as db:
            self.guard(db, run)
            self._event(db, run["id"], kind, {"action": action, "result": result})
        return result

    def finish(self, run: Data, state: str, result: Data) -> None:
        """提交唯一终态，取消和重领后旧执行者无权提交。"""
        with self.db(write=True) as db:
            self.guard(db, run)
            db.execute(
                """UPDATE research_run SET state=?,output_json=?,lease_until=NULL,lease_token=NULL
                WHERE id=?""",
                (state, encode(result), run["id"]),
            )
            self._event(db, run["id"], state, {"stop": result.get("stop")})

    def cancel(self, run: str) -> Data:
        """停止后续调用和状态提交。"""
        with self.db(write=True) as db:
            row = self._run(db, run)
            if row["state"] not in TERMINAL:
                db.execute(
                    "UPDATE research_run SET state='CANCELLED',lease_until=NULL,lease_token=NULL "
                    "WHERE id=?",
                    (run,),
                )
                self._event(db, run, "CANCELLED", {})
            return self._public(self._run(db, run))
