"""量化实验路由。写接口仅接受登记键及声明的模板输入。"""

import asyncio
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Query, Response

from ..adapters.records import Data, transaction
from ..adapters.research_sources import read_blob, search
from ..application.dispatch import Dispatcher
from ..application.experiments import Experiments
from ..domain.plans import Key, RecordError
from ..reports.experiment import csv_bytes, tables
from ..settings import StrictModel
from ..tools.review_trade import review_trade
from ..workflows.experiment import artifact
from ..workflows.store import RunStore
from .views import result_view


def simulated_review(rows: list[Data], daily: list[Data]) -> Data | None:
    """复用 T06 分摊与核算，仅构建内存模拟事件，不写个人账本。"""
    events = []
    for row in rows:
        if row["event"] not in ("BUY", "SELL_OPEN", "SELL_CLOSE"):
            continue
        period = "15:00:00" if row["event"] == "SELL_CLOSE" else "09:30:00"
        events.append(
            dict(
                event_key=str(row["seq"]),
                event_type="FILL",
                side="BUY" if row["event"] == "BUY" else "SELL",
                occurred_at=row["session"] + "T" + period + "+08:00",
                qty=row["qty"],
                price=str(Decimal(row["price_fen"]) / 100),
                amount_fen=row["gross_fen"],
                fee_fen=row["fee_fen"],
            )
        )
    if not events:
        return None
    if len(events) == 1 and daily and daily[-1]["mark_fen"] is not None:
        events.append(
            dict(
                event_key="mark",
                event_type="OBSERVE",
                occurred_at=daily[-1]["session"] + "T15:00:00+08:00",
                price=str(Decimal(daily[-1]["mark_fen"]) / 100),
            )
        )
    return review_trade(events)


WriteKey = Annotated[Key, Header(alias="Idempotency-Key")]


class Selection(StrictModel):
    ids: list[Key]


def read_tables(store: RunStore) -> dict[str, list[Data]]:
    """明细只从已发布任务的步骤回执导出。"""
    if not store.status()["result"]:
        raise RecordError("NO_REPORT", 404)
    with transaction(store.home) as db:
        refs = dict(
            db.execute(
                """SELECT step_key,output_ref FROM step_run WHERE task_id=? AND status='DONE'
            AND step_key NOT LIKE 'inspect_%'""",
                (store.id,),
            )
        )
    return tables({k: artifact(store, v, k) for k, v in refs.items()})


def export(store: RunStore, info: Data, name: str) -> bytes:
    """导出标明来源及单位的同一视图。"""
    if name not in info["tables"]:
        raise RecordError("TABLE_NOT_FOUND", 404)
    spec = info["spec"]
    return csv_bytes(
        read_tables(store)[name],
        {
            "experiment_version": info["version_id"],
            "scope": info["scope"],
            "method": spec["method"],
            "cutoff": spec["window"]["last_session"],
            "source_digest": spec["manifest_digest"],
        },
    )


