"""按月配额的稳定抽样与账户差异分析。"""

from collections import Counter, defaultdict
from math import ceil

from ..adapters.records import Data, digest, encode
from ..domain.plans import RecordError


def sample(pool: list[Data], kept: set[str], seed: int, index: int) -> set[str]:
    """每月无放回，按入场月匹配过滤后、资金检查前的信号数。"""
    quota = Counter()
    groups = defaultdict(list)
    for x in pool:
        m = x["entry"][:7]
        key = x["signal_id"]
        groups[m].append(key)
        quota[m] += int(key in kept)
    result = set()
    for m, ids in groups.items():
        ordered = sorted(
            ids, key=lambda k: (digest(encode(["monthly-sha256-v1", seed, index, m, k])), k)
        )
        result.update(ordered[: quota[m]])
    return result


def compare(a: Data, b: Data, controls: list[Data], spec: Data) -> Data:
    """用净收益差和权益逐日变化解释分歧，跨月归因按金额保持可加性。"""
    if len(controls) != spec["controls"]["draws"] or [r["draw"] for r in controls] != list(
        range(len(controls))
    ):
        raise RecordError("CONTROL_INCOMPLETE")
    ra, rb = a["stats"]["net_return_pct"], b["stats"]["net_return_pct"]
    delta = round(rb - ra, 8) if ra is not None and rb is not None else None
    distribution = sorted(
        round(r["net_return_pct"] - ra, 8)
        for r in controls
        if r["net_return_pct"] is not None and ra is not None
    )
    n = len(distribution)
    quantiles = {
        f"p{p:02d}": distribution[ceil(n * p / 100) - 1] if n else None for p in (5, 50, 95)
    }
    rank = (
        round(sum(v <= delta for v in distribution) * 100 / n, 4)
        if n and delta is not None
        else None
    )
    first = None
    monthly = {}
    previous = 0
    for x, y in zip(a["daily"], b["daily"], strict=False):
        d = x["session"]
        if d != y["session"]:
            raise RecordError("CALENDAR_MISMATCH")
        if first is None and (x["code"], x["qty"], x["cash_fen"]) != (
            y["code"],
            y["qty"],
            y["cash_fen"],
        ):
            first = d
        if None in (x["equity_fen"], y["equity_fen"]):
            break
        diff = y["equity_fen"] - x["equity_fen"]
        m = monthly.setdefault(d[:7], {"month": d[:7], "opening_gap_fen": previous})
        m.update(
            a_fen=x["equity_fen"], b_fen=y["equity_fen"], change_fen=diff - m["opening_gap_fen"]
        )
        previous = diff
    extreme = []
    for arm, book in (("A", a), ("B", b)):
        rows = [r for r in book["events"] if "pnl_fen" in r]
        extreme.extend({"arm": arm, **r} for r in sorted(rows, key=lambda r: r["pnl_fen"])[:3])
    return dict(
        delta_pp=delta,
        first_divergence=first,
        valid_draws=n,
        percentile=rank,
        quantiles=quantiles,
        months=list(monthly.values()),
        extremes=extreme,
    )
