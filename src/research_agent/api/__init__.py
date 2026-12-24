"""本机单用户 FastAPI 入口。所有写操作共享业务库的回执空间。"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, Field, ValidationError

from ..adapters.records import Data, encode
from ..agent.router import Ask, register
from ..application.dispatch import Dispatcher
from ..application.followups import Followups
from ..application.indicators import Indicators
from ..application.records import ResearchRecords
from ..application.research_sessions import ResearchSessions
from ..application.strategy_research import StrategyResearch
from ..clock import Clock
from ..domain.plans import Key, RecordError
from ..samples import load_sample
from ..settings import Settings, StrictModel
from ..workflows.demo import seed
from ..workflows.review import ReviewWorkflow
from . import views
from .events import stream
from .indicators import mount_indicators
from .research import mount_research
from .strategy_research import mount_strategy_research
from .topics import mount_topics
from .trades import mount_trades

WriteKey = Annotated[Key, Header(alias="Idempotency-Key")]
OWNER = "local"
WEB = Path(__file__).resolve().parent.parent / "web"


class Budget(StrictModel):
    """请求只能收紧本地配置。"""

    max_steps: int | None = Field(None, gt=0)
    timeout_seconds: int | None = Field(None, gt=0)
    max_tokens: int | None = Field(None, ge=0)
    max_cost_fen: int | None = Field(None, ge=0)
    max_model_calls: int | None = Field(None, ge=0)
    max_supplements: int | None = Field(None, ge=0)


class Cancel(StrictModel):
    """基于最近读取的修订号请求取消。"""

    expected_revision: int = Field(gt=0)


class Resume(Cancel):
    """等待项只允许选择冻结的候选。"""

    wait_id: Key
    answer: Key


def create_app(home: Path, settings: Settings, clock: Clock) -> FastAPI:
    """装配已初始化的本机工作台，首页合成样例在独立临时库内重放。"""
    dispatcher = Dispatcher(home, OWNER, clock, settings)
    records = ResearchRecords(home, OWNER, clock, settings)
    research = ResearchSessions(home, OWNER, clock, settings)
    indicators = Indicators(home, OWNER, clock)
    followups = Followups(research.topics, indicators, settings.sources.sessions)
    strategies = StrategyResearch(research.topics, indicators)
    sample = load_sample(settings, "a01")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with TemporaryDirectory() as tmp:
            demo, spec = seed(Path(tmp) / "a01", settings, historical=True)
            result = await ReviewWorkflow(demo).run(spec)
            app.state.example = views.result_view(demo.home, OWNER, result["result"]["id"])
            app.state.example_home = demo.home
            worker = asyncio.create_task(dispatcher.serve())
            researcher = asyncio.create_task(research.serve())
            follower = asyncio.create_task(followups.serve())
            strategist = asyncio.create_task(strategies.serve(settings.limits.timeout_seconds))
            try:
                yield
            finally:
                worker.cancel()
                researcher.cancel()
                follower.cancel()
                strategist.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
                with suppress(asyncio.CancelledError):
                    await researcher
                with suppress(asyncio.CancelledError):
                    await follower
                with suppress(asyncio.CancelledError):
                    await strategist

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if (
            host.split(":")[0] not in {"127.0.0.1", "localhost"}
            or origin
            and origin != "http://" + host
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse({"code": "ORIGIN_FORBIDDEN"}, 403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.exception_handler(RecordError)
    async def conflict(request: Request, exc: RecordError):
        return JSONResponse({"code": exc.code}, exc.status)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc: Exception):
        return JSONResponse({"code": "INVALID_INPUT"}, 422)

    @app.exception_handler(Exception)
    async def failed(request: Request, exc: Exception):
        logging.getLogger(__name__).error("工作台操作失败 %s", type(exc).__name__)
        return JSONResponse({"code": "SERVICE_ERROR"}, 500)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.get("/v1/workspace")
    def workspace() -> Data:
        return {
            "trade_csv": bool(settings.trade.csv),
            "datasets": ["a01", *settings.sources.files],
            "provider": settings.agent.provider,
            "sessions": settings.sources.sessions,
            "now": clock.now(),
            "limits": settings.limits.model_dump(),
            "names": {r.symbol: r.name for r in sample.rows},
            "sample_date": sample.sample_date,
            "evaluation_date": sample.evaluation_date,
        }

    @app.get("/v1/example")
    def example() -> Data:
        return {**app.state.example, "download": "/v1/example/report"}

    @app.get("/v1/example/evidence/{ref}")
    def example_evidence(ref: Key) -> Data:
        return views.evidence(app.state.example_home, OWNER, ref)

    def download(content: str) -> Response:
        return Response(
            content,
            media_type="text/markdown",
            headers={"Content-Disposition": 'attachment; filename="research-report.md"'},
        )

    @app.get("/v1/example/report")
    def example_report() -> Response:
        return download(app.state.example["report"])

    def write(op: str, key: str, body: Data) -> Data:
        return records.execute(op, encode({"request_id": key, "body": body}))

    @app.post("/v1/example/import", status_code=201)
    def import_example(key: WriteKey) -> Data:
        card = views.evidence(
            app.state.example_home, OWNER, app.state.example["references"]["original"]
        )["content"]
        return write("import", key, {"plan": card, "source": "A01"})

    mount_trades(app, records, write)
    from .experiments import mount_experiments

    mount_experiments(app, dispatcher)
    mount_research(app, research)
    mount_topics(app, research.topics, followups)
    mount_indicators(app, indicators)
    mount_strategy_research(app, strategies)

    @app.get("/v1/tasks")
    def tasks() -> Data:
        return {"items": views.history(home, OWNER)}

    @app.post("/v1/tasks", status_code=202)
    async def submit(body: Data, key: WriteKey, response: Response) -> Data:
        if "request_id" in body:
            raise RecordError("INVALID_INPUT", 422)
        if body.get("kind") == "TRADE_REVIEW" or body.get("kind") == "TRADE_FOLLOW":
            op = "trade-api" if body["kind"] == "TRADE_REVIEW" else "trade-follow-api"
            if op == "trade-follow-api":
                body.pop("kind")
            receipt = await asyncio.to_thread(write, op, key, body)
            dispatcher.wake.set()
            return {
                "task_id": receipt["id"],
                "status": receipt["status"],
                "revision": receipt["revision"],
            }
        conversation = body.pop("conversation_id", None)
        budget = Budget.model_validate(body.pop("budget", {})).model_dump(exclude_none=True)
        req = Ask.model_validate_json(encode({**body, "request_id": key}))
        receipt = await asyncio.to_thread(
            register,
            home,
            OWNER,
            clock,
            settings,
            req,
            api=True,
            conversation_id=conversation,
            budget=budget,
        )
        if "id" not in receipt:
            response.status_code = 422 if receipt["status"] == "CLARIFY" else 200
            return receipt
        dispatcher.wake.set()
        return {
            "task_id": receipt["id"],
            "status": receipt["status"],
            "revision": receipt["revision"],
        }

    @app.get("/v1/tasks/{task_id}")
    def status(task_id: Key) -> Data:
        return views.task_view(dispatcher.store(task_id).status())

    @app.get("/v1/tasks/{task_id}/events")
    async def events(
        task_id: Key, last_event_id: Annotated[int | None, Header(ge=0)] = None, after: int = 0
    ) -> StreamingResponse:
        store = dispatcher.store(task_id)
        initial = await asyncio.to_thread(store.status)
        return StreamingResponse(
            stream(store, after if last_event_id is None else last_event_id, initial),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    @app.post("/v1/tasks/{task_id}/resume", status_code=202)
    async def resume(task_id: Key, body: Resume, key: WriteKey) -> Data:
        trade = dispatcher.store(task_id).status()["kind"] == "TRADE_REVIEW"
        state = await asyncio.to_thread(
            write,
            "trade-answer" if trade else "choose",
            key,
            {
                "task_id": task_id,
                "wait_id": body.wait_id,
                "expected_revision": body.expected_revision,
                **(
                    {"skip": True}
                    if trade and body.answer == "SKIP"
                    else {"plan_version_id": body.answer}
                ),
            },
        )
        dispatcher.wake.set()
        return {"task_id": task_id, "revision": state["revision"], "status": state["status"]}

    @app.post("/v1/tasks/{task_id}/cancel", status_code=202)
    def cancel(task_id: Key, body: Cancel, key: WriteKey) -> Data:
        return dispatcher.store(task_id).cancel(body.expected_revision, request_id=key)

    @app.get("/v1/plans")
    def plans() -> Data:
        return {"items": views.plan_list(home, OWNER, clock.now())}

    @app.post("/v1/plans", status_code=201)
    def create(body: Data, key: WriteKey) -> Data:
        task_id = body.pop("source_task_id", None)
        refs = body.pop("source_refs", [])
        if "conditions" in body:
            conditions = body.pop("conditions")
            if (
                not isinstance(conditions, dict)
                or set(conditions) - {"trigger", "invalidate"}
                or conditions.keys() & body.keys()
            ):
                raise RecordError("INVALID_INPUT", 422)
            body.update(conditions)
        return write(
            "create", key, {"plan": body, "source_task_id": task_id, "source_refs": refs}
        )

    @app.get("/v1/plans/{plan_id}/versions")
    def versions(plan_id: Key, as_of: AwareDatetime | None = None) -> Data:
        return views.plan_history(home, OWNER, plan_id, min(as_of or clock.now(), clock.now()))

    @app.post("/v1/plans/{plan_id}/actions")
    def action(plan_id: Key, body: Data, key: WriteKey) -> Data:
        if "plan_id" in body:
            raise RecordError("INVALID_INPUT", 422)
        return write("change", key, {**body, "plan_id": plan_id})

    @app.get("/v1/evidence/{ref}")
    def evidence(ref: Key) -> Data:
        return views.evidence(home, OWNER, ref)

    @app.get("/v1/results/{result_id}")
    def result(result_id: Key) -> Data:
        return views.result_view(home, OWNER, result_id)

    @app.get("/v1/results/{result_id}/report")
    def report(result_id: Key) -> Response:
        return download(result(result_id)["report"])

    app.mount("/assets", StaticFiles(directory=WEB))
    return app
