"""研究会话、轮次状态和事件入口。"""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import FastAPI, Header
from fastapi.responses import StreamingResponse

from ..adapters.records import Data, encode
from ..adapters.session_store import TERMINAL
from ..application.evidence import search_results
from ..application.research_sessions import NewSession, ResearchSessions, Turn
from ..domain.plans import Key
from ..tracing import history

WriteKey = Annotated[Key, Header(alias="Idempotency-Key")]


def mount_research(app: FastAPI, sessions: ResearchSessions) -> None:
    """在现有同源工作台内装配研究 API。"""

    @app.get("/v1/evaluation/history")
    def benchmarks() -> Data:
        return {"items": history(sessions.store.home)}

    @app.get("/v1/research-sessions")
    def list_sessions() -> Data:
        return {"items": sessions.store.list()}

    @app.post("/v1/research-sessions", status_code=201)
    def create(body: NewSession, key: WriteKey) -> Data:
        return sessions.store.create(key, body.title)

    @app.get("/v1/research-sessions/{session_id}")
    def session(session_id: Key) -> Data:
        return sessions.store.session(session_id)

    @app.post("/v1/research-sessions/{session_id}/turns", status_code=202)
    async def submit(session_id: Key, body: Data, key: WriteKey) -> Data:
        request = Turn.model_validate_json(encode(body))
        result = await asyncio.to_thread(sessions.submit, session_id, request, key)
        sessions.wake.set()
        return result

    @app.get("/v1/research-runs/{run_id}")
    def status(run_id: Key) -> Data:
        return sessions.store.status(run_id)

    @app.post("/v1/research-runs/{run_id}/cancel", status_code=202)
    def cancel(run_id: Key) -> Data:
        return sessions.store.cancel(run_id)

    @app.get("/v1/research-runs/{run_id}/events")
    async def stream(
        run_id: Key,
        last_event_id: Annotated[int | None, Header(ge=0)] = None,
    ) -> StreamingResponse:
        first = await asyncio.to_thread(sessions.store.status, run_id, last_event_id or 0)

        async def events() -> AsyncIterator[str]:
            data, after = first, last_event_id or 0
            while True:
                for event in data["events"]:
                    after = event["seq"]
                    yield f"id: {after}\nevent: progress\ndata: {encode(event)}\n\n"
                if data["state"] in TERMINAL:
                    yield f"event: finished\ndata: {encode(data)}\n\n"
                    return
                await asyncio.sleep(0.5)
                data = await asyncio.to_thread(sessions.store.status, run_id, after)

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.get("/v1/research-results")
    def results() -> Data:
        store = sessions.store
        return {"items": search_results(store.home, store.owner, store.clock.now(), limit=100)}
