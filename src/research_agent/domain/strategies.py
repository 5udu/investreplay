"""受控策略研究契约。"""

from datetime import date

from pydantic import AwareDatetime, Field, model_validator

from ..settings import StrictModel
from .plans import Key
from .topics import ShortText


class StrategyDraft(StrictModel):
    """同一份已登记信号上比较基准与时点可见的指标过滤。"""

    name: ShortText
    material_set_id: Key
    indicator_id: Key
    start_date: date
    end_date: date
    research_as_of: AwareDatetime
    initial_cash_fen: int = Field(default=1000000, ge=10000, le=100000000)
    controls: int = Field(default=30, ge=1, le=100)
    seed: int = 20261223
    parent_id: Key | None = None

    @model_validator(mode="after")
    def valid_window(self) -> "StrategyDraft":
        if not 0 < (self.end_date - self.start_date).days <= 367:
            raise ValueError("验证窗口最多 367 个自然日")
        return self
