"""D02 以真实临时 SQLite 数据库验证 A02、A03、A04 与本地权限。"""

import json
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from research_agent.application.records import ResearchRecords
from research_agent.backup import create_backup, restore_backup
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.domain.plans import RecordError
from research_agent.samples import load_sample
from research_agent.settings import load_settings, resource_root, runtime_home
from research_agent.storage import connect, migrate, prepare_home

T1 = "2026-12-21T16:00:00+08:00"
T2 = "2026-12-21T17:00:00+08:00"
T3 = "2026-12-22T09:00:00+08:00"
T4 = "2026-12-22T17:00:00+08:00"
CARD = {
    "trade_date": "2026-12-21",
    "topic": "机器人",
    "thesis": "观察次日表现",
    "original_text": "  原文（含未量化表述）\n",
    "observe_window": "次日收盘",
    "members": [{"symbol": "SZ990001", "group_key": "主组", "inclusion_reason": "原始报告"}],
    "trigger": "收盘大于昨收",
    "invalidate": "收盘跌幅超过 5%",
}
REQUEST = {
    "question": "昨日机器人方向表现如何？",
    "filters": {"topic": "机器人"},
    "decision_at": T2,
    "evaluation_at": T4,
}


def at(when=T1, owner="local", home=None):
    return ResearchRecords(
        home or runtime_home(), owner, FixedClock(datetime.fromisoformat(when))
    )


def write(op, body, *, when=T1, key=None, owner="local"):
    return at(when, owner).execute(
        op, json.dumps({"request_id": key or str(uuid4()), "body": body})
    )


def change(plan, action="ADOPT", *, when=T1, key=None, **extra):
    return write(
        "change",
        {
            "plan_id": plan["plan_id"],
            "expected_version": plan["version"],
            "target_version": plan["version"],
            "action": action,
            **extra,
        },
        when=when,
        key=key,
    )


def find(cut=T4, mode="ADOPTED", owner="local", **filters):
    return at(T4, owner).execute(
        "find", json.dumps({"as_of": cut, "mode": mode, "filters": filters})
    )


def history(plan, cut=T4, home=None):
    return at(T4, home=home).execute(
        "history", json.dumps({"plan_id": plan["plan_id"], "as_of": cut})
    )["versions"]


def read(op, ref, owner="local", home=None):
    return at(T4, owner, home).execute(op, json.dumps({"id": ref}))


@pytest.fixture
def card(clock):
    initialize(runtime_home(), clock)
    return write("create", {"plan": CARD}, key="original")


