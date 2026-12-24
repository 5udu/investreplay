"""T06 逐事件核算。输入是已按评价时点裁剪的单笔事件，金额均为分。"""

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby

from ..adapters.records import Data
from ..domain.plans import RecordError


def events_as_of(events: list[Data], cutoff: datetime, *, retrospective: bool) -> list[Data]:
    """补录仅在事后视图可用。按时间稳定排序，检查同刻影响成本的未定顺序。"""
    visible = []
    for event in events:
        when = datetime.fromisoformat(event["occurred_at"])
        available = event.get("available_at")
        if when <= cutoff and (
            retrospective or available and datetime.fromisoformat(available) <= cutoff
        ):
            visible.append(event)
    return sorted(visible, key=lambda e: datetime.fromisoformat(e["occurred_at"]))


def reconcile_fees(events: list[Data]) -> list[Data]:
    """独立费用按委托键关联唯一成交。多笔对应或重复收费不猜测分配。"""
    fills = [dict(e) for e in events if e["event_type"] == "FILL"]
    for fee in (e for e in events if e["event_type"] == "FEE"):
        matched = [
            e for e in fills if fee.get("order_key") and fee["order_key"] == e.get("order_key")
        ]
        if (
            len(matched) != 1
            or matched[0]["fee_fen"] is not None
            or (fee.get("side") and fee["side"] != matched[0]["side"])
        ):
            raise RecordError("FEE_CONFLICT")
        matched[0]["fee_fen"] = fee["fee_fen"]
    return fills


def review_trade(events: list[Data]) -> Data:
    """按累计卖出比例分摊入场成本，缺费与缺估值只影响依赖字段。"""
    fills = reconcile_fees(events)
    if len({e["event_key"] for e in events}) != len(events):
        raise RecordError("DUPLICATE_EVENT")
    for _, group in groupby(fills, key=lambda e: datetime.fromisoformat(e["occurred_at"])):
        if len({e["side"] for e in group}) > 1:
            raise RecordError("ORDER_UNKNOWN")
    bought = sold = paid = proceeds = buy_fee = sell_fee = assigned = 0
    missing = set()
    allocations = []
    for e in fills:
        qty, amount, fee = e["qty"], e["amount_fen"], e["fee_fen"]
        if Decimal(e["price"]) * qty * 100 != amount:
            raise RecordError("AMOUNT_MISMATCH")
        if fee is None:
            missing.add(e["side"] + "_FEE_UNKNOWN")
        if e["side"] == "BUY":
            if sold:
                raise RecordError("REENTRY_UNSUPPORTED")
            paid += amount
            bought += qty
            buy_fee += fee or 0
        else:
            sold += qty
            if sold > bought:
                raise RecordError("OVERSELL")
            proceeds += amount
            sell_fee += fee or 0
            cumulative = (2 * (paid + buy_fee) * sold + bought) // (2 * bought)
            allocations.append(
                {
                    "sold_qty": qty,
                    "cost_fen": None if "BUY_FEE_UNKNOWN" in missing else cumulative - assigned,
                }
            )
            assigned = cumulative
    left = bought - sold
    mark = next(
        (
            e
            for e in reversed(events)
            if e["event_type"] == "OBSERVE"
            and e.get("price")
            and fills
            and datetime.fromisoformat(e["occurred_at"])
            >= datetime.fromisoformat(fills[-1]["occurred_at"])
        ),
        None,
    )
    market = (
        0
        if not left
        else int(
            (Decimal(mark["price"]) * left * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        if mark
        else None
    )
    cost = paid + buy_fee if bought and "BUY_FEE_UNKNOWN" not in missing else None
    remaining = 0 if bought and not left else cost - assigned if cost is not None else None
    realized = None if not bought or sold and missing else proceeds - sell_fee - assigned
    unrealized = market - remaining if market is not None and remaining is not None else None
    if left and not mark:
        missing.add("MARK_MISSING")
    types = {e["event_type"] for e in events}
    status = (
        ("CLOSED" if not left else "PARTIAL_EXIT" if sold else "OPEN")
        if bought
        else (
            "CANCELLED"
            if "CANCEL" in types
            else "UNFILLED"
            if "ORDER" in types
            else "MISSED"
            if events
            else "UNAVAILABLE"
        )
    )
    return {
        "status": status,
        "bought_qty": bought,
        "sold_qty": sold,
        "remaining_qty": left if events else None,
        "buy_amount_fen": paid,
        "sell_amount_fen": proceeds,
        "buy_fee_fen": None if "BUY_FEE_UNKNOWN" in missing else buy_fee,
        "sell_fee_fen": None if "SELL_FEE_UNKNOWN" in missing else sell_fee,
        "buy_cost_fen": cost,
        "remaining_cost_fen": remaining,
        "market_fen": market if bought else None,
        "gross_fen": proceeds + market - paid if bought and market is not None else None,
        "realized_fen": realized,
        "unrealized_fen": unrealized,
        "total_fen": realized + unrealized
        if realized is not None and unrealized is not None
        else None,
        "mark_at": mark["occurred_at"] if left and mark else None,
        "allocations": allocations,
        "issues": sorted(missing),
    }
