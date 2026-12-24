"""后台策略工作项的原子登记、领取、停止和恢复。"""

from datetime import timedelta
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..adapters.records import Data, stamp, transaction
from ..clock import Clock
from ..domain.plans import RecordError


class WorkItems:
    """以策略版本为幂等键管理独立于会话的计算工作。"""

    def __init__(self, home: Path, owner: str, clock: Clock) -> None:
        self.home, self.owner, self.clock = home, owner, clock

    def _public(self, db: Connection, version: str) -> Data:
        row = db.execute(
            "SELECT id,state,error_code,created_at FROM research_work_item WHERE id=? AND owner_id=?",
            (version, self.owner),
        ).fetchone()
        if not row:
            raise RecordError("WORK_ITEM_NOT_FOUND", 404)
        return dict(row)

    def status(self, version: str) -> Data:
        """返回当前任务状态。"""
        with transaction(self.home) as db:
            return self._public(db, version)

    def enqueue(self, version: str, fingerprint: str) -> Data:
        """确认后入队，同一冻结版本的确认可安全重试。"""
        with transaction(self.home, write=True) as db:
            db.execute(
                """INSERT OR IGNORE INTO research_work_item
                VALUES (?,?,?,'QUEUED',NULL,NULL,NULL,?)""",
                (version, self.owner, fingerprint, stamp(self.clock.now())),
            )
            return self._public(db, version)

    def claim(self, seconds: int) -> Data | None:
        """服务重启后领取过期租约的工作。"""
        now = self.clock.now()
        with transaction(self.home, write=True) as db:
            row = db.execute(
                """SELECT id,payload_digest FROM research_work_item WHERE owner_id=?
                AND (state='QUEUED' OR (state='RUNNING' AND lease_until<=?))
                ORDER BY rowid LIMIT 1""",
                (self.owner, stamp(now)),
            ).fetchone()
            if not row:
                return None
            token = uuid4().hex
            db.execute(
                """UPDATE research_work_item SET state='RUNNING',lease_token=?,lease_until=?
                WHERE id=?""",
                (token, stamp(now + timedelta(seconds=seconds)), row["id"]),
            )
            return {**dict(row), "lease_token": token}

    def guard(self, db: Connection, item: Data) -> None:
        """过期或撤销的执行者无权提交。"""
        row = db.execute(
            """SELECT 1 FROM research_work_item
            WHERE id=? AND owner_id=? AND state='RUNNING' AND lease_token=? AND lease_until>?""",
            (item["id"], self.owner, item["lease_token"], stamp(self.clock.now())),
        ).fetchone()
        if not row:
            raise RecordError("WORK_ITEM_LEASE_LOST")

    def cancel(self, version: str) -> Data:
        """停止待处理或执行中的计算。"""
        with transaction(self.home, write=True) as db:
            current = self._public(db, version)
            if current["state"] in {"QUEUED", "RUNNING"}:
                db.execute(
                    """UPDATE research_work_item SET state='CANCELLED',lease_until=NULL,
                    lease_token=NULL WHERE id=?""",
                    (version,),
                )
            return self._public(db, version)

    def complete(self, db: Connection, item: Data, error: str | None = None) -> None:
        """在提交结果的事务中更新终态。"""
        self.guard(db, item)
        db.execute(
            """UPDATE research_work_item SET state=?,lease_until=NULL,lease_token=NULL,
            error_code=? WHERE id=?""",
            ("FAILED" if error else "COMPLETED", error, item["id"]),
        )
