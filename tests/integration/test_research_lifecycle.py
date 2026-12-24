"""覆盖从课题、指标盲区到定时核对与双账户对照。"""

import asyncio
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from research_agent.adapters.records import stamp
from research_agent.adapters.research_sources import register
from research_agent.api import create_app
from research_agent.application.followups import FollowRule, Followups
from research_agent.application.indicators import Indicators
from research_agent.application.research_sessions import ResearchSessions, Turn
from research_agent.application.strategy_research import StrategyResearch
from research_agent.application.topics import Topics
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.domain.indicators import ImportObservations, Observation, RegisterIndicator
from research_agent.domain.plans import RecordError
from research_agent.domain.strategies import StrategyDraft
from research_agent.domain.topics import CreateTopic, Hypothesis, ReviseTopic
from research_agent.indicators.expression import draft
from research_agent.settings import load_settings, resource_root


def at(text):
    return datetime.fromisoformat(text + "+08:00")


def test_cross_session_and_revisions(tmp_path):
    home = tmp_path / "db"
    early = FixedClock(at("2026-12-21T18:00"))
    late = FixedClock(at("2026-12-22T17:00"))
    initialize(home, early)
    topics = Topics(home, "local", early)
    initial = Hypothesis(statement="热度过高时接力偏弱", falsifier="有足够同口径样本显示无差异")
    topic = topics.create(CreateTopic(title="接力环境", initial=initial), "topic")["id"]
    settings = load_settings()
    service = ResearchSessions(home, "local", late, settings)
    session = service.store.create("session", "继续原课题")["id"]
    later = Topics(home, "local", late)
    later.link(topic, session, "link")
    new = Hypothesis(
        statement="按原计划做也可能亏损", falsifier="观察窗口无亏损", reason="修正判断口径"
    )
    later.revise(topic, ReviseTopic(expected_version=1, hypothesis=new), "revision")
    assert len(later.timeline(topic, early.now())["versions"]) == 1
    run_id = service.submit(session, Turn(question="这个课题的历史判断是什么？"), "ask")["id"]
    assert asyncio.run(ResearchSessions(home, "local", late, settings).run_next())
    result = service.store.status(run_id)["result"]
    assert result["topic"]["versions"][0]["statement"] == initial.statement
    assert result["topic"]["versions"][-1]["statement"] == new.statement
    with pytest.raises(RecordError, match="TOPIC_NOT_FOUND"):
        Topics(home, "another", late).timeline(topic)


def test_indicator_api_time_and_ingestion(tmp_path, clock):
    home = tmp_path / "db"
    initialize(home, clock)
    headers = {"Idempotency-Key": "indicator"}
    base = {"source": "合成发布凭据", "session_date": "2026-12-21", "visibility": "VERIFIED"}
    rows = [
        {
            **base,
            "feature": "RHI-P",
            "value": "55",
            "available_at": "2026-12-21T20:08:00+08:00",
        },
        {
            **base,
            "feature": "RHI-P-HOT",
            "value": "55",
            "available_at": "2026-12-21T20:08:00+08:00",
        },
        {
            **base,
            "feature": "STEI-CLOSE",
            "value": "44",
            "available_at": "2026-12-21T15:10:00+08:00",
        },
    ]
    with TestClient(
        create_app(home, load_settings(), clock), base_url="http://localhost"
    ) as client:
        samples = client.post("/v1/indicators/observations", json={"items": rows})
        assert samples.status_code == 201, samples.text
        assert samples.json()["added"] == 3
        assert (
            client.post("/v1/indicators/observations", json={"items": rows}).json()["added"]
            == 0
        )
        proposed = client.post(
            "/v1/indicators/draft",
            json={
                "name": "偏热且接力弱",
                "formula": "RHI-P 达到偏热线 且 收盘 STEI 低于 45",
            },
        )
        assert proposed.status_code == 200, proposed.text
        response = client.post("/v1/indicators", json=proposed.json(), headers=headers)
        assert response.status_code == 201, response.text
        ref = response.json()["id"]
        endpoint = f"/v1/indicators/{ref}/preview"
        assert (
            client.post(
                endpoint,
                json={
                    "session_date": "2026-12-21",
                    "as_of": "2026-12-21T20:00:00+08:00",
                },
            ).json()["value"]
            is None
        )
        assert (
            client.post(
                endpoint,
                json={
                    "session_date": "2026-12-21",
                    "as_of": "2026-12-21T20:08:00+08:00",
                },
            ).json()["value"]
            is True
        )


