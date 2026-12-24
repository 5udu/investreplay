"""合成补查与独立手算核验。模型仅用内置 mock，输入和评分标签分开读。"""

import asyncio
import json
import time
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from uuid import uuid4

from research_agent.adapters.records import digest, encode, stamp
from research_agent.adapters.research_sources import register
from research_agent.agent.experiment import investigate
from research_agent.application.experiments import Experiments
from research_agent.bootstrap import initialize
from research_agent.clock import SystemClock
from research_agent.experiments.ledger import replay
from research_agent.settings import AgentSettings, load_settings
from research_agent.workflows.store import RunStore

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / ".tools" / "evaluation"
PATHS = {"fixed": 0, "rule_1": 1, "rule_2": 2, "mock_1": 1, "mock_2": 2}


def accounts(cases: list) -> list:
    """只读取输入，保留逐笔事实供手算对照。"""
    out = []
    for x in cases:
        sig = [dict(signal_id=c, entry=d, code=c, breadth_T=50) for d, c in x["signals"]]
        raw = {}
        for c, d, o, close, prev in x["prices"]:
            raw.setdefault(c, {})[d] = dict(open=o, close=close, prev=prev)
        result = replay(["d1", "d2"], sig, raw, set(raw))
        out.append(
            dict(
                events=[[e["event"], e["qty"], e["fee_fen"]] for e in result["events"]],
                daily=[[d["cash_fen"], d["qty"], d["equity_fen"]] for d in result["daily"]],
            )
        )
    return out


async def run(root: Path, views: list) -> list:
    """用真实回执表和有上限的模型协议，独立测试补查阶段。"""
    home = root / "lab"
    clock = SystemClock()
    initialize(home, clock)
    source = root / "input"
    source.mkdir(parents=True)
    for name in ("daily", "observations"):
        (source / (name + ".csv")).write_text("date,code\n2026-01-06,000001\n", "utf8")
    register(home, "local", stamp(clock.now()), source)
    settings = load_settings()
    settings = settings.model_copy(
        update={
            "limits": settings.limits.model_copy(
                update={"max_supplements": 2, "max_model_calls": 4, "max_tokens": 12000}
            ),
            "agent": AgentSettings(provider="mock"),
        }
    )
    svc = Experiments(home, "local", clock, settings)
    outputs = []
    for i, view in enumerate(views):
        for mode, cap in PATHS.items():
            use = mode.startswith("mock")
            v = svc.write("experiment-draft", str(uuid4()), {"question": "市场广度 分档"})
            req = dict(
                confirmed_digest=v["spec_digest"],
                engine="model" if use else "rule",
                share_aggregates=use,
                budget=dict(max_supplements=cap, max_model_calls=4, max_tokens=12000),
            )
            job = svc.write("experiment-cli", str(uuid4()), req, v["id"])
            store = RunStore(home, "local", clock, settings, job["id"])
            store.claim(None, runner="experiment")
            start = time.perf_counter()
            result = await investigate(store, view)
            ms = round((time.perf_counter() - start) * 1000, 2)
            outputs.append(
                dict(
                    case=i,
                    mode=mode,
                    ms=ms,
                    actions=list(result["observations"]),
                    stop=result["stop"],
                    observations=result["observations"],
                    model=result["model"],
                    usage=store.status()["usage"],
                )
            )
            store.cancel()
    return outputs


def score(outputs: list, labels: list) -> dict:
    """按应核实的动作集合评分，单列触发、漏检和误报。"""
    summary = {}
    for mode in PATHS:
        rows = [x for x in outputs if x["mode"] == mode]
        hits = miss = false = opportunities = solved = 0
        for r in rows:
            expected = set(labels[r["case"]])
            actual = set(r["actions"])
            hits += len(actual & expected)
            miss += len(expected - actual)
            false += len(actual - expected)
            opportunities += 6 - len(expected)
            solved += expected == actual
        summary[mode] = dict(
            n=len(rows),
            exact=solved,
            correct_actions=hits,
            miss=miss,
            extra=false,
            miss_rate=miss / (hits + miss),
            extra_rate=false / opportunities,
            model_triggered=sum(bool(r["usage"]["model_calls"]) for r in rows),
            accepted=sum(r["model"] == "ACCEPTED" for r in rows),
            bad_citation=sum(r["model"] == "BAD_CITATION" for r in rows),
            model_calls=sum(r["usage"]["model_calls"] for r in rows),
            cost_fen=sum(r["usage"]["cost_fen"] for r in rows),
            p50_ms=median(r["ms"] for r in rows),
            p95_ms=max(r["ms"] for r in rows),
        )
    return summary


def main() -> None:
    inputs = json.loads((HERE / "inputs.json").read_text("utf8"))
    OUT.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=OUT) as root:
        out = dict(
            accounts=accounts(inputs["accounts"]),
            investigation=asyncio.run(run(Path(root), inputs["investigation"])),
        )
    sealed = digest(encode(out))
    (OUT / "D21-observations.json").write_text(encode(out), "utf8")
    labels = json.loads((HERE / "labels.json").read_text("utf8"))
    mismatches = [
        i
        for i, (a, b) in enumerate(zip(out["accounts"], labels["accounts"], strict=True))
        if a != b
    ]
    report = {
        "scope": "SYNTHETIC_COMPONENT_EVALUATION",
        "output_digest": sealed,
        "account_cases": len(out["accounts"]),
        "account_mismatches": mismatches,
        "agent": score(out["investigation"], labels["tools"]),
        "confirmed_user_tasks": 0,
        "live_model_evaluated": False,
    }
    (OUT / "D21-evaluation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf8"
    )
    print(encode(report))
    assert not mismatches


if __name__ == "__main__":
    main()
