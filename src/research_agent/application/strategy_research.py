"""冻结策略实验草稿、显式确认、核验与版本关联。"""

import asyncio
import json
import logging
import sqlite3
from datetime import date, datetime, time
from time import monotonic
from uuid import uuid4

from ..adapters.records import Data, digest, encode, evidence_record, stamp, transaction
from ..adapters.research_sources import inputs
from ..domain.indicators import IndicatorSpec
from ..domain.market import CN
from ..domain.plans import RecordError
from ..domain.strategies import StrategyDraft
from ..experiments.breadth import records
from ..experiments.signal import select
from ..workflows.strategy_experiment import execute
from .indicators import Indicators
from .topics import Topics
from .work_items import WorkItems

log = logging.getLogger(__name__)


class StrategyResearch:
    """提供指标过滤实验的确认和可重复比较。"""

    def __init__(self, topics: Topics, indicators: Indicators) -> None:
        self.topics, self.indicators = topics, indicators
        self.work = WorkItems(topics.home, topics.owner, topics.clock)
        self.wake = asyncio.Event()

    def _load(self, version: str) -> Data:
        with transaction(self.topics.home) as db:
            row = db.execute(
                "SELECT * FROM strategy_version WHERE id=? AND owner_id=?",
                (version, self.topics.owner),
            ).fetchone()
        if not row:
            raise RecordError("STRATEGY_NOT_FOUND", 404)
        return dict(row)

    def list(self) -> list[Data]:
        """列出实验版本及是否已有核验结果。"""
        with transaction(self.topics.home) as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT v.id,v.parent_id,v.spec_digest,v.created_at,
                json_extract(v.spec_json,'$.request.name') name,
                (SELECT state FROM research_work_item WHERE id=v.id) state,
                (r.version_id IS NOT NULL) AS completed FROM strategy_version v
                LEFT JOIN strategy_result r ON r.version_id=v.id
                WHERE v.owner_id=? ORDER BY v.rowid DESC LIMIT 100""",
                    (self.topics.owner,),
                )
            ]

    def validate_inputs(
        self, request: StrategyDraft, cutoff: datetime
    ) -> tuple[IndicatorSpec, Data]:
        """工具预览和实际冻结共用归属、版本与研究窗口检查。"""
        now = min(cutoff, self.topics.clock.now())
        if (
            request.research_as_of > now
            or datetime.combine(request.end_date, time(15), CN) > request.research_as_of
        ):
            raise RecordError("STRATEGY_WINDOW_UNAVAILABLE", 422)
        limit = stamp(request.research_as_of)
        if request.parent_id and self._load(request.parent_id)["created_at"] > limit:
            raise RecordError("STRATEGY_WINDOW_UNAVAILABLE", 422)
        spec = self.indicators.spec(request.indicator_id)
        with transaction(self.topics.home) as db:
            if not db.execute(
                "SELECT 1 FROM indicator_version WHERE id=? AND owner_id=? AND created_at<=?",
                (request.indicator_id, self.topics.owner, limit),
            ).fetchone():
                raise RecordError("INDICATOR_OUTSIDE_WINDOW", 422)
            source = evidence_record(db, self.topics.owner, request.material_set_id)
            if source["quality"] != "EXP_SET" or source["created_at"] > stamp(
                request.research_as_of
            ):
                raise RecordError("SOURCE_UNAVAILABLE", 422)
        return spec, source["content"]

    def draft(self, request: StrategyDraft, key: str) -> Data:
        """按信号日和次日开盘前实际可见的指标冻结比较样本。"""
        spec, manifest = self.validate_inputs(request, self.topics.clock.now())
        data = inputs(self.topics.home, manifest)
        if not {"features", "raw", "calendar"} <= data.keys():
            raise RecordError("SOURCE_UNAVAILABLE", 422)
        calendar = json.loads(data["calendar"])
        if calendar != sorted(set(calendar)):
            raise RecordError("CALENDAR_MISMATCH", 422)
        start, end = request.start_date.isoformat(), request.end_date.isoformat()
        days = [day for day in calendar if start <= day <= end]
        if not days:
            raise RecordError("EMPTY_WINDOW", 422)
        screen = []
        for signal in select(records(data, "features"), {}, calendar):
            if not start <= signal["T"] <= signal["entry"] <= end:
                continue
            cutoff = datetime.combine(date.fromisoformat(signal["entry"]), time(9, 25), CN)
            window = self.indicators.preview(spec, date.fromisoformat(signal["T"]), cutoff)
            screen.append({"signal": signal, **window})
        frozen = {
            "request": request.model_dump(mode="json"),
            "manifest": manifest,
            "days": days,
            "screen": screen,
            "method": "indicator-mask-v1/ledger-v1/monthly-sha256-v1",
        }
        fingerprint = digest(encode(frozen))

        def save(db, created_at: str) -> Data:
            identity = uuid4().hex
            db.execute(
                "INSERT INTO strategy_version VALUES (?,?,?,?,?,?)",
                (
                    identity,
                    self.topics.owner,
                    request.parent_id,
                    encode(frozen),
                    fingerprint,
                    created_at,
                ),
            )
            return {
                "id": identity,
                "spec_digest": fingerprint,
                "signals": len(screen),
                "known": sum(row["value"] is not None for row in screen),
            }

        return self.topics._write(key, "strategy-draft", request.model_dump(mode="json"), save)

    def _frozen(self, version: str, fingerprint: str) -> Data:
        row = self._load(version)
        frozen = json.loads(row["spec_json"])
        if row["spec_digest"] != fingerprint or digest(encode(frozen)) != fingerprint:
            raise RecordError("DRAFT_CHANGED", 422)
        return frozen

    def enqueue(self, version: str, fingerprint: str) -> Data:
        """核对确认摘要后登记长期计算。"""
        frozen = self._frozen(version, fingerprint)
        if not any(s["value"] is not None for s in frozen["screen"]):
            raise RecordError("INDICATOR_EVIDENCE_INSUFFICIENT", 422)
        return self.work.enqueue(version, fingerprint)

    def run(self, version: str, fingerprint: str, item: Data | None = None) -> Data:
        """按已确认摘要重放。重复确认读取同一版本结果。"""
        frozen = self._frozen(version, fingerprint)
        prior = self.result(version)
        if prior is not None:
            if item:
                with transaction(self.topics.home, write=True) as db:
                    self.work.complete(db, item)
            return prior
        last = 0.0

        def check() -> None:
            nonlocal last
            if item and monotonic() - last > 0.1:
                with transaction(self.topics.home) as db:
                    self.work.guard(db, item)
                last = monotonic()

        result = execute(self.topics.home, frozen, check)
        with transaction(self.topics.home, write=True) as db:
            if item:
                self.work.complete(db, item)
            encoded = encode(result)
            db.execute(
                "INSERT OR IGNORE INTO strategy_result VALUES (?,?,?,?)",
                (version, encoded, digest(encoded), stamp(self.topics.clock.now())),
            )
        committed = self.result(version)
        assert committed is not None
        return committed

    def run_next(self, seconds: int) -> bool:
        """执行一个已登记的任务，保留用户取消或过期租约的语义。"""
        item = self.work.claim(seconds)
        if not item:
            return False
        try:
            self.run(item["id"], item["payload_digest"], item)
            return True
        except RecordError as exc:
            failure = exc.code
        except Exception as exc:
            log.error("策略实验执行异常 %s %s", item["id"], type(exc).__name__)
            failure = "STRATEGY_EXECUTION_ERROR"
        if failure != "WORK_ITEM_LEASE_LOST":
            try:
                with transaction(self.topics.home, write=True) as db:
                    self.work.complete(db, item, failure)
            except RecordError as exc:
                if exc.code != "WORK_ITEM_LEASE_LOST":
                    raise
        return True

    async def serve(self, seconds: int) -> None:
        """从持久队列继续处理实验。"""
        while True:
            self.wake.clear()
            try:
                if await asyncio.to_thread(self.run_next, seconds):
                    continue
            except RecordError as exc:
                if exc.code != "INIT_REQUIRED":
                    raise
            except sqlite3.OperationalError as exc:
                log.warning("策略队列暂不可用 %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except TimeoutError:
                continue

    def result(self, version: str) -> Data | None:
        """按版本读取完整账户及信号证据。"""
        self._load(version)
        with transaction(self.topics.home) as db:
            row = db.execute(
                "SELECT result_json,result_digest FROM strategy_result WHERE version_id=?",
                (version,),
            ).fetchone()
        if not row:
            return None
        if digest(row["result_json"]) != row["result_digest"]:
            raise RecordError("RESULT_CHANGED")
        return json.loads(row["result_json"])

    def compare_versions(self, before: str, after: str) -> Data:
        """报告版本变更，仅在材料、窗口和样本一致时给出净收益差。"""
        left_row, right_row = self._load(before), self._load(after)
        left = self._frozen(before, left_row["spec_digest"])
        right = self._frozen(after, right_row["spec_digest"])
        old, new = left["request"], right["request"]
        keys = (
            "material_set_id",
            "indicator_id",
            "start_date",
            "end_date",
            "initial_cash_fen",
            "seed",
            "controls",
            "research_as_of",
        )
        changes = [
            {"field": field, "before": old[field], "after": new[field]}
            for field in keys
            if old[field] != new[field]
        ]
        left_ids, right_ids = (
            {x["signal"]["signal_id"] for x in spec["screen"] if x["value"] is not None}
            for spec in (left, right)
        )
        comparable = (
            left["manifest"]["digest"] == right["manifest"]["digest"]
            and left["days"] == right["days"]
            and left_ids == right_ids
            and old["initial_cash_fen"] == new["initial_cash_fen"]
        )
        results = [self.result(ref) for ref in (before, after)]
        left_return, right_return = (
            result["B"]["stats"]["net_return_pct"] if result else None for result in results
        )
        delta = None
        if comparable and left_return is not None and right_return is not None:
            delta = round(right_return - left_return, 8)
        return {
            "before": before,
            "after": after,
            "changes": changes,
            "comparable": comparable,
            "before_return_pct": left_return,
            "after_return_pct": right_return,
            "delta_pp": delta,
            "common_signals": len(left_ids & right_ids),
        }
