"""A02 的初始化、历史保护、备份和故障测试。"""

import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from research_agent.backup import create_backup, restore_backup
from research_agent.bootstrap import initialize, main
from research_agent.clock import FixedClock
from research_agent.settings import resource_root, runtime_home
from research_agent.storage import connect, migrate


def test_migration_once_and_rollback(clock: FixedClock, tmp_path: Path) -> None:
    home = runtime_home()
    assert initialize(home, clock).applied == 15
    assert initialize(home, clock).applied == 0
    folder = tmp_path / "migrations"
    shutil.copytree(resource_root() / "migrations", folder)
    probe = folder / "016_probe.sql"
    probe.write_text("CREATE TABLE marker(n INTEGER); INVALID SQL;", encoding="utf8")
    with pytest.raises(sqlite3.OperationalError):
        migrate(home, clock, directory=folder)
    with connect(home / "research.sqlite", readonly=True) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert db.execute("SELECT version, applied_at FROM schema_migrations").fetchall() == [
            (number, "2026-12-22T09:00:00+00:00") for number in range(1, 16)
        ]
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='marker'").fetchall()
    probe.write_text("CREATE TABLE marker(n INTEGER);", encoding="utf8")
    assert migrate(home, clock, directory=folder).version == 16
    probe.write_text("CREATE TABLE renamed(n INTEGER);", encoding="utf8")
    with pytest.raises(ValueError, match="改动"):
        migrate(home, clock, directory=folder)
    with pytest.raises(ValueError, match="版本过新"):
        migrate(home, clock)


def test_concurrent_start(clock: FixedClock) -> None:
    home = runtime_home()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: initialize(home, clock), range(2)))
    assert sorted(r.applied for r in results) == [0, 15]


def test_backup_roundtrip(tmp_path: Path, clock: FixedClock) -> None:
    home = runtime_home()
    initialize(home, clock)
    with connect(home / "research.sqlite") as db:
        db.execute("INSERT INTO app_metadata VALUES ('test_revision', 'v1')")
    evidence = Path("snapshots/day/quote.json")
    (home / evidence).parent.mkdir()
    (home / evidence).write_bytes(b'{"value":10}')
    (home / "artifacts/report.md").write_bytes(b"v1")
    (home / "checkpoints.sqlite").write_bytes(b"not business data")
    token = create_backup(home)
    with connect(home / "research.sqlite") as db:
        db.execute("UPDATE app_metadata SET value='v2' WHERE key='test_revision'")
    target = tmp_path / "restored"
    restore_backup(home, token, target)
    assert initialize(target, clock).applied == 0
    with connect(target / "research.sqlite", readonly=True) as db:
        assert db.execute(
            "SELECT value FROM app_metadata WHERE key='test_revision'"
        ).fetchone() == ("v1",)
    assert (target / evidence).read_bytes() == b'{"value":10}'
    assert (target / "artifacts/report.md").read_bytes() == b"v1"
    assert not (target / "checkpoints.sqlite").exists()
    with pytest.raises(FileExistsError):
        restore_backup(home, token, target)
    (home / "backups" / token / evidence).write_bytes(b"changed")
    with pytest.raises(ValueError, match="清单"):
        restore_backup(home, token, tmp_path / "damaged")
    assert not (tmp_path / "damaged").exists()


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init"]) == 0
    assert json.loads(capsys.readouterr().out)["applied_count"] == 15
    assert main(["backup"]) == 0
    token = json.loads(capsys.readouterr().out)["backup_id"]
    assert main(["restore", token, "--target", str(tmp_path / "restored")]) == 0
    assert main(["restore", "../data", "--target", str(tmp_path / "other")]) == 1
    assert not (tmp_path / "other").exists()


def test_reject_foreign_database(clock: FixedClock) -> None:
    home = runtime_home()
    home.mkdir()
    path = home / "research.sqlite"
    with connect(path) as db:
        db.execute("CREATE TABLE foreign_source (n INTEGER)")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="其他数据库"):
        initialize(home, clock)
    assert path.read_bytes() == before
    assert list(home.iterdir()) == [path]
