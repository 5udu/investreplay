"""D20 补查按实际触发核对，绝不使用外部凭据。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from research_agent.agent import experiment
from research_agent.agent.model import Unavailable
from research_agent.domain.experiments import method_version


def fake_store():
    return SimpleNamespace(
        spec=SimpleNamespace(
            engine="model",
            share_aggregates=True,
            provider="mock",
            method_digest=method_version(),
        ),
        settings=SimpleNamespace(
            limits=SimpleNamespace(max_supplements=2, max_model_calls=4),
            agent=SimpleNamespace(provider="mock"),
        ),
    )


@pytest.mark.parametrize("name", ["finish", "other_account", "inspect_ledger_event"])
def test_forbidden_action_or_finish(monkeypatch, name):
    from research_agent.agent import langchain_runner

    async def loop(tools, choose, act):
        assert await choose() == "finish"

    monkeypatch.setattr(langchain_runner, "run_loop", loop)
    monkeypatch.setattr(
        experiment.Model,
        "parse_intent",
        AsyncMock(return_value=SimpleNamespace(focus="groups")),
    )
    monkeypatch.setattr(
        experiment.Model, "_call", AsyncMock(return_value=SimpleNamespace(name=name))
    )
    monkeypatch.setattr(
        experiment.Model,
        "summarize",
        AsyncMock(return_value=SimpleNamespace(metric_ref="unknown", counter_ref="elsewhere")),
    )
    result = asyncio.run(
        experiment.investigate(fake_store(), {"difference": 9, "availability": True})
    )
    assert result["observations"] == {}
    assert result["stop"] == ("MODEL_FINISH" if name == "finish" else "ACTION_DENIED")
    assert result["model"] == "BAD_CITATION"


def test_unknown_model_not_retried(monkeypatch):
    from research_agent.agent import langchain_runner

    async def loop(tools, choose, act):
        await choose()

    monkeypatch.setattr(langchain_runner, "run_loop", loop)
    call = AsyncMock(side_effect=Unavailable("MODEL_UNKNOWN"))
    monkeypatch.setattr(experiment.Model, "parse_intent", call)
    result = asyncio.run(
        experiment.investigate(fake_store(), {"difference": 9, "availability": True})
    )
    assert call.await_count == 1 and result["stop"] == "MODEL_UNKNOWN" and not result["actions"]
