"""工作台仅公开合成评测标量，避免读取或转发原始研究材料。"""

import json
import logging
import re
from pathlib import Path

from .adapters.records import Data
from .storage import local_path

FIELDS = {
    "n",
    "successes",
    "task_success_rate",
    "numerical_accuracy",
    "citation_accuracy",
    "temporal_leakage_rate",
    "tool_precision",
    "tool_recall",
    "invalid_rate",
    "repeat_rate",
    "recovery_rate",
    "recovery_n",
    "p50_ms",
    "p95_ms",
    "tokens",
    "calls",
    "estimated_fen",
    "unsettled",
}


def history(home: Path) -> list[Data]:
    """读取最近二十个有效概览，忽略运行中的目录。"""
    base = local_path(home, Path("evaluation"))
    if not base.is_dir():
        return []
    results = []
    for folder in sorted(base.iterdir(), reverse=True):
        if not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z", folder.name):
            continue
        try:
            path = local_path(base, Path(folder.name) / "summary.json")
            if not path.is_file() or path.stat().st_size > 500000:
                continue
            data = json.loads(path.read_text("utf8"))
            if data["model"] not in ("deepseek-flash", "offline-rule") or not all(
                re.fullmatch("[0-9a-f]{64}", data[k]) for k in ("dataset", "version")
            ):
                continue
            scores = {}
            for arm in ("fixed", "native", "current", "optimized"):
                if arm in data["summary"]:
                    item = data["summary"][arm]
                    scores[arm] = {
                        k: item[k]
                        for k in FIELDS
                        if k in item and (item[k] is None or type(item[k]) in (int, float))
                    }
            results.append(
                dict(
                    run=folder.name,
                    version=data["version"],
                    dataset=data["dataset"],
                    model=data["model"],
                    summary=scores,
                )
            )
        except (OSError, TypeError, ValueError, KeyError):
            logging.getLogger(__name__).warning("评测概览无效 %s", folder.name)
        if len(results) == 20:
            break
    return results
