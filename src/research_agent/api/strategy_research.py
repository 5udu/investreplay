"""版本化策略对照的工作台接口。"""

import asyncio

from fastapi import FastAPI
from pydantic import Field

from ..adapters.records import Data, encode
from ..application.strategy_research import StrategyResearch
from ..domain.plans import Key, RecordError
from ..domain.strategies import StrategyDraft
from ..settings import StrictModel
from .research import WriteKey


class Confirm(StrictModel):
    """确认并复用同一份已冻结的规格。"""

    spec_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


def mount_strategy_research(app: FastAPI, service: StrategyResearch) -> None:
    """装配草稿、确认与已完成结果。"""

    @app.get("/v1/strategy-research")
    def list_runs() -> Data:
        return {"items": service.list()}

    @app.post("/v1/strategy-research", status_code=201)
    def draft(body: Data, key: WriteKey) -> Data:
        return service.draft(StrategyDraft.model_validate_json(encode(body)), key)

    @app.post("/v1/strategy-research/{version_id}/run", status_code=202)
    async def run(version_id: Key, body: Confirm) -> Data:
        receipt = await asyncio.to_thread(service.enqueue, version_id, body.spec_digest)
        service.wake.set()
        return receipt

    @app.get("/v1/strategy-research/{version_id}/status")
    def status(version_id: Key) -> Data:
        return service.work.status(version_id)

    @app.post("/v1/strategy-research/{version_id}/cancel")
    def cancel(version_id: Key) -> Data:
        return service.work.cancel(version_id)

    @app.get("/v1/strategy-research/{version_id}/result")
    def result(version_id: Key) -> Data:
        output = service.result(version_id)
        if output is None:
            raise RecordError("RESULT_NOT_FOUND", 404)
        return output

    @app.get("/v1/strategy-research/{version_id}/compare/{other_version}")
    def compare(version_id: Key, other_version: Key) -> Data:
        return service.compare_versions(version_id, other_version)
