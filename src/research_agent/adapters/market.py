"""只读行情适配器。文件位置来自本机配置，不接受工具传入的路径或 SQL。"""

import csv
import json
import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import duckdb
from pydantic import ValidationError

from ..domain.market import CN, MarketRow, close_at
from ..domain.plans import RecordError
from ..samples import load_sample
from ..settings import Settings
from ..storage import local_path


def _validated(data: dict) -> MarketRow:
    try:
        return MarketRow.model_validate_json(
            json.dumps(data, ensure_ascii=False, allow_nan=False)
        )
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        field = error["loc"][0] if error["loc"] else ""
        if error["type"] == "missing" and field in MarketRow.model_fields:
            raise RecordError("MISSING_COLUMN_" + field, 422) from exc
        raise RecordError("INVALID_QUOTE_SCHEMA", 422) from exc


def _structured(path: Path, kind: str) -> Iterator[MarketRow]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        if kind == "json":
            rows = json.load(stream, parse_float=str)
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise RecordError("INVALID_QUOTE_SCHEMA", 422)
            for data in rows:
                yield _validated(data)
        else:
            reader = csv.DictReader(stream, strict=True)
            names = reader.fieldnames or []
            if len(names) != len(set(names)) or set(names) - MarketRow.model_fields.keys():
                raise RecordError("INVALID_HEADER", 422)
            for key, field in MarketRow.model_fields.items():
                if field.is_required() and key not in names:
                    raise RecordError("MISSING_COLUMN_" + key, 422)
            for raw in reader:
                if None in raw or None in raw.values():
                    raise RecordError("CSV_ROW_WIDTH", 422)
                yield _validated({k: v or None for k, v in raw.items()})


def _report(path: Path, day: date, symbols: dict[str, str]) -> Iterator[MarketRow]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    title = re.fullmatch(
        r"# (\d{4}) 年 (\d{1,2}) 月 (\d{1,2}) 日 A 股盘后核对表", lines[0] if lines else ""
    )
    if not title or date(*map(int, title.groups())) != day:
        raise RecordError("REPORT_DATE_MISMATCH", 422)
    section = next(
        (i for i, s in enumerate(lines) if re.fullmatch(r"## \d+ 只昨日涨停股的分时反馈", s)),
        None,
    )
    if section is None:
        raise RecordError("REPORT_SECTION_MISSING", 422)
    expected = "代码 名称 昨日首项 昨收 开盘 09:35 10:00 11:30 14:30 收盘涨幅 收盘价".split()
    table = []
    for line in lines[section + 1 :]:
        if not line.startswith("|"):
            if table or line.strip():
                break
            continue
        table.append([s.strip() for s in line.strip("|").split("|")])
    if not table or table[0] != expected:
        missing = next((name for name in expected if not table or name not in table[0]), None)
        raise RecordError(
            "MISSING_COLUMN_" + missing if missing else "INVALID_REPORT_HEADER", 422
        )
    if len(table) < 3 or len(table) - 2 != int(lines[section].split()[1]):
        raise RecordError("REPORT_COVERAGE_MISMATCH", 422)
    for cells in table[2:]:
        if len(cells) != len(expected) or not re.fullmatch(r"[0-9]{6}", cells[0]):
            raise RecordError("INVALID_REPORT_ROW", 422)
        if cells[0] not in symbols:
            continue
        if not all(cells[i].endswith("%") for i in range(4, 10)):
            raise RecordError("INVALID_REPORT_UNIT", 422)
        yield MarketRow(
            symbol=symbols[cells[0]],
            event_time=close_at(day),
            kind="CLOSE",
            adjustment="raw",
            available_at=None,
            prev_close=Decimal(cells[3]),
            price=Decimal(cells[10]),
            open_pct=Decimal(cells[4][:-1]),
        )


def _daily(
    path: Path, day: date, previous: date | None, symbols: dict[str, str]
) -> Iterator[MarketRow]:
    if not symbols:
        return
    with duckdb.connect(
        str(path), read_only=True, config={"enable_external_access": "false"}
    ) as db:
        sql = """SELECT d.ts_code,d.open,d.close,d.volume,p.close,d.fetched_at
               FROM stock_daily d LEFT JOIN stock_daily p
                 ON p.ts_code=d.ts_code AND p.trade_date=? AND p.adj_type=d.adj_type
                 AND p.source=d.source
               WHERE d.trade_date=? AND d.adj_type='qfq' AND d.ts_code IN (SELECT unnest(?))"""
        rows = db.execute(sql, [previous, day, list(symbols)]).fetchall()
    for code, opening, price, volume, prev, fetched in rows:
        yield MarketRow(
            symbol=symbols[code],
            event_time=close_at(day),
            kind="CLOSE",
            adjustment="qfq",
            available_at=None,
            ingested_at=fetched.replace(tzinfo=CN) if fetched else None,
            status="NO_TRADE" if volume == 0 else "TRADED",
            prev_close=Decimal(str(prev)) if prev is not None else None,
            open=Decimal(str(opening)) if opening is not None else None,
            price=Decimal(str(price)) if price is not None else None,
        )


def read_market(
    settings: Settings, dataset: str, day: date, scope: list[str]
) -> tuple[list[MarketRow], list[str] | None, list[str]]:
    """读取指定日和范围，返回报价、样例对照组及数据精度限制。"""
    if dataset == "a01":
        sample = load_sample(settings, "a01")
        if day != sample.evaluation_date:
            raise RecordError("NO_DATA_FOR_DATE", 422)
        rows = [
            MarketRow(
                symbol=r.symbol,
                event_time=close_at(day),
                available_at=None,
                kind="CLOSE",
                adjustment="raw",
                price=r.close_cny,
                prev_close=r.prev_close_cny,
                open_pct=r.open_pct,
                from_open_pct=r.from_open_pct,
            )
            for r in sample.rows
            if r.symbol in scope
        ]
        comparison = [
            r.symbol for r in sample.rows if "机器人" in r.reason_first and r.symbol in scope
        ]
        return rows, comparison, ["A01_ORIGINAL_SCOPE_ONLY", "SOURCE_OPEN_RETURNS"]
    sources = settings.sources
    if dataset not in sources.files:
        raise RecordError("SOURCE_NOT_AUTHORIZED", 403)
    if day not in sources.sessions:
        raise RecordError("SESSION_NOT_REGISTERED", 422)
    index = sources.sessions.index(day)
    previous = sources.sessions[index - 1] if index else None
    configured = Path(sources.files[dataset])
    path = local_path(configured.parent, Path(configured.name))
    warnings = []
    symbols = {s[2:]: s for s in scope}
    try:
        if dataset in {"csv", "json"}:
            rows = [
                r
                for r in _structured(path, dataset)
                if r.symbol in scope and r.event_time.astimezone(CN).date() == day
            ]
        else:
            if len(symbols) != len(scope):
                raise RecordError("AMBIGUOUS_SYMBOL", 422)
            if dataset == "report":
                rows = list(_report(path, day, symbols))
                warnings = ["REPORT_ROUNDED_OPEN_PCT", "NO_OPEN_PRICE"]
            else:
                rows = list(_daily(path, day, previous, symbols))
                warnings = ["ADJUSTED_HISTORY"]
                if previous is None:
                    warnings.append("NO_PREVIOUS_SESSION")
    except (OSError, duckdb.Error) as exc:
        raise RecordError("SOURCE_UNAVAILABLE", 503) from exc
    except (ValueError, InvalidOperation, csv.Error) as exc:
        raise RecordError("INVALID_SOURCE_DATA", 422) from exc
    return rows, None, warnings
