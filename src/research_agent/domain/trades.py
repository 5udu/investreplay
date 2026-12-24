"""单笔交易版本、只读预览与任务登记的输入契约。"""

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field, model_validator

from ..settings import StrictModel
from .market import Dataset
from .plans import Key, Symbol, Text


def _parse_moment(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not re.search(r"(?:Z|[+-]\d\d:\d\d)$", value):
        raise ValueError("请填写带偏移的时间")
    return datetime.fromisoformat(value)


Moment = Annotated[
    AwareDatetime, BeforeValidator(_parse_moment), AfterValidator(lambda dt: dt.astimezone(UTC))
]
Fen = Annotated[int, Field(ge=0, le=2**63 - 1)]
Price = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,8})(\.[0-9]{1,8})?$")]
Source = Literal["REAL", "PAPER", "REPLAY"]
Proof = Literal["SELF_REPORT", "MARKET_PROXY", "FILL_FILE", "PAPER_LEDGER"]
Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def yuan_to_fen(value: str) -> int:
    """精确换算非负元金额，拒绝不足一分的尾数和浮点输入。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,17}(\.[0-9]{1,2})?", value):
        raise ValueError("元金额最多两位小数")
    result = int(Decimal(value) * 100)
    if result > 2**63 - 1:
        raise ValueError("金额越界")
    return result


class ExecutionEvent(StrictModel):
    """单个事件。保留未知费用、凭证可见时间和独立成交键。"""

    event_key: Key
    order_key: Key | None = None
    event_type: Literal["OBSERVE", "ORDER", "FILL", "CANCEL", "FEE"]
    side: Literal["BUY", "SELL"] | None = None
    occurred_at: Moment
    available_at: Moment | None = None
    qty: int | None = Field(None, gt=0, le=2**31 - 1)
    price: Price | None = None
    amount_fen: Fen | None = None
    fee_fen: Fen | None = None

    @model_validator(mode="after")
    def check_event(self) -> Self:
        """阻断不完整成交，禁止把撤单或观察当作成交。"""
        if self.available_at and self.available_at < self.occurred_at:
            raise ValueError("凭证时间早于事件")
        if self.price is not None and Decimal(self.price) <= 0:
            raise ValueError("价格必须为正")
        if self.event_type in ("ORDER", "FILL") and not (self.side and self.qty):
            raise ValueError("缺少方向或数量")
        if self.event_type == "FILL" and (not self.price or not self.amount_fen):
            raise ValueError("成交需价格和金额")
        if self.event_type == "FEE" and self.fee_fen is None:
            raise ValueError("缺费用")
        if self.event_type in ("CANCEL", "ORDER") and not self.order_key:
            raise ValueError("缺委托编号")
        if self.event_type != "FILL" and self.amount_fen is not None:
            raise ValueError("非成交事件不能登记成交额")
        if self.event_type not in ("FEE", "FILL") and self.fee_fen is not None:
            raise ValueError("费用须独立登记或随成交登记")
        return self


class TradeData(StrictModel):
    """一个来源键只标识一个标的的一次意图。"""

    source_key: Key
    source_kind: Source
    symbol: Symbol
    intent_at: Moment | None = None
    events: list[ExecutionEvent] = Field(min_length=1, max_length=1000)
    note: Text | None = Field(default=None, max_length=2000)


class ManualTrade(TradeData):
    """手录只能描述实盘或模拟，凭据强度由服务决定。"""

    source_kind: Literal["REAL", "PAPER"]

    @model_validator(mode="before")
    @classmethod
    def normalize_amounts(cls, value: object) -> object:
        """手录金额可选元字符串，不能同时填元和分。"""
        if not isinstance(value, dict) or not isinstance(value.get("events"), list):
            return value
        events = []
        for raw in value["events"]:
            if not isinstance(raw, dict):
                return value
            item = dict(raw)
            for name in ("amount", "fee"):
                key = name + "_yuan"
                if key in item:
                    if name + "_fen" in item:
                        raise ValueError("请明确单一金额单位")
                    item[name + "_fen"] = yuan_to_fen(item.pop(key))
            events.append(item)
        return {**value, "events": events}

    @model_validator(mode="after")
    def check_key(self) -> Self:
        """保留已登记回放的来源键命名空间。"""
        if self.source_key.startswith("radar:"):
            raise ValueError("来源键保留")
        return self


class TradeVersion(TradeData):
    """服务投影的不可变交易版本，记录时间和保存时间分别保存。"""

    id: Key
    trade_id: Key
    version: int = Field(gt=0)
    parent_id: Key | None
    proof_kind: Proof
    recorded_at: Moment
    saved_at: Moment | None
    evidence_id: Key
    input_digest: Hash
    change_reason: Text | None


class Preview(StrictModel):
    """手录与只读白名单二选一，更正时明确父版本。"""

    manual: ManualTrade | None = None
    source_id: Literal["radar_1450", "trade_csv"] | None = None
    source_key: Key | None = None
    trade_id: Key | None = None
    expected_version: int | None = Field(None, gt=0)
    change_reason: Text | None = Field(None, max_length=500)

    @model_validator(mode="after")
    def check_request(self) -> Self:
        """拒绝混合来源及缺少更正原因的写请求。"""
        if (self.manual is None) == (self.source_id is None):
            raise ValueError("请选择一种来源")
        if (self.source_id == "trade_csv") != bool(self.source_key):
            raise ValueError("CSV 必须选择唯一来源键")
        fields = (self.trade_id, self.expected_version, self.change_reason)
        if any(fields) and not all(fields):
            raise ValueError("修订须给出交易编号、原版本和原因")
        return self


class Register(StrictModel):
    """无状态预览回传。提交时重新生成摘要。"""

    preview: Preview
    preview_id: Hash
    input_digest: Hash


class TradeLookup(StrictModel):
    """由交易编号查看历史，或由预案版本反查关联交易。"""

    id: Key | None = None
    plan_version_id: Key | None = None

    @model_validator(mode="after")
    def one_reference(self) -> Self:
        """限定一个精确查询条件。"""
        if bool(self.id) == bool(self.plan_version_id):
            raise ValueError("请选择交易或预案版本编号")
        return self


class TradeBudget(StrictModel):
    """可选补查共享任务总预算。"""

    max_supplements: int = Field(default=1, ge=0, le=2)
    max_model_calls: int = Field(default=0, ge=0, le=8)
    max_cost_fen: Fen | None = None
    max_tokens: int | None = Field(None, ge=0)
    max_steps: int | None = Field(None, gt=0)
    timeout_seconds: int | None = Field(None, gt=0)


class TradeReviewSpec(StrictModel):
    """交易任务只接受本地交易版本和明确的评价截止。"""

    kind: Literal["TRADE_REVIEW"]
    trade_version_id: Key
    question: Text = Field(max_length=2000)
    decision_at: Moment | None = None
    evaluation_at: Moment
    dataset: Dataset
    share_aggregates: bool = False
    budget: TradeBudget = TradeBudget()
    retrospective: bool = True
    alternative: Symbol | Literal["CASH"] | None = None
    group: Text | None = None
    engine: Literal["fixed", "rule", "model"] = "rule"

    @model_validator(mode="after")
    def check_window(self) -> Self:
        """不允许倒置时点，模型使用须单独授权。"""
        if self.decision_at and self.decision_at > self.evaluation_at:
            raise ValueError("交易时点倒置")
        if self.engine == "model" and not self.share_aggregates:
            raise ValueError("未授权模型")
        return self


class Constraints(StrictModel):
    """本地保存时间确定首次可见，不能用当前资金回填过去。"""

    effective_from: Moment
    effective_until: Moment | None = None
    cash_fen: Fen | None = None
    cap_fen: Fen | None = None
    permitted: bool | None = None
    sellable_qty: int | None = Field(None, ge=0)
    windows: list[tuple[Moment, Moment]] | None = None

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if (
            self.effective_until
            and self.effective_until <= self.effective_from
            or any(a > b for a, b in self.windows or [])
        ):
            raise ValueError("无效生效区间")
        return self


class TradeFollow(StrictModel):
    """一次只变更一项，禁止继承外发授权。"""

    parent_task_id: Key
    evaluation_at: Moment | None = None
    alternative: Symbol | Literal["CASH"] | None = None

    @model_validator(mode="after")
    def one(self) -> Self:
        if bool(self.evaluation_at) == bool(self.alternative):
            raise ValueError("请选择一个变化项")
        return self


class Answer(StrictModel):
    """显式选择被冻结的计划或跳过。"""

    task_id: Key
    wait_id: Key
    expected_revision: int = Field(gt=0)
    plan_version_id: Key | None = None
    skip: bool = False

    @model_validator(mode="after")
    def check_choice(self) -> Self:
        """拒绝同时选择与跳过。"""
        if self.skip == bool(self.plan_version_id):
            raise ValueError("请选择一个版本或显式跳过")
        return self
