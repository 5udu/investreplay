"""本地运行目录与 SQLite 迁移。所有 SQL 只来自随应用发布的迁移文件。"""

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .clock import Clock
from .settings import resource_root


@dataclass(frozen=True)
class MigrationResult:
    """数据库当前版本和本次实际执行的迁移数。"""

    version: int
    applied: int


def local_path(root: Path, relative: Path) -> Path:
    """限制文件在已授权的目录内，拒绝链接和父目录跳转。

    Raises:
        ValueError: 路径跨根、经过链接或目标文件有多个硬链接。
    """
    if relative.anchor or not relative.parts or ".." in relative.parts:
        raise ValueError("文件不在授权范围内")
    current = root.resolve()
    for part in relative.parts:
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError("不允许链接路径")
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError("文件不在授权范围内")
    if current.is_file() and current.stat().st_nlink > 1:
        raise ValueError("不允许多硬链接文件")
    return current


def prepare_home(home: Path) -> None:
    """准备独立运行目录，不在已有外部数据目录中创建应用文件。"""
    home.mkdir(parents=True, exist_ok=True)
    for file in (
        "research.sqlite",
        "research.sqlite-wal",
        "research.sqlite-shm",
        "research.sqlite-journal",
        "logs/events.jsonl",
    ):
        local_path(home, Path(file))
    database = home / "research.sqlite"
    if not database.exists():
        # 同时启动时另一进程可能刚创建了数据库，在拒绝目录前再次核对。
        foreign = any(
            p.name not in {"snapshots", "artifacts", "logs", "backups"} for p in home.iterdir()
        )
        if foreign and not database.exists():
            raise ValueError("请指定空目录或现有应用目录")
    if database.exists() and database.stat().st_size:
        with connect(database, readonly=True) as db:
            tables = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if tables and not {"app_metadata", "schema_migrations"} <= tables:
                raise ValueError("拒绝写入其他数据库")
    for folder in ("snapshots", "artifacts", "logs", "backups"):
        local_path(home, Path(folder)).mkdir(exist_ok=True)


@contextmanager
def connect(path: Path, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    """每次操作使用独立连接并启用外键，退出时关闭。"""
    uri = path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rwc")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        yield db


def _scripts(directory: Path) -> list[tuple[int, str, str, str]]:
    scripts = []
    for i, path in enumerate(sorted(directory.glob("*.sql")), start=1):
        if not re.fullmatch(rf"{i:03d}_[a-z0-9_]+\.sql", path.name):
            raise ValueError("迁移编号必须从 001 连续递增")
        sql = path.read_text(encoding="utf-8-sig")
        digest = hashlib.sha256(sql.encode()).hexdigest()
        scripts.append((i, path.name, digest, sql))
    if not scripts:
        raise ValueError("未找到迁移文件")
    return scripts


def _execute_script(db: sqlite3.Connection, script: str) -> None:
    # executescript 会隐式提交已有事务，逐句执行以保证迁移和版本记录一起回滚。
    start = 0
    for i, char in enumerate(script):
        if char == ";" and sqlite3.complete_statement(script[start : i + 1]):
            db.execute(script[start : i + 1])
            start = i + 1
    if script[start:].strip() or start == 0:
        raise ValueError("迁移缺少完整 SQL 语句")


def _rebuild_table(db: sqlite3.Connection, script: str, table: str) -> None:
    """重建前保存旧列，提交前逐行比较，避免历史任务或关联引用悄然丢失。"""
    columns = ",".join(r[1] for r in db.execute(f"PRAGMA table_info({table})"))
    db.execute(f"CREATE TEMP TABLE prior_tasks AS SELECT * FROM {table}")
    _execute_script(db, script)
    if (
        db.execute(
            f"SELECT * FROM prior_tasks EXCEPT SELECT {columns} FROM {table} LIMIT 1"
        ).fetchone()
        or db.execute(
            f"SELECT (SELECT count(*) FROM {table}) != (SELECT count(*) FROM prior_tasks)"
        ).fetchone()[0]
    ):
        raise ValueError("历史任务校验失败")
    db.execute("DROP TABLE prior_tasks")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("数据库完整性检查失败")


def _verify_identity(db: sqlite3.Connection) -> None:
    if db.execute("SELECT value FROM app_metadata WHERE key='application'").fetchone() != (
        "research_agent",
    ):
        raise ValueError("应用标识不匹配")


def migrate(home: Path, clock: Clock, *, directory: Path | None = None) -> MigrationResult:
    """在专用连接上持锁核对历史、备份旧库并原子应用待执行脚本。

    Args:
        home: 已准备的运行目录。
        clock: 迁移记录时钟。
        directory: 仅用于注入可信测试脚本。

    Raises:
        ValueError: 历史、身份、备份或数据完整性校验失败。
        sqlite3.Error: 连接或脚本执行失败，未完成的迁移整体回滚。
    """
    from .backup import create_backup

    scripts = _scripts(directory or resource_root() / "migrations")
    rebuild = {
        "006_trade_records.sql": "task",
        "007_trade_context.sql": "trade_version",
        "010_experiment_tasks.sql": "task",
    }
    with connect(local_path(home, Path("research.sqlite"))) as db:
        # 外键开关只作用于这条连接，SQLite 要求在事务外切换。
        has_history = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        applied = (
            {r[0] for r in db.execute("SELECT version FROM schema_migrations")}
            if has_history
            else set()
        )
        needs_rebuild = any(v not in applied and name in rebuild for v, name, _, _ in scripts)
        try:
            if needs_rebuild:
                db.execute("PRAGMA foreign_keys=OFF")
            db.execute("BEGIN IMMEDIATE")
            with db:
                tables = {
                    r[0]
                    for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if tables and not {"app_metadata", "schema_migrations"} <= tables:
                    raise ValueError("拒绝写入其他数据库")
                if tables:
                    _verify_identity(db)
                db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
                    digest TEXT NOT NULL, applied_at TEXT NOT NULL)""")
                history = db.execute(
                    "SELECT version, name, digest FROM schema_migrations ORDER BY version"
                ).fetchall()
                if history != [s[:3] for s in scripts[: len(history)]]:
                    raise ValueError("数据库版本过新或已应用的迁移被改动")
                remaining = scripts[len(history) :]
                if history and remaining:
                    # 此时已持有写锁，另开只读连接备份上次已提交的完整状态。
                    create_backup(home)
                for version, name, digest, sql in remaining:
                    if name in rebuild:
                        _verify_identity(db)
                        _rebuild_table(db, sql, rebuild[name])
                    else:
                        _execute_script(db, sql)
                    db.execute(
                        "INSERT INTO schema_migrations VALUES (?, ?, ?, ?)",
                        (version, name, digest, clock.now().isoformat()),
                    )
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("外键校验失败")
                _verify_identity(db)
        finally:
            if db.in_transaction:
                db.rollback()
            db.execute("PRAGMA foreign_keys=ON")
            if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
                raise ValueError("恢复外键检查失败")
    return MigrationResult(len(scripts), len(remaining))
