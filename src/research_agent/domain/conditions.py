"""只允许有明确观测时点和单位的单项条件及其组合。"""

from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from ..settings import StrictModel


class Condition(StrictModel):
    """涨幅用百分点，家数用整数，subject 为代码或原计划组名。"""

    subject: Annotated[str, Field(min_length=1)]
    metric: Literal["return_pct", "mean_return_pct", "n_up"]
    operator: Literal["gt", "ge", "lt", "le", "eq"]
    threshold: Annotated[Decimal, Field(allow_inf_nan=False, max_digits=36, decimal_places=24)]
    unit: Literal["pct", "count"]
    window: AwareDatetime
    rule_version: Literal["point-v1"] = "point-v1"

    @model_validator(mode="after")
    def check_units(self) -> Self:
        """拒绝混用家数和百分数。"""
        if self.metric == "n_up":
            if (
                self.unit != "count"
                or self.threshold < 0
                or int(self.threshold) != self.threshold
            ):
                raise ValueError("上涨家数必须使用非负整数")
        elif self.unit != "pct":
            raise ValueError("涨幅阈值使用百分点")
        return self


class Rule(StrictModel):
    """一组预先登记的固定时点条件。"""

    aggregation: Literal["all", "any"]
    conditions: list[Condition] = Field(min_length=1)
