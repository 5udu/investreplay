"""公开合成回归题的离线结构与隔离检查，不运行策略或披露逐题答案。"""

import csv
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from research_agent.adapters.records import digest, encode
from research_agent.domain.market import CN
from research_agent.domain.trades import TradeData

from ..baseline import DAYS

ROOT = Path(__file__).parent
DEVELOPMENT = {
    "2026-12-16",
    "2026-12-21",
    "2026-12-22",
    *DAYS,
    *((date.fromisoformat(day) - timedelta(days=1)).isoformat() for day in DAYS),
}
EVENTS = {"f-buy", "f-sell", "signal", "entry", "mark", "a", "b"}
ARMS = ("manual", "fixed", "rule", "model_one", "model_two", "model_direct")


def check_inputs(rows: list[dict]) -> None:
    """只允许固定输入字段，拒绝标签以及跨题复用事件或交易日。"""
    days = set(DEVELOPMENT)
    keys = set(EVENTS)
    ids = set()
    sources = set()
    for case in rows:
        if set(case) != {"id", "trade", "decision_at", "evaluation_at"}:
            raise ValueError("输入字段越界")
        trade = TradeData.model_validate_json(encode(case["trade"]))
        if case["id"] in ids or trade.source_key in sources or trade.note is not None:
            raise ValueError("重复样本或自由备注")
        ids.add(case["id"])
        sources.add(trade.source_key)
        seen = {case["decision_at"][:10], case["evaluation_at"][:10]}
        for event in trade.events:
            if event.event_key in keys:
                raise ValueError("交易事件重叠")
            keys.add(event.event_key)
            for instant in (event.occurred_at, event.available_at, trade.intent_at):
                if instant:
                    seen.add(instant.astimezone(CN).date().isoformat())
        if days & seen:
            raise ValueError("样本日期重叠")
        days.update(seen)


def check_archive() -> dict:
    """仅供评测管理者核对归档，标签不参与业务输入。"""
    inputs = (ROOT / "inputs.json").read_text(encoding="utf8")
    labels = (ROOT / "scoring/labels.json").read_text(encoding="utf8")
    if (
        digest(inputs) != "c72fbc063d6f76c0a435f956867b0e4b194503f877581a60e3cbf1ae4f62c67f"
        or digest(labels) != "9b6401db6883fb0fdfdffe7d5f90f933ef7ae231f8b1837886e3e386ea8a793b"
    ):
        raise ValueError("封存样例发生变化")
    rows = json.loads(inputs)
    check_inputs(rows)
    scores = json.loads(labels)
    ids = {case["id"] for case in rows}
    counts = Counter(s["category"] for s in scores)
    if counts != {"closed": 3, "open": 3, "missed": 3, "replay": 3} or ids != {
        s["id"] for s in scores
    }:
        raise ValueError("评分清单不完整")
    with (ROOT / "timing.csv").open(encoding="utf8", newline="") as stream:
        timing = list(csv.DictReader(stream))
    if len(timing) != len(ids) * len(ARMS) or {(r["case_id"], r["arm"]) for r in timing} != {
        (k, a) for k in ids for a in ARMS
    }:
        raise ValueError("计时清单不完整")
    return {
        "synthetic": len(ids),
        "real": 0,
        "groups": dict(counts),
        "timing_rows": len(timing),
    }


if __name__ == "__main__":
    print(encode(check_archive()))
