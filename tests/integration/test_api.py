"""D06 的 HTTP 权限、版本、断线补发、重启与取消。"""

import threading
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from research_agent.adapters.records import transaction
from research_agent.agent.demo import question
from research_agent.agent.router import register
from research_agent.api import create_app
from research_agent.bootstrap import initialize
from research_agent.settings import load_settings
from research_agent.workflows.demo import seed
from research_agent.workflows.review import ReviewWorkflow


def client(store):
    return TestClient(
        create_app(store.home, store.settings, store.clock), base_url="http://127.0.0.1"
    )


def post(c, path, body, key):
    return c.post("/v1/" + path, json=body, headers={"Idempotency-Key": key})


def request_body(**changes):
    return question(**changes).model_dump(
        mode="json", exclude_none=True, exclude={"request_id"}
    )


def wait_done(c, task):
    for _ in range(160):
        state = c.get("/v1/tasks/" + task).json()
        if state["status"] in {"FAILED", "COMPLETED", "PARTIAL", "CANCELLED"}:
            return state
        time.sleep(0.06)
    pytest.fail("任务未完成")


def test_a03_versions_history_and_authority(tmp_path, clock):
    initialize(tmp_path, clock)
    with TestClient(
        create_app(tmp_path, load_settings(), clock), base_url="http://127.0.0.1"
    ) as c:
        assert c.get("/v1/tasks").json() == {"items": []}
        assert c.get("/v1/plans").json() == {"items": []}
        assert c.get("/v1/example").json()["facts"]["original"]["n_total"] == 19
        assert c.get("/v1/tasks", headers={"host": "example.com"}).status_code == 403
        assert (
            c.post("/v1/plans", json={}, headers={"origin": "https://example.com"}).status_code
            == 403
        )
        assert c.post("/v1/plans", json={}).status_code == 422
        assert post(c, "plans", {"secret": "private"}, "malformed").json() == {
            "code": "INVALID_INPUT"
        }
        card = {
            "topic": "合成",
            "trade_date": "2026-12-22",
            "thesis": "待观察",
            "members": [
                {"symbol": "SZ990001", "group_key": "原组", "inclusion_reason": "测试"}
            ],
            "observe_window": "次日",
            "original_text": "<script>secret</script>",
        }
        resp = post(c, "plans", card, "card")
        assert resp.status_code == 201
        assert post(c, "plans", card, "card").json() == resp.json()
        assert post(c, "plans", {**card, "topic": "外部"}, "card").status_code == 409
        pid = resp.json()["plan_id"]
        route = f"plans/{pid}/actions"
        adopt = {"expected_version": 1, "target_version": 1, "action": "ADOPT"}
        old = post(c, route, adopt, "adopt")
        assert old.json()["state"] == "ADOPTED"
        revised = post(
            c,
            route,
            {
                **adopt,
                "action": "REVISE",
                "reason": "改条件",
                "changes": {**card, "thesis": "新条件"},
            },
            "rev",
        )
        assert revised.json()["state"] == "DRAFT"
        assert post(c, route, adopt, "adopt").json() == old.json()
        assert post(c, route, adopt, "stale").status_code == 409
        assert c.get("/v1/plans").json()["items"][0]["active"]["version"] == 1
        url = f"/v1/plans/{pid}/versions"
        assert (
            c.get(
                url, params={"as_of": (clock.now() - timedelta(seconds=1)).isoformat()}
            ).status_code
            == 404
        )
        assert c.get(url, params={"as_of": "2026-12-22"}).status_code == 422
        assert (
            post(
                c,
                route,
                {"expected_version": 2, "target_version": 2, "action": "DISCARD"},
                "discard",
            ).json()["state"]
            == "DISCARDED"
        )
        assert len(c.get(url).json()["versions"]) == 2
        assert c.get("/v1/evidence/not-found").status_code == 404
        assert c.get("/v1/results/not-found").status_code == 404
        assert c.get("/assets/../.env").status_code == 404
        history = post(c, "example/import", {}, "sample").json()
        assert (
            post(c, f"plans/{history['plan_id']}/actions", adopt, "forbid").status_code == 403
        )


def test_a08_reopen_choose_idempotent_and_cancel(tmp_path):
    store, _ = seed(tmp_path / "queue", load_settings(), ambiguous=True)
    with client(store) as c:
        submitted = post(c, "tasks", request_body(), "waiting")
        assert submitted.status_code == 202
        task = submitted.json()["task_id"]
        base = f"tasks/{task}"
        first = c.get("/v1/" + base).json()
        assert first["status"] == "WAITING" and len(first["choices"]) == 2
        assert "thread_id" not in first
    with client(store) as c:
        resume = {
            "expected_revision": first["revision"],
            "wait_id": first["wait_id"],
            "answer": first["choices"][1]["plan_version_id"],
        }
        assert (
            post(c, base + "/resume", {**resume, "answer": "other"}, "bad").status_code == 403
        )
        accepted = post(c, base + "/resume", resume, "choose")
        assert accepted.status_code == 202
        terminal = wait_done(c, task)
        assert terminal["status"] == "COMPLETED"
        assert post(c, base + "/resume", resume, "choose").json() == accepted.json()
        assert post(c, base + "/resume", resume, "other").status_code == 409
        assert post(c, "tasks", request_body(), "waiting").json() == submitted.json()
        assert (
            post(c, base + "/cancel", {"expected_revision": 1}, "late").json()["status"]
            == "COMPLETED"
        )
        task2 = post(c, "tasks", request_body(), "cancel-me").json()["task_id"]
        stop = f"tasks/{task2}/cancel"
        assert post(c, stop, {"expected_revision": 2}, "stale").status_code == 409
        cancelled = post(c, stop, {"expected_revision": 1}, "cancel")
        assert cancelled.json()["status"] == "CANCELLED"
        assert post(c, stop, {"expected_revision": 1}, "cancel").json() == cancelled.json()
        assert post(c, stop, {"expected_revision": 2}, "cancel").status_code == 409
        assert post(c, f"tasks/{task2}/resume", resume, "too-late").status_code == 409


