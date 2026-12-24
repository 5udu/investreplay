"""单笔交易 API，预览与登记共用 CLI 命令服务。"""

from collections.abc import Callable
from typing import Annotated

from fastapi import FastAPI, Header

from ..adapters.records import Data, encode, transaction
from ..application.records import ResearchRecords
from ..domain.plans import Key, RecordError

WriteKey = Annotated[Key, Header(alias="Idempotency-Key")]


def mount_trades(app: FastAPI, records: ResearchRecords, write: Callable) -> None:
    """预览句柄只在当前本地服务有效，客户端可携带原请求以支持重启重放。"""
    cache = {}

    @app.post("/v1/trades/preview")
    def preview(body: Data, key: WriteKey) -> Data:
        p = records.execute("trade-preview", encode(body))
        if len(cache) >= 64:
            cache.pop(next(iter(cache)))
        cache[p["preview_id"]] = body
        return p

    def register(key: str, body: Data, tid: str | None) -> Data:
        original = body.get("preview") or cache.get(body.get("preview_id"))
        if not original:
            raise RecordError("PREVIEW_EXPIRED")
        if original.get("trade_id") != tid:
            raise RecordError("VERSION_CONFLICT")
        for k in ("expected_version", "change_reason"):
            if k in body and body.pop(k) != original.get(k):
                raise RecordError("VERSION_CONFLICT")
        return write("trade-register", key, {**body, "preview": original})

    @app.post("/v1/trades", status_code=201)
    def create(body: Data, key: WriteKey) -> Data:
        return register(key, body, None)

    @app.post("/v1/trades/{trade_id}/versions", status_code=201)
    def revise(trade_id: Key, body: Data, key: WriteKey) -> Data:
        return register(key, body, trade_id)

    @app.post("/v1/constraints", status_code=201)
    def constraints(body: Data, key: WriteKey) -> Data:
        return write("trade-constraints", key, body)

    @app.get("/v1/trades/{trade_id}/versions")
    def versions(trade_id: Key) -> Data:
        return records.execute("trade-show", encode({"id": trade_id}))

    @app.get("/v1/trades")
    def trades(
        symbol: str = "",
        source_kind: str = "",
        day: str = "",
        status: str = "",
        plan_version_id: str = "",
    ) -> Data:
        if plan_version_id:
            return records.execute("trade-show", encode({"plan_version_id": plan_version_id}))
        with transaction(records.home) as db:
            rows = db.execute(
                """SELECT v.id trade_version_id,v.trade_id,v.symbol,v.source_kind,v.proof_kind,
             v.version,v.intent_at,v.recorded_at,v.saved_at,min(e.occurred_at) first_at,max(e.occurred_at) last_at,
             CASE WHEN sum(e.event_type='FILL')=0 THEN
                CASE WHEN sum(e.event_type='CANCEL')>0 THEN 'CANCELLED'
                     WHEN sum(e.event_type='ORDER')>0 THEN 'UNFILLED' ELSE 'MISSED' END
                WHEN sum(CASE WHEN e.event_type='FILL' AND e.side='SELL' THEN e.qty ELSE 0 END)=0 THEN 'OPEN'
                WHEN sum(CASE WHEN e.event_type='FILL' THEN iif(e.side='BUY',e.qty,-e.qty) ELSE 0 END)=0 THEN 'CLOSED'
                ELSE 'PARTIAL_EXIT' END status
             FROM trade_version v JOIN execution_event e ON e.trade_version_id=v.id
             WHERE v.owner_id=? AND NOT EXISTS(SELECT 1 FROM trade_version t WHERE t.parent_id=v.id)
             AND (?='' OR v.symbol=?) AND (?='' OR v.source_kind=?)
             GROUP BY v.id HAVING (?='' OR date(coalesce(v.intent_at,first_at),'+8 hours')=?)
             ORDER BY v.recorded_at DESC,v.rowid DESC""",
                (records.owner, symbol, symbol, source_kind, source_kind, day, day),
            )
            return {"items": [dict(r) for r in rows if not status or r["status"] == status]}
