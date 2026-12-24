"""生成可追溯的评测概览与人工复审清单。"""

import csv
import json
from pathlib import Path

from research_agent.adapters.records import Data, digest, encode

from .dataset import ROOT, labels, load
from .evaluator import evaluate
from .metrics import summarize


def report(directory: Path) -> Data:
    """按冻结题集逐条检查回执，缺题时禁止发布汇总。"""
    cases, budget, key = load()
    meta = json.loads((directory / "run.json").read_text("utf8"))
    if key != meta["dataset"] or budget.model_dump() != meta["budget"]:
        raise ValueError("输入或预算变化")
    if "labels_digest" in meta and meta["labels_digest"] != digest(
        (ROOT / "labels/v1.json").read_text("utf8")
    ):
        raise ValueError("评分标准已变化")
    gold = labels(cases)
    summary = {}
    review = []
    for arm in meta["arms"]:
        rows = []
        for case in cases:
            row = json.loads((directory / f"{case.id}-{arm}.json").read_text("utf8"))
            if (row["arm"], row["id"], row["group"]) != (arm, case.id, case.group):
                raise ValueError("回执与任务不匹配")
            grade = evaluate(case, gold[case.id], row)
            rows.append({**row, "grade": grade})
            review.append(
                [
                    case.id,
                    arm,
                    case.question,
                    encode(row["answer"]),
                    encode(gold[case.id].model_dump()),
                    encode(grade["checks"]),
                    "",
                    "",
                ]
            )
        summary[arm] = dict(
            **summarize(rows),
            groups={
                g: summarize([r for r in rows if r["group"] == g])
                for g in sorted({c.group for c in cases})
            },
        )
    review_path = directory / "review.csv"
    if not review_path.exists():
        with review_path.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(
                ["编号", "组别", "问题", "回答", "金标准", "分项结果", "人工判断", "复审理由"]
            )
            writer.writerows(review)
    result = dict(**meta, summary=summary, run=directory.name)
    temp = directory / "summary.tmp"
    temp.write_text(json.dumps(result, indent=2, ensure_ascii=False), "utf8")
    temp.replace(directory / "summary.json")
    return result
