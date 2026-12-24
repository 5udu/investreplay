"""T04 只对预先采纳的精确条件求值，不把事后统计当作命中记录。"""

import operator
from datetime import datetime
from decimal import Decimal, localcontext

from ..domain.analysis import display, returns
from ..domain.conditions import Rule
from ..domain.market import CN, Snapshot
from ..domain.plans import Plan

_OPS = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
    "eq": operator.eq,
}


def _check(rule: Rule, plan: Plan, frame: Snapshot, decision_at: datetime) -> dict:
    checks = []
    for term in rule.conditions:
        scope = {
            m.symbol
            for m in plan.members
            if (
                m.symbol == term.subject
                if term.metric == "return_pct"
                else m.group_key == term.subject
            )
        }
        gap = None
        value = None
        if term.window <= decision_at:
            gap = "NOT_AFTER_DECISION"
        elif term.window > frame.as_of:
            gap = "NOT_DUE"
        elif term.window.astimezone(CN).date() != frame.trade_date:
            gap = "WRONG_SESSION"
        elif not scope:
            gap = "EMPTY_SCOPE"
        else:
            values = {}
            for row in frame.rows:
                if row.symbol not in scope or row.event_time != term.window:
                    continue
                pct = returns(row)[0]["close_pct"]
                if row.symbol in values and values[row.symbol] != pct:
                    gap = "CONFLICT"
                    break
                values[row.symbol] = pct
            if not gap:
                valid = [v for v in values.values() if v is not None]
                if len(valid) != len(scope):
                    gap = "INCOMPLETE_POINT"
                elif term.metric == "n_up":
                    value = Decimal(sum(v > 0 for v in valid))
                else:
                    value = sum(valid, Decimal(0)) / len(valid)
        checks.append(
            {
                "condition": term.model_dump(mode="json"),
                "actual": display(value),
                "matched": _OPS[term.operator](value, term.threshold)
                if value is not None
                else None,
                "gap": gap,
            }
        )
    flags = [item["matched"] for item in checks]
    complete = None not in flags
    matched = (all(flags) if rule.aggregation == "all" else any(flags)) if complete else None
    return {
        "aggregation": rule.aggregation,
        "matched": matched,
        "checks": checks,
        "mixed": complete and any(flags) and not all(flags),
    }


def review_plan(plan: Plan, snapshot: Snapshot, *, decision_at: datetime | None) -> dict:
    """返回逐项真值、触发与失效轨迹，以及待观察或证据不足的原因。"""
    base = {
        "verdict": "INSUFFICIENT",
        "trigger": None,
        "invalidate": None,
        "trajectory": [],
        "gaps": [],
        "window_complete": False,
    }
    if snapshot.purpose != "EVALUATION" or decision_at is None:
        return {**base, "gaps": ["RETROSPECTIVE_ONLY"]}
    if not isinstance(plan.trigger, Rule) or isinstance(plan.invalidate, str):
        return {**base, "gaps": ["UNSTRUCTURED_CONDITION"]}
    with localcontext() as ctx:
        ctx.prec = 48
        trigger = _check(plan.trigger, plan, snapshot, decision_at)
        invalid = (
            _check(plan.invalidate, plan, snapshot, decision_at) if plan.invalidate else None
        )
    base.update(trigger=trigger, invalidate=invalid)
    if trigger["matched"] is True:
        base["trajectory"] = ["TRIGGERED"]
    checks = trigger["checks"] + (invalid["checks"] if invalid else [])
    gaps = sorted({c["gap"] for c in checks if c["gap"]})
    base["gaps"] = gaps
    base["window_complete"] = "NOT_DUE" not in gaps
    if gaps:
        if gaps == ["NOT_DUE"]:
            base["verdict"] = "PENDING"
        return base
    if trigger["mixed"] and not trigger["matched"]:
        return {**base, "verdict": "MIXED"}
    if not trigger["matched"]:
        return {**base, "verdict": "NOT_TRIGGERED", "trajectory": ["NOT_TRIGGERED"]}
    if invalid and invalid["matched"]:
        if max(c.window for c in plan.trigger.conditions) >= min(
            c.window for c in plan.invalidate.conditions
        ):
            return {**base, "gaps": ["ORDER_UNCERTAIN"]}
        return {**base, "verdict": "INVALIDATED", "trajectory": ["TRIGGERED", "INVALIDATED"]}
    return {**base, "verdict": "CONFIRMED", "trajectory": ["TRIGGERED"]}
