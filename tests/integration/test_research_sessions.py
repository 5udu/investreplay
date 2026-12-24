"""研究轮次从 API 调用已有结果，并重放已提交的观察。"""

import asyncio
import io
import json
import time

from fastapi.testclient import TestClient

from research_agent.agent.providers import deepseek
from research_agent.api import create_app
from research_agent.api.mcp import serve_stdio
from research_agent.application.research_sessions import ResearchSessions, Turn
from research_agent.settings import load_settings
from research_agent.workflows.demo import seed
from research_agent.workflows.review import ReviewWorkflow


def run_result(home):
    store, spec = seed(home, load_settings())
    state = asyncio.run(ReviewWorkflow(store).run(spec))
    return store, state["result"]["id"]


def test_research_api_and_followup(tmp_path):
    store, result = run_result(tmp_path / "research")

    with TestClient(
        create_app(store.home, store.settings, store.clock), base_url="http://localhost"
    ) as client:
        session = client.post(
            "/v1/research-sessions",
            json={"title": "条件复核"},
            headers={"Idempotency-Key": "test-session"},
        ).json()["id"]

        def ask(question, key, **fields):
            url = f"/v1/research-sessions/{session}/turns"
            body = {"question": question, **fields}
            headers = {"Idempotency-Key": key}
            response = client.post(url, json=body, headers=headers)
            assert response.status_code == 202, response.text
            run = response.json()["id"]
            assert client.post(url, json=body, headers=headers).json()["id"] == run
            for _ in range(100):
                status = client.get(f"/v1/research-runs/{run}").json()
                if status["state"] not in {"QUEUED", "RUNNING"}:
                    assert status["state"] == "COMPLETED", status
                    return status
                time.sleep(0.05)
            raise AssertionError("研究轮次未结束")

        trigger = ask("核对预案，只看触发，不看失效", "trigger", result_id=result)
        assert {x["label"] for x in trigger["result"]["facts"]} == {"触发"}
        assert "3.000000%" in trigger["result"]["facts"][0]["value"]
        invalid = ask("为什么后来失效了？", "invalidate")
        assert {x["label"] for x in invalid["result"]["facts"]} == {"失效"}
        earlier = ask("把评价时间改成 11:00，并比较到收盘的差异", "earlier")
        assert [e["kind"] for e in earlier["events"]] == [
            "QUEUED",
            "RUNNING",
            "TOOL_0",
            "TOOL_1",
            "COMPLETED",
        ]
        facts = earlier["result"]["facts"]
        assert {x["value"] for x in facts if x["label"] == "评价结论"} == {
            "触发后失效",
            "尚待观察",
        }
        assert "event: finished" in client.get(f"/v1/research-runs/{earlier['id']}/events").text


def test_local_search_and_owner_scope(tmp_path):
    store, result = run_result(tmp_path / "research")
    research = ResearchSessions(store.home, "local", store.clock, store.settings)
    session = research.store.create("find", "定位报告")["id"]
    run = research.submit(session, Turn(question="核对原预案"), "locate")["id"]
    assert asyncio.run(research.run_next())
    assert research.store.status(run)["result"]["result_id"] == result
    other = ResearchSessions(store.home, "another", store.clock, store.settings)
    foreign_session = other.store.create("find", "隔离")["id"]
    foreign_run = other.submit(
        foreign_session, Turn(question="核对原预案", result_id=result), "read"
    )
    assert asyncio.run(other.run_next())
    output = other.store.status(foreign_run["id"])["result"]
    assert output["facts"] == [] and output["issues"] == ["RESULT_NOT_FOUND"]


def test_readonly_mcp_protocol(tmp_path):
    store, result = run_result(tmp_path / "research")
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "read_result",
                "arguments": {"result_id": result, "focus": "trigger"},
            },
        },
        {"id": 4, "method": "tools/call", "params": {"name": "change_plan"}},
    ]
    output = io.StringIO()
    serve_stdio(
        store.home,
        "local",
        store.clock,
        (json.dumps({"jsonrpc": "2.0", **item}) for item in requests),
        output,
    )
    launch, listing, reading, forbidden = [
        json.loads(line) for line in output.getvalue().splitlines()
    ]
    assert launch["result"]["protocolVersion"] == "2025-11-25"
    assert {t["name"] for t in listing["result"]["tools"]} == {"search_results", "read_result"}
    facts = json.loads(reading["result"]["content"][0]["text"])["facts"]
    assert [item["label"] for item in facts] == ["触发"]
    assert forbidden["error"]["code"] == -32602


def test_model_uses_tool_observations_and_explicit_permission(tmp_path, monkeypatch):
    store, result = run_result(tmp_path / "research")
    data = store.settings.model_dump()
    data["agent"] = {"provider": "deepseek", "fen_per_million_tokens": 1000}
    data["limits"].update(max_model_calls=5, max_tokens=24000, max_cost_fen=50)
    settings = type(store.settings).model_validate(data)
    seen = []

    async def fake(messages, key, timeout):
        context = json.loads(messages[1]["content"])
        seen.append(context)
        if not context["observations"]:
            action = {"kind": "tool", "tool": "search_results", "arguments": {}}
        elif len(context["observations"]) == 1:
            found = context["observations"][0]["result"]["items"][0]["id"]
            assert found == result
            action = {
                "kind": "tool",
                "tool": "read_result",
                "arguments": {"result_id": found, "focus": "invalidate"},
            }
        else:
            assert context["observations"][1]["result"]["facts"][0]["label"] == "失效"
            action = {"kind": "finish", "select": [0]}
        return json.dumps(action), 500

    monkeypatch.setattr(deepseek, "_credential", lambda: "fixture")
    monkeypatch.setattr(deepseek, "_deepseek", fake)
    service = ResearchSessions(store.home, "local", store.clock, settings)
    session = service.store.create("model-session", "模型选择")["id"]
    first = service.submit(session, Turn(question="只看失效"), "local")["id"]
    assert asyncio.run(service.run_next())
    assert service.store.status(first)["result"]["mode"] == "offline"
    assert seen == []
    session = service.store.create("model-live-session", "有授权")["id"]
    run = service.submit(
        session,
        Turn(question="帮我看为什么失效了", share_model=True),
        "with-consent",
    )["id"]
    assert asyncio.run(service.run_next())
    answer = service.store.status(run)["result"]
    assert answer["mode"] == "deepseek"
    assert len(seen) == 3 and seen[0]["question"] == "帮我看为什么失效了"
    assert answer["facts"][0]["label"] == "失效"
