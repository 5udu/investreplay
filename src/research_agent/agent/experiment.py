"""实验调查仅展开已锁定的差集与账目。模型可选动作，无权改写实验。"""

from dataclasses import dataclass

from ..adapters.records import Data, digest, encode, evidence_record, stamp, transaction
from ..application.trades import save_evidence
from ..domain.experiments import instructions, method_version
from ..domain.plans import RecordError
from ..settings import StrictModel
from ..workflows.store import RunStore
from .model import Model, Unavailable


@dataclass(frozen=True)
class ExperimentMethod:
    instructions: str


class Proposal(StrictModel):
    name: str


def context(prior: Data) -> Data:
    """从已完成的必查单元建立可选动作，排除用户原文及原始材料。"""
    audit = prior.get("audit", {})
    agg = prior["aggregate"]
    diff = [] if agg.get("first_divergence") else audit.get("differences", [])
    day = agg.get("first_divergence")
    return {
        "difference": len(diff),
        "date_count": sum(r["reason"] == "日期边界" for r in diff),
        "missing_count": sum(r["reason"] == "缺少广度" for r in diff) if diff else None,
        "divergence": day,
        "events": [
            {"arm": arm, "event": r["event"], "fee_fen": r["fee_fen"]}
            for arm in ("A", "B")
            for r in prior.get("arm_" + arm, {}).get("events", [])
            if r["session"] == day
        ],
        "months": agg.get("months", []),
        "availability": True,
    }


def menu(view: Data, done: Data) -> list[str]:
    """对每次新观察重新判断依赖和剩余风险。"""
    options = []
    if "inspect_date_window" in done:
        if done["inspect_date_window"]["remaining"] and "inspect_missing_score" not in done:
            if view.get("missing_count") is not None:
                options.append("inspect_missing_score")
    elif view.get("difference"):
        options.append("inspect_date_window")
    if "inspect_divergence" in done:
        if (
            done["inspect_divergence"]["day"]
            and view.get("events")
            and "inspect_ledger_event" not in done
        ):
            options.append("inspect_ledger_event")
    elif view.get("divergence"):
        options.append("inspect_divergence")
    if view.get("months") and "inspect_concentration" not in done:
        options.append("inspect_concentration")
    if view.get("availability") and "inspect_availability" not in done:
        options.append("inspect_availability")
    return options


def observe(view: Data, done: Data, tool: str) -> Data:
    """每次只读一项授权投影。"""
    if tool not in menu(view, done):
        raise RecordError("ACTION_DENIED")
    if tool == "inspect_date_window":
        return {
            "explained": view["date_count"],
            "remaining": view["difference"] - view["date_count"],
        }
    if tool == "inspect_missing_score":
        return {
            "explained": view["missing_count"],
            "remaining": done["inspect_date_window"]["remaining"] - view["missing_count"],
        }
    if tool == "inspect_divergence":
        return {"day": view["divergence"]}
    if tool == "inspect_ledger_event":
        return {"events": view["events"]}
    if tool == "inspect_concentration":
        return max(view["months"], key=lambda m: abs(m["change_fen"]))
    return {"availability": "RECONSTRUCTED", "verified_auction": False}


def _perform(s: RunStore, view: Data, done: Data, tool: str) -> tuple[str, Data]:
    obs = observe(view, done, tool)
    action = digest(encode([s.id, s.fingerprint, tool, "EVALUATION"]))
    fp = digest(encode([view, done]))
    step = "inspect_" + action
    prior, attempt = s.reserve(step)
    if prior:
        with transaction(s.home) as db:
            row = db.execute(
                "SELECT input_digest,observation_ref,round_no FROM investigation_step WHERE task_id=? AND action_key=?",
                (s.id, action),
            ).fetchone()
            if (
                not row
                or tuple(row) != (fp, prior, len(done) + 1)
                or evidence_record(db, s.owner, prior)["content"] != obs
            ):
                raise RecordError("CHECKPOINT_CONFLICT")
        return prior, obs
    with transaction(s.home, write=True) as db:
        ref = save_evidence(
            db, s.owner, stamp(s.clock.now()), "EXP_OBSERVATION", obs, task_id=s.id
        )
        db.execute(
            "INSERT INTO investigation_step VALUES(?,'EVALUATION',?,?,?,?,?)",
            (s.id, len(done) + 1, action, tool, fp, ref),
        )
        s.receipt(db, step, attempt, ref)
    return ref, obs


