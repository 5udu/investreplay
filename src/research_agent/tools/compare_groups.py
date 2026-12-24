"""T03 固定成分左连接、差集和逐指标分母。"""

from decimal import Decimal, localcontext
from statistics import median

from ..domain.analysis import display, returns
from ..domain.market import CompareRequest, MarketRow, Snapshot
from ..domain.plans import Plan, RecordError


def _group(symbols: set[str], quotes: dict[str, MarketRow], metrics: list[str]) -> dict:
    samples: dict[str, list[Decimal]] = {"close_pct": [], "open_pct": [], "from_open_pct": []}
    details = []
    for symbol in sorted(symbols):
        values, reasons = returns(quotes.get(symbol))
        for field, value in values.items():
            if value is not None:
                samples[field].append(value)
        details.append(
            {"symbol": symbol, **{k: display(v) for k, v in values.items()}, "gaps": reasons}
        )
    close = samples["close_pct"]
    result = {
        "n_total": len(symbols),
        "n_valid": len(close),
        "denominators": {},
        "details": details,
    }
    for metric in metrics:
        key = {"mean_open_pct": "open_pct", "mean_from_open_pct": "from_open_pct"}.get(
            metric, "close_pct"
        )
        series = samples[key]
        result["denominators"][metric] = len(series)
        if not series:
            result[metric] = None
        elif metric == "n_up":
            result[metric] = sum(x > 0 for x in close)
        elif metric == "n_loss_ge_5pct":
            result[metric] = sum(x <= -5 for x in close)
        elif metric == "median_close_pct":
            result[metric] = display(median(close))
        else:
            result[metric] = display(sum(series, Decimal(0)) / len(series))
    return result


def compare_groups(plan: Plan, snapshot: Snapshot, request: CompareRequest) -> dict:
    """独立计算原组和可选对照组，区分成员缺失与行情缺失。"""
    if snapshot.purpose == "DECISION":
        raise RecordError("SNAPSHOT_PURPOSE_MISMATCH", 403)
    groups: dict[str, set[str]] = {}
    for member in plan.members:
        groups.setdefault(member.group_key, set()).add(member.symbol)
    if request.original_ref not in groups and plan.members:
        raise RecordError("UNKNOWN_ORIGINAL_GROUP", 422)
    original = groups.get(request.original_ref, set())
    comparison = None
    if request.comparison_ref is not None:
        if request.comparison_ref == "a01:reason" and snapshot.comparison is not None:
            comparison = set(snapshot.comparison)
        elif request.comparison_ref in groups:
            comparison = groups[request.comparison_ref]
        else:
            raise RecordError("UNKNOWN_COMPARISON_GROUP", 422)
    all_symbols = original | (comparison or set())
    if not all_symbols.issubset(snapshot.symbols):
        raise RecordError("SCOPE_MISMATCH", 403)
    quotes = {r.symbol: r for r in snapshot.rows if r.kind == "CLOSE"}
    if len(quotes) != sum(r.kind == "CLOSE" for r in snapshot.rows):
        raise RecordError("QUOTE_CONFLICT")
    with localcontext() as ctx:
        ctx.prec = 48
        result = {
            "original_ref": request.original_ref,
            "comparison_ref": request.comparison_ref,
            "quotes_ref": request.quotes_ref,
            "original": _group(original, quotes, request.metrics),
            "comparison": _group(comparison, quotes, request.metrics)
            if comparison is not None
            else None,
            "original_only": sorted(original - comparison) if comparison is not None else None,
            "comparison_only": sorted(comparison - original)
            if comparison is not None
            else None,
            "intersection": sorted(original & comparison) if comparison is not None else None,
            "missing_symbols": sorted(all_symbols - quotes.keys()),
            "invalid_price_symbols": sorted(
                s
                for s in all_symbols
                if s in quotes
                and returns(quotes[s])[1].get("close_pct") in ("INVALID_PRICE", "INVALID")
            ),
            "no_trade_symbols": sorted(
                s for s in all_symbols if s in quotes and quotes[s].status == "NO_TRADE"
            ),
            "warnings": list(snapshot.warnings),
            "formula_version": "returns-v1",
        }
    if comparison is None:
        result["warnings"].append("NO_COMPARISON")
    if not original:
        result["warnings"].append("EMPTY_ORIGINAL")
    return result
