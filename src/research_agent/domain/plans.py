"""预案写命令、检索与追问的输入边界。"""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from ..settings import StrictModel
from .conditions import Rule

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:-]{1,128}$")]
Symbol = Annotated[str, Field(pattern=r"^(SH|SZ|BJ)[0-9]{6}$")]
Mode = Literal["ADOPTED", "RECONSTRUCTION"]


class RecordError(Exception):
    """可安全返回给调用方的业务错误，不携带原始材料。"""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class Member(StrictModel):
    """固定原组与归组理由，同一标的可分属多个组。"""

    symbol: Symbol
    group_key: Text
    inclusion_reason: Text


class Plan(StrictModel):
    """原始观察卡。保留历史文本，只有结构化条件可以求值。"""

    trade_date: date
    topic: Text
    thesis: Text
    original_text: Annotated[str, Field(pattern=r"\S")]
    observe_window: Text
    members: list[Member]
    trigger: Text | Rule | None = None
    invalidate: Text | Rule | None = None
    rule_version: Text = Field(
        default_factory=lambda data: (
            "point-v1"
            if any(isinstance(data.get(field), Rule) for field in ("trigger", "invalidate"))
            else "text-v1"
        )
    )

    @model_validator(mode="after")
    def unique_members(self) -> Self:
        """拒绝组内重复和来源不明的空白原文。"""
        if len({(m.group_key, m.symbol) for m in self.members}) != len(self.members):
            raise ValueError("同一组内标的重复")
        for rule in (self.trigger, self.invalidate):
            if isinstance(rule, Rule):
                if self.rule_version != "point-v1":
                    raise ValueError("结构化条件须使用 point-v1")
                for item in rule.conditions:
                    subjects = {
                        m.symbol if item.metric == "return_pct" else m.group_key
                        for m in self.members
                    }
                    if item.subject not in subjects:
                        raise ValueError("条件对象不在原始名单内")
        return self


class Create(StrictModel):
    """录入观察卡，导入历史报告时必须同时给出来源定位。"""

    plan: Plan
    source: Text | None = None
    source_task_id: Key | None = None
    source_refs: list[Key] = Field(default_factory=list, max_length=16)


class Change(StrictModel):
    """用户显式操作。修订提交完整新卡，原版保留。"""

    plan_id: Key
    expected_version: int = Field(gt=0)
    target_version: int = Field(gt=0)
    action: Literal["ADOPT", "DISCARD", "REVISE"]
    changes: Plan | None = None
    reason: Text | None = None

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        """修订需要变更原因，采纳和放弃不允许夹带改动。"""
        if self.action == "REVISE":
            if self.changes is None or self.reason is None:
                raise ValueError("修订必须提供新卡和理由")
        elif self.changes is not None or self.reason is not None:
            raise ValueError("请单独提交修订")
        return self


class Query(StrictModel):
    """按给定条件找回原记录，只在已授权范围内查询。"""

    query: str = ""
    plan_version_id: Key | None = None
    trade_date: date | None = None
    topic: Text | None = None
    symbols: list[Symbol] = Field(default_factory=list)


class Search(StrictModel):
    """本地操作者指定时点，模型入口仅允许提供 Query。"""

    filters: Query
    as_of: AwareDatetime
    mode: Mode = "ADOPTED"


class TaskRequest(StrictModel):
    """一次核对意图，原始判断与后续评价使用不同截止点。"""

    question: Text
    filters: Query
    decision_at: AwareDatetime | None = None
    evaluation_at: AwareDatetime
    mode: Mode = "ADOPTED"

    @model_validator(mode="after")
    def validate_times(self) -> Self:
        """拒绝无决策时间的事前任务与倒置时间窗口。"""
        if self.mode == "ADOPTED" and self.decision_at is None:
            raise ValueError("必须明确原决策截止时间")
        if self.decision_at is not None and self.decision_at > self.evaluation_at:
            raise ValueError("评价截止时间过早")
        return self


class Choose(StrictModel):
    """只能选择原等待项冻结的候选版本。"""

    task_id: Key
    wait_id: Key
    expected_revision: int = Field(gt=0)
    plan_version_id: Key


class FollowUp(StrictModel):
    """仅变更评价时间，保留已绑定的原决策与版本。"""

    parent_task_id: Key
    evaluation_at: AwareDatetime


class History(StrictModel):
    """查询指定时点的版本与事件。"""

    plan_id: Key
    as_of: AwareDatetime


class Reference(StrictModel):
    """本地任务或证据的引用。"""

    id: Key


class Command(StrictModel):
    """写请求在所有操作间共享同一请求编号命名空间。"""

    request_id: Key
    body: dict[str, object]
