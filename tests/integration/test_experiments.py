"""D15–D21 的隔离材料、迁移、外发、故障与旧证据检查。"""

import asyncio
import shutil
import sqlite3

import pytest
from fastapi.testclient import TestClient

from research_agent.adapters.records import stamp, transaction
from research_agent.adapters.research_sources import read_blob, register, search
from research_agent.api import create_app
from research_agent.api.experiments import simulated_review
from research_agent.api.views import result_view
from research_agent.application.experiments import Experiments
from research_agent.bootstrap import initialize
from research_agent.domain.plans import RecordError
from research_agent.settings import load_settings, resource_root
from research_agent.storage import migrate, prepare_home
from research_agent.workflows.experiment import ExperimentWorkflow
from research_agent.workflows.store import RunStore


@pytest.fixture
def lab(tmp_path, clock):
    home = tmp_path / "h"
    initialize(home, clock)
    source = tmp_path / "materials"
    source.mkdir(parents=True)
    (source / "daily.csv").write_text("date,breadth,notes\n2026-01-05,100,original\n", "utf8")
    (source / "observations.csv").write_text(
        "date,code,change_pct\n" + "".join(f"2026-01-05,{i:06d},1\n" for i in range(10)),
        "utf8",
    )
    src = register(home, "local", stamp(clock.now()), source)
    return Experiments(home, "local", clock, load_settings()), src


def draft(lab):
    svc, src = lab
    return svc.write(
        "experiment-draft",
        "d",
        dict(question="市场广度 强档", material_set_id=src["material_set_id"]),
    )


def start(lab):
    svc, _ = lab
    v = draft(lab)
    r = svc.write("experiment-cli", "r", {"confirmed_digest": v["spec_digest"]}, v["id"])
    return RunStore(svc.home, "local", svc.clock, svc.settings, r["id"])


def test_a37_versions(lab, tmp_path):
    svc, src = lab
    register(svc.home, "local", stamp(svc.clock.now()), tmp_path / "materials")
    assert len(search(svc.home, "local", "强档")["hits"]) == 2
    (tmp_path / "materials" / "daily.csv").write_text(
        "date,breadth,notes\n2026-01-05,100,revised\n", "utf8"
    )
    new = register(svc.home, "local", stamp(svc.clock.now()), tmp_path / "materials")
    assert new["material_set_id"] != src["material_set_id"]
    assert search(svc.home, "local", "daily")["hits"][0]["version"] == 2
    assert (
        svc.write("experiment-draft", "ambiguity", {"question": "市场广度"})["status"]
        == "NEEDS_INPUT"
    )
    assert (
        read_blob(svc.home, src["roles"]["daily"]["digest"]).splitlines()[-1]
        == b"2026-01-05,100,original"
    )
    assert not search(svc.home, "other")["hits"]
    with pytest.raises(RecordError, match="INVALID_MATERIAL_SET"):
        svc.write("experiment-set", "path", {"ids": ["../daily.csv"]})


def test_a39_api_auth_and_cancel(lab):
    svc, src = lab
    with TestClient(
        create_app(svc.home, svc.settings, svc.clock), base_url="http://127.0.0.1"
    ) as c:
        path = "/v1/experiments"
        h = {"Idempotency-Key": "scheme"}
        body = {"question": "市场广度 强档"}
        v = c.post(path, headers=h, json=body).json()
        assert c.post(path, headers=h, json=body).json() == v
        assert c.post(path, headers=h, json={"question": "信号"}).status_code == 409
        assert c.get("/v1/evidence/" + src["material_set_id"]).status_code == 404
        assert not c.get("/v1/tasks").json().get("items")
        path += "/" + v["id"] + "/runs"
        assert (
            c.post(
                path, headers={"Idempotency-Key": "k2"}, json={"confirmed_digest": "stale"}
            ).status_code
            == 409
        )
        assert (
            c.post(
                path,
                headers={"Idempotency-Key": "k3"},
                json={"confirmed_digest": v["spec_digest"], "engine": "model"},
            ).status_code
            == 403
        )
        assert (
            c.post(
                path,
                headers={"Idempotency-Key": "k4"},
                json={"confirmed_digest": v["spec_digest"], "budget": {"max_steps": 1}},
            ).status_code
            == 409
        )
    store = start(lab)
    assert store.cancel()["status"] == "CANCELLED"
    assert asyncio.run(ExperimentWorkflow(store).run())["status"] == "CANCELLED"


