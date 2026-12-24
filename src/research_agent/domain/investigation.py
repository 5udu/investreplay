"""受信任的事前意图、可选补查范围与事后凭证。"""

from typing import Literal

from pydantic import Field

from ..settings import StrictModel
from .plans import Key, Symbol
from .trades import Fen, Moment


class OrderIntent(StrictModel):
    """计划用量必须在决策时可见，不能从最终成交倒推。"""

    side: Literal["BUY", "SELL"]
    qty: int = Field(gt=0)
    amount_fen: Fen
    fee_fen: Fen | None = None


class FeeProof(StrictModel):
    """按已有成交键关联外部费项。"""

    event_key: Key
    fee_fen: Fen
    available_at: Moment


class ResearchContext(StrictModel):
    """本地只读证据。一个来源键对应一组冻结范围。"""

    available_at: Moment | None = None
    members: list[Symbol] = Field(default_factory=list)
    minimum_up_fraction: str | None = Field(None, pattern=r"^(?:0(?:\.\d+)?|1(?:\.0+)?)$")
    order: OrderIntent | None = None
    fees: list[FeeProof] = Field(default_factory=list)


class TradeAction(StrictModel):
    """模型只提议一个名字，工具参数由运行时填充。"""

    name: Literal[
        "peer_snapshot",
        "member_attribution",
        "constraint_check",
        "execution_check",
        "alternative_check",
        "finish",
    ]
