"""公开教学策略只接收事先指定的信号，不从未来收益筛选。"""

import json
import re
from datetime import date

from ..adapters.records import Data
from ..domain.plans import RecordError
from .breadth import records


def bars(data: dict[str, bytes], end: str) -> Data:
    """价格以整数分提供。缺价保持未知。"""
    raw = json.loads(data["raw"])
    for quotes in raw.values():
        for bar in quotes.values():
            for name in ("open", "close"):
                price = bar.get(name)
                if price is not None and (type(price) is not int or price <= 0):
                    raise RecordError("INVALID_PRICE")
    return {code: {d: b for d, b in quotes.items() if d <= end} for code, quotes in raw.items()}


def select(rows: list[Data], scores: Data, calendar: list[str]) -> list[Data]:
    """校验相邻交易日。只投影信号日、入场日、标的和当时的广度。"""
    following = dict(zip(calendar, calendar[1:], strict=False))
    result = []
    seen = set()
    for row in rows:
        day, entry, code = row["date"], row["entry_date"], row["code"]
        if following.get(day) != entry:
            raise RecordError("CALENDAR_MISMATCH")
        if not re.fullmatch(r"[0-9]{6}", code):
            raise RecordError("INVALID_SYMBOL")
        if entry in seen:
            raise RecordError("DUPLICATE_SIGNAL")
        seen.add(entry)
        result.append(
            dict(
                T=day,
                entry=entry,
                code=code,
                signal_id=f"{day}-{code}",
                breadth_T=scores.get(day),
            )
        )
    return sorted(result, key=lambda x: x["entry"])


def audit_signal(data: dict[str, bytes], score: Data, end: str) -> Data:
    """核对信号日期与覆盖缺口。未覆盖的观测不当作弱档。"""
    calendar = json.loads(data["calendar"])
    if (
        not calendar
        or calendar != sorted(set(calendar))
        or any(date.fromisoformat(d).isoformat() != d for d in calendar)
    ):
        raise RecordError("CALENDAR_MISMATCH")
    scores = {row["day"]: row["breadth"] for row in score["scores"]}
    signals = select(records(data, "features"), scores, calendar)
    signals = [x for x in signals if x["entry"] <= end]
    differences = [
        {**x, "reason": "日期边界" if x["T"] not in scores else "缺少广度"}
        for x in signals
        if x["breadth_T"] is None
    ]
    return dict(signals=signals, differences=differences, verified=True)
