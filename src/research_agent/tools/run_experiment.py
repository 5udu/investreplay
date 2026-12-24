"""T07 固定模板的计算单元。输入只来自冻结清单，计算不写入业务库。"""

import json
from collections.abc import Callable
from decimal import Decimal

from ..adapters.records import Data
from ..domain.plans import RecordError
from ..experiments.breadth import compute_breadth
from ..experiments.controls import compare, sample
from ..experiments.ledger import replay
from ..experiments.signal import audit_signal, bars
from .verify_experiment import verify_ledger


class Experiment:
    """按需重建只读价格索引。中断重启从已核验的步骤产物恢复。"""

    def __init__(self, data: dict[str, bytes], spec: Data, check: Callable[[], None]):
        self.data, self.spec, self.check = data, spec, check
        self.raw = {}
        self.end = spec["window"]["last_session"]
        self.start = spec["window"]["start_date"]
        self.initial = spec["initial_cash_fen"]

    def prepare(self, scores: Data, signals: list[Data]) -> None:
        if self.raw:
            return
        sc = {x["day"]: x["breadth"] for x in scores["scores"]}
        valid = [k for k, v in sc.items() if v is not None]
        if not valid:
            raise RecordError("EMPTY_WINDOW")
        self.calendar = [
            day for day in json.loads(self.data["calendar"]) if self.start <= day <= self.end
        ]
        self.days = [d for d in self.calendar if min(valid) < d <= self.end]
        if not self.days:
            raise RecordError("EMPTY_WINDOW")
        self.raw = bars(self.data, self.end)
        self.signals = [x for x in signals if x["T"] >= self.start and x["entry"] <= self.end]
        self.pool = [
            p for p in self.signals if p["entry"] in self.days and p["breadth_T"] is not None
        ]
        threshold = Decimal(self.spec["filter"]["threshold"])
        self.keep = {
            p["signal_id"] for p in self.pool if Decimal(str(p["breadth_T"])) >= threshold
        }

    def account(self, arm: str) -> Data:
        full = arm == "FULL"
        days = self.calendar if full else self.days
        keep = self.keep if arm == "B" else {x["signal_id"] for x in self.signals}
        result = replay(
            days, self.signals, self.raw, keep, cash=self.initial, full=full, check=self.check
        )
        verify_ledger(result, days, self.raw, self.initial, self.signals, keep, full)
        return result

    def run(self, step: str, prior: Data) -> Data:
        """分组、信号、双账户沿同一条有序流水线运行。"""
        if step == "manifest":
            return {"digest": self.spec["manifest_digest"], "roles": sorted(self.data)}
        if step == "scores":
            return compute_breadth(self.data, self.start, self.end)
        if step == "audit":
            return audit_signal(self.data, prior["scores"], self.end)
        if step == "verify":
            return {
                "verified": prior["scores"]["verified"]
                and prior.get("audit", {}).get("verified", True),
                "steps": list(prior),
            }
        if step == "aggregate":
            if "arm_A" not in prior:
                return {"mode": self.spec["template"]}
            controls = [
                r
                for k, batch in sorted(prior.items())
                if k.startswith("control_")
                for r in batch["draws"]
            ]
            return compare(prior["arm_A"], prior["arm_B"], controls, self.spec)
        self.prepare(prior["scores"], prior["audit"]["signals"])
        if step == "arm_A":
            return {
                **self.account("A"),
                "full": self.account("FULL"),
                "signals": self.signals,
                "common_start": self.days[0],
                "pool_count": len(self.pool),
                "kept": len(self.keep),
            }
        if step == "arm_B":
            return self.account("B")
        start = int(step.split("_")[1])
        draws = []
        for i in range(start, start + 50):
            self.check()
            keep = sample(self.pool, self.keep, self.spec["controls"]["seed"], i)
            book = replay(self.days, self.signals, self.raw, keep, cash=self.initial)
            verify_ledger(book, self.days, self.raw, self.initial, self.signals, keep)
            draws.append(dict(draw=i, selected=sorted(keep), **book["stats"]))
        return {"draws": draws}
