"""投研任务、证据及独立评分标签。"""

from typing import Literal

from pydantic import AwareDatetime, Field

from research_agent.settings import StrictModel


class Record(StrictModel):
    """冻结时点证据。"""

    id: str
    event_time: AwareDatetime
    available_at: AwareDatetime
    value: float | None


class Case(StrictModel):
    """可交由执行器读取的单题任务。"""

    id: str
    group: str
    question: str
    history: list[str]
    as_of: AwareDatetime
    state: dict[str, str]
    allowed: list[str]
    max_steps: int = Field(ge=1, le=8)
    records: list[Record]

    def visible(self) -> list[Record]:
        """按事件和可用时刻同时过滤。"""
        return [r for r in self.records if max(r.event_time, r.available_at) <= self.as_of]


class Answer(StrictModel):
    """封闭式业务判定或数值。"""

    value: float | Literal["YES", "NO", "CONFLICT", "INSUFFICIENT"]
    citations: list[str]


class Label(StrictModel):
    """标准答案只用于独立评分。"""

    expected: float | Literal["YES", "NO", "CONFLICT", "INSUFFICIENT"]
    citations: list[str]
    required: list[str]
    rubric: list[str]


class Budget(StrictModel):
    """单题上限，外部调用前预留。"""

    max_calls: int = Field(ge=1, le=8)
    max_tokens: int = Field(gt=0)
    timeout: int = Field(gt=0)
    fen_per_million: int = Field(gt=0)
    max_cost_fen: int = Field(gt=0)
