"""可选子图只做选择与分派。绑定的工具没有可由模型填写的业务参数。"""

from collections.abc import Awaitable, Callable
from typing import Any

from .model import Unavailable


async def run_loop(
    tools: tuple[str, ...], select: Callable[[], Awaitable[str]], act: Callable[[str], str]
) -> None:
    """将受限 JSON 单动作转换为一次工具调用，子图仅传引用。"""
    try:
        from langchain.agents import create_agent
        from langchain_core.language_models import BaseChatModel
        from langchain_core.messages import AIMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
    except ImportError as exc:
        raise Unavailable("HARNESS_MISSING") from exc

    class Bridge(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "trade-selector"

        def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
            return self

        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("仅支持异步")

        async def _agenerate(self, messages: list, **kwargs: Any) -> ChatResult:
            name = await select()
            calls = (
                []
                if name == "finish"
                else [{"name": name, "args": {}, "id": f"t{len(messages)}"}]
            )
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="", tool_calls=calls))]
            )

    def register(name: str):
        def execute() -> str:
            """按冻结的任务范围只读核实一项事实。"""
            return act(name)

        execute.__name__ = name
        return execute

    graph = create_agent(Bridge(), tools=[register(n) for n in tools], checkpointer=None)
    await graph.ainvoke({"messages": [("user", "review")]}, {"recursion_limit": 18})
