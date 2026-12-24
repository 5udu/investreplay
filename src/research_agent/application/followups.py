"""本地持续核对规则、交易日调度和去重。"""

import asyncio
import logging
import sqlite3
from bisect import bisect_right
from datetime import date, datetime, time
from uuid import uuid4

from pydantic import Field

from ..adapters.records import Data, stamp, transaction
from ..adapters.topic_store import append_observation, topic_record, topic_versions
from ..domain.market import CN
from ..domain.plans import Key, RecordError
from ..settings import StrictModel
from ..workflows.followup import evaluate_window
from .indicators import Indicators
from .topics import Topics

log = logging.getLogger(__name__)


class FollowRule(StrictModel):
    """固定判断、指标版本和起始交易日。"""

    version: int = Field(gt=0)
    indicator_id: Key
    start_date: date


class Followups:
    """按明确配置的交易日核对，支持暂停与恢复。"""

    def __init__(self, topics: Topics, indicators: Indicators, sessions: list[date]) -> None:
        self.topics, self.indicators, self.calendar = topics, indicators, tuple(sessions)

    def enable(self, topic: str, spec: FollowRule, key: str) -> Data:
        """登记同一规则只生成一个跟踪项。"""
        if spec.start_date not in self.calendar or self.calendar.index(spec.start_date) == 0:
            raise RecordError("FOLLOWUP_REQUIRES_CALENDAR", 422)
        self.indicators.spec(spec.indicator_id)

        def save(db: sqlite3.Connection, now: str) -> Data:
            topic_record(db, self.topics.owner, topic)
            if spec.version not in {v["version"] for v in topic_versions(db, topic, now)}:
                raise RecordError("VERSION_CONFLICT")
            args = (topic, spec.version, spec.indicator_id, spec.start_date.isoformat())
            db.execute(
                """INSERT OR IGNORE INTO topic_follow_rule
                (id,owner_id,topic_id,version,indicator_id,start_date,active,created_at)
                VALUES (?,?,?,?,?,?,1,?)""",
                (uuid4().hex, self.topics.owner, *args, now),
            )
            row = db.execute(
                """SELECT id,active FROM topic_follow_rule
                WHERE topic_id=? AND version=? AND indicator_id=? AND start_date=?""",
                args,
            ).fetchone()
            return dict(row)

        return self.topics._write(
            key,
            "follow-enable",
            {"topic": topic, **spec.model_dump(mode="json")},
            save,
        )

    def list(self, topic: str) -> list[Data]:
        """列出指定课题的跟踪规则。"""
        with transaction(self.topics.home) as db:
            topic_record(db, self.topics.owner, topic)
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM topic_follow_rule WHERE topic_id=? AND owner_id=? ORDER BY rowid",
                    (topic, self.topics.owner),
                )
            ]

    def set_active(self, rule: str, active: bool, key: str) -> Data:
        """暂停或继续后续核对。"""

        def save(db: sqlite3.Connection, _: str) -> Data:
            if not db.execute(
                "UPDATE topic_follow_rule SET active=? WHERE id=? AND owner_id=?",
                (active, rule, self.topics.owner),
            ).rowcount:
                raise RecordError("FOLLOWUP_NOT_FOUND", 404)
            return {"id": rule, "active": active}

        return self.topics._write(key, "follow-state", {"id": rule, "active": active}, save)

    def tick(self) -> int:
        """逐个处理到期窗口，只有事实变化才追加观察修订。"""
        now = self.topics.clock.now()
        with transaction(self.topics.home) as db:
            rules = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM topic_follow_rule WHERE owner_id=? AND active=1",
                    (self.topics.owner,),
                )
            ]
        evaluated = 0
        for rule in rules:
            windows = [
                (prior, day, datetime.combine(day, time(15, 15), CN))
                for prior, day in zip(self.calendar, self.calendar[1:], strict=False)
                if day.isoformat() >= rule["start_date"]
                and datetime.combine(day, time(15, 15), CN) <= now
            ]
            days = [day.isoformat() for _, day, _ in windows]
            cursor = bisect_right(days, rule["cursor_date"] or "")
            for prior, day, due in (windows[cursor:] + windows[:cursor])[:24]:
                payload = evaluate_window(self.indicators, self.topics, rule, prior, day, now)
                with transaction(self.topics.home, write=True) as db:
                    active = db.execute(
                        "SELECT active FROM topic_follow_rule WHERE id=?", (rule["id"],)
                    ).fetchone()
                    if active and active[0]:
                        append_observation(
                            db,
                            rule["topic_id"],
                            rule["version"],
                            f"follow:{rule['id']}:{day}",
                            stamp(due),
                            stamp(now),
                            payload,
                        )
                        db.execute(
                            "UPDATE topic_follow_rule SET cursor_date=? WHERE id=?",
                            (day.isoformat(), rule["id"]),
                        )
                        evaluated += 1
        return evaluated

    async def serve(self) -> None:
        """本地服务恢复后补查已到期窗口。"""
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except (RecordError, sqlite3.Error) as exc:
                log.warning("课题跟踪暂不可用 %s", type(exc).__name__)
            await asyncio.sleep(30)