async def investigate(s: RunStore, view: Data) -> Data:
    """真实、模拟与规则路径共用菜单，单一可行动作不调用模型。"""
    done, refs = {}, {}
    cap = s.settings.limits.max_supplements
    reason = None
    model_status = "NOT_TRIGGERED"
    model = Model(s, ExperimentMethod(instructions()))
    model.summary_hold = 1600
    focus = None
    calls = 0
    use = (
        s.spec.engine == "model"
        and s.spec.share_aggregates
        and s.spec.provider == s.settings.agent.provider
        and method_version() == s.spec.method_digest
    )

    if s.spec.engine == "model" and not use:
        model_status = "POLICY_CHANGED"

    async def choose() -> str:
        nonlocal reason, focus, calls, model_status
        allowed = menu(view, done)
        if reason or not allowed:
            return "finish"
        if len(done) >= cap:
            reason = "LIMIT_REACHED"
            return "finish"
        if not use or len(allowed) == 1:
            return allowed[0]
        if not focus:
            focus = (await model.parse_intent(["对照"])).focus
            if focus == "clarify":
                reason = "FOCUS_UNCLEAR"
                return "finish"
        if calls + 3 > s.settings.limits.max_model_calls:
            reason = "SUMMARY_RESERVED"
            return "finish"
        proposal = await model._call(
            f"action_{calls}",
            Proposal,
            "选择一项核对，返回 name 字段，取 allowed 中的动作或 finish。",
            {
                "allowed": allowed,
                "focus": focus,
                "prior": list(done),
                "remaining": done.get("inspect_date_window", {}).get("remaining"),
            },
            {"name": allowed[0]},
        )
        calls += 1
        model_status = "ACTIVE"
        if proposal.name not in allowed:
            reason = "MODEL_FINISH" if proposal.name == "finish" else "ACTION_DENIED"
            return "finish"
        return proposal.name

    def act(name: str) -> str:
        nonlocal reason
        if len(done) >= cap:
            raise RecordError("ACTION_DENIED")
        ref, obs = _perform(s, view, done, name)
        if obs in done.values():
            reason = "NO_NEW_FACT"
        if (
            name == "inspect_date_window"
            and obs["remaining"]
            and view.get("missing_count") is None
        ):
            reason = "SOURCE_MISSING"
        done[name] = obs
        refs[name] = ref
        return ref

    try:
        if use and len(menu(view, done)) > 1 and cap:
            from .langchain_runner import run_loop

            tools = (
                "inspect_date_window",
                "inspect_missing_score",
                "inspect_divergence",
                "inspect_ledger_event",
                "inspect_concentration",
                "inspect_availability",
            )
            try:
                await run_loop(tools, choose, act)
            except Unavailable as exc:
                if str(exc) != "HARNESS_MISSING":
                    raise
                model_status = str(exc)
                use = False
        if not use or not done and not reason:
            while (tool := await choose()) != "finish":
                act(tool)
        if focus and focus != "clarify":
            facts = {"coverage": len(done)}
            counters = {"historical_proxy": True}
            reply = await model.summarize({"facts": facts, "counters": counters})
            model_status = (
                "ACCEPTED"
                if reply.metric_ref in facts and reply.counter_ref in counters
                else "BAD_CITATION"
            )
    except Unavailable as exc:
        model_status = reason = str(exc)
    except RecordError as exc:
        if exc.code != "BUDGET_EXHAUSTED":
            raise
        reason = exc.code
    return {
        "observations": done,
        "refs": refs,
        "stop": reason or "SUFFICIENT",
        "remaining": menu(view, done),
        "model": model_status,
        "actions": calls,
    }
