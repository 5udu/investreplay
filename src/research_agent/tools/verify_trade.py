"""T05 独立从原事件复核数量、现金流、分摊和估值，拒绝错误结果。"""

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from ..adapters.records import Data
from ..domain.plans import RecordError


def verify_trade(events: list[Data], result: Data) -> None:
    """根据订单和原始费用重新算账，不依赖 T06 计算函数。"""

    def cents(x: Decimal) -> int:
        return int(x.to_integral_value(rounding=ROUND_HALF_UP))

    def check(ok: bool) -> None:
        if not ok:
            raise RecordError("TRADE_MISMATCH")

    fills = [e for e in events if e["event_type"] == "FILL"]
    buys = [e for e in fills if e["side"] == "BUY"]
    sells = [e for e in fills if e["side"] == "SELL"]
    check(fills == buys + sells)
    fees = {}
    for f in events:
        if f["event_type"] == "FEE":
            key = f.get("order_key")
            check(
                bool(key)
                and key not in fees
                and sum(t.get("order_key") == key for t in fills) == 1
            )
            fees[key] = f["fee_fen"]

    def side(rows: list[Data]) -> tuple[int, int, int | None]:
        q = a = total = 0
        known = True
        for e in rows:
            q += e["qty"]
            a += e["amount_fen"]
            check(Decimal(e["price"]) * 100 * e["qty"] == e["amount_fen"])
            fee = e["fee_fen"]
            if e.get("order_key") in fees:
                check(fee is None)
                fee = fees[e["order_key"]]
            if fee is None:
                known = False
            else:
                total += fee
        return q, a, total if known else None

    n, b, bf = side(buys)
    m, s, sf = side(sells)
    check(m <= n)
    cost = b + bf if n and bf is not None else None
    consumed = 0
    check(len(result["allocations"]) == len(sells))
    for fill, part in zip(sells, result["allocations"], strict=True):
        start = consumed
        consumed += fill["qty"]
        check(part["sold_qty"] == fill["qty"])
        check(
            part["cost_fen"]
            == (
                cents(Decimal(cost * consumed) / n) - cents(Decimal(cost * start) / n)
                if cost is not None
                else None
            )
        )
    allocated = cents(Decimal(cost * m) / n) if cost is not None else None
    basis = 0 if n and n == m else cost - allocated if cost is not None else None
    marks = [
        e
        for e in events
        if e["event_type"] == "OBSERVE"
        and e.get("price")
        and fills
        and datetime.fromisoformat(e["occurred_at"])
        >= datetime.fromisoformat(fills[-1]["occurred_at"])
    ]
    mark = marks[-1] if marks and n > m else None
    value = (
        cents(Decimal(mark["price"]) * 100 * (n - m)) if mark else 0 if n and n == m else None
    )
    net = (
        0
        if n and not m
        else s - sf - allocated
        if sf is not None and allocated is not None
        else None
    )
    types = {e["event_type"] for e in events}
    status = "UNAVAILABLE"
    if n:
        status = "CLOSED" if m == n else "PARTIAL_EXIT" if m else "OPEN"
    elif types:
        status = (
            "CANCELLED" if "CANCEL" in types else "UNFILLED" if "ORDER" in types else "MISSED"
        )
    expected = {
        "status": status,
        "bought_qty": n,
        "sold_qty": m,
        "remaining_qty": n - m if events else None,
        "buy_amount_fen": b,
        "sell_amount_fen": s,
        "buy_fee_fen": bf,
        "sell_fee_fen": sf,
        "market_fen": value,
        "buy_cost_fen": cost,
        "remaining_cost_fen": basis,
        "gross_fen": s + value - b if value is not None else None,
        "realized_fen": net,
        "mark_at": mark["occurred_at"] if mark else None,
        "unrealized_fen": value - basis if value is not None and basis is not None else None,
        "total_fen": s - sf + value - cost
        if value is not None and sf is not None and cost is not None
        else None,
    }
    check(all(result[k] == v for k, v in expected.items()))
