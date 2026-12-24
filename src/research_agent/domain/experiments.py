"""固定模板、版本和每次运行的授权。"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from ..adapters.records import digest
from ..settings import Limits, StrictModel, resource_root
from .plans import Key, Text

Template = Literal["BREADTH_GROUP", "SIGNAL_AUDIT", "BREADTH_AB"]
GRAPH = "experiment-v1"


def instructions() -> str:
    """从随包发布的方法卡加载受限指令。"""
    return (resource_root() / "methods/experiment/v1.md").read_text("utf8")


def implementation() -> str:
    """锁文件和纯计算源码共同标识计算版本，不随运行目录改变。"""
    base = Path(__file__).resolve().parents[1]
    paths = [
        resource_root() / "uv.lock",
        *sorted((base / "experiments").glob("*.py")),
        base / "tools/run_experiment.py",
        base / "tools/verify_experiment.py",
    ]
    return digest("\n".join(p.read_text("utf8") for p in paths))


class Window(StrictModel):
    start_date: date = date(2000, 1, 1)
    last_session: date = date(2099, 12, 31)


class Filter(StrictModel):
    feature: Literal["breadth_T"] = "breadth_T"
    op: Literal["ge"] = "ge"
    threshold: str = Field(default="50", pattern=r"^(?:100|[0-9]{1,2})(?:\.[0-9]{1,6})?$")


class Controls(StrictModel):
    kind: Literal["MONTHLY_COUNT"] = "MONTHLY_COUNT"
    draws: Literal[500] = 500
    seed: int = 20261223


class Draft(StrictModel):
    question: Text
    template: Template | None = None
    material_set_id: Key | None = None
    window: Window = Window()
    filter: Filter = Filter()
    comparison: Literal["COMMON_SCORED"] = "COMMON_SCORED"
    price_mode: Literal["OPEN_PROXY"] = "OPEN_PROXY"
    initial_cash_fen: Literal[1000000] = 1000000
    fee_policy: Literal["DEMO_FEES"] = "DEMO_FEES"
    exit_policy: Literal["NEXT_CLOSE"] = "NEXT_CLOSE"
    controls: Controls = Controls()
    parent_task_id: Key | None = None

    @model_validator(mode="after")
    def validate_window(self) -> "Draft":
        if (
            self.window.start_date > self.window.last_session
            or Decimal(self.filter.threshold) > 100
        ):
            raise ValueError("区间无效")
        return self


class Change(StrictModel):
    field: Literal["filter.threshold"]
    value: str


class Fork(StrictModel):
    expected_version: int
    change: Change
    reason: Text


class Budget(StrictModel):
    max_steps: int | None = Field(default=None, gt=0)
    timeout_seconds: int | None = Field(default=None, gt=0)
    max_supplements: int = Field(default=1, ge=0, le=2)
    max_model_calls: int = Field(default=0, ge=0, le=4)
    max_tokens: int = Field(default=0, ge=0)
    max_cost_fen: int = Field(default=0, ge=0)


class Confirm(StrictModel):
    confirmed_digest: Text
    engine: Literal["rule", "model"] = "rule"
    share_aggregates: bool = False
    budget: Budget = Budget()
    rerun: bool = False


class ExperimentRunSpec(StrictModel):
    experiment_version_id: Key
    confirmed_digest: Text
    engine: Literal["rule", "model"]
    share_aggregates: bool
    budget: Limits
    graph_version: Literal["experiment-v1"] = GRAPH
    method_digest: str
    provider: Literal["off", "mock", "deepseek"]


def method_version() -> str:
    """模型指令与计算版本分别绑定。"""
    return digest(instructions())
