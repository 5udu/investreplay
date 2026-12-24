"""逐股收益与缺失原因，统计和条件检查使用同一份未舍入的计算。"""

from decimal import ROUND_HALF_UP, Decimal

from .market import MarketRow


def display(value: Decimal | None) -> str | None:
    """仅在输出边界保留六位百分点。"""
    return (
        format(value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP), "f")
        if value is not None
        else None
    )


def returns(row: MarketRow | None) -> tuple[dict[str, Decimal | None], dict[str, str]]:
    """按指标分别判断正价格、无成交、缺字段及来源收益可用性。"""
    values: dict[str, Decimal | None] = {}
    reasons: dict[str, str] = {}
    for key, top, bottom, fallback in (
        ("close_pct", "price", "prev_close", None),
        ("open_pct", "open", "prev_close", "open_pct"),
        ("from_open_pct", "price", "open", "from_open_pct"),
    ):
        values[key] = None
        if row is None:
            reasons[key] = "MISSING"
        elif row.status != "TRADED":
            reasons[key] = row.status
        else:
            num, den = getattr(row, top), getattr(row, bottom)
            if any(v is not None and v <= 0 for v in (num, den)):
                reasons[key] = "INVALID_PRICE"
            elif num is not None and den is not None:
                values[key] = (num - den) * 100 / den
            elif fallback and getattr(row, fallback) is not None:
                values[key] = getattr(row, fallback)
            else:
                reasons[key] = "FIELD_UNAVAILABLE"
    return values, reasons
