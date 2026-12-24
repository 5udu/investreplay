"""D04 的离线工作流、故障恢复与交付验收。"""

import asyncio
import json
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from research_agent.adapters.records import encode, transaction
from research_agent.application.records import ResearchRecords
from research_agent.clock import FixedClock
from research_agent.domain.plans import RecordError
from research_agent.settings import load_settings
from research_agent.workflows import review
from research_agent.workflows.demo import seed
from research_agent.workflows.review import ReviewWorkflow
from research_agent.workflows.store import RunStore


def new(store):
    return RunStore(store.home, store.owner, store.clock, store.settings, store.id)


def run(store, spec=None):
    return asyncio.run(ReviewWorkflow(store).run(spec))


def choose(store, waiting, key="select"):
    data = {
        "request_id": key,
        "body": {
            "task_id": store.id,
            "plan_version_id": waiting["candidates"][0],
            "wait_id": waiting["wait_id"],
            "expected_revision": waiting["revision"],
        },
    }
    return ResearchRecords(store.home, store.owner, store.clock).execute("choose", encode(data))


def count(store, table):
    with transaction(store.home) as db:
        return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_a08_interrupt_and_resume(tmp_path):
    store, spec = seed(tmp_path / "w", load_settings(), ambiguous=True)
    waiting = run(store, spec)
    assert waiting["status"] == "WAITING" and waiting["usage"]["steps"] == 0
    assert run(new(store)) == waiting
    with pytest.raises(RecordError, match="WAIT_CONFLICT"):
        choose(store, {**waiting, "wait_id": "stale"})
    selected = choose(new(store), waiting)
    assert selected["status"] == "QUEUED"
    result = run(new(store))
    assert (
        result["status"] == "COMPLETED"
        and result["plan_version_id"] == selected["plan_version_id"]
    )
    assert result["thread_id"] == waiting["thread_id"]
    assert choose(store, waiting) == selected
    assert run(new(store)) == result
    assert count(store, "plan_action") == 2
    assert "触发后失效" in store.report()


def test_a08_post_commit_restart(tmp_path, monkeypatch):
    store, spec = seed(tmp_path / "w", load_settings())
    runner = ReviewWorkflow(store)
    original = runner._call

    def fault(step, state, attempt):
        ref = original(step, state, attempt)
        if step == "snapshot":
            raise RuntimeError("after business commit")
        return ref

    monkeypatch.setattr(runner, "_call", fault)
    with pytest.raises(RuntimeError, match="after business"):
        asyncio.run(runner.run(spec.model_copy(update={"next_draft": True})))
    assert count(store, "snapshot") == 1 and store.status()["status"] == "QUEUED"
    (store.home / "quotes.json").write_text("[]", encoding="utf8")
    with pytest.raises(RecordError, match="FROZEN_INPUT_CONFLICT"):
        run(new(store), spec)
    result = run(new(store))
    assert result["status"] == "COMPLETED" and "触发后失效" in store.report()
    assert result["usage"] == {"steps": 4, "model_calls": 0, "tokens": 0, "cost_fen": 0}
    assert result["result"]["next_draft_id"]
    assert run(new(store)) == result
    assert (
        count(store, "result") == count(store, "plan_review") == count(store, "snapshot") == 1
    )
    assert count(store, "plan_version") == 2 and count(store, "plan_action") == 1
    assert count(store, "step_run") == 4
    assert store.status(after=result["events"][-1]["seq"])["events"] == []


def test_a08_version_and_lease(tmp_path):
    store, spec = seed(tmp_path / "w", load_settings())
    assert store.claim(spec)
    with pytest.raises(RecordError, match="TASK_BUSY"):
        run(new(store))
    replacement = new(store)
    replacement.clock = FixedClock(store.clock.now() + timedelta(seconds=31))
    assert replacement.claim(spec)
    with pytest.raises(RecordError, match="LEASE_LOST"):
        store.reserve("snapshot")
    replacement.release("QUEUED", "interrupted")
    with transaction(store.home, write=True) as db:
        db.execute("UPDATE workflow_run SET graph_version='obsolete'")
    with pytest.raises(RecordError, match="VERSION_CONFLICT"):
        run(new(store))


def test_workflow_cli_restart_and_report(tmp_path):
    store, spec = seed(tmp_path / "run", load_settings(), historical=True)
    # 合成样例使用本地授权的重建模式，适合验证真实系统时钟下的跨进程运行。
    env = dict(os.environ, RESEARCH_AGENT_HOME=str(store.home), PYTHONUTF8="1")

    def command(action, body=""):
        return subprocess.check_output(
            [sys.executable, "-m", "research_agent", "workflow", action, store.id],
            env=env,
            input=body.encode(),
            timeout=40,
        ).decode()

    result = json.loads(command("run", spec.model_dump_json()))
    assert result["status"] == "PARTIAL"
    assert json.loads(command("resume")) == result
    assert "0.315789%" in command("report")


def test_crash_after_review_then_restart(tmp_path, monkeypatch):
    store, spec = seed(tmp_path / "run", load_settings())
    runner = ReviewWorkflow(store)
    original = runner._call

    def fault(step, state, attempt):
        ref = original(step, state, attempt)
        if step == "review":
            raise RuntimeError("after review")
        return ref

    monkeypatch.setattr(runner, "_call", fault)
    with pytest.raises(RuntimeError):
        asyncio.run(runner.run(spec))
    assert count(store, "plan_review") == 1 and count(store, "result") == 0
    assert run(new(store))["status"] == "COMPLETED"
    assert count(store, "plan_review") == 1 and count(store, "result") == 1


