"""交易补查方法卡。"""

import tomllib
from dataclasses import dataclass

from ..adapters.records import digest
from ..settings import resource_root


@dataclass(frozen=True)
class TradeMethod:
    """方法卡只能收窄网关的合法工具。"""

    tools: tuple[str, ...]
    instructions: str
    fingerprint: str


def load_trade_method() -> TradeMethod:
    """加载随安装包分发的交易方法。"""
    raw = (resource_root() / "methods/trade_review/v1.md").read_text(encoding="utf8")
    _, head, body = raw.split("+++", 2)
    return TradeMethod(tuple(tomllib.loads(head)["tools"]), body.strip(), digest(raw))
