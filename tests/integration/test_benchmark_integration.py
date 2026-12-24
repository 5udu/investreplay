"""历史版本限制、工作台接口及数据冻结回归。"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from research_agent.agent.research_tools import build_catalog
from research_agent.api import create_app
from research_agent.application.indicators import Indicators
from research_agent.application.market import preview_a01
from research_agent.application.strategy_research import StrategyResearch
from research_agent.application.topics import Topics
from research_agent.bootstrap import initialize
from research_agent.domain.indicators import RegisterIndicator
from research_agent.domain.plans import RecordError
from research_agent.domain.strategies import StrategyDraft
from research_agent.indicators.expression import draft
from research_agent.settings import load_settings


def test_future_indicator_and_scope(tmp_path, clock):
    initialize(tmp_path, clock)
    service = Indicators(tmp_path, "local", clock)
    ref = service.save(
        RegisterIndicator(spec=draft("弱接力", "收盘 STEI 低于 45")), "test-indicator"
    )["id"]
    catalog = build_catalog(
        tmp_path,
        "local",
        clock.now(),
        None,
        session_id="s",
        topics=Topics(tmp_path, "local", clock),
    )
    args = dict(
        name="策略",
        indicator_id=ref,
        material_set_id="absent",
        start_date="2026-01-01",
        end_date="2026-01-05",
        research_as_of=(clock.now() - timedelta(days=1)).isoformat(),
    )
    strategy = StrategyResearch(Topics(tmp_path, "local", clock), service)
    with pytest.raises(RecordError) as failure:
        strategy.draft(StrategyDraft.model_validate_json(json.dumps(args)), "as-of-test")
    assert failure.value.code == "INDICATOR_OUTSIDE_WINDOW"
    assert catalog.execute("draft_strategy", args, set())["code"] == "TOOL_DENIED"
    assert (
        catalog.execute("draft_strategy", args, {"draft_strategy"})["code"]
        == "INDICATOR_OUTSIDE_WINDOW"
    )
    assert (
        catalog.execute("draft_strategy", {}, {"draft_strategy"})["code"]
        == "INVALID_TOOL_ARGUMENTS"
    )


def test_snapshot_and_summary_privacy(tmp_path, clock):
    settings = load_settings()
    frame = preview_a01(settings)["snapshot"]
    assert frame["snapshot_digest"] == preview_a01(settings)["snapshot"]["snapshot_digest"]
    assert all(r["quality"] == "UNKNOWN_TIME" for r in frame["records"])
    initialize(tmp_path, clock)
    folder = tmp_path / "evaluation" / "20261224T031336264637Z"
    folder.mkdir(parents=True)
    data = dict(
        model="offline-rule",
        version="a" * 64,
        dataset="b" * 64,
        summary=dict(fixed=dict(n=30, raw="private")),
    )
    (folder / "summary.json").write_text(json.dumps(data), "utf8")
    with TestClient(create_app(tmp_path, settings, clock), base_url="http://localhost") as api:
        response = api.get("/v1/evaluation/history")
        assert response.json()["items"][0]["summary"]["fixed"] == {"n": 30}
        assert "private" not in response.text
