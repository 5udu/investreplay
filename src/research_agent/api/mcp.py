"""可选的本机 MCP stdio 入口，仅暴露只读金融服务。"""

import json
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from ..adapters.records import Data, encode
from ..agent.research_tools import ReadResult, SearchResults
from ..agent.tool_catalog import Tool, ToolCatalog
from ..application.evidence import result_facts, search_results
from ..clock import Clock

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def serve_stdio(
    home: Path,
    owner: str,
    clock: Clock,
    incoming: Iterable[str],
    outgoing: TextIO,
) -> None:
    """使用隔离工作区的可读结果，逐行处理 MCP 请求。"""
    registry = ToolCatalog()

    def search(body: SearchResults) -> Data:
        return {
            "items": search_results(home, owner, clock.now(), kind=body.kind, query=body.query)
        }

    def read(body: ReadResult) -> Data:
        if body.evaluation_at and body.evaluation_at > clock.now():
            return {"status": "UNAVAILABLE", "code": "FUTURE_AS_OF"}
        return result_facts(
            home,
            owner,
            body.result_id,
            clock.now(),
            focus=body.focus,
            evaluation_at=body.evaluation_at,
        )

    registry.register("search_results", Tool("在本机已发布报告中查询", SearchResults, search))
    registry.register("read_result", Tool("读取报告的已核验证据", ReadResult, read))
    allowed = {"search_results", "read_result"}
    available = registry.schema(allowed)
    initialized = ready = False
    for line in incoming:
        if not line.strip():
            continue
        key: str | int | None = None
        try:
            request = json.loads(line) if len(line) <= 128000 else None
        except ValueError:
            _send(outgoing, None, error=(-32700, "Parse error"))
            continue
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            _send(outgoing, None, error=(-32600, "Invalid request"))
            continue
        method = request.get("method")
        if "id" not in request:
            if initialized and method == "notifications/initialized":
                ready = True
            continue
        key = request["id"]
        if type(key) not in (str, int):
            _send(outgoing, None, error=(-32600, "Invalid request id"))
            continue
        params = request.get("params", {})
        if not isinstance(params, dict):
            _send(outgoing, key, error=(-32602, "Invalid params"))
        elif method == "initialize" and not initialized:
            proposed = params.get("protocolVersion")
            if not isinstance(proposed, str):
                _send(outgoing, key, error=(-32602, "Invalid protocol version"))
                continue
            version = proposed if proposed in SUPPORTED_PROTOCOLS else "2025-11-25"
            initialized = True
            _send(
                outgoing,
                key,
                result={
                    "protocolVersion": version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "investreplay-readonly", "version": "0.3.0"},
                },
            )
        elif method == "ping":
            _send(outgoing, key, result={})
        elif not ready:
            _send(outgoing, key, error=(-32002, "Server not initialized"))
        elif method == "tools/list":
            _send(
                outgoing,
                key,
                result={
                    "tools": [
                        {
                            "name": name,
                            "description": spec["description"],
                            "inputSchema": spec["parameters"],
                            "annotations": {"readOnlyHint": True, "openWorldHint": False},
                        }
                        for name, spec in available.items()
                    ]
                },
            )
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in allowed or not isinstance(args, dict):
                _send(outgoing, key, error=(-32602, "Invalid tool or arguments"))
                continue
            output = registry.execute(name, args, allowed)
            _send(
                outgoing,
                key,
                result={
                    "isError": output["status"] != "OK",
                    "content": [{"type": "text", "text": encode(output)}],
                },
            )
        else:
            _send(outgoing, key, error=(-32601, "Method not found"))


def _send(
    stream: TextIO,
    key: str | int | None,
    *,
    result: Data | None = None,
    error: tuple[int, str] | None = None,
) -> None:
    value: Data = {"jsonrpc": "2.0", "id": key}
    if error:
        value["error"] = {"code": error[0], "message": error[1]}
    else:
        value["result"] = result
    stream.write(encode(value) + "\n")
    stream.flush()
