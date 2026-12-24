"""SSE 按业务序号补发，连接关闭只结束订阅。"""

import asyncio
from collections.abc import AsyncIterator

from ..adapters.records import Data, encode
from ..workflows.state import TERMINAL
from ..workflows.store import RunStore
from .views import task_view


def _event(kind: str, payload: Data, seq: int | None = None) -> str:
    prefix = f"id: {seq}\n" if seq is not None else ""
    return f"{prefix}event: {kind}\ndata: {encode(payload)}\n\n"


async def stream(store: RunStore, cursor: int, initial: Data) -> AsyncIterator[str]:
    """先读取一致快照，再增量读取任务事件。游标失效时让页面重新读取详情。"""
    state = initial
    idle = 0
    while True:
        events = state["events"]
        latest = events[-1]["seq"] if events else 0
        if cursor > latest or (events and cursor < events[0]["seq"] - 1):
            yield _event("reset", {"last_seq": latest})
            return
        completed = 0
        for row in events:
            completed += int(row["code"] == "DONE")
            if row["seq"] <= cursor:
                continue
            cursor = row["seq"]
            status = row["status"]
            kind = "stage"
            if status == "WAITING":
                kind = "waiting"
            elif status in TERMINAL:
                kind = "error" if status == "FAILED" else "done"
            elif row["code"] == "DONE":
                kind = "progress"
            elif row["stage"].startswith("model_"):
                kind = "usage"
            yield _event(kind, {**row, "progress": completed, "usage": state["usage"]}, cursor)
        if state["status"] in TERMINAL or state["status"] == "WAITING":
            if state["status"] == "WAITING" and not events:
                yield _event("waiting", {"status": "WAITING", "reason": state["wait_reason"]})
            yield _event("snapshot", task_view(state))
            return
        idle += 1
        if idle % 40 == 0:
            yield ": heartbeat\n\n"
        await asyncio.sleep(0.25)
        state = await asyncio.to_thread(store.status)