def mount_experiments(app: FastAPI, dispatcher: Dispatcher) -> None:
    home, owner = dispatcher.home, dispatcher.owner
    service = Experiments(home, owner, dispatcher.clock, dispatcher.settings)

    @app.get("/v1/research/materials")
    def materials(
        q: str = "",
        kind: str = "",
        strategy: str = "",
        symbol: str = "",
        start: str = Query("", alias="from"),
        to: str = "",
        cursor: int = Query(0, ge=0),
    ) -> Data:
        return search(home, owner, q or strategy, kind, symbol, start, to, cursor)

    @app.post("/v1/research/material-sets", status_code=201)
    def material_set(body: Selection, key: WriteKey) -> Data:
        return service.write("experiment-set", key, body.model_dump())

    @app.get("/v1/experiments")
    def history(
        q: str = "", family_id: str = "", status: str = "", cursor: int = Query(0, ge=0)
    ) -> Data:
        return service.history(q, family_id, status, cursor)

    @app.get("/v1/experiments/{ref}")
    def version(ref: Key) -> Data:
        return service.get(ref)

    @app.post("/v1/experiments", status_code=201)
    def draft(body: Data, key: WriteKey, response: Response) -> Data:
        item = service.write("experiment-draft", key, body)
        if item.get("required"):
            response.status_code = 200
        return item

    @app.post("/v1/experiments/{ref}/versions", status_code=201)
    def fork(ref: Key, body: Data, key: WriteKey) -> Data:
        return service.write("experiment-fork", key, body, ref)

    @app.post("/v1/experiments/{ref}/runs", status_code=202)
    async def run(ref: Key, body: Data, key: WriteKey, response: Response) -> Data:
        out = await asyncio.to_thread(service.write, "experiment-api", key, body, ref)
        if out.get("reused"):
            response.status_code = 200
        dispatcher.wake.set()
        return out

    def info(rid: str) -> Data:
        item = result_view(home, owner, rid)
        if item.get("kind") != "EXPERIMENT":
            raise RecordError("RESULT_NOT_FOUND", 404)
        return item

    @app.get("/v1/results/{rid}/tables/{name}")
    def download(rid: Key, name: Key) -> Response:
        result = info(rid)
        body = export(dispatcher.store(result["task_id"]), result, name)
        return Response(
            body,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
        )

    @app.get("/v1/results/{rid}/accounts.parquet")
    def accounts(rid: Key) -> Response:
        key = info(rid).get("account_file")
        if not key:
            raise RecordError("TABLE_NOT_FOUND", 404)
        return Response(
            read_blob(home, key, "artifacts/experiment"),
            media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="accounts.parquet"'},
        )

    @app.get("/v1/results/{rid}/series")
    def series(rid: Key) -> Data:
        result = info(rid)
        data = read_tables(dispatcher.store(result["task_id"]))
        return {k: data[k] for k in ("differences", "equity_A", "equity_B") if k in data}

    @app.get("/v1/results/{rid}/ledger")
    def ledger(
        rid: Key,
        arm: Literal["A", "B", "FULL"] = "A",
        session: str = "",
        signal_id: str = "",
        cursor: int = Query(0, ge=0),
    ) -> Data:
        result = info(rid)
        data = read_tables(dispatcher.store(result["task_id"]))
        if "ledger_" + arm in data:
            rows = data["ledger_" + arm]
            daily = data["equity_" + arm]
        else:
            raise RecordError("TABLE_NOT_FOUND", 404)
        events = [
            r
            for r in rows
            if (not session or r["session"] == session)
            and (not signal_id or r.get("signal_id") == signal_id)
        ]
        days = {x["session"] for x in events[cursor : cursor + 50]}
        equity = [
            r for r in daily if (r["session"] == session if session else r["session"] in days)
        ]
        signals = [
            x
            for x in data.get("decisions", [])
            if x["entry"] in days or signal_id and x["signal_id"] == signal_id
        ]
        return {
            "arm": arm,
            "source": "SIMULATED",
            "version_id": result["version_id"],
            "events": events[cursor : cursor + 50],
            "trade_review": simulated_review(events, daily)
            if signal_id and not session
            else None,
            "equity": equity,
            "signals": signals,
            "next_cursor": cursor + 50 if len(events) > cursor + 50 else None,
        }

    @app.get("/v1/results/{rid}/compare")
    def compare(rid: Key, other_result_id: Key) -> Data:
        first, second = info(rid), info(other_result_id)
        diff = {
            k: [v, second["spec"].get(k)]
            for k, v in first["spec"].items()
            if k not in ("question", "parent_task_id") and v != second["spec"].get(k)
        }
        return {
            "differences": diff,
            "comparable": set(diff) <= {"filter"}
            and not first["issues"]
            and not second["issues"],
            "results": [
                {
                    k: r.get(k)
                    for k in (
                        "version_id",
                        "template",
                        "conclusion",
                        "comparison",
                        "arms",
                        "issues",
                    )
                }
                for r in (first, second)
            ],
        }