def test_a51_resume_and_citation(lab):
    store = start(lab)
    flow = ExperimentWorkflow(store)
    original = flow._run_step

    def crash(step):
        out = original(step)
        if step == "scores":
            raise RuntimeError("断电")
        return out

    flow._run_step = crash
    with pytest.raises(RuntimeError, match="断电"):
        asyncio.run(flow.run())
    fresh = RunStore(store.home, store.owner, store.clock, store.settings, store.id)
    result = asyncio.run(ExperimentWorkflow(fresh).run())
    assert result["status"] == "COMPLETED" and result["usage"]["model_calls"] == 0
    assert result["usage"]["steps"] == 5
    rid = result["result"]["id"]
    info = result_view(store.home, "local", rid)
    assert info["score"]["days"] == 1
    assert asyncio.run(ExperimentWorkflow(fresh).run())["result"] == result["result"]
    with transaction(store.home) as db:
        assert (
            db.execute("SELECT count(*) FROM step_run WHERE step_key='scores'").fetchone()[0]
            == 1
        )
    with pytest.raises(RecordError, match="RESULT_NOT_FOUND"):
        result_view(store.home, "other", rid)
    with transaction(store.home, write=True) as db:
        db.execute("DROP TRIGGER result_fixed")
        db.execute(
            "UPDATE result SET verification_json=json_set(verification_json,'$.score.days',1234)"
        )
    with pytest.raises(RecordError, match="CITATION_MISMATCH"):
        result_view(store.home, "local", rid)


def test_a51_changed_snapshot(lab):
    store = start(lab)
    blob = store.home / "snapshots" / "experiment" / lab[1]["roles"]["daily"]["digest"][:32]
    blob.write_bytes(b"mutation")
    state = asyncio.run(ExperimentWorkflow(store).run())
    assert state["status"] == "FAILED" and state["stop_reason"] == "SNAPSHOT_CHANGED"
    assert lab[0].history(status="FAILED")["items"][0]["task_id"] == store.id


def test_a51_upgrade_008(tmp_path, clock):
    folder = tmp_path / "migrations"
    folder.mkdir()
    home = tmp_path / "old"
    prepare_home(home)
    for p in sorted((resource_root() / "migrations").glob("*.sql"))[:8]:
        shutil.copy(p, folder)
    assert migrate(home, clock, directory=folder).version == 8
    with transaction(home, write=True) as db:
        db.execute("INSERT INTO conversation VALUES('x','local','case','t')")
        db.execute("""INSERT INTO task (id,conversation_id,thread_id,question,evaluation_at,mode,query_json,status,wait_id,candidates_json,created_at)
          VALUES('p','x','p','q','t','RECONSTRUCTION','{}','WAITING','w','[]','t')""")
    shutil.copytree(resource_root() / "migrations", folder, dirs_exist_ok=True)
    sql = folder / "010_experiment_tasks.sql"
    sql.write_text(
        sql.read_text("utf8").replace("DROP TABLE task;", "DROP TABLE task; INVALID;"), "utf8"
    )
    with pytest.raises(sqlite3.OperationalError):
        migrate(home, clock, directory=folder)
    with transaction(home) as db:
        assert db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 8
        assert db.execute("SELECT wait_id FROM task").fetchone()[0] == "w"
    assert initialize(home, clock).applied == 7
    with transaction(home) as db:
        assert tuple(
            db.execute("SELECT wait_id,experiment_version_id FROM task").fetchone()
        ) == ("w", None)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_t06_readonly():
    x = simulated_review(
        [
            dict(
                seq=1,
                session="2026-01-05",
                event="BUY",
                qty=100,
                price_fen=1000,
                gross_fen=100000,
                fee_fen=501,
            ),
            dict(
                seq=2,
                session="2026-01-06",
                event="SELL_CLOSE",
                qty=100,
                price_fen=1100,
                gross_fen=110000,
                fee_fen=556,
            ),
        ],
        [],
    )
    assert x["realized_fen"] == 8943


def test_public_example_independent_accounts(tmp_path, clock):
    """公开样例需在独立目录完成建库、注册、执行、证据读取与对照。"""
    home = tmp_path / "public"
    initialize(home, clock)
    svc = Experiments(home, "local", clock, load_settings())
    registered = register(home, "local", stamp(clock.now()), resource_root() / "examples")
    draft = svc.write(
        "experiment-draft",
        "public",
        dict(question="市场广度过滤策略", material_set_id=registered["material_set_id"]),
    )
    assert draft["spec"]["window"] == {"start_date": "2026-01-05", "last_session": "2026-01-14"}
    job = svc.write(
        "experiment-cli", "run", {"confirmed_digest": draft["spec_digest"]}, draft["id"]
    )
    store = RunStore(home, "local", clock, svc.settings, job["id"])
    state = asyncio.run(ExperimentWorkflow(store).run())
    assert state["status"] == "COMPLETED" and state["usage"]["model_calls"] == 0
    result = result_view(home, "local", state["result"]["id"])
    assert result["audit"] == {"verified": True, "signals": 7, "missing": 1}
    assert result["score"]["valid"] == 7
    assert result["comparison"]["first_divergence"] == "2026-01-06"
    assert result["comparison"]["valid_draws"] == 500
    for key, gross, fees in [("A", 54000, 4433), ("B", 60000, 4488)]:
        arm = result["arms"][key]
        assert arm["fees_fen"] == fees and arm["equity_fen"] == 1000000 + gross - fees
    assert result["comparison"]["delta_pp"] == 0.5945
