"""将研究 Agent 的参数绑定到当前用户和时间边界。"""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field

from ..adapters.records import Data, stamp, transaction
from ..application.evidence import result_facts, search_results
from ..application.indicators import Indicators
from ..application.strategy_research import StrategyResearch
from ..application.topics import Topics
from ..domain.plans import Key, RecordError
from ..domain.strategies import StrategyDraft
from ..indicators.expression import draft
from ..settings import StrictModel
from .runtime.context import memory_view
from .tool_catalog import Tool, ToolCatalog

Kind = Literal["PLAN_REVIEW", "TRADE_REVIEW", "EXPERIMENT"]


class SearchResults(StrictModel):
    """按结果类型和查询词筛选。"""

    kind: Kind | None = None
    query: str = Field("", max_length=80)


class ReadResult(StrictModel):
    """选取一个已有结果，按需比较更早的评价时点。"""

    result_id: Key
    focus: Literal["all", "trigger", "invalidate"] = "all"
    evaluation_at: AwareDatetime | None = None


class Empty(StrictModel):
    """工具范围已由当前会话绑定。"""


class DraftIndicator(StrictModel):
    """把可读公式转成可验证并经用户确认的指标草稿。"""

    name: str = Field(min_length=1, max_length=100)
    formula: str = Field(min_length=1, max_length=1500)


class ReadStrategy(StrictModel):
    """读取已核算的策略结果及风险对照。"""

    version_id: Key


def build_catalog(
    home: Path,
    owner: str,
    cutoff: datetime,
    result_id: str | None,
    *,
    session_id: str,
    topics: Topics,
    question: str = "",
) -> ToolCatalog:
    """以固定归属和截止点构造只读工具。"""
    catalog = ToolCatalog()

    def search(request: SearchResults) -> Data:
        return {
            "items": search_results(
                home,
                owner,
                cutoff,
                kind=request.kind,
                query=result_id or request.query,
            )
        }

    def read(request: ReadResult) -> Data:
        if result_id and request.result_id != result_id:
            raise RecordError("RESULT_OUTSIDE_SCOPE", 403)
        if request.evaluation_at and request.evaluation_at > cutoff:
            raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
        return result_facts(
            home,
            owner,
            request.result_id,
            cutoff,
            focus=request.focus,
            evaluation_at=request.evaluation_at,
        )

    def topic(_: Empty) -> Data:
        found = topics.session_context(session_id, cutoff)
        if not found:
            raise RecordError("TOPIC_NOT_LINKED", 404)
        return {"topic": memory_view(found, question)}

    def indicator(request: DraftIndicator) -> Data:
        return {"indicator_draft": draft(request.name, request.formula).model_dump(mode="json")}

    def strategy_inputs(_: Empty) -> Data:
        limit = stamp(cutoff)
        with transaction(home) as db:
            materials = [
                dict(row)
                for row in db.execute(
                    """SELECT id,created_at FROM evidence WHERE owner_id=? AND quality='EXP_SET'
                    AND created_at<=? ORDER BY created_at DESC LIMIT 10""",
                    (owner, limit),
                )
            ]
            experiments = [
                dict(row)
                for row in db.execute(
                    """SELECT v.id,json_extract(v.spec_json,'$.request.name') name
                    FROM strategy_version v JOIN strategy_result r ON r.version_id=v.id
                    WHERE v.owner_id=? AND r.created_at<=? ORDER BY r.created_at DESC LIMIT 10""",
                    (owner, limit),
                )
            ]
            indicators = [
                dict(row)
                for row in db.execute(
                    """SELECT id,name,version,spec_digest,created_at FROM indicator_version
                WHERE owner_id=? AND created_at<=? ORDER BY name,version DESC LIMIT 20""",
                    (owner, limit),
                )
            ]
        return {
            "inputs": {
                "cutoff": limit,
                "material_sets": materials,
                "strategy_results": experiments,
                "indicators": indicators,
            }
        }

    def strategy(request: StrategyDraft) -> Data:
        service = StrategyResearch(topics, Indicators(home, owner, topics.clock))
        service.validate_inputs(request, cutoff)
        return {"strategy_draft": request.model_dump(mode="json")}

    def read_strategy(request: ReadStrategy) -> Data:
        with transaction(home) as db:
            row = db.execute(
                """SELECT 1 FROM strategy_version v JOIN strategy_result r ON r.version_id=v.id
                WHERE v.owner_id=? AND v.id=? AND r.created_at<=?""",
                (owner, request.version_id, stamp(cutoff)),
            ).fetchone()
        if not row:
            raise RecordError("RESULT_NOT_FOUND", 404)
        service = StrategyResearch(topics, Indicators(home, owner, topics.clock))
        result = service.result(request.version_id)
        if not result:
            raise RecordError("RESULT_NOT_FOUND", 404)
        comparison = result["comparison"]
        return {
            "strategy_result": {
                "version_id": request.version_id,
                **{k: result[k] for k in ("scope", "qualified", "unknown", "kept")},
                "A": result["A"]["stats"],
                "B": result["B"]["stats"],
                "first_divergence": comparison["first_divergence"],
                "delta_pp": comparison["delta_pp"],
                "valid_draws": comparison["valid_draws"],
                "percentile": comparison["percentile"],
                "months": comparison["months"],
            }
        }

    catalog.register(
        "search_results", Tool("查找已有预案、交易或实验报告", SearchResults, search)
    )
    catalog.register(
        "read_result", Tool("读取核验事实，也可指定更早的评价时点", ReadResult, read)
    )
    catalog.register(
        "read_topic",
        Tool(
            "读取当前会话关联的用户判断和历史观察",
            Empty,
            topic,
            "课题|原判断|历史判断|以前.*判断",
        ),
    )
    catalog.register(
        "draft_indicator",
        Tool(
            "生成组合指标草稿，不保存版本", DraftIndicator, indicator, "^(创建|定义|新建)指标"
        ),
    )
    catalog.register(
        "strategy_inputs", Tool("列出已登记的材料和指标版本", Empty, strategy_inputs)
    )
    catalog.register(
        "draft_strategy", Tool("提出过滤策略草稿，等待用户确认", StrategyDraft, strategy)
    )
    catalog.register(
        "read_strategy",
        Tool(
            "查看可复算的账户对照及反证",
            ReadStrategy,
            read_strategy,
            r"策略(实验|结果)\s*[：:]?\s*[a-fA-F0-9]{32}",
        ),
    )
    return catalog
