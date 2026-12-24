"""主 Agent 仅消费已核验的匿名事实，建议与正式结论分别校验。"""

import json
import sqlite3
from decimal import Decimal

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    transaction,
)
from ..domain.market import Snapshot
from ..domain.plans import RecordError
from ..tools.verify_result import verify_result
from ..workflows.store import RunStore
from .method import VERSION, load_method
from .model import MODEL, Model, Summary, Unavailable


def _catalog(claims: list[Data], mode: str) -> tuple[Data, Data]:
    """建立可解释项及成立所需的证据，整个目录只含程序渲染的语句。"""
    values = {c["kind"]: c["values"] for c in claims}
    facts = {}
    counters = {}
    if "verdict" in values:
        verdict = values["verdict"]["verdict"]
        facts["verdict.verdict"] = {
            "INVALIDATED": "虽然满足了触发条件，随后也满足了失效条件，不能只统计首次触发。",
            "PENDING": "观察窗口尚未结束，现在判断成败会遗漏后续条件。",
            "INSUFFICIENT": "缺少可核验的事前条件或时点证据，无法判定命中。",
            "NOT_TRIGGERED": "原触发条件没有满足，后续表现不能替代触发证据。",
            "CONFIRMED": "在规定窗口内条件成立，这一判断仅适用于原预案。",
            "MIXED": "只有部分条件满足，应分项看待。",
        }[verdict]
        if mode == "RECONSTRUCTION":
            facts.pop("verdict.verdict")
            counters["verdict.verdict"] = "当前材料只支持事后重建，不能计入个人命中率。"
    for group, label in (("original", "原组"), ("comparison", "对照组")):
        if group not in values:
            continue
        stats = values[group]
        mean = stats["mean_close_pct"]
        if mean is not None:
            direction = "上涨" if Decimal(mean) > 0 else "下跌" if Decimal(mean) < 0 else "持平"
            facts[group + ".mean_close_pct"] = (
                f"{label}收盘等权平均{direction}，均值为 {mean}%。"
            )
        n, total = stats["n_valid"], stats["n_total"]
        limit = "缺报不能按零涨幅处理。" if n < total else "收盘结果不能说明盘中回流先后。"
        counters[group + ".n_valid"] = f"{label}收盘有效 {n} / {total} 只。" + limit
        if n and stats["n_up"] is not None:
            facts[group + ".n_up"] = f"{label}收涨 {stats['n_up']} 只，收盘有效 {n} 只。"
    if "difference" in values:
        a, b = (len(values["difference"][k]) for k in ("original_only", "comparison_only"))
        if a or b:
            counters["difference.original_only"] = (
                f"原组独有 {a} 只，对照组独有 {b} 只，两组均值不能互换。"
            )
    return facts, counters


def _inspect(
    db: sqlite3.Connection, store: RunStore, name: str, refs: Data
) -> tuple[str, Data]:
    """固定只读注册表。通过本任务 T02/T03 引用重算，禁止模型提供任意引用。"""
    source, kind = {"coverage": ("snapshot", "T02"), "membership": ("compare", "T03")}[name]
    ref = refs[source]
    evidence = evidence_record(db, store.owner, ref)
    if evidence["task_id"] != store.id or evidence["quality"] != kind:
        raise RecordError("CITATION_MISMATCH")
    content = evidence["content"]
    if name == "coverage":
        frame = Snapshot.model_validate_json(encode(content))
        return ref, {
            "intraday_symbols": len(
                {
                    r.symbol
                    for r in frame.rows
                    if r.kind == "POINT"
                    and r.status == "TRADED"
                    and r.price is not None
                    and r.price > 0
                }
            )
        }
    return ref, {k: len(content["result"][k]) for k in ("original_only", "comparison_only")}


