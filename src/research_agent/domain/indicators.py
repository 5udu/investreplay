"""可版本化的投研指标定义和时点观测。"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from ..settings import StrictModel
from .topics import ShortText

Feature = Literal["RHI-P", "RHI-C", "RHI-P-HOT", "STEI-CLOSE", "STEI-0945", "STEI-1000"]
Score = Annotated[Decimal, Field(ge=0, le=100, max_digits=25, decimal_places=22)]


class Observation(StrictModel):
    """每个数值关联一条来源，历史重建不作为已知时点数据。"""

    feature: Feature
    session_date: date
    value: Score
    source: ShortText
    visibility: Literal["VERIFIED", "RECONSTRUCTED"] = "RECONSTRUCTED"
    available_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_visibility(self) -> "Observation":
        if self.visibility == "VERIFIED" and self.available_at is None:
            raise ValueError("首次可见必须有明确时间")
        return self


class ImportObservations(StrictModel):
    """一次登记一批格式统一的观察值。"""

    items: list[Observation] = Field(min_length=1, max_length=5000)


class Condition(StrictModel):
    """同一交易日的点值比较。"""

    feature: Feature
    op: Literal["lt", "le", "gt", "ge", "eq"]
    threshold: Score | None = None
    other: Feature | None = None

    @model_validator(mode="after")
    def check_target(self) -> "Condition":
        if (self.threshold is None) == (self.other is None):
            raise ValueError("请选择一个常数或指标作为比较值")
        return self


class IndicatorSpec(StrictModel):
    """用可审核的比较规则定义一个组合指标。"""

    name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
    description: ShortText
    aggregation: Literal["all", "any"] = "all"
    conditions: list[Condition] = Field(min_length=1, max_length=12)


class RegisterIndicator(StrictModel):
    """对同名指标的修改需要明确当前版本。"""

    expected_version: int = Field(default=0, ge=0)
    spec: IndicatorSpec