def test_upgrade_from_d01(tmp_path, clock):
    home = runtime_home()
    prepare_home(home)
    legacy = tmp_path / "migrations"
    legacy.mkdir()
    shutil.copy(resource_root() / "migrations/001_initial.sql", legacy)
    assert migrate(home, clock, directory=legacy).version == 1
    with connect(home / "research.sqlite") as db:
        db.execute("INSERT INTO app_metadata VALUES('legacy','kept')")
    assert initialize(home, clock).applied == 14
    assert initialize(home, clock).applied == 0
    with connect(home / "research.sqlite", readonly=True) as db:
        assert db.execute("SELECT value FROM app_metadata WHERE key='legacy'").fetchone() == (
            "kept",
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_version_at_cutoff_and_evidence(card):
    assert find()["status"] == "EMPTY"
    change(card, when=T2)
    assert find(T1)["candidates"] == []
    assert find("2026-12-21T09:00:00Z")["resolution"] == "MATCH"
    revised = change(
        card,
        "REVISE",
        when=T3,
        changes={**CARD, "members": [], "topic": "算力"},
        reason="切换方向",
    )
    assert find(T3, topic="机器人")["candidates"][0]["version"] == 1
    assert find(T3, topic="算力")["status"] == "EMPTY"
    change(revised, when=T4)
    assert find(T4, topic="机器人")["status"] == "EMPTY"
    assert find(T4, plan_version_id=card["plan_version_id"])["status"] == "EMPTY"
    assert find(T4, topic="算力")["candidates"][0]["version"] == 2
    assert [v["state"] for v in history(card, T2)] == ["ADOPTED"]
    before = history(card, T3)
    assert [v["state"] for v in before] == ["ADOPTED", "DRAFT"]
    assert before[0]["successor_id"] is None
    assert [event["action"] for event in before[0]["actions"]] == ["ADOPT"]
    old, new = history(card)
    assert [event["action"] for event in old["actions"]] == ["ADOPT", "REPLACE"]
    assert old["state"] == "REPLACED" and old["successor_id"] == new["id"]
    assert new["parent_version_id"] == old["id"] and new["change_reason"] == "切换方向"
    assert old["members"][0]["symbol"] == "SZ990001" and new["members"] == []
    assert (
        read("evidence", old["evidence_id"])["content"]["original_text"]
        == CARD["original_text"]
    )
    assert read("evidence", new["evidence_id"])["parents"] == [old["evidence_id"]]


def test_idempotency_and_conflicts(card):
    assert card == write("create", {"plan": CARD}, key="original")
    with pytest.raises(RecordError, match="IDEMPOTENCY_CONFLICT") as caught:
        write("create", {"plan": {**CARD, "topic": "其他"}}, key="original")
    assert caught.value.status == 409
    receipt = change(card, key="adopt")
    assert change(card, when=T2) == receipt
    revised = change(card, "REVISE", when=T2, changes=CARD, reason="补充", key="revision")
    assert change(card, when=T3, key="adopt") == receipt
    assert (
        change(card, "REVISE", when=T3, changes=CARD, reason="补充", key="revision") == revised
    )
    with pytest.raises(RecordError, match="VERSION_CONFLICT"):
        change(card, when=T3)
    with pytest.raises(RecordError, match="CANNOT_DISCARD_ADOPTED"):
        change(card, "DISCARD", expected_version=2, when=T3)
    change(revised, "DISCARD", when=T3)
    assert find()["candidates"][0]["version"] == 1
    with pytest.raises(RecordError, match="INACTIVE_VERSION"):
        change(revised, when=T4)
    with connect(runtime_home() / "research.sqlite", readonly=True) as db:
        assert db.execute(
            "SELECT count(*) FROM plan_action WHERE action='ADOPT'"
        ).fetchone() == (1,)


def test_competing_revisions_and_same_key(card):
    def revise(i):
        try:
            return change(card, "REVISE", when=T2, changes=CARD, reason=str(i))["version"]
        except RecordError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: change(card, key="same"), range(4)))
        assert all(r == receipts[0] for r in receipts)
        results = list(pool.map(revise, range(4)))
    assert results.count(2) == 1 and results.count("VERSION_CONFLICT") == 3
    assert len(history(card)) == 2
    with connect(runtime_home() / "research.sqlite", readonly=True) as db:
        assert db.execute("SELECT count(*) FROM command_receipt").fetchone() == (3,)


