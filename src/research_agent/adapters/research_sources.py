"""D15 只读登记。只有本机命令行可以指定项目根目录，网页只使用已归档的编号。"""

import hashlib
import json
import os
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..application.trades import save_evidence
from ..domain.plans import RecordError
from ..storage import local_path
from .records import Data, digest, encode, evidence_record, transaction

FILES = {
    "daily": "daily.csv",
    "observations": "observations.csv",
    "features": "signals.csv",
    "calendar": "calendar.json",
    "raw": "bars.json",
}


def write_blob(home: Path, data: bytes, folder: str = "snapshots/experiment") -> str:
    """同目录原子归档，引用为内容摘要。"""
    key = hashlib.sha256(data).hexdigest()
    # Windows 的长临时目录中用短文件名定位，仍核对完整摘要。
    path = local_path(home, Path(folder) / key[:32])
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        temp = path.with_name(uuid4().hex + ".tmp")
        temp.write_bytes(data)
        os.replace(temp, path)
    elif hashlib.sha256(path.read_bytes()).hexdigest() != key:
        raise RecordError("SNAPSHOT_CHANGED")
    return key


def read_blob(home: Path, key: str, folder: str = "snapshots/experiment") -> bytes:
    """校验冻结副本，避免读取当下版本或静默补数。"""
    # Windows 的长临时目录中用短文件名定位，仍核对完整摘要。
    path = local_path(home, Path(folder) / key[:32])
    if not path.is_file():
        raise RecordError("SOURCE_UNAVAILABLE")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != key:
        raise RecordError("SNAPSHOT_CHANGED")
    return data


def collect(home: Path, root: Path) -> Data:
    """按固定文件角色读取本地材料。缺少的角色在冻结时显示。"""
    import csv
    import io

    data = {}
    for role, name in FILES.items():
        path = local_path(root, Path(name))
        if path.is_file():
            data[role] = path.read_bytes()
    if not data:
        raise RecordError("SOURCE_UNAVAILABLE")
    entries = {}
    for role, content in data.items():
        meta = {
            "digest": write_blob(home, content),
            "bytes": len(content),
            "source": Path(FILES.get(role, role)).name,
        }
        if meta["source"].endswith(".csv"):
            rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
            days = set()
            symbols = set()
            count = 0
            for row in rows:
                count += 1
                days.add(row.get("date") or row.get("entry_date"))
                if row.get("code"):
                    symbols.add(row["code"].zfill(6))
            if days:
                meta.update(rows=count, start=min(days), end=max(days), symbols=sorted(symbols))
        elif role == "raw":
            raw = json.loads(content)
            meta.update(
                rows=sum(map(len, raw.values())),
                symbols=list(raw),
                file_digests={k: digest(encode(v)) for k, v in raw.items()},
            )
        entries[role] = meta
    return entries


def freeze(db: Connection, owner: str, now: str, ids: list[str]) -> Data:
    """固定角色与版本组合。缺少必要角色的模板不开放。"""
    roles = {}
    for ref in ids:
        row = db.execute(
            "SELECT source_key,version,content_digest FROM research_material WHERE owner_id=? AND id=?",
            (owner, ref),
        ).fetchone()
        if not row or row[0] in roles:
            raise RecordError("INVALID_MATERIAL_SET", 422)
        roles[row[0]] = {"id": ref, "version": row[1], "digest": row[2]}
    if not roles:
        raise RecordError("INVALID_MATERIAL_SET", 422)
    absent = sorted((set(FILES)) - roles.keys())
    templates = []
    if "observations" in roles and "daily" in roles:
        templates.append("BREADTH_GROUP")
        if not absent:
            templates.extend(["SIGNAL_AUDIT", "BREADTH_AB"])
    manifest = {
        "roles": roles,
        "missing": absent,
        "templates": templates,
        "digest": digest(encode(roles)),
    }
    prior = db.execute(
        "SELECT id FROM evidence WHERE owner_id=? AND quality='EXP_SET' AND digest=?",
        (owner, digest(encode(manifest))),
    ).fetchone()
    ref = (
        prior[0]
        if prior
        else save_evidence(db, owner, now, "EXP_SET", manifest, parents=tuple(ids))
    )
    return {"material_set_id": ref, **manifest}


def register(home: Path, owner: str, now: str, root: Path) -> Data:
    """相同内容不重复登记，修订时追加版本并保留旧材料集。"""
    items = collect(home, root)
    ids = []
    with transaction(home, write=True) as db:
        for role, meta in items.items():
            old = db.execute(
                "SELECT id,version,content_digest FROM research_material WHERE owner_id=? AND source_key=? ORDER BY version DESC LIMIT 1",
                (owner, role),
            ).fetchone()
            if old and old[2] == meta["digest"]:
                ids.append(old[0])
                continue
            ref = save_evidence(db, owner, now, "EXP_MATERIAL", meta)
            ids.append(ref)
            title = ("市场广度 强档 " if role in ("observations", "daily") else "信号 ") + meta[
                "source"
            ]
            db.execute(
                "INSERT INTO research_material VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    ref,
                    owner,
                    role,
                    old[1] + 1 if old else 1,
                    role,
                    title,
                    title.lower(),
                    None,
                    now,
                    meta["digest"],
                ),
            )
        return freeze(db, owner, now, ids)


def search(
    home: Path,
    owner: str,
    q: str = "",
    kind: str = "",
    symbol: str = "",
    start: str = "",
    end: str = "",
    cursor: int = 0,
) -> Data:
    """按来源角色、策略、关键词、标的、历史窗口检索本地版本。"""
    hits = []
    with transaction(home) as db:
        for r in db.execute(
            """SELECT * FROM research_material WHERE owner_id=? AND instr(search_text,?)
            AND (?='' OR kind=?) ORDER BY recorded_at DESC,rowid DESC""",
            (owner, q.strip().lower(), kind, kind),
        ):
            meta = evidence_record(db, owner, r["id"])["content"]
            if symbol and symbol[-6:] not in meta.get("symbols", []):
                continue
            if start and meta.get("end", "") < start or end and meta.get("start", "9999") > end:
                continue
            hits.append(
                {**dict(r), **{k: meta[k] for k in ("rows", "start", "end") if k in meta}}
            )
        sets = [
            {"material_set_id": r[0], "recorded_at": r[1], **json.loads(r[2])}
            for r in db.execute(
                "SELECT id,created_at,content_json FROM evidence WHERE quality='EXP_SET' AND owner_id=? ORDER BY rowid DESC",
                (owner,),
            )
        ]
    return {
        "hits": hits[cursor : cursor + 40],
        "next_cursor": cursor + 40 if len(hits) > cursor + 40 else None,
        "sets": sets,
    }


def inputs(home: Path, manifest: Data) -> dict[str, bytes]:
    """T02 只访问清单内已冻结内容。"""
    return {k: read_blob(home, v["digest"]) for k, v in manifest["roles"].items()}
