"""T01 只读工具。调用者绑定用户、可见时间与用途。"""

import sqlite3
from datetime import datetime
from pathlib import Path

from ..adapters.records import Data, candidates, transaction
from ..domain.plans import Mode, Query, Search


def resolve(db: sqlite3.Connection, owner: str, search: Search) -> Data:
    """返回空集、唯一命中或多候选，不推断缺失的个人原计划。"""
    matches = candidates(db, owner, search)
    return {
        "status": "EMPTY" if not matches else "OK",
        "resolution": "MISSING"
        if not matches
        else "MATCH"
        if len(matches) == 1
        else "AMBIGUOUS",
        "candidates": matches,
        "evidence_ids": [m["evidence_id"] for m in matches],
        "warnings": ["RETROSPECTIVE_ONLY"] if search.mode == "RECONSTRUCTION" else [],
    }


def find_research(
    home: Path, owner: str, filters: Query, *, as_of: datetime, mode: Mode = "ADOPTED"
) -> Data:
    """按授权范围搜索研究记录。检索参数不得包含权限、时点或写操作。"""
    search = Search(filters=filters, as_of=as_of, mode=mode)
    with transaction(home) as db:
        return resolve(db, owner, search)
