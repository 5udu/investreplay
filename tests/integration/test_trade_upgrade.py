"""D08 从真实 v5 快照升级、失败回滚与旧图兼容。"""

import asyncio
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from research_agent import storage
from research_agent.adapters.records import encode, transaction
from research_agent.application.records import ResearchRecords
from research_agent.backup import restore_backup
from research_agent.bootstrap import initialize
from research_agent.settings import load_settings, resource_root
from research_agent.workflows import demo
from research_agent.workflows.review import ReviewWorkflow
from research_agent.workflows.store import RunStore


def _v5(tmp_path, ambiguous):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for file in sorted((resource_root() / "migrations").glob("*.sql"))[:5]:
        shutil.copyfile(file, scripts / file.name)

    def old(home, clock):
        storage.prepare_home(home)
        assert storage.migrate(home, clock, directory=scripts).version == 5

    with patch.object(demo, "initialize", old):
        store, spec = demo.seed(tmp_path / "old", load_settings(), ambiguous=ambiguous)
    return store, asyncio.run(ReviewWorkflow(store).run(spec))


def _data(home):
    with transaction(home) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return {
            name: [tuple(r) for r in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
            for name in (
                "plan_version",
                "evidence",
                "snapshot",
                "result",
                "task_event",
                "step_run",
                "workflow_run",
                "claim",
                "claim_evidence",
                "command_receipt",
            )
        }


@pytest.mark.parametrize("ambiguous", [True, False])
def test_v5_inflight_and_finished(tmp_path, ambiguous):
    store, state = _v5(tmp_path, ambiguous)
    home = store.home
    assert state["status"] == ("WAITING" if ambiguous else "COMPLETED")
    prior = _data(home)
    if not ambiguous:
        assert prior["result"] and prior["snapshot"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: initialize(home, store.clock).applied, range(2))) == [
            0,
            10,
        ]
    assert _data(home) == prior
    (backup,) = (home / "backups").iterdir()
    target = tmp_path / "restored"
    restore_backup(home, backup.name, target)
    assert _data(target) == prior
    assert initialize(target, store.clock).applied == 10
    assert _data(target) == prior
    reopened = RunStore(home, store.owner, store.clock, store.settings, store.id)
    assert reopened.status() == state
    if ambiguous:
        ResearchRecords(home, store.owner, store.clock).execute(
            "choose",
            encode(
                {
                    "request_id": "resume",
                    "body": {
                        "task_id": store.id,
                        "wait_id": state["wait_id"],
                        "expected_revision": state["revision"],
                        "plan_version_id": state["candidates"][0],
                    },
                }
            ),
        )
    finished = asyncio.run(ReviewWorkflow(reopened).run())
    assert finished["status"] == "COMPLETED" and reopened.report()
    assert len(_data(home)["result"]) == 1


@pytest.mark.parametrize("fault", ["sql", "fk", "copy"])
def test_rebuild_rolls_back(tmp_path, fault):
    store, _ = _v5(tmp_path, True)
    home = store.home
    before = _data(home)
    source = resource_root() / "migrations/006_trade_records.sql"
    sql = source.read_text(encoding="utf8")
    if fault == "sql":
        sql = sql.replace("DROP TABLE task;", "DROP TABLE task; BAD SQL;")
    elif fault == "fk":
        sql += "\nINSERT INTO task_wait VALUES ('w','absent','test','missing',1,NULL,NULL);"
    else:
        sql += "\nUPDATE task SET revision=999;"
    (tmp_path / "scripts" / source.name).write_text(sql, encoding="utf8")
    with pytest.raises((sqlite3.OperationalError, ValueError)):
        storage.migrate(home, store.clock, directory=tmp_path / "scripts")
    with transaction(home) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 5
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='trade_version'"
        ).fetchone()
    assert _data(home) == before
    assert initialize(home, store.clock).applied == 10
