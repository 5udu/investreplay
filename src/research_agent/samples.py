"""仅加载登记的离线样例输入，预期结论由独立测试读取。"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator

from .settings import Settings, StrictModel, resource_root
from .storage import local_path

Symbol = Annotated[str, Field(pattern=r"^(SH|SZ|BJ)[0-9]{6}$")]
Price = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Percent = Annotated[Decimal, Field(allow_inf_nan=False)]


class Quote(StrictModel):
    """历史报价与来源分类，文本只作为不可信数据处理。"""

    symbol: Symbol
    name: str
    reason_first: str
    prev_close_cny: Price
    close_cny: Price
    open_pct: Percent
    from_open_pct: Percent


class HistoricalSample(StrictModel):
    """A01 事后重建数据，不接受个人采纳时间或事前条件。"""

    sample_date: date
    evaluation_date: date
    available_at: None
    adopted_at: None
    condition: None
    universe_size: int = Field(gt=0)
    universe_valid: int = Field(ge=0)
    original_members: list[Symbol]
    regroup_rule: str
    rows: list[Quote]

    @model_validator(mode="after")
    def check_membership(self) -> Self:
        """验证日期、覆盖和逐股唯一性，防止静默丢样。"""
        symbols = {row.symbol for row in self.rows}
        if not self.sample_date < self.evaluation_date:
            raise ValueError("核对日期必须在样本日之后")
        if not 0 < len(self.rows) <= self.universe_valid <= self.universe_size:
            raise ValueError("覆盖数量不一致")
        if len(symbols) != len(self.rows) or len(symbols) != len(self.original_members):
            raise ValueError("原始名单与报价必须逐一对应")
        if symbols != set(self.original_members):
            raise ValueError("成分不匹配")
        return self


def load_sample(settings: Settings, name: str) -> HistoricalSample:
    """仅按样例编号读取固定的本地输入文件，拒绝外部路径。

    Raises:
        ValueError: 样例未授权，或内容不满足输入契约。
        OSError: 已登记的样例不可读。
    """
    if name != "a01" or name not in settings.sources.enabled:
        raise ValueError("未登记的样例")
    path = local_path(resource_root(), Path("tests/fixtures/a01_inputs.json"))
    return HistoricalSample.model_validate_json(path.read_bytes())
