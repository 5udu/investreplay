"""加载隔离的合成输入，核对清单及标签。"""

import json
import tomllib
from pathlib import Path

from research_agent.adapters.records import digest, encode

from .contracts import Budget, Case, Label

ROOT = Path(__file__).resolve().parent


def load() -> tuple[list[Case], Budget, str]:
    """返回版本化输入及运行配置，不读取评分标签。"""
    base = ROOT / "datasets/v1"
    manifest = json.loads((base / "manifest.json").read_text("utf8"))
    records = json.loads((ROOT / "fixtures/v1.json").read_text("utf8"))
    cases = []
    for group in manifest["groups"]:
        for row in json.loads((base / f"{group}.json").read_text("utf8")):
            case = Case.model_validate_json(encode({**row, "records": records[row["id"]]}))
            if (
                case.group != group
                or case.state["owner"] != "synthetic"
                or len({r.id for r in case.records}) != len(case.records)
            ):
                raise ValueError("输入来源或编号异常")
            cases.append(case)
    if (
        len(cases) != manifest["count"]
        or len(cases) != len(records)
        or {c.id for c in cases} != set(records)
    ):
        raise ValueError("数据集清单不一致")
    budget = Budget.model_validate(
        tomllib.loads((ROOT.parent / "config/benchmark.toml").read_text("utf8"))
    )
    return cases, budget, digest(encode([c.model_dump(mode="json") for c in cases]))


def labels(cases: list[Case]) -> dict[str, Label]:
    """校验独立标签与可见证据的对应关系。"""
    data = json.loads((ROOT / "labels/v1.json").read_text("utf8"))
    if set(data) != {c.id for c in cases}:
        raise ValueError("标签不完整")
    result = {}
    for case in cases:
        label = Label.model_validate(data[case.id])
        if (
            not set(label.required) <= set(case.allowed)
            or not set(label.citations) <= {r.id for r in case.visible()}
            or set(label.rubric) != {"result", "citations", "time", "operations", "constraints"}
        ):
            raise ValueError(case.id)
        result[case.id] = label
    return result