def _supplement(store: RunStore, name: str, refs: Data) -> Data:
    with transaction(store.home, write=True) as db:
        run = store.guard(db)
        prior = db.execute(
            "SELECT evidence_id FROM agent_read WHERE task_id=? AND name=?", (store.id, name)
        ).fetchone()
        if not prior:
            if run["steps_used"] >= store.max_steps or store.clock.now() >= store.deadline:
                raise Unavailable("MODEL_BUDGET")
            db.execute(
                "UPDATE workflow_run SET steps_used=steps_used+1 WHERE task_id=?", (store.id,)
            )
        ref, values = _inspect(db, store, name, refs)
        if prior and prior[0] != ref:
            raise RecordError("CITATION_MISMATCH")
        if not prior:
            db.execute("INSERT INTO agent_read VALUES(?,?,?)", (store.id, name, ref))
            record_event(db, store.id, "RUNNING", name, stamp(store.clock.now()), "DONE")
        return values


async def interpret(store: RunStore, task: Data, refs: Data, claims: list[Data]) -> Data | None:
    """在解释节点执行有上限的补查。无授权、无预算或无有效建议时保留离线结果。"""
    with transaction(store.home) as db:
        if not db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone():
            return None
        binding = db.execute(
            "SELECT * FROM agent_request WHERE task_id=?", (store.id,)
        ).fetchone()
        if not binding:
            return None
        provider = binding["provider"]
        info = {
            "method": VERSION,
            "digest": binding["method_digest"],
            "provider": provider,
            "model": MODEL if provider == "deepseek" else provider,
            "reads": [],
        }
        if provider == "off":
            return {**info, "status": "MODEL_OFF"}
        method = load_method()
        settings = store.settings
        if (
            method.fingerprint != binding["method_digest"]
            or provider != settings.agent.provider
            or binding["policy_digest"]
            != digest(settings.agent.model_dump_json() + settings.limits.model_dump_json())
        ):
            return {**info, "status": "POLICY_CHANGED"}
        if not set(method.required) <= refs.keys():
            return {**info, "status": "INCOMPLETE_EVIDENCE"}
        checked = verify_result(db, store.owner, task, refs, claims)
        if checked["decision"] != "PASS":
            return {**info, "status": "UNVERIFIED_INPUT"}
    facts, counters = _catalog(checked["claims"], task["mode"])
    if not facts or not counters:
        return {**info, "status": "INCOMPLETE_EVIDENCE"}
    model = Model(store, method)
    try:
        intent = await model.parse_intent(json.loads(binding["keywords_json"]))
        if intent.focus == "clarify":
            return {**info, "status": "FOCUS_UNCLEAR"}
        allowed = [
            name
            for name in method.tools
            if name != "membership" or "difference" in {c["kind"] for c in claims}
        ]
        context = {"focus": intent.focus, "facts": facts, "counters": counters, "checks": {}}
        for index in range(settings.limits.max_supplements):
            if not allowed:
                break
            action = await model.propose_action({**context, "allowed": allowed}, index)
            if action.name == "finish":
                break
            if action.name not in allowed:
                raise Unavailable("ACTION_DENIED")
            allowed.remove(action.name)
            context["checks"][action.name] = _supplement(store, action.name, refs)
            info["reads"].append(action.name)
        answer = await model.summarize(context)
        return {**info, "status": "PROPOSED", "suggestion": answer.model_dump()}
    except Unavailable as exc:
        return {**info, "status": str(exc)}


def verify_explanation(
    db: sqlite3.Connection, store: RunStore, task: Data, result: Data, info: Data
) -> Data:
    """使用最终 T05 的指标和证据重建文字。错误引用不会影响其余统计。"""
    output = {**info, "checks": []}
    for name in info["reads"]:
        ref, values = _inspect(db, store, name, result["references"])
        output["checks"].append({"name": name, "ref": ref, "values": values})
    if info["status"] != "PROPOSED":
        return output
    answer = Summary.model_validate(output.pop("suggestion"))
    facts, counters = _catalog(result["claims"], task["mode"])
    if (
        answer.metric_ref not in facts
        or answer.counter_ref not in counters
        or answer.metric_ref == answer.counter_ref
        or result["issues"]
    ):
        return {**output, "status": "BAD_CITATION"}
    citations = {c["kind"]: c["refs"] for c in result["claims"]}
    output["items"] = [
        {"metric_ref": key, "text": catalog[key], "refs": citations[key.split(".")[0]]}
        for key, catalog in ((answer.metric_ref, facts), (answer.counter_ref, counters))
    ]
    return {**output, "status": "ACCEPTED"}
