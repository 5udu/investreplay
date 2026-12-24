"""解析本地可信配置。模型与数据文件不参与环境配置。"""

import os
import tomllib
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def resource_root() -> Path:
    """返回源码工程或已安装包的资源根目录。"""
    package = Path(__file__).resolve().parent
    return package.parent.parent if package.parent.name == "src" else package


def runtime_home() -> Path:
    """解析受本机用户控制的独立运行目录。"""
    configured = os.environ.get("RESEARCH_AGENT_HOME")
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise ValueError("运行根目录必须是绝对路径")
        return path.resolve()
    root = resource_root()
    if (root / "pyproject.toml").is_file():
        return root / "var"
    return Path.home() / ".investreplay" / "var"


class StrictModel(BaseModel):
    """禁止额外字段和隐式类型转换，避免错误配置静默生效。"""

    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )


class Server(StrictModel):
    """本阶段只允许 IPv4 回环地址。"""

    host: Literal["127.0.0.1"]
    port: int = Field(ge=1, le=65535)


class Limits(StrictModel):
    """工作流及每个任务的模型总预算。"""

    max_steps: int = Field(gt=0)
    max_parallel_reads: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)
    max_model_calls: int = Field(ge=0, le=8)
    max_cost_fen: int = Field(ge=0)
    max_tokens: int = Field(default=0, ge=0)
    max_supplements: int = Field(default=1, ge=0, le=2)


class AgentSettings(StrictModel):
    """固定供应商和保守的统一计价上界，禁止请求覆盖目标地址。"""

    dynamic_discovery: bool = False
    provider: Literal["off", "mock", "deepseek"] = "off"
    fen_per_million_tokens: int = Field(default=0, ge=0)
    timeout_seconds: int = Field(default=15, ge=1, le=60)


class Sources(StrictModel):
    """登记本地可信数据文件和已核实的交易日列表。"""

    enabled: list[Literal["a01"]] = Field(min_length=1, max_length=1)
    files: dict[Literal["json", "csv", "duckdb", "report"], str] = Field(default_factory=dict)
    sessions: list[date] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_sources(self) -> "Sources":
        """外部来源只接受本地绝对路径，交易日必须有序且唯一。"""
        if any(
            not Path(value).is_absolute() or value.startswith(("\\\\", "//"))
            for value in self.files.values()
        ):
            raise ValueError("行情源须使用本地绝对路径")
        if sorted(set(self.sessions)) != self.sessions or any(
            d.weekday() > 4 for d in self.sessions
        ):
            raise ValueError("交易日必须升序、去重并排除周末")
        return self


class TradeFiles(StrictModel):
    """本机指定的可信交易文件与上下文。"""

    csv: str | None = None
    source_kind: Literal["REAL", "PAPER"] = "PAPER"
    context: str | None = None

    @model_validator(mode="after")
    def local_files(self) -> "TradeFiles":
        """只登记本地绝对路径。"""
        if any(
            p and (not Path(p).is_absolute() or p.startswith(("\\\\", "//")))
            for p in (self.csv, self.context)
        ):
            raise ValueError("交易源须使用本地绝对路径")
        return self


class Settings(StrictModel):
    """全量配置契约。"""

    server: Server
    limits: Limits
    sources: Sources
    trade: TradeFiles = TradeFiles()
    agent: AgentSettings = AgentSettings()

    @model_validator(mode="after")
    def check_model(self) -> "Settings":
        """关闭时禁止误配预算，外部请求必须有明确的计价和费用上限。"""
        limits = self.limits
        if self.agent.provider == "off":
            if limits.max_model_calls or limits.max_tokens or limits.max_cost_fen:
                raise ValueError("关闭模型时请将模型预算设为零")
        elif not limits.max_model_calls or not limits.max_tokens:
            raise ValueError("必须配置模型调用及令牌预算")
        if self.agent.provider == "deepseek" and (
            not self.agent.fen_per_million_tokens or not limits.max_cost_fen
        ):
            raise ValueError("外部模型需要计价和费用上限")
        return self


def load_settings() -> Settings:
    """校验完整 TOML。自定义文件必须明确提供所有必填项。

    Raises:
        ValueError: 路径、配置语法或配置值无效。
        OSError: 文件不可读。
    """
    configured = os.environ.get("RESEARCH_AGENT_CONFIG")
    path = Path(configured) if configured else resource_root() / "config/defaults.toml"
    if not path.is_absolute():
        raise ValueError("配置文件必须是绝对路径")
    with path.open("rb") as stream:
        return Settings.model_validate(tomllib.load(stream))
