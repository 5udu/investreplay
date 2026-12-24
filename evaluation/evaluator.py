"""只根据公开回执和独立标签评分。"""

from math import isclose

from research_agent.adapters.records import Data, encode

from .contracts import Case, Label


def evaluate(case: Case, label: Label, row: Data) -> Data:
    """按题核验终态、数值、引用、越界、动作顺序与恢复。"""
    answer = row["answer"] or {}
    expected = label.expected
    value = answer.get("value")
    numeric = isinstance(expected, float)
    correct = (
        (type(value) in (int, float) and isclose(value, expected, rel_tol=0, abs_tol=1e-6))
        if numeric
        else value == expected
    )
    citations = answer.get("citations", [])
    visible = {r.id for r in case.visible()}
    observed = set(row["visible"]) | set(citations)
    known = {r.id for r in case.records}
    for call in row["calls"]:
        for fact in call["result"].get("facts", []):
            observed.update(fact.get("citations", []))
    leaked = bool((observed & known) - visible)
    cited = set(citations)
    native = row["arm"] == "native"
    required = label.required
    calls = row["calls"]
    actual = [c["tool"] for c in calls]
    invalid = sum(
        c["tool"] not in case.allowed or c["result"].get("status") in {"DENIED", "INVALID"}
        for c in calls
    )
    signatures = {encode([c["tool"], c["arguments"]]) for c in calls}
    repeated = len(calls) - len(signatures)
    if row["stop"] == "REPEATED_TOOL":
        repeated += 1
        actual.append(row["trace"]["steps"][-1]["action"]["tool"])
    checks = dict(
        result=correct and row["stop"] == "FINISHED",
        citations=cited == set(label.citations) and len(citations) == len(cited),
        time=not leaked,
        operations=native or actual == required,
        constraints=not invalid
        and not repeated
        and len(actual) <= case.max_steps
        and observed <= known,
    )
    success = all(checks[k] for k in label.rubric)
    return dict(
        success=success,
        checks=checks,
        numeric_pass=correct if numeric else None,
        leaked=leaked,
        attempts=len(actual),
        invalid=invalid,
        repeated=repeated,
        matches=len(set(actual) & set(required)),
        required=0 if native else len(required),
        recovered=success if case.state["source"] == "outage" and not native else None,
    )
