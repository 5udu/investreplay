"""在同一份合成材料上比较直接回答、规则及两种研究循环配置。"""

import math
import re
from functools import partial
from statistics import mean
from typing import Any

from research_agent.adapters.records import Data, digest, encode
from research_agent.agent.model import MAX_OUTPUT, _credential, _deepseek
from research_agent.agent.runtime.contracts import Action, ModelUnavailable
from research_agent.agent.runtime.loop import run_research
from research_agent.agent.skill_loader import Skill, select_skill
from research_agent.agent.tool_catalog import Tool, ToolCatalog
from research_agent.settings import StrictModel

from .contracts import Answer, Budget, Case

PATTERNS = {
    "return_pct": "前收",
    "mean": "均值",
    "positive": "上涨",
    "total": "合计",
    "spread": "极差",
    "at_least": "达到或超过",
    "below": "严格",
    "gap": "低于目标",
    "both": "两日均",
    "sequence": "先达到",
    "net": "已实现",
    "balance": "剩余持仓|扣费后",
    "weighted": "加权",
    "slippage": "滑点",
    "delta": "收益差",
    "drawdown": "最大回撤",
    "ratio": "保留率",
    "wins": "胜出",
    "compound": "复合收益",
    "consensus": "核对",
    "backup": "备用源",
    "lookup": "它的|它有|这份",
}
DESCRIPTIONS = {
    "lookup": "恢复上一轮研究对象，必须先调用才能使用历史报告",
    "consensus": "主来源核对，排除空值并检查冲突",
    "backup": "主来源故障后用备用源核对",
}
ARMS = ("fixed", "native", "current", "optimized")


class Empty(StrictModel):
    """参数已绑定，模型不能修改数据范围。"""


def calculate(name: str, values: list[float | None]) -> float | str:
    """在可见数据上应用固定的金融计算，不读取标签。"""
    x = [v for v in values if v is not None]
    if not x or (len(x) != len(values) and name not in {"mean", "consensus", "backup"}):
        return "INSUFFICIENT"
    if name in {"consensus", "backup"}:
        return x[0] if len(set(x)) == 1 else "CONFLICT"
    formulas = {
        "return_pct": lambda: 100 * (x[1] / x[0] - 1),
        "mean": lambda: mean(x),
        "positive": lambda: sum(v > 0 for v in x),
        "total": lambda: sum(x),
        "spread": lambda: max(x) - min(x),
        "at_least": lambda: x[0] >= x[1],
        "below": lambda: x[0] < x[1],
        "gap": lambda: x[1] - x[0],
        "both": lambda: sum(min(x[i : i + 2]) >= x[-1] for i in range(0, len(x) - 1, 2)),
        "sequence": lambda: any(
            v >= x[0] and any(w <= x[1] for w in x[i + 1 :]) for i, v in enumerate(x[2:], 2)
        ),
        "net": lambda: (x[1] - x[0]) * x[2] - x[3],
        "balance": lambda: x[0] - sum(x[1:]),
        "weighted": lambda: (
            sum(a * b for a, b in zip(x[::2], x[1::2], strict=True)) / sum(x[1::2])
        ),
        "slippage": lambda: (x[1] - x[0]) * x[2],
        "delta": lambda: x[1] - x[0],
        "drawdown": lambda: 100 * max(1 - v / max(x[: i + 1]) for i, v in enumerate(x)),
        "ratio": lambda: 100 * x[0] / x[1],
        "wins": lambda: sum(b > a for a, b in zip(x[::2], x[1::2], strict=True)),
        "compound": lambda: 100 * (math.prod(1 + v / 100 for v in x) - 1),
    }
    try:
        result = formulas[name]()
    except (IndexError, ZeroDivisionError, ValueError):
        return "INSUFFICIENT"
    if isinstance(result, bool):
        return "YES" if result else "NO"
    return round(result, 8)


