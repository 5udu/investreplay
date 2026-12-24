"""合成评测的金标准、失败分母、权限和时点回归。"""

import asyncio
from collections import Counter
from datetime import timedelta

import pytest

from evaluation.dataset import labels, load
from evaluation.evaluator import evaluate
from evaluation.metrics import summarize
from evaluation.report import report
from evaluation.runner import collect, execute
from research_agent.agent.runtime.context import build_context, memory_view
from research_agent.agent.skill_loader import select_skill
from research_agent.domain.plans import RecordError
from research_agent.tracing import history


def test_frozen_dataset_and_runner(tmp_path):
    cases, budget, _ = load()
    assert len(cases) == 30 and set(Counter(c.group for c in cases).values()) == {5}
    assert len(labels(cases)) == 30
    directory = tmp_path / "evaluation" / "20261224T031336264637Z"
    run = asyncio.run(collect(directory))
    assert len(run["rows"]) == 90
    assert all(r["usage"]["calls"] == 0 for r in run["rows"])
    summary = report(directory)
    assert all(s["successes"] == 30 for s in summary["summary"].values())
    assert history(tmp_path)[0]["summary"]["optimized"]["recovery_rate"] == 1
    review = directory / "review.csv"
    review.write_text("保留复审意见", "utf8")
    report(directory)
    assert review.read_text("utf8") == "保留复审意见"
    receipt = directory / "market-1-fixed.json"
    receipt.write_text("{}", "utf8")
    with pytest.raises(KeyError):
        report(directory)


def test_future_and_false_citation():
    cases, budget, _ = load()
    case = cases[-4]
    gold = labels(cases)[case.id]
    assert len(case.visible()) == 1
    future = case.records[0].model_copy(
        update={"event_time": case.as_of + timedelta(seconds=1)}
    )
    assert not case.model_copy(update={"records": [future]}).visible()
    row = asyncio.run(execute(case, budget, "fixed", False))
    assert evaluate(case, gold, row)["success"]
    row["answer"]["citations"] = ["E2"]
    assert evaluate(case, gold, row)["leaked"]
    row["answer"]["citations"] = ["invented"]
    assert not evaluate(case, gold, row)["success"]
    row["answer"] = None
    grade = evaluate(case, gold, row)
    result = summarize([{**row, "grade": grade}])
    assert result["task_success_rate"] == 0 and result["numerical_accuracy"] == 0
    assert result["recovery_rate"] is None


def test_recovery_and_dependency():
    cases, budget, _ = load()
    for index, expected in [(-1, ["consensus", "backup"]), (-10, ["lookup", "delta"])]:
        result = asyncio.run(execute(cases[index], budget, "optimized", False))
        assert [c["tool"] for c in result["calls"]] == expected
        assert result["trace"]["steps"][0]["tools"] == [expected[0]]
        assert result["trace"]["steps"][1]["tools"] == [expected[1]]


def test_context_separates_revisions():
    topic = dict(
        versions=[dict(statement="假设", falsifier="反例")],
        observations=[
            dict(version=1, stance=s) for s in ["support", "against", "inference", "unverified"]
        ],
    )
    memory = memory_view(topic, "课题")
    assert memory["knowledge"]["conflicting_versions"] == [1]
    assert "facts" not in memory
    skill = select_skill("核对交易")
    with pytest.raises(RecordError):
        build_context("问题", None, skill, {}, [], 1, None)
    assert skill.name == "trade-attribution"
    assert select_skill("回测策略").name == "indicator-research"
