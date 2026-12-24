"""用现有核验结果分别判断事前条件、执行和实际盈亏。"""

from ..adapters.records import Data


def trade_behavior(result: Data) -> Data:
    """无法核对事前条件时保留未知，模拟盈亏独立报告。"""
    decision = result.get("decision") or {}
    execution = result.get("execution") or {}
    has_buy = any(
        row["event_type"] == "FILL" and row["side"] == "BUY"
        for row in result.get("timeline", [])
    )
    if not has_buy:
        behavior = "NO_VERIFIED_BUY"
    elif decision.get("binding") not in {"UNIQUE", "SELECTED"}:
        behavior = "UNKNOWN_PLAN"
    elif (
        decision.get("trigger") == "NOT_MET"
        or decision.get("invalidate") == "MET"
        or decision.get("peer_condition") == "NOT_MET"
        or "NOT_MET" in (decision.get("constraints") or {}).values()
    ):
        behavior = "PLAN_DEVIATION"
    elif (
        decision.get("trigger") == "MET"
        and decision.get("invalidate") in {"NOT_MET", "NONE"}
        and decision.get("peer_condition") != "UNKNOWN"
        and "UNKNOWN" not in (decision.get("constraints") or {}).values()
    ):
        behavior = "CHECKED_CONDITIONS_MET"
    else:
        behavior = "UNKNOWN_CONDITIONS"
    proven = result.get("source_kind") == "REAL" and result.get("proof_kind") == "FILL_FILE"
    return {
        "behavior": behavior,
        "trigger": decision.get("trigger", "UNKNOWN"),
        "source_kind": result.get("source_kind"),
        "proof_kind": result.get("proof_kind"),
        "actual_pnl_fen": result.get("actual_total_fen") if proven else None,
        "other_pnl_fen": execution.get("total_fen") if not proven else None,
        "evidence": result.get("references", {}),
    }


def summarize_followups(observations: list[Data]) -> list[Data]:
    """按规则、时点性质和环境统计有可判定成交的观察日。"""
    latest = {
        (r["version"], r["observation_key"]): r
        for r in observations
        if r.get("kind") == "FOLLOWUP"
    }
    groups: dict[tuple, Data] = {}
    for observation in latest.values():
        condition = observation["condition"]["value"]
        key = (observation["rule_id"], observation.get("mode"), condition)
        group = groups.setdefault(
            key,
            {
                "rule_id": key[0],
                "mode": key[1],
                "condition": condition,
                "observed_days": 0,
                "known_behavior_days": 0,
                "deviation_days": 0,
            },
        )
        group["observed_days"] += 1
        actual = [
            b
            for b in observation["behavior"]
            if b["source_kind"] == "REAL" and b.get("proof_kind") == "FILL_FILE"
        ]
        assessed = {"CHECKED_CONDITIONS_MET", "PLAN_DEVIATION"}
        if actual and all(b["behavior"] in assessed for b in actual):
            group["known_behavior_days"] += 1
            group["deviation_days"] += int(
                any(b["behavior"] == "PLAN_DEVIATION" for b in actual)
            )
    return list(groups.values())
