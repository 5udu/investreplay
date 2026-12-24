"""交易源使用独立白名单。只读指定回放的两个文件，不解释原文中的操作指令。"""

import csv
import hashlib
import io
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ..domain.market import CN
from ..domain.plans import RecordError
from ..domain.trades import ExecutionEvent, Preview, TradeData
from ..settings import TradeFiles, resource_root
from ..storage import local_path
from .records import Data, stamp


def replay_root() -> Path:
    """两种安装方式均读取同一组随包合成数据。"""
    return local_path(resource_root(), Path("tests/fixtures/replay"))


def _wall(raw: str) -> datetime:
    return datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=CN)


def _replay() -> tuple[TradeData, Data]:
    root = replay_root()
    payload = local_path(root, Path("replay.json")).read_bytes()
    inputs = local_path(root, Path("input.json")).read_bytes()
    source = json.loads(payload, parse_float=Decimal)
    input_hash = hashlib.sha256(inputs).hexdigest()
    (item,) = source["items"]
    if not isinstance(item, dict) or not isinstance(item.get("order"), dict):
        raise RecordError("SOURCE_INVALID", 422)
    if (
        source["version"] != 1
        or item["replay"] is not True
        or item["mode"] != "盘中回放"
        or item["source"] != "InvestReplay 合成回放"
        or item["code"] != "990088"
        or item["time"] != "20261216145000"
        or item["inputSHA256"] != input_hash
        or item.get("source_kind", "REPLAY") != "REPLAY"
        or item["state"] != "模拟持有"
        or item["order"]["status"] != "持仓"
        or item["selected"] is not True
    ):
        raise RecordError("SOURCE_CONFLICT")
    saved = datetime.fromisoformat(item["replayAt"])
    order = item["order"]
    intent, fill, mark = (_wall(item[k]) for k in ("time", "entryTime", "lastTime"))
    if not intent <= fill <= mark <= saved:
        raise RecordError("SOURCE_CONFLICT")
    trade = TradeData(
        source_key="radar:synthetic:990088",
        source_kind="REPLAY",
        symbol="SH990088",
        intent_at=intent,
        events=[
            ExecutionEvent(
                event_key="signal", event_type="OBSERVE", occurred_at=intent, available_at=saved
            ),
            ExecutionEvent(
                event_key="entry",
                event_type="FILL",
                side="BUY",
                occurred_at=fill,
                available_at=saved,
                price=str(item["entry"]),
                qty=order["qty"],
                amount_fen=order["amount"],
                fee_fen=order["buyFee"],
            ),
            ExecutionEvent(
                event_key="mark",
                event_type="OBSERVE",
                occurred_at=mark,
                available_at=saved,
                price=str(item["lastPrice"]),
            ),
        ],
    )
    candidate = next((c for c in json.loads(inputs)["候选"] if c["代码"] == item["code"]), None)
    if candidate is None:
        raise RecordError("SOURCE_CONFLICT")
    group = candidate["同板其他个股"]
    alert = candidate["预警"]
    return trade, {
        "replay_context": {
            "alert_time": alert["时间"],
            "alert_pct": str(alert["预警时板块上涨比例"]),
            "up": group["上涨"],
            "denominator": group["样本"],
            "as_of": stamp(intent),
        },
        "source_id": "radar_1450",
        "proof_kind": "MARKET_PROXY",
        "saved_at": stamp(saved),
        "input_sha256": input_hash,
        "replay_sha256": hashlib.sha256(payload).hexdigest(),
    }


def _csv_trade(files: TradeFiles, key: str) -> tuple[TradeData, Data]:
    if not files.csv:
        raise RecordError("SOURCE_NOT_AUTHORIZED", 403)
    path = Path(files.csv)
    raw = local_path(path.parent, Path(path.name)).read_bytes()
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if (
        rows.fieldnames
        != "source_key,event_key,symbol,event_type,side,occurred_at,available_at,qty,price,amount_fen,fee_fen,order_key".split(
            ","
        )
    ):
        raise RecordError("INVALID_HEADER", 422)
    events = []
    symbols = set()
    for row in rows:
        if None in row or None in row.values():
            raise RecordError("CSV_ROW_WIDTH", 422)
        if row.pop("source_key") != key:
            continue
        symbols.add(row.pop("symbol"))
        fields = {
            k: int(v) if k in ("qty", "amount_fen", "fee_fen") else v
            for k, v in row.items()
            if v
        }
        events.append(ExecutionEvent.model_validate(fields))
    if len(symbols) != 1 or key.startswith("radar:"):
        raise RecordError("SOURCE_CONFLICT")
    return TradeData(
        source_kind=files.source_kind, source_key=key, symbol=symbols.pop(), events=events
    ), {
        "source_id": "trade_csv",
        "saved_at": None,
        "file_digest": hashlib.sha256(raw).hexdigest(),
        "proof_kind": "FILL_FILE" if files.source_kind == "REAL" else "PAPER_LEDGER",
    }


def resolve_source(request: Preview, files: TradeFiles) -> tuple[TradeData, Data]:
    """按可信入口绑定证明等级、单位及内容指纹。"""
    if request.manual:
        return request.manual, {
            "source_id": "manual",
            "proof_kind": "SELF_REPORT",
            "saved_at": None,
        }
    try:
        if request.source_id == "trade_csv":
            return _csv_trade(files, request.source_key)
        return _replay()
    except OSError as exc:
        raise RecordError("SOURCE_UNAVAILABLE", 422) from exc
    except (csv.Error, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise RecordError("SOURCE_INVALID", 422) from exc
