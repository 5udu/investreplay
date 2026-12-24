"""浏览器专用固定时钟测试服务，回环随机端口，仅操作独立测试库。"""

import socket
import sys
from datetime import datetime
from pathlib import Path

import uvicorn

from research_agent.api import create_app
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.settings import load_settings


def main() -> None:
    """用同一个临时数据库模拟跨日和服务重启。"""
    home = Path(sys.argv[1])
    clock = FixedClock(datetime.fromisoformat(sys.argv[2]))
    initialize(home, clock)
    app = create_app(home, load_settings(), clock)

    async def disconnect(scope, receive, send):
        # 单独的测试订阅在传完第一条事件后关闭，交给浏览器原生 EventSource 自动重连。
        if (
            scope["type"] == "http"
            and scope.get("query_string") == b"drop=1"
            and scope["path"].endswith("/events")
        ):
            last = dict(scope["headers"]).get(b"last-event-id")
            if last:
                (home / "reconnected.txt").write_bytes(last)
            else:
                closed = False

                async def once(event):
                    nonlocal closed
                    if closed:
                        return
                    if event["type"] == "http.response.body" and event.get("body"):
                        event = {**event, "more_body": False}
                        closed = True
                    await send(event)

                return await app(scope, receive, once)
        await app(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        print(sock.getsockname()[1], flush=True)
        uvicorn.Server(uvicorn.Config(disconnect, access_log=False, log_level="warning")).run(
            sockets=[sock]
        )


if __name__ == "__main__":
    main()
