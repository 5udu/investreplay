"""在冻结信号和指标证据上执行策略对照。"""

import json
from collections.abc import Callable
from pathlib import Path

from ..adapters.records import Data, digest, encode
from ..adapters.research_sources import inputs
from ..domain.plans import RecordError
from ..experiments.signal import bars
from ..strategies.simulation import simulate


def execute(home: Path, frozen: Data, check: Callable[[], None] | None = None) -> Data:
    """读取冻结清单，重放两套账户和随机对照。"""
    data = inputs(home, frozen["manifest"])
    end = frozen["request"]["end_date"]
    days = frozen["days"]
    if set(days) - set(json.loads(data["calendar"])):
        raise RecordError("CALENDAR_MISMATCH")
    prices = bars(data, end)
    accepted = [s for s in frozen["screen"] if s["value"] is not None]
    if not accepted:
        raise RecordError("INDICATOR_EVIDENCE_INSUFFICIENT", 422)
    # 旧账本以 breadth_T 是否有值区分可比样本。新版掩码已经独立冻结。
    signals = [{**item["signal"], "breadth_T": 1} for item in accepted]
    mask = {item["signal"]["signal_id"] for item in accepted if item["value"]}
    result = simulate(
        days,
        signals,
        prices,
        mask,
        cash=frozen["request"]["initial_cash_fen"],
        draws=frozen["request"]["controls"],
        seed=frozen["request"]["seed"],
        check=check,
    )
    return {
        **result,
        "spec_digest": digest(encode(frozen)),
        "qualified": len(accepted),
        "kept": len(mask),
        "unknown": len(frozen["screen"]) - len(accepted),
        "scope": "已归档信号、可见指标、开盘价模拟与独立账户对照",
        "screen": frozen["screen"],
    }
