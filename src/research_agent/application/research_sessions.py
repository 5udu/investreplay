"""研究会话应用服务与可恢复执行器。"""

import asyncio
import json
import logging
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Annotated

from pydantic import AwareDatetime, Field, StringConstraints

from ..adapters.records import Data, digest, encode
from ..adapters.session_store import SessionStore
from ..agent.model import MODEL
from ..agent.providers.deepseek import DeepSeekProvider
from ..agent.providers.offline import OfflineProvider
from ..agent.research_tools import build_catalog
from ..agent.runtime.context import VERSION
from ..agent.runtime.loop import run_research
from ..agent.skill_loader import select_skill
from ..clock import Clock
from ..domain.plans import Key, RecordError
from ..settings import Settings, StrictModel
from .topics import Topics

log = logging.getLogger(__name__)


class NewSession(StrictModel):
    """创建一个用户可辨认的研究会话。"""

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]


class Turn(StrictModel):
    """完整问题与独立的外发授权。"""

    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)
    ]
    result_id: Key | None = None
    as_of: AwareDatetime | None = None
    share_model: bool = Field(default=False)


class ResearchSessions:
    """登记、领取和重放研究轮次，不依赖 HTTP 连接存活。"""

    def __init__(self, home: Path, owner: str, clock: Clock, settings: Settings) -> None:
        self.store = SessionStore(home, owner, clock)
        self.topics = Topics(home, owner, clock)
        self.settings = settings
        self.wake = asyncio.Event()

    def _policy(self) -> str:
        settings = self.settings
        return digest(
            encode([settings.agent.model_dump(), settings.limits.model_dump(), MODEL, VERSION])
        )

    def _contracts(self, sid: str, at: datetime, tools: frozenset[str]) -> str:
        catalog = build_catalog(
            self.store.home, self.store.owner, at, None, session_id=sid, topics=self.topics
        )
        return digest(encode(catalog.contracts(set(tools))))

    def submit(self, sid: str, request: Turn, key: str) -> Data:
        """冻结时间、关注对象、模型授权与技能版本。"""
        now = self.store.clock.now()
        if request.as_of and request.as_of > now:
            raise RecordError("FUTURE_AS_OF", 422)
        skill = select_skill(request.question)
        return self.store.submit(
            sid,
            key,
            request.question,
            request.model_dump(mode="json"),
            {
                "as_of": (request.as_of or now).isoformat(),
                "result_id": request.result_id,
                "model": "deepseek"
                if request.share_model and self.settings.agent.provider == "deepseek"
                else "offline",
                "policy": self._policy(),
                "contracts": self._contracts(sid, request.as_of or now, skill.tools),
                "skill": skill.fingerprint,
                "skill_name": skill.name,
                "skill_version": skill.version,
            },
        )

    async def run_next(self) -> bool:
        """执行一个持久轮次。没有可领取工作时返回 False。"""
        limits = self.settings.limits
        run = await asyncio.to_thread(self.store.claim, limits.timeout_seconds + 15)
        if not run:
            return False
        scope = json.loads(run["scope_json"])
        mode = scope["model"]
        try:
            skill = select_skill(run["question"])
            if (skill.name, skill.version, skill.fingerprint) != (
                scope["skill_name"],
                scope["skill_version"],
                scope["skill"],
            ) or scope["policy"] != self._policy():
                raise RecordError("RESEARCH_POLICY_CHANGED")
            catalog = build_catalog(
                self.store.home,
                self.store.owner,
                datetime.fromisoformat(scope["as_of"]),
                scope["result_id"],
                session_id=run["session_id"],
                topics=self.topics,
                question=run["question"],
            )
            if scope.get("contracts") != digest(encode(catalog.contracts(set(skill.tools)))):
                raise RecordError("RESEARCH_CONTRACT_CHANGED")
            provider = (
                DeepSeekProvider(self.store, run, self.settings)
                if mode == "deepseek"
                else OfflineProvider()
            )
            answer = await run_research(
                run["question"],
                scope["result_id"],
                skill,
                catalog,
                provider,
                budget=min(limits.max_steps, 12),
                timeout=limits.timeout_seconds,
                optimized=self.settings.agent.dynamic_discovery,
                mode=mode,
                cutoff=scope["as_of"],
                context_limit=limits.max_tokens if mode == "deepseek" else 0,
                observe=partial(self.store.observe, run),
            )
            state = (
                "COMPLETED"
                if answer["stop"] == "FINISHED" and not answer["issues"]
                else "PARTIAL"
            )
        except RecordError as exc:
            if exc.code == "RESEARCH_LEASE_LOST":
                return True
            answer = {"stop": exc.code}
            state = "FAILED"
        except TimeoutError:
            answer = {"stop": "RESEARCH_TIMEOUT"}
            state = "FAILED"
        except Exception as exc:
            log.error("研究轮次执行异常 %s %s", run["id"], type(exc).__name__)
            answer = {"stop": "RESEARCH_EXECUTION_ERROR"}
            state = "FAILED"
        try:
            await asyncio.to_thread(self.store.finish, run, state, answer)
        except RecordError as exc:
            if exc.code != "RESEARCH_LEASE_LOST":
                raise
        return True

    async def serve(self) -> None:
        """后台继续已登记的轮次，服务关闭时由租约处理恢复。"""
        while True:
            self.wake.clear()
            try:
                if await self.run_next():
                    continue
            except RecordError as exc:
                if exc.code not in {"INIT_REQUIRED", "RESEARCH_SCHEMA_REQUIRED"}:
                    raise
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except TimeoutError:
                continue
