"""在同一解释器里实际执行 Web、检查点和金融计算依赖。"""

import asyncio
from pathlib import Path
from typing import TypedDict

import duckdb
import httpx
import numpy as np
import pandas as pd
from fastapi import FastAPI
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph


class Probe(TypedDict):
    count: int


def test_local_stack(tmp_path: Path) -> None:
    """在内存 ASGI 请求中执行离线工作流，再关闭并重新打开检查点。"""
    config = {"configurable": {"thread_id": "offline-d01"}}
    db_path = str(tmp_path / "checkpoint.sqlite")

    def calculate(state: Probe) -> Probe:
        rows = pd.DataFrame({"n": np.array([state["count"], 2])})
        with duckdb.connect(":memory:") as db:
            db.register("probe_rows", rows)
            return {"count": int(db.execute("SELECT sum(n) FROM probe_rows").fetchone()[0])}

    async def run() -> None:
        builder = StateGraph(Probe)
        builder.add_node("calculate", calculate)
        builder.add_edge(START, "calculate")
        builder.add_edge("calculate", END)
        app = FastAPI()
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            graph = builder.compile(checkpointer=saver)

            @app.get("/probe")
            async def probe() -> dict[str, int]:
                return dict(await graph.ainvoke({"count": 3}, config))

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client:
                response = await client.get("/probe")
                assert response.status_code == 200
                assert response.json() == {"count": 5}
        async with AsyncSqliteSaver.from_conn_string(db_path) as saver:
            state = await builder.compile(checkpointer=saver).aget_state(config)
            assert state.values == {"count": 5}

    asyncio.run(run())
