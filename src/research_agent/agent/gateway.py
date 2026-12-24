"""五项补查的领域边界与恢复回执。"""

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    transaction,
)
from ..application.trades import save_evidence
from ..domain.plans import RecordError
from ..tools import trade_checks as checks
from ..workflows.store import RunStore

TOOLS = {
    "peer_snapshot": checks.peer_snapshot,
    "member_attribution": checks.member_attribution,
    "constraint_check": checks.constraint_check,
    "execution_check": checks.execution_check,
    "alternative_check": checks.alternative_check,
}


def available(phase: str, view: Data) -> list[str]:
    """只有实际可补的缺口产生动作。依赖未满足时不开放下游工具。"""
    choices = []
    if phase == "DECISION" and view.get("at"):
        if view["members"] and "peer_snapshot" not in view:
            choices.append("peer_snapshot")
        if (
            view.get("peer_snapshot", {}).get("state") == "READY"
            and "member_attribution" not in view
        ):
            choices.append("member_attribution")
        if view["order"] and "constraint_check" not in view:
            choices.insert(0 if view["constraints"] else len(choices), "constraint_check")
    if phase == "EVALUATION":
        if view["missing"] and "execution_check" not in view:
            choices.append("execution_check")
        if view["alternative"] and "alternative_check" not in view:
            choices.append("alternative_check")
    return choices


def perform(
    store: RunStore, phase: str, view: Data, tool: str, round_no: int
) -> tuple[str, Data]:
    """校验用途和轮次。同一动作重放读取旧回执，换轮重复提议不再执行。"""
    if tool not in available(phase, view):
        raise RecordError("ACTION_DENIED")
    key = digest(
        encode([store.id, phase, tool, store.fingerprint, view.get("alternative"), "v1"])
    )
    fingerprint = digest(encode(view))
    step = "check_" + key
    prior, attempt = store.reserve(step)
    if prior:
        with transaction(store.home) as db:
            row = db.execute(
                "SELECT * FROM investigation_step WHERE task_id=? AND action_key=?",
                (store.id, key),
            ).fetchone()
            if not row or row["round_no"] != round_no:
                raise RecordError("DUPLICATE_ACTION")
            if row["input_digest"] != fingerprint or row["observation_ref"] != prior:
                raise RecordError("FROZEN_INPUT_CONFLICT")
            return prior, evidence_record(db, store.owner, prior)["content"]["observation"]
    obs = TOOLS[tool](view)
    with transaction(store.home, write=True) as db:
        store.guard(db)
        ref = save_evidence(
            db,
            store.owner,
            stamp(store.clock.now()),
            "TRADE_OBSERVATION",
            {"tool": tool, "phase": phase, "observation": obs},
            task_id=store.id,
        )
        db.execute(
            "INSERT INTO investigation_step VALUES(?,?,?,?,?,?,?)",
            (store.id, phase, round_no, key, tool, fingerprint, ref),
        )
        store.receipt(db, step, attempt, ref)
        record_event(db, store.id, "RUNNING", tool, stamp(store.clock.now()), obs["state"])
    return ref, obs
