"""主 Agent 结构化协议、无网络模拟器及 DeepSeek 适配器。"""

import asyncio
import os
from pathlib import Path
from time import monotonic
from typing import Literal

import httpx
from pydantic import Field, ValidationError

from ..adapters.records import Data, digest, encode, record_event, stamp, transaction
from ..settings import StrictModel, resource_root
from ..storage import local_path
from ..workflows.store import RunStore
from .method import Method

MAX_OUTPUT = 256
MODEL = "deepseek-flash"


class Unavailable(Exception):
    """模型分支可降级的安全错误码。"""


class Intent(StrictModel):
    """模型仅提出分析重点，不授予任何权限。"""

    focus: Literal["conditions", "groups", "coverage", "clarify"]


class Empty(StrictModel):
    """工具不接受路径、账号、截止点或自选标的。"""


class Action(StrictModel):
    """模型可选择退出或只读补查。"""

    name: Literal["coverage", "membership", "finish"]
    arguments: Empty


class Summary(StrictModel):
    """只允许引用可复核的解释项，禁止自由填入数字。"""

    metric_ref: str = Field(pattern=r"^[a-z_.]{1,48}$")
    counter_ref: str = Field(pattern=r"^[a-z_.]{1,48}$")


def _credential() -> str:
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        root = resource_root()
        try:
            path = local_path(root, Path(".env"))
            if (root / "pyproject.toml").is_file() and path.is_file():
                for line in path.read_text(encoding="utf-8-sig").splitlines():
                    name, _, value = line.partition("=")
                    if name.strip() == "DEEPSEEK_API_KEY":
                        key = value.strip().strip("'").strip('"')
        except (OSError, ValueError):
            raise Unavailable("INVALID_CREDENTIAL_FILE") from None
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise Unavailable("NO_CREDENTIAL")
    return key


async def _deepseek(messages: list[Data], key: str, timeout: float) -> tuple[str, int]:
    # 不采信代理环境、重定向和服务端工具。研究会话只在用户明确授权时发送问题及工具观察。
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, follow_redirects=False
    ) as client:
        response = await client.post(
            "https://api.deepseek.com/chat/completions",
            headers={"Authorization": "Bearer " + key},
            json={
                "model": MODEL,
                "messages": messages,
                "response_format": {"type": "json_object"},
                "thinking": {"type": "disabled"},
                "max_tokens": MAX_OUTPUT,
                "temperature": 0,
            },
        )
        response.raise_for_status()
        data = response.json()
        tokens = data["usage"]["total_tokens"]
        if type(tokens) is not int or not 0 < tokens < 10_000_000:
            raise ValueError("无效用量")
        choice = data["choices"][0]
        answer = choice["message"]["content"] if choice["finish_reason"] == "stop" else ""
        return answer if isinstance(answer, str) else "", tokens


