"""T05 独立重算账目。只使用事件、行情和冻结的原始费率。"""

from decimal import ROUND_HALF_UP, Decimal

from ..adapters.records import Data
from ..domain.plans import RecordError


def verify_ledger(
    result: Data,
    days: list[str],
    raw: dict[str, Data],
    initial: int,
    signals: list[Data],
    keep: set[str],
    full: bool = False,
) -> None:
    """按日核验金额守恒、时序、成交价格、最大手数与跳过原因。"""

    def require(ok: bool) -> None:
        if not ok:
            raise RecordError("LEDGER_MISMATCH")

    def fee(amount: int, sell: bool = False) -> int:
        def rnd(rate: str) -> int:
            return int((Decimal(rate) * amount).quantize(Decimal(1), rounding=ROUND_HALF_UP))

        return max(500, rnd(".00025")) + rnd(".00001") + (rnd(".0005") if sell else 0)

    cash, qty, code, total = initial, 0, None, 0
    basis = 0
    events = {}
    for n, e in enumerate(result["events"], 1):
        require(e["seq"] == n)
        events.setdefault(e["session"], []).append(e)
    daily = result["daily"]
    stats = result["stats"]
    require(
        [d["session"] for d in daily] == days[: len(daily)]
        and (len(days) == len(daily) or bool(stats["issues"]))
    )
    candidates = {x["entry"]: x for x in signals}
    for d in daily:
        day = d["session"]
        held = qty > 0
        require(held == d["held_before_open"])
        sig = candidates.get(day)
        rows = events.pop(day, [])
        choices = [r for r in rows if not r["event"].startswith("SELL_")]
        require(len(choices) == int(bool(sig)))
        if sig:
            bar = raw.get(sig["code"], {}).get(day, {})
            one = 100 * (bar.get("open") or 0)
            expected = (
                "MISSING_SCORE"
                if not full and sig["breadth_T"] is None
                else "FILTERED"
                if sig["signal_id"] not in keep
                else "HELD_AT_AUCTION"
                if held
                else "HALTED"
                if bar.get("halt")
                else "OPEN_MISSING"
                if not one
                else "INSUFFICIENT_CASH"
                if one + fee(one) > cash
                else "BUY"
            )
            require(
                choices[0]["event"] == expected
                and choices[0]["signal_id"] == sig["signal_id"]
                and choices[0]["code"] == sig["code"]
            )
        for e in rows:
            side = e["event"]
            old_cash = cash
            if side in ("BUY", "SELL_OPEN", "SELL_CLOSE"):
                sell = side != "BUY"
                px = raw[e["code"]][day]["close" if side == "SELL_CLOSE" else "open"]
                n = e["qty"]
                gross = n * px
                charge = fee(gross, sell)
                require(
                    n > 0
                    and n % 100 == 0
                    and px == e["price_fen"]
                    and gross == e["gross_fen"]
                    and charge == e["fee_fen"]
                )
                total += charge
                if sell:
                    require(
                        n == qty
                        and code == e["code"]
                        and held
                        and e["pnl_fen"] == gross - charge - basis
                    )
                    cash += gross - charge
                    qty, code = 0, None
                else:
                    require(
                        not held and not qty and gross + 100 * px + fee(gross + 100 * px) > cash
                    )
                    basis = gross + charge
                    cash -= basis
                    qty, code = n, e["code"]
            else:
                require(e["fee_fen"] == e["gross_fen"] == e["qty"] == 0)
            require(
                cash >= 0 and cash == e["cash_fen"] and cash - old_cash == e["cash_delta_fen"]
            )
        mark = raw[code].get(day, {}).get("close") if code else 0
        equity = None if mark is None else cash + qty * mark
        require(
            (cash, qty, code, mark, equity)
            == (d["cash_fen"], d["qty"], d["code"], d["mark_fen"], d["equity_fen"])
        )
    require(stats["buys"] == sum(e["event"] == "BUY" for e in result["events"]))
    require(
        stats["closed"]
        == sum(e["event"] in ("SELL_OPEN", "SELL_CLOSE") for e in result["events"])
    )
    require(
        stats["worst_trade_fen"]
        == min((r["pnl_fen"] for r in result["events"] if "pnl_fen" in r), default=None)
    )
    require(
        not events
        and stats["fees_fen"] == total
        and stats["end_cash_fen"] == cash
        and stats["open_qty"] == qty
    )
    if stats["issues"]:
        require(stats["net_return_pct"] is None)
    else:
        peak = initial
        worst = 0.0
        for row in daily:
            peak = max(peak, row["equity_fen"])
            worst = max(worst, 100 * (1 - row["equity_fen"] / peak))
        require(abs(worst - stats["max_drawdown_pct"]) < 1e-7)
        require(
            stats["equity_fen"] == equity
            and stats["net_return_pct"] == round((equity - initial) * 100 / initial, 8)
        )
