"""T02 先筛选当时可见的版本，再投影字段和生成清单。"""

from collections import defaultdict
from datetime import datetime

from ..adapters.connector import MarketConnector, freeze
from ..domain.market import CN, FIELDS, Purpose, Snapshot, SnapshotRequest
from ..domain.plans import RecordError
from ..settings import Settings


def get_snapshot(
    settings: Settings,
    request: SnapshotRequest,
    *,
    scope_ref: str,
    symbols: list[str],
    purpose: Purpose,
    as_of: datetime,
) -> Snapshot:
    """按已绑定用途、截止点、原始名单限制行情，避免用最新值回填历史。"""
    if scope_ref != request.scope_ref:
        raise RecordError("SCOPE_MISMATCH", 403)
    if as_of.utcoffset() is None or request.trade_date > as_of.astimezone(CN).date():
        raise RecordError("FUTURE_SESSION", 403)
    if purpose != "RECONSTRUCTION" and request.dataset in {"a01", "duckdb", "report"}:
        raise RecordError("UNKNOWN_AVAILABILITY", 403)
    scope = sorted(set(symbols))
    records, comparison, warnings = MarketConnector(settings).fetch(request, scope)
    source = (record.value for record in records)
    if purpose == "RECONSTRUCTION":
        warnings.append("RETROSPECTIVE_ONLY")
    grouped = defaultdict(list)
    for row in source:
        if row.event_time > as_of:
            continue
        if row.available_at is None:
            if purpose != "RECONSTRUCTION":
                if "UNKNOWN_AVAILABILITY_EXCLUDED" not in warnings:
                    warnings.append("UNKNOWN_AVAILABILITY_EXCLUDED")
                continue
        elif row.available_at > as_of:
            continue
        grouped[(row.symbol, row.event_time, row.kind)].append(row)
    rows = []
    for versions in grouped.values():
        last = max(
            (v.available_at for v in versions if v.available_at is not None), default=None
        )
        latest = [v for v in versions if v.available_at == last]
        values = {v.model_copy(update={"ingested_at": None}) for v in latest}
        if len(values) > 1:
            raise RecordError("QUOTE_CONFLICT")
        row = max(latest, key=lambda r: r.ingested_at or r.event_time)
        hidden = {f: None for f in FIELDS if f not in request.fields}
        if purpose != "RECONSTRUCTION" and row.ingested_at and row.ingested_at > as_of:
            hidden["ingested_at"] = None
        rows.append(row.model_copy(update=hidden))
    rows.sort(key=lambda r: (r.symbol, r.event_time, r.kind))
    if len({r.adjustment for r in rows}) > 1:
        raise RecordError("ADJUSTMENT_CONFLICT")
    if not rows:
        warnings.append("NO_VISIBLE_QUOTES")
    return Snapshot(
        dataset=request.dataset,
        scope_ref=scope_ref,
        trade_date=request.trade_date,
        purpose=purpose,
        as_of=as_of,
        fields=request.fields,
        rows=rows,
        symbols=scope,
        warnings=warnings,
        comparison=comparison,
    )


def manifest(snapshot: Snapshot) -> dict:
    """列出实际事件窗口、字段、覆盖和缺报，统计分母由各指标另算。"""
    times = [r.event_time for r in snapshot.rows]
    covered = {r.symbol for r in snapshot.rows}
    return {
        **freeze(snapshot),
        "dataset": snapshot.dataset,
        "trade_date": snapshot.trade_date.isoformat(),
        "as_of": snapshot.as_of.isoformat(),
        "purpose": snapshot.purpose,
        "fields": snapshot.fields,
        "event_min": min(times).isoformat() if times else None,
        "event_max": max(times).isoformat() if times else None,
        "rows": len(times),
        "n_total": len(snapshot.symbols),
        "n_covered": len(covered),
        "coverage": {"numerator": len(covered), "denominator": len(snapshot.symbols)},
        "no_trade_symbols": sorted({r.symbol for r in snapshot.rows if r.status == "NO_TRADE"}),
        "adjustment": snapshot.rows[0].adjustment if snapshot.rows else None,
        "missing_symbols": sorted(set(snapshot.symbols) - covered),
        "warnings": snapshot.warnings,
    }
