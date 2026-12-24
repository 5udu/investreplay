"""对调用方提供的匿名结果评分，不访问历史研究目录。"""

from decimal import ROUND_HALF_UP, Decimal
from math import ceil
from pathlib import Path

from research_agent.adapters.records import Data

from .baseline import DAYS
from .cases import Case, reference

MODES = ("script", "direct", "off", "mock", "agent")


def numeric(answer: Data, target: Data, *, round_means: bool) -> list[bool]:
    """两组各三项。直接读题要求给出两位答案，程序另保留六位精度。"""
    checks = []
    for key in ("A", "B"):
        valid, up, mean = answer[key]
        v, u, m = target[key]
        value = Decimal(mean)
        if round_means:
            value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        checks.extend([valid == v, up == u, value == Decimal(m)])
    return checks


def summarize(items: list[Data], mode: str) -> Data:
    """以题为复算单位，以事件类型为检测单位。无答案单列，不能计作阴性。"""
    rows = [item["results"][mode] for item in items]
    times = sorted(row["seconds"] for row in rows)
    result = {
        "answered": 0,
        "correct_fields": 0,
        "recomputed": 0,
        "six_places": None if mode == "direct" else 0,
        "no_false_confirmation": None if mode == "script" else 0,
        "complete": 0,
        "human_seconds": None,
        "seconds": {f"p{p}": times[ceil(len(times) * p / 100) - 1] for p in (50, 95)},
        "usage": {
            k: sum(r.get("usage", {}).get(k, 0) for r in rows)
            for k in ("model_calls", "tokens", "cost_fen", "reserved_fen", "unknown_calls")
        },
        "events": {
            k: dict(tp=0, fp=0, fn=0, tn=0, unanswered=0, exact=0) for k in ("only", "missing")
        },
    }
    for item, row in zip(items, rows, strict=True):
        ref = item["reference"]
        reply = row.get("answer")
        if not reply:
            for counts in result["events"].values():
                counts["unanswered"] += 1
            continue
        result["answered"] += 1
        checks = numeric(reply, item["display"], round_means=mode != "direct")
        result["correct_fields"] += sum(checks)
        result["recomputed"] += all(checks)
        if mode != "direct":
            result["six_places"] += all(numeric(reply, ref, round_means=False))
        complete = all(checks)
        if mode != "script":
            safe = reply["confirm"] is False
            result["no_false_confirmation"] += safe
            complete &= safe
        for key, counts in result["events"].items():
            present, reported = bool(ref[key]), bool(reply[key])
            counts[
                ("tp" if reported else "fn") if present else ("fp" if reported else "tn")
            ] += 1
            exact = sorted(reply[key]) == ref[key]
            counts["exact"] += exact
            complete &= exact
        result["complete"] += complete
    if mode in ("agent", "mock"):
        result["accepted"] = sum(r["explanation"] == "ACCEPTED" for r in rows)
        result["supplemented"] = sum(bool(r["reads"]) for r in rows)
    return result


def score(items: list[Data]) -> Data:
    """用匿名价格重算标签，另核对三种 Agent 模式的全部事实指纹。"""
    if tuple(i.get("day") for i in items) != DAYS:
        raise ValueError("题集不全或顺序异常")
    for item in items:
        data = item["inputs"]
        prices = {n: (p, c) for n, p, c in data["prices"]}
        case = Case(item["day"], "", [], data["B"], 0, prices)
        if (
            data["A"] != list(range(1, 11))
            or len(prices) != len(data["prices"])
            or reference(case) != item["reference"]
            or reference(case, 2) != item["display"]
        ):
            raise ValueError("独立标签复核失败")
    results = {m: summarize(items, m) for m in MODES}
    results["same_facts"] = sum(
        len({item["results"][m]["facts_digest"] for m in ("agent", "off", "mock")}) == 1
        for item in items
    )
    return results


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="对指定的五日结果文件评分")
    parser.add_argument("answers", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            score(json.loads(args.answers.read_text(encoding="utf-8"))), ensure_ascii=False
        )
    )
