"""单笔交易的只读预览、不可变登记与历史查询。操作共用研究记录的事务与回执。"""

from datetime import datetime
from decimal import Decimal
from sqlite3 import Connection
from uuid import uuid4

from ..adapters.records import Data, digest, encode, evidence_record, stamp
from ..adapters.trade_sources import resolve_source
from ..domain.market import CN
from ..domain.plans import RecordError
from ..domain.trades import Preview, Register, TradeVersion
from ..settings import TradeFiles


def require_schema(db: Connection) -> None:
    """旧库需通过 init 完成专用迁移。"""
    if not db.execute("SELECT 1 FROM schema_migrations WHERE version=6").fetchone():
        raise RecordError("INIT_REQUIRED", 503)


def save_evidence(
    db: Connection,
    owner: str,
    now: str,
    kind: str,
    content: Data,
    *,
    task_id: str | None = None,
    parents: tuple[str, ...] = (),
    eid: str | None = None,
) -> str:
    """写入本地交易证据与同归属上游引用。"""
    eid = eid or str(uuid4())
    snapshot = encode(content)
    db.execute(
        """INSERT INTO evidence
        (id,owner_id,task_id,locator_json,content_json,digest,visibility,quality,created_at)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            eid,
            owner,
            task_id,
            encode({"source": kind}),
            snapshot,
            digest(snapshot),
            "RETROSPECTIVE" if content.get("source_kind") == "REPLAY" else "LOCAL",
            kind,
            now,
        ),
    )
    for parent in parents:
        evidence_record(db, owner, parent)
        db.execute("INSERT INTO evidence_edge VALUES(?,?)", (eid, parent))
    return eid


def _reference(row: Data) -> Data:
    return {
        "trade_id": row["trade_id"],
        "trade_version_id": row["id"],
        "version": row["version"],
    }


def preview_trade(db: Connection, owner: str, request: Preview, files: TradeFiles) -> Data:
    """按行检查事件，返回内容摘要、冲突和当前版本，不写入预览表。"""
    require_schema(db)
    trade, source = resolve_source(request, files)
    data = trade.model_dump(mode="json")
    snapshot = {**data, **source}
    fingerprint = digest(encode(snapshot))
    preview_id = digest(encode([owner, request.model_dump(mode="json"), fingerprint]))
    issues, missing = [], []
    keys = set()
    for line, event in enumerate(trade.events, 1):
        if event.event_key in keys:
            issues.append({"line": line, "code": "DUPLICATE_EVENT"})
        keys.add(event.event_key)
        if event.event_type == "FILL":
            amount = Decimal(event.price) * event.qty * 100
            if amount != event.amount_fen:
                issues.append(
                    {
                        "line": line,
                        "code": "AMOUNT_MISMATCH",
                        "difference_fen": str(event.amount_fen - amount),
                    }
                )
            if event.fee_fen is None:
                missing.append({"line": line, "code": "FEE_UNKNOWN"})
        if event.available_at is None:
            missing.append({"line": line, "code": "AVAILABILITY_UNKNOWN"})
    rows = db.execute(
        """SELECT * FROM trade_version WHERE owner_id=? AND source_key=?
                     ORDER BY version DESC""",
        (owner, trade.source_key),
    ).fetchall()
    prior = rows[0] if rows else None
    duplicate = None
    if request.trade_id:
        current = db.execute(
            """SELECT * FROM trade_version WHERE owner_id=? AND trade_id=?
             ORDER BY version DESC LIMIT 1""",
            (owner, request.trade_id),
        ).fetchone()
        if not current:
            raise RecordError("TRADE_NOT_FOUND", 404)
        if current["version"] != request.expected_version:
            issues.append({"code": "VERSION_CONFLICT"})
        elif not prior or current["id"] != prior["id"]:
            issues.append({"code": "SOURCE_CONFLICT"})
    if prior:
        if (prior["source_kind"], prior["symbol"], prior["proof_kind"]) != (
            trade.source_kind,
            trade.symbol,
            source["proof_kind"],
        ):
            issues.append({"code": "SOURCE_CONFLICT"})
        elif not request.trade_id:
            match = next((r for r in rows if r["input_digest"] == fingerprint), None)
            if match:
                duplicate = _reference(match)
            else:
                issues.append({"code": "SOURCE_CONFLICT"})
        elif prior["input_digest"] == fingerprint:
            issues.append({"code": "NO_CHANGE"})
    return {
        "preview_id": preview_id,
        "input_digest": fingerprint,
        "record": snapshot,
        "beijing": {
            "intent_at": trade.intent_at.astimezone(CN).isoformat()
            if trade.intent_at
            else None,
            "saved_at": datetime.fromisoformat(source["saved_at"]).astimezone(CN).isoformat()
            if source["saved_at"]
            else None,
        },
        "previous": _reference(prior) if prior else None,
        "duplicate": duplicate,
        "errors": issues,
        "missing": missing,
        "units": {"price": "元", "amount": "分", "qty": "股", "time": "UTC"},
        "status": "BLOCKED" if issues else "DUPLICATE" if duplicate else "READY",
    }


def register_trade(
    db: Connection, owner: str, now: str, cmd: Register, files: TradeFiles
) -> Data:
    """在写锁内重新取源，整笔写入或回滚，修订只追加版本。"""
    preview = preview_trade(db, owner, cmd.preview, files)
    if cmd.preview_id != preview["preview_id"] or cmd.input_digest != preview["input_digest"]:
        raise RecordError("PREVIEW_CHANGED")
    if preview["errors"]:
        raise RecordError(preview["errors"][0]["code"])
    if preview["duplicate"]:
        return preview["duplicate"]
    prior = preview["previous"]
    parent = prior["trade_version_id"] if prior else None
    tid = prior["trade_id"] if prior else str(uuid4())
    vid = str(uuid4())
    version = prior["version"] + 1 if prior else 1
    data = preview["record"]
    parents = ()
    if parent:
        parents = (
            db.execute(
                "SELECT evidence_id FROM trade_version WHERE id=? AND owner_id=?",
                (parent, owner),
            ).fetchone()[0],
        )
    eid = save_evidence(db, owner, now, "TRADE_VERSION", data, parents=parents)
    db.execute(
        """INSERT INTO trade_version(id,trade_id,owner_id,version,parent_id,source_kind,
        proof_kind,source_key,symbol,intent_at,recorded_at,saved_at,evidence_id,input_digest,change_reason)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            vid,
            tid,
            owner,
            version,
            parent,
            data["source_kind"],
            data["proof_kind"],
            data["source_key"],
            data["symbol"],
            stamp_from_json(data["intent_at"]),
            now,
            data["saved_at"],
            eid,
            cmd.input_digest,
            cmd.preview.change_reason,
        ),
    )
    for event in data["events"]:
        db.execute(
            """INSERT INTO execution_event(trade_version_id,event_key,order_key,event_type,
          side,occurred_at,available_at,qty,price,amount_fen,fee_fen,evidence_id)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                vid,
                event["event_key"],
                event["order_key"],
                event["event_type"],
                event["side"],
                stamp_from_json(event["occurred_at"]),
                stamp_from_json(event["available_at"]),
                event["qty"],
                event["price"],
                event["amount_fen"],
                event["fee_fen"],
                eid,
            ),
        )
    return {"trade_id": tid, "trade_version_id": vid, "version": version}


def stamp_from_json(value: str | None) -> str | None:
    """统一数据库时间精度。"""
    return stamp(datetime.fromisoformat(value)) if value else None


def linked_trades(db: Connection, owner: str, plan_version_id: str) -> Data:
    """按可见计划版本反查已绑定的交易版本，不展示其他用户的任务。"""
    require_schema(db)
    if not db.execute(
        "SELECT 1 FROM plan_version WHERE owner_id=? AND id=?", (owner, plan_version_id)
    ).fetchone():
        raise RecordError("PLAN_NOT_FOUND", 404)
    rows = db.execute(
        """SELECT v.trade_id,v.version,v.id trade_version_id,b.task_id
        FROM trade_binding b JOIN trade_version v ON b.trade_version_id=v.id
        JOIN task t ON t.id=b.task_id JOIN conversation c ON t.conversation_id=c.id
        WHERE b.plan_version_id=? AND v.owner_id=? AND c.owner_id=? ORDER BY b.rowid""",
        (plan_version_id, owner, owner),
    )
    return {"plan_version_id": plan_version_id, "trades": [dict(r) for r in rows]}


def show_trade(db: Connection, owner: str, trade_id: str) -> Data:
    """只读指定交易的全部版本及任务引用，逐版校验证据指纹。"""
    require_schema(db)
    items = []
    for row in db.execute(
        "SELECT * FROM trade_version WHERE owner_id=? AND trade_id=? ORDER BY version",
        (owner, trade_id),
    ):
        evidence = evidence_record(db, owner, row["evidence_id"])
        if evidence["digest"] != row["input_digest"] or evidence["quality"] != "TRADE_VERSION":
            raise RecordError("EVIDENCE_CHANGED")
        raw = dict(row)
        raw.pop("owner_id")
        raw.update(events=evidence["content"]["events"], note=evidence["content"]["note"])
        item = TradeVersion.model_validate_json(encode(raw)).model_dump(mode="json")
        item["tasks"] = [
            dict(t)
            for t in db.execute(
                """SELECT t.id task_id,b.plan_version_id,
            b.selection_reason,r.id result_id FROM task t JOIN conversation c ON t.conversation_id=c.id
            LEFT JOIN trade_binding b ON t.id=b.task_id LEFT JOIN result r ON r.task_id=t.id
            WHERE t.trade_version_id=? AND c.owner_id=? ORDER BY t.rowid""",
                (row["id"], owner),
            )
        ]
        items.append(item)
    if not items:
        raise RecordError("TRADE_NOT_FOUND", 404)
    return {"trade_id": trade_id, "versions": items}