def test_scheduled_followup_and_strategy(tmp_path):
    home = tmp_path / "db"
    early = FixedClock(at("2026-01-05T08:00"))
    late = FixedClock(at("2026-01-15T17:00"))
    initialize(home, early)
    topics = Topics(home, "local", early)
    topic = topics.create(
        CreateTopic(
            title="接力",
            initial=Hypothesis(
                statement="验证低接力环境",
                falsifier="更大独立样本不支持",
            ),
        ),
        "topic",
    )["id"]
    material = register(home, "local", stamp(early.now()), resource_root() / "examples")
    indicator = Indicators(home, "local", late)
    spec = draft("弱接力", "收盘 STEI 低于 45")
    ref = Indicators(home, "local", early).save(RegisterIndicator(spec=spec), "indicator")["id"]
    days = [date(2026, 1, d) for d in [5, 6, 7, 8, 9, 12, 13, 14]]
    values = [
        Observation(
            feature="STEI-CLOSE",
            session_date=day,
            value=Decimal(value),
            available_at=at(f"{day}T16:00"),
            source="合成发布凭证",
            visibility="VERIFIED",
        )
        for day, value in zip(days[:6], [44, 80, 35, 65, 40, 75], strict=True)
    ]
    indicator.ingest(ImportObservations(items=values))
    early_follow = Followups(topics, Indicators(home, "local", early), days)
    rule = early_follow.enable(
        topic, FollowRule(version=1, indicator_id=ref, start_date=days[1]), "follow"
    )
    late_topics = Topics(home, "local", late)
    scheduler = Followups(late_topics, indicator, days)
    assert scheduler.tick() == 7
    assert scheduler.tick() == 7
    rows = late_topics.timeline(topic)["observations"]
    assert len(rows) == 7 and all(r["revision"] == 1 for r in rows)
    assert rows[0]["condition"]["value"] is True
    assert rows[-1]["status"] == "WAITING_DATA"
    scheduler.set_active(rule["id"], False, "pause")
    assert scheduler.tick() == 0

    strategies = StrategyResearch(late_topics, indicator)
    version = strategies.draft(
        StrategyDraft(
            name="弱接力对照",
            material_set_id=material["material_set_id"],
            indicator_id=ref,
            start_date=days[0],
            end_date=days[-1],
            research_as_of=late.now(),
            controls=4,
        ),
        "strategy",
    )
    assert version["known"] == 6
    assert strategies.enqueue(version["id"], version["spec_digest"])["state"] == "QUEUED"
    assert StrategyResearch(late_topics, indicator).run_next(120)
    assert strategies.work.status(version["id"])["state"] == "COMPLETED"
    result = strategies.result(version["id"])
    assert result["qualified"] == 6 and result["kept"] == 3 and result["unknown"] == 1
    assert result["comparison"]["valid_draws"] == 4
    assert strategies.enqueue(version["id"], version["spec_digest"])["state"] == "COMPLETED"
    assert result == strategies.result(version["id"])
    comparison = strategies.compare_versions(version["id"], version["id"])
    assert comparison["comparable"] and comparison["delta_pp"] == 0
    research = ResearchSessions(home, "local", late, load_settings())
    session = research.store.create("comparison-session", "查找策略反证")["id"]
    run = research.submit(session, Turn(question="策略结果 " + version["id"]), "compare")["id"]
    assert asyncio.run(research.run_next())
    projected = research.store.status(run)["result"]["strategy_result"]
    assert projected["qualified"] == 6 and projected["valid_draws"] == 4