def test_rollback_on_receipt_error(card):
    with connect(runtime_home() / "research.sqlite") as db:
        db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON command_receipt
            BEGIN SELECT RAISE(ABORT,'failure'); END;""")
    with pytest.raises(sqlite3.IntegrityError):
        change(card)
    assert history(card)[0]["state"] == "DRAFT"


def test_multi_candidate_choice_and_follow_up(card):
    change(card)
    other = write("create", {"plan": {**CARD, "thesis": "第二份"}}, when=T2)
    change(other, when=T2)
    assert find(T2, trade_date="2026-12-21", symbols=["SZ990001"])["resolution"] == "AMBIGUOUS"
    assert find(T2, query="第二")["candidates"][0]["plan_id"] == other["plan_id"]
    assert (
        find(T2, plan_version_id=card["plan_version_id"], query="不匹配")["resolution"]
        == "MATCH"
    )
    waiting = write("task", REQUEST, when=T4)
    assert waiting["status"] == "WAITING" and waiting["wait_reason"] == "AMBIGUOUS"
    assert {option["thesis"] for option in waiting["choices"]} == {"第二份", CARD["thesis"]}
    assert set(waiting["candidates"]) == {card["plan_version_id"], other["plan_version_id"]}
    choice = {
        "task_id": waiting["id"],
        "wait_id": waiting["wait_id"],
        "expected_revision": 1,
        "plan_version_id": card["plan_version_id"],
    }
    with pytest.raises(RecordError, match="NOT_A_CANDIDATE"):
        write("choose", {**choice, "plan_version_id": "unrelated"}, when=T4)
    chosen = write("choose", choice, key="pick", when=T4)
    assert chosen["status"] == "QUEUED" and chosen["revision"] == 2
    assert chosen == write("choose", choice, key="pick", when=T4)
    with pytest.raises(RecordError, match="WAIT_CONFLICT"):
        write("choose", choice, when=T4)
    child = write(
        "follow",
        {"parent_task_id": chosen["id"], "evaluation_at": "2026-12-23T15:00:00+08:00"},
        when=T4,
    )
    assert child["parent_task_id"] == chosen["id"] and child["thread_id"] != chosen["thread_id"]
    for field in (
        "conversation_id",
        "question",
        "decision_at",
        "mode",
        "filters",
        "plan_version_id",
    ):
        assert child[field] == chosen[field]
    assert child["evaluation_at"] != chosen["evaluation_at"]
    assert read("get-task", chosen["id"]) == chosen


def test_import_cannot_become_original(card):
    sample = load_sample(load_settings(), "a01")
    members = [
        {"group_key": "机器人", "symbol": s, "inclusion_reason": "A01"}
        for s in sample.original_members
    ]
    body = {
        "plan": {**CARD, "members": members, "trigger": None, "invalidate": None},
        "source": "A01 原报告",
    }
    imported = write("import", body, when=T3)
    assert find(T4, topic="机器人")["status"] == "EMPTY"
    assert find(T2, "RECONSTRUCTION")["status"] == "EMPTY"
    assert find(T4, "RECONSTRUCTION")["warnings"] == ["RETROSPECTIVE_ONLY"]
    assert len(history(imported)[0]["members"]) == 19
    with pytest.raises(RecordError, match="RETROSPECTIVE_ONLY"):
        change(imported, when=T4)
    with pytest.raises(RecordError, match="RETROSPECTIVE_ONLY"):
        change(imported, "REVISE", when=T4, changes=CARD, reason="回填")
    missing = write("task", REQUEST, when=T4)
    assert missing["wait_reason"] == "MISSING_ORIGINAL" and missing["plan_version_id"] is None
    with pytest.raises(RecordError, match="UNRESOLVED_PARENT"):
        write("follow", {"parent_task_id": missing["id"], "evaluation_at": T4}, when=T4)
    rebuilt = write("task", {**REQUEST, "mode": "RECONSTRUCTION", "decision_at": None}, when=T4)
    assert rebuilt["plan_version_id"] == imported["plan_version_id"]
    with pytest.raises(ValidationError):
        write("import", {**body, "adopted_at": T1}, when=T4)


def test_owner_and_time_boundaries(card):
    change(card)
    assert find(owner="other")["status"] == "EMPTY"
    with pytest.raises(RecordError, match="PLAN_NOT_FOUND"):
        change(card, when=T2, key="only-local", action="DISCARD", plan_id=str(uuid4()))
    with pytest.raises(RecordError, match="EVIDENCE_NOT_FOUND"):
        read("evidence", card["evidence_id"], owner="other")
    task = write("task", REQUEST, when=T3)
    assert task["status"] == "QUEUED"
    with pytest.raises(RecordError, match="TASK_NOT_FOUND"):
        write("create", {"plan": CARD, "source_task_id": task["id"]}, owner="other")
    with pytest.raises(ValidationError):
        write("task", {**REQUEST, "decision_at": None}, when=T4)
    with pytest.raises(ValidationError):
        write("task", {**REQUEST, "evaluation_at": T1}, when=T4)
    with pytest.raises(RecordError, match="INVALID_DECISION_TIME"):
        write("task", REQUEST, when=T1)
    with pytest.raises(ValidationError):
        write("create", {"plan": {**CARD, "members": CARD["members"] * 2}})
    with pytest.raises(ValidationError):
        find(write=True)
    with pytest.raises(ValidationError):
        find("2026-12-22T09:00:00")


def test_immutable_backup(card, tmp_path):
    change(card)
    task = write("task", REQUEST, when=T4)
    with connect(runtime_home() / "research.sqlite") as db:
        for sql in (
            "UPDATE plan_version SET thesis='changed'",
            "DELETE FROM evidence",
            "DELETE FROM command_receipt",
            "DELETE FROM plan_member",
            "DELETE FROM plan_action",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                db.execute(sql)
    backup = create_backup(runtime_home())
    restored = tmp_path / "restored"
    restore_backup(runtime_home(), backup, restored)
    assert history(card, home=restored) == history(card)
    assert read("evidence", card["evidence_id"], home=restored) == read(
        "evidence", card["evidence_id"]
    )
    assert read("get-task", task["id"], home=restored) == task


def test_discard_and_revise_from_active(card):
    change(card)
    v2 = change(card, "REVISE", when=T2, changes=CARD, reason="草稿二")
    v3 = change(v2, "REVISE", when=T3, changes=CARD, reason="草稿三")
    assert history(card, T2)[1]["state"] == "DRAFT"
    assert history(card, T3)[1]["state"] == "SUPERSEDED"
    change(v3, "DISCARD", when=T3)
    signal = change(
        card, "REVISE", when=T4, expected_version=3, changes=CARD, reason="从原版另起"
    )
    assert (
        signal["version"] == 4
        and history(card)[3]["parent_version_id"] == card["plan_version_id"]
    )
    assert find(T4)["candidates"][0]["version"] == 1
    with pytest.raises(RecordError, match="CLOCK_REGRESSION"):
        change(v3, when=T3)


def test_no_cross_owner_writes_and_no_duplicate_groups(card):
    with pytest.raises(RecordError, match="PLAN_NOT_FOUND"):
        write(
            "change",
            {
                "plan_id": card["plan_id"],
                "expected_version": 1,
                "target_version": 1,
                "action": "ADOPT",
            },
            owner="other",
        )
    assert history(card)[0]["state"] == "DRAFT"
    members = [*CARD["members"], {**CARD["members"][0], "group_key": "独立对照"}]
    second = write("create", {"plan": {**CARD, "members": members}})
    assert [m["group_key"] for m in history(second)[0]["members"]] == ["主组", "独立对照"]
    with pytest.raises(RecordError, match="SOURCE_MISMATCH"):
        write("import", {"plan": CARD})


def test_cli_utf8_and_idempotency(clock):
    initialize(runtime_home(), clock)

    def invoke(operation, payload):
        return subprocess.run(
            [sys.executable, "-m", "research_agent", "records", operation],
            input=json.dumps(payload, ensure_ascii=False).encode("utf8"),
            capture_output=True,
            timeout=20,
            check=False,
        )

    command = {"request_id": "test-cli", "body": {"plan": CARD}}
    result = invoke("create", command)
    assert result.returncode == 0
    record = json.loads(result.stdout)
    assert record["state"] == "DRAFT"
    evidence = invoke("evidence", {"id": record["evidence_id"]})
    assert json.loads(evidence.stdout)["content"]["original_text"] == CARD["original_text"]
    conflict = invoke("create", {**command, "body": {"plan": {**CARD, "topic": "其他"}}})
    assert conflict.returncode != 0 and json.loads(conflict.stderr)["status"] == 409
    assert CARD["original_text"].encode() not in conflict.stderr
