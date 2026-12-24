"""行情快照的领域契约。交易日期按北京时间确定。"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from ..settings import StrictModel
from .plans import Key, Symbol, Text

CN = timezone(timedelta(hours=8))
Dataset = Literal["a01", "json", "csv", "report", "duckdb"]
Purpose = Literal["DECISION", "EVALUATION", "RECONSTRUCTION"]
QuoteField = Literal["prev_close", "open", "price", "open_pct", "from_open_pct"]
Metric = Literal[
    "n_up",
    "n_loss_ge_5pct",
    "mean_close_pct",
    "median_close_pct",
    "mean_open_pct",
    "mean_from_open_pct",
]
Number = Annotated[Decimal, Field(allow_inf_nan=False, max_digits=36, decimal_places=24)]
FIELDS: tuple[QuoteField, ...] = ("prev_close", "open", "price", "open_pct", "from_open_pct")
METRICS: tuple[Metric, ...] = (
    "n_up",
    "n_loss_ge_5pct",
    "mean_close_pct",
    "median_close_pct",
    "mean_open_pct",
    "mean_from_open_pct",
)


def close_at(day: date) -> datetime:
    """A 股日收盘快照时间。"""
    return datetime.combine(day, time(15), tzinfo=CN)


class MarketRow(StrictModel):
    """一条报价的特定版本。未知可用时间只允许事后重建。"""

    symbol: Symbol
    event_time: AwareDatetime
    available_at: AwareDatetime | None
    ingested_at: AwareDatetime | None = None
    kind: Literal["POINT", "CLOSE"]
    adjustment: Literal["raw", "qfq", "hfq"]
    status: Literal["TRADED", "NO_TRADE", "INVALID"] = "TRADED"
    prev_close: Number | None = None
    open: Number | None = None
    price: Number | None = None
    open_pct: Number | None = None
    from_open_pct: Number | None = None

    @model_validator(mode="after")
    def check_time(self) -> Self:
        """日终指标不得混入盘中行。"""
        local = self.event_time.astimezone(CN)
        if self.kind == "CLOSE" and local != close_at(local.date()):
            raise ValueError("收盘价必须对应收盘时点")
        if self.kind == "POINT" and self.from_open_pct is not None:
            raise ValueError("盘中报价不得附带开盘至收盘收益")
        if (
            self.kind == "POINT"
            and local.time() < time(9, 25)
            and (self.open is not None or self.open_pct is not None)
        ):
            raise ValueError("开盘前不得提供当天开盘结果")
        if self.available_at is not None and self.available_at < self.event_time:
            raise ValueError("报价不应提前可见")
        return self


class SnapshotRequest(StrictModel):
    """模型可以提出的只读请求，授权范围和截止点由控制器绑定。"""

    dataset: Dataset
    trade_date: date
    scope_ref: Key
    fields: list[QuoteField] = Field(default_factory=lambda: list(FIELDS), min_length=1)


class CompareRequest(StrictModel):
    """原组和对照组均为冻结名单中的分组引用。"""

    original_ref: Text
    quotes_ref: Key
    comparison_ref: Text | None = None
    metrics: list[Metric] = Field(default_factory=lambda: list(METRICS), min_length=1)


class ReviewRequest(StrictModel):
    """复核对象不得覆盖原规则。"""

    plan_version_id: Key
    evaluation_ref: Key
    metrics_ref: Key


class Snapshot(StrictModel):
    """已按用途过滤的可重放行情。"""

    dataset: Dataset
    scope_ref: Key
    trade_date: date
    purpose: Purpose
    as_of: AwareDatetime
    fields: list[QuoteField]
    rows: list[MarketRow]
    symbols: list[Symbol]
    warnings: list[str]
    comparison: list[Symbol] | None = None