def test_a14_restart_sse_results_and_budget(tmp_path):
    store, _ = seed(tmp_path / "queue", load_settings())
    receipt = register(
        store.home, store.owner, store.clock, store.settings, question(), api=True
    )
    task = receipt["id"]
    with client(store) as c:
        done = wait_done(c, task)
        assert done["status"] == "COMPLETED"
        assert c.get("/v1/tasks/" + store.id).json()["status"] == "QUEUED"
        url = f"/v1/tasks/{task}/events"
        part = c.get(url, headers={"Last-Event-ID": "2"})
        assert part.headers["content-type"].startswith("text/event-stream")
        ids = [int(s[4:]) for s in part.text.splitlines() if s.startswith("id: ")]
        assert ids == list(range(3, done["last_seq"] + 1)) and "event: done" in part.text
        assert "event: reset" in c.get(url, headers={"Last-Event-ID": "10000"}).text
        assert c.get(url, headers={"Last-Event-ID": "invalid"}).status_code == 422
        result = c.get("/v1/results/" + done["result"]["id"]).json()
        assert result["facts"]["verdict"]["verdict"] == "INVALIDATED"
        assert "触发后失效" in c.get(result["download"]).text
        card = c.get("/v1/evidence/" + result["references"]["original"]).json()["content"]
        derived = {
            **card,
            "source_task_id": task,
            "source_refs": list(result["references"].values()),
        }
        assert (
            post(c, "plans", {**derived, "source_refs": ["unknown"]}, "bad-link").status_code
            == 403
        )
        draft = post(c, "plans", derived, "linked").json()
        assert draft["state"] == "DRAFT"
        assert set(c.get("/v1/evidence/" + draft["evidence_id"]).json()["parents"]) == set(
            derived["source_refs"]
        )
        assert (
            c.get("/v1/evidence/" + result["references"]["snapshot"]).json()["quality"] == "T02"
        )
        assert (
            post(c, "tasks", {"question": "核对昨天预案"}, "clarify").json()["status"]
            == "CLARIFY"
        )
        assert (
            post(
                c, "tasks", {**request_body(), "budget": {"max_steps": 999}}, "over"
            ).status_code
            == 422
        )
        limited = post(
            c, "tasks", {**request_body(), "budget": {"max_steps": 1}}, "limited"
        ).json()
        assert wait_done(c, limited["task_id"])["stop_reason"] == "BUDGET_EXHAUSTED"
        follow = {
            "parent_task_id": task,
            "question": "改为11:00",
            "conversation_id": done["conversation_id"],
        }
        assert (
            post(c, "tasks", {**follow, "conversation_id": "other"}, "bad").status_code == 409
        )
        reply = post(c, "tasks", follow, "follow")
        assert wait_done(c, reply.json()["task_id"])["status"] == "PARTIAL"
        with transaction(store.home) as db:
            assert (
                db.execute("SELECT count(*) FROM result WHERE task_id=?", (task,)).fetchone()[0]
                == 1
            )


def test_a09_cancel_during_read(tmp_path, monkeypatch):
    store, _ = seed(tmp_path / "race", load_settings())
    entered, finish, returned = threading.Event(), threading.Event(), threading.Event()
    original = ReviewWorkflow._call

    def delayed(self, step, state, attempt):
        if step != "snapshot" or self.store.home != store.home:
            return original(self, step, state, attempt)
        entered.set()
        try:
            assert finish.wait(10)
            return original(self, step, state, attempt)
        finally:
            returned.set()

    monkeypatch.setattr(ReviewWorkflow, "_call", delayed)
    with client(store) as c:
        task = post(c, "tasks", request_body(), "racing").json()["task_id"]
        try:
            assert entered.wait(10)
            state = c.get("/v1/tasks/" + task).json()
            assert state["status"] == "RUNNING"
            cancelled = post(
                c, f"tasks/{task}/cancel", {"expected_revision": state["revision"]}, "stop"
            )
            assert cancelled.json()["status"] == "CANCELLED"
        finally:
            finish.set()
        assert returned.wait(10)
        other = post(c, "tasks", request_body(), "after-stop").json()["task_id"]
        assert wait_done(c, other)["status"] == "COMPLETED"
        assert wait_done(c, task)["status"] == "CANCELLED"
        with transaction(store.home) as db:
            for table in ("snapshot", "result"):
                assert not db.execute(
                    f"SELECT 1 FROM {table} WHERE task_id=?", (task,)
                ).fetchone()
