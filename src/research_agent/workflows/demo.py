"""两个可重复运行的离线示例，合成采纳和历史重建均与日常库隔离。"""

from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from ..adapters.records import encode
from ..application.records import ResearchRecords
from ..bootstrap import initialize
from ..clock import FixedClock
from ..samples import load_sample
from ..settings import Settings, Sources, load_settings
from .review import ReviewWorkflow
from .state import ReviewSpec
from .store import RunStore


def seed(
    home: Path, settings: Settings, *, historical: bool = False, ambiguous: bool = False
) -> tuple[RunStore, ReviewSpec]:
    """在指定的空测试目录构造已登记的结构化任务。"""
    sample = load_sample(settings, "a01")
    first = FixedClock(datetime.fromisoformat("2026-12-21T16:00:00+08:00"))
    later = FixedClock(datetime.fromisoformat("2026-12-22T17:00:00+08:00"))
    initialize(home, first)
    user = ResearchRecords(home, "local", first if not historical else later)
    symbol = "SZ990001"
    topic = "机器人" if historical else "合成观察组"

    def when(t: str) -> str:
        return f"2026-12-22T{t}:00+08:00"

    def condition(t: str, op: str, value: str) -> dict:
        return {
            "aggregation": "all",
            "conditions": [
                {
                    "subject": symbol,
                    "metric": "return_pct",
                    "operator": op,
                    "threshold": value,
                    "unit": "pct",
                    "window": when(t),
                }
            ],
        }

    card = {
        "trade_date": "2026-12-21",
        "topic": topic,
        "thesis": "按原名单核对",
        "observe_window": "次日",
        "original_text": "A01 历史材料" if historical else "合成条件，不代表真实行情",
        "members": [
            {"symbol": s, "group_key": topic, "inclusion_reason": "示例"}
            for s in (sample.original_members if historical else [symbol])
        ],
    }
    if historical:
        user.execute(
            "import", encode({"request_id": "import", "body": {"plan": card, "source": "A01"}})
        )
    else:
        card.update(
            trigger=condition("10:00", "ge", "2"), invalidate=condition("14:30", "lt", "0")
        )
        for i in range(2 if ambiguous else 1):
            draft = user.execute(
                "create", encode({"request_id": f"create-{i}", "body": {"plan": card}})
            )
            user.execute(
                "change",
                encode(
                    {
                        "request_id": f"adopt-{i}",
                        "body": {
                            "plan_id": draft["plan_id"],
                            "expected_version": 1,
                            "target_version": 1,
                            "action": "ADOPT",
                        },
                    }
                ),
            )
        path = home / "quotes.json"
        path.write_text(
            encode(
                [
                    {
                        "symbol": symbol,
                        "event_time": when(t),
                        "available_at": when(t),
                        "kind": "CLOSE" if t == "15:00" else "POINT",
                        "adjustment": "raw",
                        "prev_close": "100",
                        "price": p,
                        "open": "101",
                    }
                    for t, p in [("10:00", "103"), ("14:30", "99"), ("15:00", "99")]
                ]
            ),
            encoding="utf-8",
        )
        settings = settings.model_copy(
            update={
                "sources": Sources(
                    enabled=["a01"], files={"json": str(path)}, sessions=[date(2026, 12, 22)]
                )
            }
        )
    # 第二次实例化模拟跨会话按原计划找回，不依赖第一轮内存。
    task = ResearchRecords(home, "local", later).execute(
        "task",
        encode(
            {
                "request_id": "check",
                "body": {
                    "question": "原计划是否成立",
                    "filters": {"topic": topic},
                    "mode": "RECONSTRUCTION" if historical else "ADOPTED",
                    "decision_at": None if historical else "2026-12-21T17:00:00+08:00",
                    "evaluation_at": when("16:00"),
                },
            }
        ),
    )
    spec = ReviewSpec(
        dataset="a01" if historical else "json",
        trade_date=sample.evaluation_date,
        original_ref=topic,
        comparison_ref="a01:reason" if historical else None,
    )
    return RunStore(home, "local", later, settings, task["id"]), spec


async def demo() -> str:
    """依次演示合成预案和 A01。演示数据库及其短期引用在退出后清理。"""
    reports = ["# D04 离线演示", "临时演示编号仅用于展示证据关系，演示结束后清理。"]
    with TemporaryDirectory() as tmp:
        for historical, label in [(False, "合成预案"), (True, "A01 历史重建")]:
            store, spec = seed(
                Path(tmp) / str(historical), load_settings(), historical=historical
            )
            result = await ReviewWorkflow(store).run(spec)
            reports.extend([f"## {label} · {result['status']}", store.report()])
    return "\n\n".join(reports)
