"""为运行环境和离线测试提供一致的 UTC 时间。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """业务代码通过注入的时钟读取时间。"""

    def now(self) -> datetime:
        """返回带时区的 UTC 时间。"""
        ...


class SystemClock:
    """系统时钟。"""

    def now(self) -> datetime:
        """返回当前 UTC 时间。"""
        return datetime.now(UTC)


@dataclass(frozen=True)
class FixedClock:
    """供合成样例与可重复测试使用的固定时钟。"""

    instant: datetime

    def __post_init__(self) -> None:
        if self.instant.utcoffset() is None:
            raise ValueError("固定时间必须带时区")

    def now(self) -> datetime:
        """返回转换为 UTC 的固定时间。"""
        return self.instant.astimezone(UTC)
