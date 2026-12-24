"""研究轮次的结构化工具动作。"""

from typing import Literal, Protocol

from pydantic import Field, model_validator

from ...adapters.records import Data
from ...settings import StrictModel


class Action(StrictModel):
    """模型可调用工具、选择已取证结果或请求澄清。"""

    kind: Literal["tool", "finish", "clarify"]
    tool: str | None = None
    arguments: Data = Field(default_factory=dict)
    select: list[int] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def check_action(self) -> "Action":
        if self.kind == "tool":
            if not self.tool or self.select:
                raise ValueError("工具动作缺少名称或含有选择项")
        elif self.tool or self.arguments or (self.kind == "clarify" and self.select):
            raise ValueError("结束和澄清动作不能带工具")
        return self


class ModelUnavailable(Exception):
    """模型失败时保留现有的本地证据。"""


class Provider(Protocol):
    """执行层通过统一接口取得下一步动作。"""

    async def choose(self, context: Data, step: int) -> Action:
        """根据问题、工具和实际观察返回动作。"""
        ...
