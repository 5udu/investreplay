"""按交易日结算研究课题，市场条件和个人执行分开记录。"""

from datetime import date, datetime, time, timedelta

from ..adapters.records import Data, stamp, transaction
from ..application.behavior import trade_behavior
from ..application.evidence import result_view
from ..application.indicators import Indicators
from ..application.topics import Topics
from ..domain.market import CN


def evaluate_window(
    indicators: Indicators,
    topics: Topics,
    rule: Data,
    prior: date,
    day: date,
    now: datetime,
) -> Data:
    """冻结入场前的指标截止点，个人结果仅来自明确关联的已核验证据。"""
    cutoff = datetime.combine(day, time(9, 25), CN)
    condition = indicators.preview(indicators.spec(rule["indicator_id"]), prior, cutoff)
    end = datetime.combine(day + timedelta(days=1), time(), CN)
    start = datetime.combine(day, time(), CN)
    with transaction(topics.home) as db:
        trade_ids = {
            row[0]
            for row in db.execute(
                """SELECT json_extract(payload_json,'$.result_id') FROM topic_observation
                WHERE topic_id=? AND version=? AND json_extract(payload_json,'$.kind')='TRADE_REVIEW'
                AND observed_at>=? AND observed_at<? AND recorded_at<=?""",
                (rule["topic_id"], rule["version"], stamp(start), stamp(end), stamp(now)),
            )
        }
    reviewed = [
        {"result_id": ref, **trade_behavior(result_view(topics.home, topics.owner, ref))}
        for ref in sorted(trade_ids)
    ]
    return {
        "kind": "FOLLOWUP",
        "rule_id": rule["id"],
        "session_date": day.isoformat(),
        "mode": "HISTORICAL" if rule["created_at"] > stamp(cutoff) else "PROSPECTIVE",
        "indicator_id": rule["indicator_id"],
        "condition": condition,
        "behavior": reviewed,
        "status": "WAITING_DATA"
        if condition["value"] is None
        else "OBSERVED"
        if reviewed
        else "WAITING_TRADE_EVIDENCE",
    }
