"""按授权装配研究工具，执行前校验模型参数。"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from ..adapters.records import Data, encode
from ..domain.plans import RecordError
from ..settings import StrictModel


@dataclass(frozen=True)
class Tool[Request: StrictModel]:
    """工具的模型可见描述与实际请求契约。"""

    description: str
    request: type[Request]
    handler: Callable[[Request], Data]
    pattern: str = ""
    prerequisite: str = ""
    on_error: str = ""
    terminal: bool = False
    version: str = "1"


class ToolCatalog:
    """每次运行只装配当前授权下的处理器。"""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register[Request: StrictModel](self, name: str, tool: Tool[Request]) -> None:
        """注册单一命名工具，拒绝覆盖。"""
        if name in self._tools:
            raise ValueError("工具名重复")
        self._tools[name] = tool

    def discover(self, allowed: set[str], question: str, observations: list[Data]) -> set[str]:
        """每步按已成功的前置操作和实际错误重新计算可用工具。"""
        done = {o["tool"] for o in observations if o["result"].get("status") == "OK"}
        error = observations[-1]["result"].get("code") if observations else None
        ready = {
            n
            for n, t in self._tools.items()
            if n in allowed and (not t.prerequisite or t.prerequisite in done)
        }
        recovery = {
            n for n in ready if self._tools[n].on_error and self._tools[n].on_error == error
        }
        if recovery:
            return recovery
        candidates = {
            n
            for n in ready
            if not self._tools[n].on_error
            and (n not in done or self._tools[n].request.model_fields)
        }
        hits = {
            n
            for n in candidates
            if self._tools[n].pattern and re.search(self._tools[n].pattern, question, re.I)
        }
        return hits or candidates

    def terminal(self, name: str) -> bool:
        """仅显式声明的封闭计算可以在工具成功后提前结束。"""
        return name in self._tools and self._tools[name].terminal

    def contracts(self, allowed: set[str]) -> Data:
        """冻结描述、参数契约、版本和启用条件。"""
        return {
            name: [schema, t.pattern, t.prerequisite, t.on_error, t.terminal, t.version]
            for name, schema in self.schema(allowed).items()
            if (t := self._tools[name])
        }

    def schema(self, allowed: set[str]) -> Data:
        """生成当前轮次可见的请求约束。"""
        return {
            name: {
                "description": tool.description,
                "parameters": tool.request.model_json_schema(),
            }
            for name, tool in self._tools.items()
            if name in allowed
        }

    def execute(self, name: str, arguments: Data, allowed: set[str]) -> Data:
        """执行已注册的工具，保留可恢复的业务错误码。"""
        if name not in allowed or name not in self._tools:
            return {"status": "DENIED", "code": "TOOL_DENIED"}
        tool = self._tools[name]
        try:
            request = tool.request.model_validate_json(encode(arguments))
        except ValueError:
            return {"status": "INVALID", "code": "INVALID_TOOL_ARGUMENTS"}
        try:
            return {"status": "OK", **tool.handler(request)}
        except RecordError as exc:
            return {"status": "UNAVAILABLE", "code": exc.code}