def test_empty_source_is_not_a_failed_request(tmp_path):
    store, spec = seed(tmp_path / "run", load_settings())
    (store.home / "quotes.json").write_text("[]", encoding="utf8")
    result = run(store, spec)
    assert result["status"] == "FAILED" and result["stop_reason"] == "NO_VERIFIABLE_RESULT"
    assert count(store, "snapshot") == 1 and count(store, "result") == 0


def test_a09_cancel_waiting(tmp_path):
    store, spec = seed(tmp_path / "w", load_settings(), ambiguous=True)
    waiting = run(store, spec)
    with pytest.raises(RecordError, match="VERSION_CONFLICT"):
        store.cancel(waiting["revision"] - 1)
    cancelled = store.cancel(waiting["revision"])
    assert cancelled["status"] == "CANCELLED" and cancelled["wait_id"] is None
    assert run(new(store)) == cancelled == store.cancel()
    with pytest.raises(RecordError, match="WAIT_CONFLICT"):
        choose(store, waiting)


def test_a09_cancel_before_late_result(tmp_path, monkeypatch):
    from research_agent.application import market

    store, spec = seed(tmp_path / "w", load_settings())
    fetch = market.get_snapshot

    def late(*args, **kwargs):
        frame = fetch(*args, **kwargs)
        new(store).cancel()
        return frame

    monkeypatch.setattr(market, "get_snapshot", late)
    result = run(store, spec)
    assert result["status"] == "CANCELLED"
    assert count(store, "snapshot") == count(store, "result") == 0
    assert count(store, "evidence") == 1
    with pytest.raises(RecordError, match="NO_REPORT"):
        store.report()


def test_a09_cancel_before_publish(tmp_path, monkeypatch):
    store, spec = seed(tmp_path / "w", load_settings())
    publish = ReviewWorkflow._publish

    def cancel(self, state):
        new(store).cancel()
        return publish(self, state)

    monkeypatch.setattr(ReviewWorkflow, "_publish", cancel)
    assert run(store, spec.model_copy(update={"next_draft": True}))["status"] == "CANCELLED"
    assert count(store, "result") == 0 and count(store, "plan_version") == 1


def test_a10_wrong_group_and_unknown_claim(tmp_path, monkeypatch):
    store, spec = seed(tmp_path / "w", load_settings(), historical=True)
    build = review.make_candidate

    def wrong(*args):
        claims = build(*args)
        claims[0]["values"]["mean_close_pct"] = claims[1]["values"]["mean_close_pct"]
        claims[0]["values"]["denominators"]["mean_close_pct"] = 17
        claims.append({"kind": "fake_tool", "values": "unsupported", "refs": []})
        return claims

    monkeypatch.setattr(review, "make_candidate", wrong)
    assert run(store, spec)["status"] == "PARTIAL"
    text = store.report()
    assert "0.315789%" in text and text.count("0.529412%") == 1
    assert "VALUE_MISMATCH" in text and "UNSUPPORTED_CLAIM" in text
    assert "unsupported" not in text and "证据不足" in text
    with pytest.raises(RecordError, match="UNKNOWN_TOOL"):
        ReviewWorkflow(store)._call("fake_tool", {}, 1)


def test_a10_invalid_citation_withheld(tmp_path, monkeypatch):
    store, spec = seed(tmp_path / "w", load_settings(), historical=True)
    build = review.make_candidate

    def damaged(*args):
        claims = build(*args)
        claims[0]["refs"] = ["bad"]
        return claims

    monkeypatch.setattr(review, "make_candidate", damaged)
    assert run(store, spec)["status"] == "PARTIAL"
    text = store.report()
    assert "BAD_CITATION" in text and "0.315789%" not in text and "0.529412%" in text


@pytest.mark.parametrize(
    ("steps", "status"), [(1, "FAILED"), (2, "FAILED"), (3, "PARTIAL"), (4, "COMPLETED")]
)
def test_a11_budget(tmp_path, steps, status):
    store, spec = seed(tmp_path / "w", load_settings())
    result = run(store, spec.model_copy(update={"max_steps": steps}))
    assert result["status"] == status and result["usage"]["steps"] == steps
    if steps < 4:
        assert result["stop_reason"] == "BUDGET_EXHAUSTED"
    if steps == 3:
        assert "条件结论尚未核验" in store.report()
    if steps == 4:
        assert store.cancel() == result


def test_a11_source_failure_and_retry(tmp_path):
    store, spec = seed(tmp_path / "w", load_settings())
    store.settings = store.settings.model_copy(
        update={
            "sources": store.settings.sources.model_copy(
                update={"files": {"json": str(tmp_path / "missing.json")}}
            )
        }
    )
    result = run(store, spec)
    assert result["status"] == "FAILED" and result["stop_reason"] == "SOURCE_UNAVAILABLE"
    assert result["usage"]["steps"] == 3
    assert count(store, "result") == 0


@pytest.mark.parametrize("fault", ["TIMEOUT", "UNKNOWN_OUTCOME"])
def test_a11_uncertain_call_is_not_replayed(tmp_path, monkeypatch, fault):
    store, spec = seed(tmp_path / "w", load_settings())
    runner = ReviewWorkflow(store)
    original = runner._call

    def failed(step, state, attempt):
        if step == "review":
            if fault == "TIMEOUT":
                raise TimeoutError
            raise RecordError(fault)
        return original(step, state, attempt)

    monkeypatch.setattr(runner, "_call", failed)
    result = asyncio.run(runner.run(spec))
    assert result["status"] == "PARTIAL" and result["usage"]["steps"] == 4
    assert result["stop_reason"] == ("TOOL_TIMEOUT" if fault == "TIMEOUT" else fault)
    assert count(store, "plan_review") == 0
