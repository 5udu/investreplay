"""每日单仓账户，价格及金额均以分计。先锁定竞价前持仓，再处理当日交易。"""

from collections.abc import Callable
from dataclasses import dataclass

from ..adapters.records import Data
from ..domain.plans import RecordError


@dataclass
class Position:
    """仅包含已发生的入场、成本和待履行的退出义务。"""

    signal: Data
    qty: int
    cost: int
    due: int
    timing: str


def fees(amount: int, sell: bool = False) -> int:
    """每个费用项目单独四舍五入，佣金下限五元。"""
    return (
        max(500, (amount + 2000) // 4000)
        + (amount + 50000) // 100000
        + ((amount + 1000) // 2000 if sell else 0)
    )


def affordable(cash: int, price: int) -> int:
    """含买费可负担的最大整手数量。"""
    qty = cash // (100 * price) * 100
    while qty and price * qty + fees(price * qty) > cash:
        qty -= 100
    return qty


def replay(
    days: list[str],
    signals: list[Data],
    raw: dict[str, Data],
    keep: set[str],
    *,
    cash: int = 1000000,
    full: bool = False,
    check: Callable[[], None] | None = None,
) -> Data:
    """在独立账户按日执行指定信号掩码。未知成交使后续路径不可判定。"""
    by_day = {r["entry"]: r for r in signals}
    if len(by_day) != len(signals):
        raise RecordError("DUPLICATE_SIGNAL")
    pos = None
    initial = peak = cash
    events, daily, issues = [], [], []
    worst = None
    max_dd = 0.0
    occupied = 0

    def event(
        sig: Data,
        reason: str,
        qty: int = 0,
        price: int = 0,
        cost: int = 0,
        delta: int = 0,
        **extra,
    ) -> None:
        events.append(
            dict(
                session=day,
                seq=len(events) + 1,
                code=sig["code"],
                signal_id=sig["signal_id"],
                event=reason,
                qty=qty,
                price_fen=price,
                gross_fen=qty * price,
                fee_fen=cost,
                cash_delta_fen=delta,
                cash_fen=cash,
                **extra,
            )
        )

    def sell(phase: str) -> None:
        nonlocal pos, cash, worst
        if not pos or pos.due != i or pos.timing != phase:
            return
        bar = raw[pos.signal["code"]].get(day, {})
        px = bar.get(phase)
        if bar.get("halt") or bar.get("blocked"):
            event(pos.signal, "SELL_BLOCKED", phase=phase)
            pos.timing, pos.due = "open", i + 1
        elif not px:
            issues.append("EXIT_UNKNOWN")
        else:
            amount = px * pos.qty
            cost = fees(amount, True)
            cash += amount - cost
            pnl = amount - cost - pos.cost
            event(
                pos.signal,
                "SELL_" + phase.upper(),
                pos.qty,
                px,
                cost,
                amount - cost,
                pnl_fen=pnl,
            )
            worst = pnl if worst is None else min(worst, pnl)
            pos = None

    for i, day in enumerate(days):
        if check:
            check()
        sig = by_day.get(day)
        held = bool(pos)
        reason = None
        if sig:
            quote = raw.get(sig["code"], {}).get(day, {})
            if not full and sig["breadth_T"] is None:
                reason = "MISSING_SCORE"
            elif sig["signal_id"] not in keep:
                reason = "FILTERED"
            elif held:
                reason = "HELD_AT_AUCTION"
            elif quote.get("halt"):
                reason = "HALTED"
            elif not quote.get("open"):
                reason = "OPEN_MISSING"
                issues.append(reason)
            elif not affordable(cash, quote["open"]):
                reason = "INSUFFICIENT_CASH"
            if reason:
                event(sig, reason)
        sell("open")
        if sig and not reason:
            price = quote["open"]
            qty = affordable(cash, price)
            amount = qty * price
            cost = fees(amount)
            cash -= amount + cost
            pos = Position(sig, qty, amount + cost, i + 1, "close")
            event(sig, "BUY", qty, price, cost, -amount - cost)
        sell("close")
        occupied += int(bool(pos) or held)
        mark = raw[pos.signal["code"]].get(day, {}).get("close") if pos else 0
        qty = pos.qty if pos else 0
        equity = dd = None
        if mark is None:
            issues.append("MARK_MISSING")
        else:
            equity = cash + qty * mark
            peak = max(peak, equity)
            dd = 100 * (peak - equity) / peak
            max_dd = max(max_dd, dd)
        daily.append(
            dict(
                session=day,
                held_before_open=held,
                cash_fen=cash,
                qty=qty,
                code=pos.signal["code"] if pos else None,
                mark_fen=mark,
                equity_fen=equity,
                drawdown_pct=dd,
            )
        )
        if any(x in issues for x in ("EXIT_UNKNOWN", "OPEN_MISSING")):
            break
    known = bool(daily) and not issues
    stats = dict(
        end_cash_fen=cash,
        open_qty=pos.qty if pos else 0,
        occupied_days=occupied,
        equity_fen=daily[-1]["equity_fen"] if known else None,
        net_return_pct=round((daily[-1]["equity_fen"] - initial) * 100 / initial, 8)
        if known
        else None,
        max_drawdown_pct=round(max_dd, 8) if known else None,
        worst_trade_fen=worst,
        fees_fen=sum(x["fee_fen"] for x in events),
        buys=sum(x["event"] == "BUY" for x in events),
        closed=sum("pnl_fen" in x for x in events),
        issues=sorted(set(issues)),
    )
    return dict(stats=stats, events=events, daily=daily)
