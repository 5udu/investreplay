"""从随包发布的目录按研究任务加载方法。"""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ..adapters.records import digest, encode
from ..settings import resource_root
from ..storage import local_path


@dataclass(frozen=True)
class Skill:
    """本轮使用的只读技能版本与工具声明。"""

    name: str
    version: str
    body: str
    tools: frozenset[str]
    fingerprint: str


def select_skill(question: str) -> Skill:
    """在现有方法中选取适用项，按需读取正文。"""
    root = resource_root() / "skills"
    with local_path(root, Path("catalog.toml")).open("rb") as stream:
        items = tomllib.load(stream)["skills"]
    ranked = sorted(items, key=lambda i: i.get("priority", 0), reverse=True)
    row = next(
        i
        for i in ranked
        if any(re.search(term, question, re.I) for term in i.get("patterns", []))
        or i.get("default", False)
    )
    name = row["name"]
    body = local_path(root, Path(name) / "SKILL.md").read_text("utf8")
    return Skill(
        name, row["version"], body, frozenset(row["tools"]), digest(encode([body, row]))
    )
