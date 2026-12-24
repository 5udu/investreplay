"""停写维护期间备份业务库及不可变文件。恢复只写入新目录。"""

import hashlib
import json
import re
import shutil
from pathlib import Path
from uuid import uuid4

from .storage import connect, local_path, prepare_home

_DATABASE = Path("research.sqlite")


def _files(root: Path) -> list[Path]:
    paths = [_DATABASE]
    for name in ("snapshots", "artifacts"):
        folder = local_path(root, Path(name))
        if not folder.is_dir():
            raise ValueError("缺少研究资料目录")
        for item in folder.rglob("*"):
            relative = item.relative_to(root)
            if local_path(root, relative).is_file():
                paths.append(relative)
    return sorted(paths)


def _manifest(root: Path) -> dict[str, str]:
    manifest = {}
    for relative in _files(root):
        with local_path(root, relative).open("rb") as stream:
            manifest[relative.as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return manifest


def _check_database(root: Path) -> None:
    with connect(local_path(root, _DATABASE), readonly=True) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("备份数据库完整性检查失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("备份数据存在失效外键")
        if db.execute("SELECT value FROM app_metadata WHERE key='application'").fetchone() != (
            "research_agent",
        ):
            raise ValueError("备份应用标识不符")


def create_backup(home: Path) -> str:
    """备份已初始化的运行库，返回自动分配的本地备份编号。"""
    backup_id = uuid4().hex
    target = local_path(home, Path("backups") / backup_id)
    target.mkdir()
    for folder in ("artifacts", "snapshots"):
        (target / folder).mkdir()
    with connect(local_path(home, _DATABASE), readonly=True) as source:
        with connect(target / _DATABASE) as destination:
            source.backup(destination)
    for relative in _files(home):
        if relative != _DATABASE:
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local_path(home, relative), target / relative)
    _check_database(target)
    # 最后才生成清单，未完成的备份不能进入恢复流程。
    (target / "manifest.json").write_text(json.dumps(_manifest(target)), encoding="utf-8")
    return backup_id


def restore_backup(home: Path, backup_id: str, target: Path) -> None:
    """验证本地备份并恢复到独立新目录，拒绝覆盖已有目录。

    Args:
        home: 已授权的源运行目录。
        backup_id: 本地备份编号，不能指定文件路径。
        target: 由本地操作者指定的新运行目录绝对路径。
    """
    if not re.fullmatch("[a-f0-9]{32}", backup_id):
        raise ValueError("备份编号无效")
    if not target.is_absolute() or target.resolve().is_relative_to(home.resolve()):
        raise ValueError("恢复目标必须是源目录之外的新绝对路径")
    source = local_path(home, Path("backups") / backup_id)
    manifest = json.loads(local_path(source, Path("manifest.json")).read_text(encoding="utf-8"))
    if manifest != _manifest(source):
        raise ValueError("备份内容与清单不一致")
    _check_database(source)
    target.mkdir(exist_ok=False)
    prepare_home(target)
    for relative in _files(source):
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local_path(source, relative), target / relative)
    if manifest != _manifest(target):
        raise ValueError("恢复后校验失败，禁止使用目标目录")
    _check_database(target)
