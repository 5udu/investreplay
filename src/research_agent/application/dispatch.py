"""单实例串行调度。仅以业务库回执为队列，HTTP 连接不持有执行权。"""

import asyncio
import json
import logging
import sqlite3
from pathlib import Path

from ..adapters.records import Data, record_event, stamp, task_record, transaction
from ..clock import Clock
from ..domain.plans import RecordError
from ..settings import Settings
from ..workflows.review import ReviewWorkflow
from ..workflows.state import TERMINAL, WORKFLOWS
from ..workflows.store import RunStore, _close_attempts, _release

logger = logging.getLogger(__name__)


class Dispatcher:
    """领取已登记的网页任务，进程重启时等待旧租约失效。"""

    def __init__(self, home: Path, owner: str, clock: Clock, settings: Settings) -> None:
        self.home, self.owner, self.clock, self.settings = home, owner, clock, settings
        self.wake = asyncio.Event()

    def store(self, task_id: str, limits: Data | None = None) -> RunStore:
        """以当前配置与提交时预算中较小者为上限。"""
        settings = self.settings
        if limits:
            cap = settings.limits.model_dump()
            bound = {key: min(value, limits[key]) for key, value in cap.items()}
            settings = settings.model_copy(
                update={"limits": settings.limits.model_copy(update=bound)}
            )
        return RunStore(self.home, self.owner, self.clock, settings, task_id)

    def _next(self) -> Data | None:
        with transaction(self.home) as db:
            row = db.execute(
                """SELECT r.result_json,t.kind FROM command_receipt r
                JOIN task t ON t.id=json_extract(r.result_json,'$.id')
                JOIN conversation c ON c.id=t.conversation_id AND c.owner_id=r.owner_id
                LEFT JOIN workflow_run w ON w.task_id=t.id
                WHERE r.owner_id=? AND ((r.operation='experiment-api' AND t.kind='EXPERIMENT' AND json_extract(r.result_json,'$.reused') IS NULL) OR (r.operation='api_task' AND t.kind='PLAN_REVIEW') OR (r.operation IN ('trade-api','trade-follow-api') AND t.kind='TRADE_REVIEW'))
                AND t.kind IN (SELECT value FROM json_each(?))
                AND coalesce(w.status,t.status) IN ('QUEUED','PLANNING','RUNNING','CHECKING')
                AND (w.lease_until IS NULL OR w.lease_until<=?)
                ORDER BY r.created_at,r.rowid LIMIT 1""",
                (
                    self.owner,
                    json.dumps([k for k, v in WORKFLOWS.items() if v.runner]),
                    stamp(self.clock.now()),
                ),
            ).fetchone()
            return {**json.loads(row[0]), "kind": row["kind"]} if row else None

    async def serve(self) -> None:
        """唤醒信号只降低延迟。关闭时工作流自行释放租约，未完成任务下次继续。"""
        while True:
            self.wake.clear()
            try:
                job = await asyncio.to_thread(self._next)
            except sqlite3.OperationalError:
                logger.warning("恢复队列暂时不可读")
                await asyncio.sleep(2)
                continue
            if job:
                store = self.store(job["id"], job["limits"])
                try:
                    from ..workflows.experiment import ExperimentWorkflow
                    from ..workflows.trade import TradeWorkflow

                    runner = {
                        "experiment": ExperimentWorkflow,
                        "plan": ReviewWorkflow,
                        "trade": TradeWorkflow,
                    }[WORKFLOWS[job["kind"]].runner]
                    await runner(store).run()
                except RecordError as exc:
                    logger.warning("任务领取失败 %s %s", store.id, exc.code)
                    if exc.code != "TASK_BUSY":
                        self._fail(store, exc.code)
                except Exception as exc:
                    # 不记录异常原文，避免恶意材料进入日志或阻塞下一任务。
                    logger.error("工作流异常 %s %s", store.id, type(exc).__name__)
                    self._fail(store, "EXECUTION_ERROR")
                continue
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except TimeoutError:
                continue

    def _fail(self, store: RunStore, code: str) -> None:
        """绑定失败时也能停止派发。事务内确认终态和租约，避免覆盖其他执行者。"""
        with transaction(self.home, write=True) as db:
            task = task_record(db, self.owner, store.id)
            if task["status"] in TERMINAL or task["status"] == "WAITING":
                return
            now = stamp(self.clock.now())
            row = db.execute(
                "SELECT lease_until FROM workflow_run WHERE task_id=?", (store.id,)
            ).fetchone()
            if row and row[0] and row[0] > now:
                return
            if not row:
                db.execute(
                    """INSERT INTO workflow_run(task_id,status,graph_version,spec_json,input_digest,stage,created_at)
                    VALUES(?,'FAILED',?,'{}','','blocked',?)""",
                    (
                        store.id,
                        task.get("registered_graph") or WORKFLOWS[task["kind"]].version,
                        now,
                    ),
                )
            _close_attempts(db, store.id, code, now)
            _release(db, store.id)
            record_event(db, store.id, "FAILED", "blocked", now, code)
