"""教学指标。每日上涨家数占比只由当日可见的横截面计算。"""

import csv
import io
from collections import defaultdict
from datetime import date
from decimal import Decimal
from statistics import mean

from ..adapters.records import Data
from ..domain.plans import RecordError


def records(data: dict[str, bytes], role: str) -> list[Data]:
    """解析已冻结的 CSV，不读取外部文件。"""
    return list(csv.DictReader(io.StringIO(data[role].decode("utf-8-sig"))))


def band(score: float | None) -> str:
    """按演示分界展示分组，账户门槛单独配置。"""
    if score is None:
        return "MISSING"
    return "STRONG" if score >= 50 else "MID" if score >= 25 else "WEAK"


def compute_breadth(data: dict[str, bytes], start: str, end: str) -> Data:
    """使用逐股变动复算广度，参考值只用于对账，缺报独立处理。"""
    by_day = defaultdict(dict)
    for row in records(data, "observations"):
        day, code = row["date"], row["code"]
        if not start <= day <= end:
            continue
        if code in by_day[day]:
            raise RecordError("DUPLICATE_OBSERVATION")
        change = row["change_pct"].strip()
        by_day[day][code] = Decimal(change) if change else None

    scores, errors = [], []
    seen = set()
    for row in sorted(records(data, "daily"), key=lambda r: r["date"]):
        day = date.fromisoformat(row["date"]).isoformat()
        if not start <= day <= end:
            continue
        if day in seen:
            raise RecordError("DUPLICATE_OBSERVATION")
        seen.add(day)
        values = [v for v in by_day[day].values() if v is not None]
        up = sum(v > 0 for v in values)
        score = up * 100 / len(values) if values else None
        ref = float(row["breadth"]) if row["breadth"].strip() else None
        if (score is None) != (ref is None):
            errors.append(100.0)
        elif score is not None:
            errors.append(abs(score - ref))
        scores.append(
            dict(
                day=day,
                breadth=score,
                band=band(score),
                up=up,
                valid=len(values),
                mean_change_pct=float(mean(values)) if values else None,
            )
        )
    if not scores:
        raise RecordError("EMPTY_WINDOW")
    if set(by_day) - seen:
        raise RecordError("CALENDAR_MISMATCH")
    groups = []
    for label in ("STRONG", "MID", "WEAK", "MISSING"):
        rows = [x for x in scores if x["band"] == label]
        vals = [x["mean_change_pct"] for x in rows if x["mean_change_pct"] is not None]
        groups.append(
            dict(band=label, days=len(rows), mean_change_pct=mean(vals) if vals else None)
        )
    error = max(errors, default=0)
    return dict(
        scores=scores,
        groups=groups,
        valid=sum(x["valid"] > 0 for x in scores),
        verified=error <= 0.000001,
        max_error=error,
    )
