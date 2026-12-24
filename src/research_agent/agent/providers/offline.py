"""本地模式覆盖结果定位、条件解释和评价时点对照。"""

import re
from datetime import datetime, time

from ...adapters.records import Data
from ...domain.market import CN
from ..runtime.contracts import Action


class OfflineProvider:
    """按真实工具观察推进可复现的离线路径。"""

    async def choose(self, context: Data, step: int) -> Action:
        """选择搜索、读取、时点对照或结束。"""
        question = context["question"]
        observations = context["observations"]
        scope = context.get("result_id")
        if "read_strategy" in context["tools"]:
            match = re.search(r"策略(?:结果|实验)\s*[：:]?\s*([a-fA-F0-9]{32})\b", question)
            if match:
                if observations:
                    return Action(kind="finish")
                return Action(
                    kind="tool", tool="read_strategy", arguments={"version_id": match[1]}
                )
        indicator = re.fullmatch(
            r"(?:创建|定义|新建)指标\s*([^:：，,]{1,100})\s*[：:]\s*(.+)",
            question,
        )
        if indicator:
            if observations:
                return Action(kind="finish")
            return Action(
                kind="tool",
                tool="draft_indicator",
                arguments={"name": indicator[1].strip(), "formula": indicator[2]},
            )
        if (
            re.search("课题|原判断|以前.*判断|历史判断", question)
            and "read_topic" in context["tools"]
        ):
            if not observations:
                return Action(kind="tool", tool="read_topic")
            if observations[-1]["tool"] == "read_topic":
                return Action(kind="finish")
        if not observations and not scope:
            kind = {
                "plan-review": None,
                "trade-attribution": "TRADE_REVIEW",
                "indicator-research": "EXPERIMENT",
            }[context["skill_name"]]
            symbol = re.search(r"\b(?:SZ|SH|BJ)\d{6}\b", question, re.IGNORECASE)
            return Action(
                kind="tool",
                tool="search_results",
                arguments={"kind": kind, "query": symbol[0].upper() if symbol else ""},
            )
        reads = [o for o in observations if o["tool"] == "read_result"]
        if not reads:
            if not scope:
                rows = observations[-1]["result"].get("items", [])
                if len(rows) != 1:
                    return Action(kind="clarify")
                scope = rows[0]["id"]
            focus = "all"
            if re.search(r"只(?:看|解释|核对|查)\s*触发|不(?:看|解释)\s*失效", question):
                focus = "trigger"
            elif re.search(
                r"只(?:看|解释|核对|查)\s*失效|不(?:看|解释)\s*触发|为什么.*失效|哪条.*失效",
                question,
            ):
                focus = "invalidate"
            return Action(
                kind="tool",
                tool="read_result",
                arguments={"result_id": scope, "focus": focus},
            )
        baseline = reads[0]["result"]
        clock = re.search(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)", question)
        if (
            clock
            and len(reads) == 1
            and baseline.get("kind") == "PLAN_REVIEW"
            and baseline.get("evaluation_at")
        ):
            date = datetime.fromisoformat(baseline["evaluation_at"]).astimezone(CN).date()
            at = datetime.combine(date, time(int(clock[1]), int(clock[2])), CN)
            return Action(
                kind="tool",
                tool="read_result",
                arguments={
                    "result_id": baseline["result_id"],
                    "focus": "all",
                    "evaluation_at": at.isoformat(),
                },
            )
        return Action(kind="finish")