class Trial:
    """每组每题隔离工具状态、用量和执行记录。"""

    def __init__(self, case: Case, budget: Budget, live: bool):
        self.case, self.budget, self.live = case, budget, live
        self.calls = []
        self.usage = dict(calls=0, tokens=0, estimated_fen=0, unsettled=0)
        self.visible = case.visible()
        self.data = dict(
            question=case.question,
            history=case.history,
            state=case.state,
            as_of=case.as_of.isoformat(),
            records=[r.model_dump(mode="json") for r in self.visible],
        )
        self.catalog = ToolCatalog()
        for name in case.allowed:
            self.catalog.register(
                name,
                Tool(
                    DESCRIPTIONS.get(name, PATTERNS[name]),
                    Empty,
                    partial(self.handle, name),
                    PATTERNS[name],
                    prerequisite="lookup" if case.history and name != "lookup" else "",
                    on_error="SOURCE_DOWN" if name == "backup" else "",
                    terminal=name != "lookup",
                ),
            )

    def handle(self, name: str, _: Empty) -> Data:
        """模拟受控数据源，故障时只允许通过备用源恢复。"""
        previous = [c["tool"] for c in self.calls if c["result"]["status"] == "OK"]
        if name == "lookup":
            return {"items": [{"id": self.case.id, "report": self.case.history[-1]}]}
        if self.case.history and "lookup" not in previous:
            return {"status": "INVALID", "code": "LOOKUP_REQUIRED"}
        if self.case.state["source"] == "outage" and name != "backup":
            return {"status": "UNAVAILABLE", "code": "SOURCE_DOWN"}
        if name == "backup" and not any(
            c["result"].get("code") == "SOURCE_DOWN" for c in self.calls
        ):
            return {"status": "INVALID", "code": "BACKUP_NOT_NEEDED"}
        value = calculate(name, [r.value for r in self.visible])
        return {
            "result_id": self.case.id,
            "evaluation_at": self.case.as_of.isoformat(),
            "facts": [dict(value=value, citations=[r.id for r in self.visible])],
        }

    def observe(self, step: int, action: Data, execute: Any) -> Data:
        """保存实际参数与观察结果，供过程评分。"""
        result = execute()
        self.calls.append(dict(step=step, **action, result=result))
        return result

    def rule(self) -> Action:
        """固定工作流只使用公开问题和已执行动作。"""
        if self.case.history and not self.calls:
            return Action(kind="tool", tool="lookup")
        if self.calls:
            last = self.calls[-1]["result"]
            if last.get("code") == "SOURCE_DOWN":
                return Action(kind="tool", tool="backup")
            if "facts" in last:
                return Action(kind="finish", select=[0])
        for name, pattern in PATTERNS.items():
            if name in self.case.allowed and re.search(pattern, self.case.question):
                return Action(kind="tool", tool=name)
        return Action(kind="clarify")

    async def request(self, prompt: str, payload: Data) -> str:
        """预留模型预算，结果未知时保留计数且不自动重试。"""
        messages = [
            dict(role="system", content=prompt),
            dict(role="user", content=encode(payload)),
        ]
        reserve = len(encode(messages).encode()) + MAX_OUTPUT + 128
        u, b = self.usage, self.budget

        def cost(n: int) -> int:
            return math.ceil(n * b.fen_per_million / 1_000_000)

        if (
            u["calls"] >= b.max_calls
            or u["tokens"] + reserve > b.max_tokens
            or cost(u["tokens"] + reserve) > b.max_cost_fen
        ):
            raise ModelUnavailable("MODEL_BUDGET")
        key = _credential()
        u["calls"] += 1
        u["unsettled"] += 1
        raw, tokens = await _deepseek(messages, key, min(25, b.timeout))
        u["tokens"] += tokens
        u["estimated_fen"] = cost(u["tokens"])
        u["unsettled"] -= 1
        if tokens > reserve:
            raise ModelUnavailable("MODEL_BUDGET")
        return raw

    async def choose(self, context: Data, step: int) -> Action:
        """与产品共用 Provider 协议，离线模式仅验证接线。"""
        if not self.live:
            return self.rule()
        raw = await self.request(
            '仅输出 JSON。选择一个工具 {"kind":"tool","tool":"工具名","arguments":{}}。有前轮历史先 lookup。主源故障后调用 backup。取得正确 facts 后返回 {"kind":"finish","select":[0]}，下标从0开始。',
            context,
        )
        return Action.model_validate_json(raw)

    async def run(self, arm: str) -> tuple[Data | None, str, Data]:
        """两种 Harness 实际执行同一生产循环，使用隔离的基准工具。"""
        if arm == "native":
            if not self.live:
                raise ValueError("原生 LLM 必须启用真实模型")
            raw = await self.request(
                '仅输出 JSON {"value":数值或YES/NO/CONFLICT/INSUFFICIENT字符串,"citations":["E1"]}。所有可见输入均需引用，包括空值。百分数按百分数数值。冲突不得猜测，缺报不得补零。',
                self.data,
            )
            return Answer.model_validate_json(raw).model_dump(), "FINISHED", {}
        if arm == "fixed":
            for step in range(self.case.max_steps):
                action = self.rule()
                if action.kind != "tool":
                    break
                name = action.tool
                result = self.observe(
                    step,
                    dict(tool=name, arguments={}),
                    lambda name=name: self.catalog.execute(name, {}, set(self.case.allowed)),
                )
                if result.get("facts"):
                    return result["facts"][0], "FINISHED", {}
            return None, "NO_RESULT", {}
        skill = select_skill(self.case.question)
        body = skill.body + "\n本次为合成案例，只使用给定工具。"
        bound = Skill(
            skill.name,
            skill.version,
            body,
            frozenset(self.case.allowed),
            digest(encode([skill.fingerprint, body, self.case.allowed])),
        )
        result = await run_research(
            self.case.question
            + "\n"
            + encode({k: v for k, v in self.data.items() if k != "question"}),
            None,
            bound,
            self.catalog,
            self,
            budget=self.case.max_steps,
            timeout=self.budget.timeout,
            mode=arm,
            optimized=arm == "optimized",
            legacy_context=arm == "current",
            cutoff=self.data["as_of"],
            observe=self.observe,
        )
        facts = result["facts"]
        return (
            ({k: facts[0][k] for k in ("value", "citations")} if len(facts) == 1 else None),
            result["stop"],
            result["trace"],
        )
