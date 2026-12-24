"""按登记版本加载方法，方法文件无法授予新能力。"""

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..adapters.records import digest
from ..domain.plans import RecordError
from ..settings import StrictModel, resource_root
from ..storage import local_path

VERSION = "plan_review/v1"


class Method(StrictModel):
    """受信任方法卡。可选工具只能缩小代码允许的集合。"""

    version: Literal["plan_review/v1"]
    required: list[Literal["original", "snapshot", "compare", "review"]]
    tools: list[Literal["coverage", "membership"]]
    instructions: str = Field(min_length=1)
    fingerprint: str


def load_method(version: str = VERSION) -> Method:
    """只加载程序登记的方法，避免将用户或模型参数用作路径。"""
    if version != VERSION:
        raise RecordError("UNKNOWN_METHOD", 403)
    path = local_path(resource_root(), Path("methods/plan_review/v1.md"))
    raw = path.read_text(encoding="utf-8")
    prefix, header, instructions = raw.split("+++", 2)
    if prefix.strip():
        raise ValueError("方法卡头部无效")
    return Method(
        **tomllib.loads(header), instructions=instructions.strip(), fingerprint=digest(raw)
    )
