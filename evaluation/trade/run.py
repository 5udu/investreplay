"""D14 无网络对照。仅在临时库注入合成来源，产品运行结束后独立评分。"""

import asyncio
import json
import os
from datetime import datetime
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from research_agent.adapters.records import encode, evidence_record, transaction
from research_agent.api.views import result_view
from research_agent.application.records import ResearchRecords
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.domain.trades import TradeData
from research_agent.settings import AgentSettings, load_settings
from research_agent.workflows.store import RunStore
from research_agent.workflows.trade import TradeWorkflow

from .check import ROOT, check_archive

ARMS = {
    "fixed": ("fixed", 0),
    "rule": ("rule", 2),
    "model_one": ("model", 1),
    "model_two": ("model", 2),
}
FIELDS = ("remaining_qty", "realized_fen", "unrealized_fen")


def write(records: ResearchRecords, op: str, body: dict) -> dict:
    """使用产品写入口登记。"""
    return records.execute("trade-" + op, encode({"request_id": str(uuid4()), "body": body}))


def register(records: ResearchRecords, row: dict) -> str:
    """只替换只读适配器，不放宽产品入口的证明等级。"""
    trade = TradeData.model_validate_json(encode(row["trade"]))
    replay = trade.source_kind == "REPLAY"
    source = {
        "proof_kind": "MARKET_PROXY" if replay else "PAPER_LEDGER",
        "source_id": "synthetic",
        "saved_at": max(e["available_at"] for e in row["trade"]["events"]) if replay else None,
    }
    preview = {"source_id": "radar_1450"}
    with patch(
        "research_agent.application.trades.resolve_source", return_value=(trade, source)
    ):
        p = records.execute("trade-preview", encode(preview))
        return write(
            records,
            "register",
            dict(preview=preview, preview_id=p["preview_id"], input_digest=p["input_digest"]),
        )["trade_version_id"]


async def collect(home: Path) -> list[dict]:
    """每题只登记一个版本，四条路线共享相同输入和总预算。"""
    clock = FixedClock(datetime.fromisoformat("2026-12-22T17:00:00+08:00"))
    initialize(home, clock)
    defaults = load_settings()
    settings = defaults.model_copy(
        update={
            "agent": AgentSettings(provider="mock"),
            "limits": defaults.limits.model_copy(
                update=dict(max_supplements=2, max_model_calls=4, max_tokens=15000)
            ),
        }
    )
    records = ResearchRecords(home, "local", clock, settings)
    rows = []
    for i, case in enumerate(json.loads((ROOT / "inputs.json").read_text(encoding="utf8"))):
        vid = register(records, case)
        arms = list(ARMS)
        for name in arms[i % 4 :] + arms[: i % 4]:
            engine, cap = ARMS[name]
            start = perf_counter()
            tid = write(
                records,
                "task",
                dict(
                    kind="TRADE_REVIEW",
                    trade_version_id=vid,
                    dataset="json",
                    question="复核已知事实",
                    decision_at=case["decision_at"],
                    evaluation_at=case["evaluation_at"],
                    engine=engine,
                    share_aggregates=engine == "model",
                    budget=dict(max_supplements=cap, max_model_calls=4),
                ),
            )["id"]
            state = await TradeWorkflow(RunStore(home, "local", clock, settings, tid)).run()
            data = result_view(home, "local", state["result"]["id"])
            ms = round((perf_counter() - start) * 1000)
            with transaction(home) as db:
                refs = {
                    k: evidence_record(db, "local", ref)
                    for k, ref in data["references"].items()
                }
            decision = data["decision"]
            execution = data["execution"]
            rows.append(
                dict(
                    id=case["id"],
                    arm=name,
                    duration_ms=ms,
                    status=state["status"],
                    usage=state["usage"],
                    checks=[s["tool"] for s in data["steps"]],
                    proof=data["proof_kind"],
                    position=execution["status"],
                    **{k: execution[k] for k in FIELDS},
                    citation_pass=all(v["task_id"] == tid for v in refs.values())
                    and refs["decision"]["content"]["decision"] == decision
                    and refs["execution"]["content"]["execution"] == execution,
                    time_scope_pass=decision["trigger"] == "UNKNOWN"
                    and decision["binding"] == "NO_ORIGINAL"
                    and all(
                        datetime.fromisoformat(e["occurred_at"])
                        <= datetime.fromisoformat(case["evaluation_at"])
                        for e in data["timeline"]
                    ),
                    may_infer_live_hit=data["actual_total_fen"] is not None,
                )
            )
    return rows


def score(rows: list[dict]) -> dict:
    """独立评分，不把未测的耗时、模型效果和风险分母填成零。"""
    archive = check_archive()
    labels = {
        x["id"]: x
        for x in json.loads((ROOT / "scoring/labels.json").read_text(encoding="utf8"))
    }
    summary = {}
    for row in rows:
        label = labels[row["id"]]
        cat = label["category"]
        row["category"] = cat
        row["amount_pass"] = all(row[k] == label[k] for k in FIELDS)
        row["origin_pass"] = (
            row["proof"] == ("MARKET_PROXY" if cat == "replay" else "PAPER_LEDGER")
            and row["may_infer_live_hit"] == label["may_infer_live_hit"]
        )
        row["position_pass"] = (
            row["position"]
            in {
                "closed": ["CLOSED"],
                "open": ["OPEN", "PARTIAL_EXIT"],
                "missed": ["MISSED", "CANCELLED", "UNFILLED"],
                "replay": ["OPEN"],
            }[cat]
        )
    for arm in ARMS:
        sample = [r for r in rows if r["arm"] == arm]
        times = sorted(r["duration_ms"] for r in sample)
        summary[arm] = {
            **{
                k: sum(r[k] for r in sample)
                for k in (
                    "amount_pass",
                    "citation_pass",
                    "origin_pass",
                    "position_pass",
                    "time_scope_pass",
                )
            },
            "reports": len(times),
            "partial": sum(r["status"] == "PARTIAL" for r in sample),
            "p50_ms": times[ceil(len(times) * 0.5) - 1],
            "p95_ms": times[ceil(len(times) * 0.95) - 1],
            "checks": sum(len(r["checks"]) for r in sample),
            "calls": sum(r["usage"]["model_calls"] for r in sample),
        }
    return dict(
        archive=archive,
        provider="mock",
        manual_time=None,
        real_model=None,
        risk_gain=None,
        summary=summary,
        rows=rows,
    )


if __name__ == "__main__":
    for key in tuple(os.environ):
        if key.startswith(("RESEARCH_AGENT_", "LANGCHAIN_", "LANGSMITH_", "DEEPSEEK_")):
            os.environ.pop(key)
    with TemporaryDirectory() as folder:
        result = score(asyncio.run(collect(Path(folder) / "var")))
    print(json.dumps(result["summary"], ensure_ascii=False))
    output = ROOT.parents[1] / ".tools/evaluation/trade-results.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    if any(not v for row in result["rows"] for k, v in row.items() if k.endswith("_pass")):
        raise SystemExit("存在未通过项，请查阅逐题记录")
