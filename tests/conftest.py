"""离线验收只向临时目录写入，避免继承真实数据源和跟踪配置。"""

import os
from datetime import datetime
from pathlib import Path

import pytest

from research_agent.clock import FixedClock


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离本地配置与模型跟踪，测试不访问账户和真实行情库。"""
    monkeypatch.setenv("RESEARCH_AGENT_HOME", str(tmp_path / "var"))
    monkeypatch.delenv("RESEARCH_AGENT_CONFIG", raising=False)
    for key in tuple(os.environ):
        if key.startswith(("LANGCHAIN_", "LANGSMITH_")):
            monkeypatch.delenv(key)


@pytest.fixture
def clock() -> FixedClock:
    """固定为样例评价日收盘后。"""
    return FixedClock(datetime.fromisoformat("2026-12-22T17:00:00+08:00"))