class Model:
    """一次任务内共享预算。外部调用不持有数据库锁，未知结果不自动重试。"""

    def __init__(self, store: RunStore, method: Method) -> None:
        self.store = store
        self.method = method

    async def parse_intent(self, keywords: list[str]) -> Intent:
        """从本地抽取的关键词确定核对重点。"""
        focus = "groups" if "对照" in keywords else "conditions"
        return await self._call(
            "intent",
            Intent,
            "仅返回 focus 字段。按关键词选核对重点，比较两组用 groups，"
            "检查缺报用 coverage，核对触发或失效用 conditions，不明确选 clarify。",
            {"keywords": keywords},
            {"focus": focus},
        )

    async def propose_action(self, context: Data, index: int) -> Action:
        """提议一次补查或退出。控制器重新核对可用集合。"""
        tools = context["allowed"]
        name = (
            "membership" if "membership" in tools and context["focus"] == "groups" else tools[0]
        )
        return await self._call(
            f"action_{index}",
            Action,
            '从 allowed 选择一项最能核实反证的补查，不需要则 finish。示例 {"name":"coverage","arguments":{}}',
            context,
            {"name": name, "arguments": {}},
        )

    async def summarize(self, context: Data) -> Summary:
        """只选择实例提供的事实和反证引用。"""
        return await self._call(
            "summary",
            Summary,
            # 重建模式的判定只属于限制项，固定示例可能越过本题事实范围。
            "只返回两个字符串字段。按核对重点各原样选一个键，禁止添加前缀、填数值或互换。"
            f"metric_ref 仅可选 {encode(sorted(context['facts']))}。"
            f"counter_ref 仅可选 {encode(sorted(context['counters']))}。"
            "优先指出实际缺报或组间差异。",
            context,
            {
                "metric_ref": next(iter(context["facts"])),
                "counter_ref": next(iter(context["counters"])),
            },
        )

    async def _call[T: StrictModel](
        self, stage: str, schema: type[T], instruction: str, context: Data, mock: Data
    ) -> T:
        store = self.store
        agent = store.settings.agent
        limits = store.settings.limits
        messages = [
            {
                "role": "system",
                "content": self.method.instructions + "\n只输出一个 json 对象。" + instruction,
            },
            {"role": "user", "content": encode(context)},
        ]
        payload = encode(messages)
        fingerprint = digest(payload)
        # 按 UTF-8 字节数加消息封装余量和最大输出预留，收到用量后才释放余额。
        reserve = len(payload.encode()) + 128 + MAX_OUTPUT
        # 交易图的总结只传固定长度的引用目录。预留不记入实际支出。
        hold = getattr(self, "summary_hold", 0) if stage != "summary" else 0
        rate = agent.fen_per_million_tokens if agent.provider == "deepseek" else 0

        def cost(tokens: int) -> int:
            return (tokens * rate + 999999) // 1000000

        key = ""
        with transaction(store.home, write=True) as db:
            run = store.guard(db)
            cached = db.execute(
                "SELECT * FROM model_call WHERE task_id=? AND stage=?", (store.id, stage)
            ).fetchone()
            if cached:
                if cached["input_digest"] != fingerprint:
                    raise Unavailable("MODEL_INPUT_CHANGED")
                if cached["status"] != "DONE":
                    raise Unavailable(
                        "INVALID_MODEL_OUTPUT"
                        if cached["status"] == "INVALID"
                        else "MODEL_UNKNOWN"
                    )
                if cached["tokens"] > reserve or store.clock.now() >= store.deadline:
                    raise Unavailable("MODEL_BUDGET")
                return schema.model_validate_json(cached["answer_json"])
            calls, tokens, fen = db.execute(
                "SELECT count(*),coalesce(sum(tokens),0),coalesce(sum(cost_fen),0) FROM model_call WHERE task_id=?",
                (store.id,),
            ).fetchone()
            now = store.clock.now()
            timeout = min(agent.timeout_seconds, (store.deadline - now).total_seconds())
            if (
                calls + bool(hold) >= limits.max_model_calls
                or tokens + reserve + hold > limits.max_tokens
                or fen + cost(reserve) + cost(hold) > limits.max_cost_fen
                or timeout <= 0
                or run["steps_used"] + (3 if hold else 0) >= store.max_steps
            ):
                raise Unavailable("MODEL_BUDGET")
            if agent.provider == "deepseek":
                key = _credential()
            elif agent.provider != "mock":
                raise Unavailable("MODEL_OFF")
            db.execute(
                """INSERT INTO model_call(task_id,stage,input_digest,status,tokens,cost_fen,created_at)
                VALUES(?,?,?,'RESERVED',?,?,?)""",
                (store.id, stage, fingerprint, reserve, cost(reserve), stamp(now)),
            )
            db.execute(
                "UPDATE workflow_run SET steps_used=steps_used+1 WHERE task_id=?", (store.id,)
            )
            record_event(db, store.id, "RUNNING", "model_" + stage, stamp(now))
        start = monotonic()
        answer = None
        used = reserve
        status = "UNKNOWN"
        try:
            if agent.provider == "mock":
                raw, used = encode(mock), 0
            else:
                raw, used = await asyncio.wait_for(_deepseek(messages, key, timeout), timeout)
            status = "INVALID"
            answer = schema.model_validate_json(raw)
            status = "DONE"
        except ValidationError:
            status = "INVALID"
        except (
            TimeoutError,
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            IndexError,
        ):
            status = "UNKNOWN"
        # 取消不撤销可能已发生的计费，迟到回复不能越过后续租约检查。
        with transaction(store.home, write=True) as db:
            db.execute(
                """UPDATE model_call SET status=?,tokens=?,cost_fen=?,duration_ms=?,answer_json=?
                WHERE task_id=? AND stage=? AND status='RESERVED'""",
                (
                    status,
                    used,
                    cost(used),
                    round((monotonic() - start) * 1000),
                    answer.model_dump_json() if answer else None,
                    store.id,
                    stage,
                ),
            )
        if not answer:
            raise Unavailable(
                "MODEL_UNKNOWN" if status == "UNKNOWN" else "INVALID_MODEL_OUTPUT"
            )
        if used > reserve or store.clock.now() >= store.deadline:
            raise Unavailable("MODEL_BUDGET")
        return answer
