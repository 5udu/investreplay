"""每步使用已提交的工具观察重新决定后续动作。"""

import asyncio
from collections.abc import Callable
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ...adapters.records import Data, digest, encode
from ..skill_loader import Skill
from ..tool_catalog import ToolCatalog
from .context import VERSION, build_context
from .contracts import ModelUnavailable, Provider


class State(TypedDict, total=False):
    """图状态仅包含动作、观察和最终投影。"""

    observations: list[Data]
    selected: list[int]
    stop: str


def _finish(state: State, mode: str) -> Data:
    facts, alternatives, issues = [], [], []
    result_id = None
    topic = None
    indicator = None
    strategy = None
    experiment = None
    for item in state.get("observations", []):
        value = item["result"]
        if value.get("result_id"):
            result_id = value["result_id"]
            facts.extend(
                {**fact, "evaluation_at": value["evaluation_at"], "result_id": result_id}
                for fact in value["facts"]
            )
            issues.extend(value.get("issues", []))
        elif "items" in value:
            alternatives = value["items"]
        elif "topic" in value:
            topic = value["topic"]
        elif "indicator_draft" in value:
            indicator = value["indicator_draft"]
        elif "strategy_draft" in value:
            strategy = value["strategy_draft"]
        elif "strategy_result" in value:
            experiment = value["strategy_result"]
        elif "code" in value:
            issues.append(value["code"])
    stop = state.get("stop", "FINISHED")
    selected = state.get("selected", [])
    if selected:
        if min(selected) < 0 or max(selected) >= len(facts):
            stop = "INVALID_CITATION"
            facts = []
        else:
            facts = [facts[i] for i in dict.fromkeys(selected)]
    if not (facts or topic or indicator or strategy or experiment) and stop == "FINISHED":
        stop = "NO_VERIFIED_EVIDENCE"
    summary = (
        "请指定要核对的研究结果。"
        if stop == "CLARIFY"
        else "已找回关联课题。"
        if topic
        else "指标草稿已生成，可核对并保存版本。"
        if indicator
        else "策略草稿已生成，可检查口径并冻结实验。"
        if strategy
        else "已找回核验后的模拟账户对照。"
        if experiment
        else "已找到以下核验事实。"
        if facts
        else "当前没有足够的已核验证据。"
    )
    return {
        "summary": summary,
        "stop": stop,
        "mode": mode,
        "result_id": result_id,
        "facts": facts,
        "candidates": alternatives if stop == "CLARIFY" else [],
        "issues": list(dict.fromkeys(issues)),
        "topic": topic,
        "indicator_draft": indicator,
        "strategy_draft": strategy,
        "strategy_result": experiment,
    }


async def run_research(
    question: str,
    result_id: str | None,
    skill: Skill,
    tools: ToolCatalog,
    provider: Provider,
    *,
    budget: int,
    timeout: int,
    mode: str,
    optimized: bool = False,
    legacy_context: bool = False,
    context_limit: int = 0,
    cutoff: str | None = None,
    observe: Callable[[int, Data, Callable[[], Data]], Data],
) -> Data:
    """执行受限的工具循环。每个观察可以从持久回执重新读取。"""
    allowed = set(skill.tools)
    started = perf_counter()
    trace = []
    schema_cache = {}
    state: State = {"observations": []}

    async def advance(current: State) -> State:
        observations = current["observations"]
        step = len(observations)
        if step >= budget:
            return {"stop": "STEP_LIMIT"}
        try:
            visible = tools.discover(allowed, question, observations) if optimized else allowed
            missing = visible - schema_cache.keys()
            if missing:
                schema_cache.update(tools.schema(missing))
            schema = {key: schema_cache[key] for key in sorted(visible) if key in schema_cache}
            context = (
                build_context(
                    question, result_id, skill, schema, observations, context_limit, cutoff
                )
                if not legacy_context
                else dict(
                    question=question,
                    result_id=result_id,
                    skill_name=skill.name,
                    skill=skill.body,
                    tools=schema,
                    observations=observations,
                )
            )
            item = {
                "step": step,
                "context_digest": digest(encode(context)),
                "bytes": len(encode(context).encode()),
                "tools": sorted(schema),
                "snapshot": {
                    "result_id": result_id,
                    "as_of": cutoff,
                    "observations": [digest(encode(x["result"])) for x in observations],
                },
            }
            trace.append(item)
            action = await provider.choose(context, step)
            item["action"] = action.model_dump(mode="json")
        except ModelUnavailable as exc:
            return {"stop": str(exc)}
        if action.kind != "tool":
            return {
                "stop": "CLARIFY" if action.kind == "clarify" else "FINISHED",
                "selected": action.select,
            }
        name = action.tool or ""
        audit = {"tool": name, "arguments": action.arguments}
        fingerprint = digest(encode(audit))
        if any(item["fingerprint"] == fingerprint for item in observations):
            return {"stop": "REPEATED_TOOL"}
        result = await asyncio.to_thread(
            observe,
            step,
            audit,
            lambda: tools.execute(name, action.arguments, visible),
        )
        item["status"] = result.get("status")
        item["result_digest"] = digest(encode(result))
        terminal = (
            optimized
            and tools.terminal(name)
            and result.get("status") == "OK"
            and bool(result.get("facts"))
        )
        return {
            **({"stop": "FINISHED"} if terminal else {}),
            "observations": [
                *observations,
                {"tool": name, "fingerprint": fingerprint, "result": result},
            ],
        }

    graph = StateGraph(State)
    graph.add_node("advance", advance)
    graph.add_edge(START, "advance")
    graph.add_conditional_edges(
        "advance",
        lambda current: "end" if current.get("stop") else "next",
        {"next": "advance", "end": END},
    )
    async with asyncio.timeout(timeout):
        state = await graph.compile().ainvoke(state, {"recursion_limit": budget + 4})
    return {
        **_finish(state, mode),
        "trace": {
            "steps": trace,
            "duration_ms": round(1000 * (perf_counter() - started)),
            "context_version": VERSION if not legacy_context else "legacy",
            "as_of": cutoff,
            "result_id": result_id,
        },
        "skill": {"name": skill.name, "version": skill.version, "digest": skill.fingerprint},
    }
