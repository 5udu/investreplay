"""用同一研究样本重放独立账户，保留成本与首个分歧。"""

from collections.abc import Callable

from ..adapters.records import Data
from ..experiments.controls import compare, sample
from ..experiments.ledger import replay
from ..tools.verify_experiment import verify_ledger


def simulate(
    days: list[str],
    signals: list[Data],
    prices: Data,
    mask: set[str],
    *,
    cash: int,
    draws: int,
    seed: int,
    check: Callable[[], None] | None = None,
) -> Data:
    """复用旧核算器和独立校验，比较参与资格与实际成交。"""
    baseline = {row["signal_id"] for row in signals}

    def account(selection: set[str]) -> Data:
        output = replay(days, signals, prices, selection, cash=cash, check=check)
        verify_ledger(output, days, prices, cash, signals, selection, False)
        return output

    left, right = account(baseline), account(mask)
    controls = [
        {"draw": index, **account(sample(signals, mask, seed, index))["stats"]}
        for index in range(draws)
    ]
    comparison = compare(left, right, controls, {"controls": {"draws": draws}})
    return {"A": left, "B": right, "comparison": comparison}
