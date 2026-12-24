"""汇总各组指标，未适用的分母返回空值。"""

from math import ceil
from statistics import median

from research_agent.adapters.records import Data


def summarize(rows: list[Data]) -> Data:
    """引用按整题精确匹配，工具按微平均统计。"""
    grades = [r["grade"] for r in rows]

    def rate(n: int, d: int) -> float | None:
        return round(n / d, 6) if d else None

    def total(field: str) -> int:
        return sum(g[field] for g in grades)

    def optional(field: str) -> float | None:
        items = [g[field] for g in grades if g[field] is not None]
        return rate(sum(items), len(items))

    times = sorted(r["latency_ms"] for r in rows)
    n = len(rows)
    return dict(
        n=n,
        successes=total("success"),
        task_success_rate=rate(total("success"), n),
        numerical_accuracy=optional("numeric_pass"),
        citation_accuracy=rate(sum(g["checks"]["citations"] for g in grades), n),
        temporal_leakage_rate=rate(total("leaked"), n),
        tool_precision=rate(total("matches"), total("attempts")),
        tool_recall=rate(total("matches"), total("required")),
        invalid_rate=rate(total("invalid"), total("attempts")),
        repeat_rate=rate(total("repeated"), total("attempts")),
        recovery_rate=optional("recovered"),
        recovery_n=sum(g["recovered"] is not None for g in grades),
        p50_ms=median(times),
        p95_ms=times[ceil(n * 0.95) - 1],
        **{
            k: sum(r["usage"][k] for r in rows)
            for k in ("tokens", "calls", "estimated_fen", "unsettled")
        },
    )
