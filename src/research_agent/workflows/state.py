"""运行契约。图中仅保存小型引用，不保存原文和账户信息。"""

from dataclasses import dataclass
from datetime import date
from typing import TypedDict

from pydantic import Field

from ..domain.experiments import GRAPH, ExperimentRunSpec
from ..domain.market import Dataset
from ..domain.plans import RecordError, Text
from ..domain.trades import TradeReviewSpec
from ..settings import StrictModel

VERSION = "offline-review-v1"
TERMINAL = frozenset({"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"})


class ReviewSpec(StrictModel):
    """首轮由本地用户指定，恢复时必须与冻结版本一致。"""

    dataset: Dataset
    trade_date: date
    original_ref: Text
    comparison_ref: Text | None = None
    decision_date: date | None = None
    max_steps: int | None = Field(default=None, gt=0)
    timeout_seconds: int | None = Field(default=None, gt=0)
    next_draft: bool = False


class PendingSelection(StrictModel):
    """当不同候选的组名不一致时，冻结各自的唯一分组，等待用户选择版本。"""

    dataset: Dataset
    trade_date: date
    comparison_ref: Text | None
    groups_by_version: dict[Text, Text]

    def select(self, version: str) -> ReviewSpec:
        """只把用户选择的版本对应的组名传给图。"""
        return ReviewSpec(
            dataset=self.dataset,
            trade_date=self.trade_date,
            comparison_ref=self.comparison_ref,
            original_ref=self.groups_by_version[version],
        )


@dataclass(frozen=True)
class WorkflowKind:
    """登记、恢复、终止与结果路由共用的任务契约。未接通的运行器不派发。"""

    version: str
    spec: type[ReviewSpec] | type[TradeReviewSpec] | type[ExperimentRunSpec]
    runner: str | None
    result_view: str | None


WORKFLOWS = {
    "EXPERIMENT": WorkflowKind(GRAPH, ExperimentRunSpec, "experiment", "experiment"),
    "PLAN_REVIEW": WorkflowKind(VERSION, ReviewSpec, "plan", "plan"),
    "TRADE_REVIEW": WorkflowKind("trade-review-v2", TradeReviewSpec, "trade", "trade"),
}


def workflow_for(task: dict, *, runnable: bool = False) -> WorkflowKind:
    """仅旧版预案允许缺省图编号，任何未知或冲突的版本均禁止执行。"""
    route = WORKFLOWS.get(task["kind"])
    version = task.get("registered_graph") or (
        VERSION if task["kind"] == "PLAN_REVIEW" else None
    )
    if task["kind"] == "TRADE_REVIEW" and version == "trade-review-v1":
        route = WorkflowKind(version, TradeReviewSpec, "trade", "trade")
    if not route or version != route.version or task.get("graph_version", version) != version:
        raise RecordError("VERSION_CONFLICT")
    if runnable and not route.runner:
        raise RecordError("WORKFLOW_NOT_READY", 409)
    return route


class ReviewState(TypedDict, total=False):
    """持久化节点进度，业务库仍是任务与工具结果的主记录。"""

    task_id: str
    input_digest: str
    plan_version_id: str
    original: str
    decision: str
    snapshot: str
    compare: str
    review: str
    candidate: str
    verified: str
    stop: str
