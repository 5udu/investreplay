"""T05 只接收可定位、可复算的结构化事实。自由文本不直接进入报告。"""

import json
import sqlite3
from datetime import datetime
from decimal import Decimal, localcontext
from statistics import median

from ..adapters.records import Data, encode, evidence_record, stamp
from ..domain.analysis import display
from ..domain.market import METRICS, Snapshot
from ..domain.plans import Plan, RecordError
from .review_plan import review_plan


def make_candidate(db: sqlite3.Connection, owner: str, refs: dict[str, str]) -> list[Data]:
    """从原始工具回执提取待核验项，原组和对照组分别引用。"""
    claims = []
    if refs.get("compare"):
        stats = evidence_record(db, owner, refs["compare"])["content"]["result"]
        for key in ("original", "comparison"):
            group = stats[key]
            if group is not None and any(group["denominators"].values()):
                claims.append(
                    {
                        "kind": key,
                        "unit": "pct/count",
                        "values": {
                            name: group[name]
                            for name in ("n_total", "n_valid", "denominators", *METRICS)
                        },
                        "refs": [refs["snapshot"], refs["compare"]],
                    }
                )
        if len(claims) == 2:
            claims.append(
                {
                    "kind": "difference",
                    "values": {
                        key: stats[key]
                        for key in ("original_only", "comparison_only", "missing_symbols")
                    },
                    "refs": [refs["compare"]],
                }
            )
    if refs.get("review"):
        review = evidence_record(db, owner, refs["review"])["content"]["result"]
        claims.append(
            {"kind": "verdict", "values": review, "refs": [refs["original"], refs["review"]]}
        )
    return claims


def _independent_stats(frame: Snapshot, symbols: set[str]) -> Data:
    # 直接对底层报价分组。独立于 T03 的逐股收益和聚合代码，防止分母错位。
    quotes = [row for row in frame.rows if row.kind == "CLOSE" and row.symbol in symbols]
    if len({r.symbol for r in quotes}) != len(quotes):
        raise RecordError("DUPLICATE_QUOTES")
    values = {"close": [], "opening": [], "intraday": []}
    with localcontext() as ctx:
        ctx.prec = 56
        for r in quotes:
            if r.status != "TRADED":
                continue
            for key, num, base, fallback in (
                ("close", r.price, r.prev_close, None),
                ("opening", r.open, r.prev_close, r.open_pct),
                ("intraday", r.price, r.open, r.from_open_pct),
            ):
                if (num is not None and num <= 0) or (base is not None and base <= 0):
                    continue
                value = (
                    (num - base) * 100 / base
                    if num is not None and base is not None
                    else fallback
                )
                if value is not None:
                    values[key].append(value)
        close = values["close"]
        stats = {"n_total": len(symbols), "n_valid": len(close), "denominators": {}}
        for key in METRICS:
            series = values[
                {"mean_open_pct": "opening", "mean_from_open_pct": "intraday"}.get(key, "close")
            ]
            stats["denominators"][key] = len(series)
            if not series:
                stats[key] = None
            elif key == "n_up":
                stats[key] = sum(n > 0 for n in series)
            elif key == "n_loss_ge_5pct":
                stats[key] = sum(n <= -5 for n in series)
            elif key == "median_close_pct":
                stats[key] = display(median(series))
            else:
                stats[key] = display(sum(series, Decimal(0)) / len(series))
        return stats


def verify_result(
    db: sqlite3.Connection,
    owner: str,
    task: Data,
    refs: dict[str, str],
    claims: list[Data],
    *,
    policy_version: str = "offline-v1",
) -> Data:
    """检查证据图、时间、原始成分和各项宣称。只返回可发布的规范值。

    Raises:
        RecordError: 原始证据失效、任务错配或存在时间泄漏。
    """
    if policy_version != "offline-v1":
        raise RecordError("VERSION_CONFLICT")
    run = db.execute(
        "SELECT spec_json FROM workflow_run WHERE task_id=?", (task["id"],)
    ).fetchone()
    if not run or not {"original", "snapshot", "compare"}.issubset(refs):
        raise RecordError("MISSING_EVIDENCE")
    spec = json.loads(run[0])
    receipts = {
        r[0]: r[1]
        for r in db.execute(
            "SELECT step_key,output_ref FROM step_run WHERE task_id=? AND status='DONE'",
            (task["id"],),
        )
    }
    if refs != receipts:
        raise RecordError("CITATION_MISMATCH")
    plan_row = db.execute(
        "SELECT evidence_id FROM plan_version WHERE owner_id=? AND id=?",
        (owner, task["plan_version_id"]),
    ).fetchone()
    if not plan_row or plan_row[0] != refs.get("original"):
        raise RecordError("ORIGINAL_MISMATCH")
    plan = Plan.model_validate_json(encode(evidence_record(db, owner, plan_row[0])["content"]))
    issues = []
    expected = []
    warnings = []

    def read(name: str, kind: str, parents: set[str]) -> Data:
        row = evidence_record(db, owner, refs[name])
        if (
            row["quality"] != kind
            or row["task_id"] != task["id"]
            or set(row["parents"]) != parents
        ):
            raise RecordError("CITATION_MISMATCH")
        return row["content"]

    frame = Snapshot.model_validate_json(encode(read("snapshot", "T02", {plan_row[0]})))
    if (
        frame.scope_ref != task["plan_version_id"]
        or frame.dataset != spec["dataset"]
        or frame.trade_date.isoformat() != spec["trade_date"]
        or stamp(frame.as_of) != task["evaluation_at"]
        or frame.purpose != ("EVALUATION" if task["mode"] == "ADOPTED" else "RECONSTRUCTION")
        or set(frame.symbols) != {m.symbol for m in plan.members}
    ):
        raise RecordError("SCOPE_MISMATCH")
    snap = db.execute(
        "SELECT content_digest FROM snapshot WHERE id=? AND task_id=?",
        (refs["snapshot"], task["id"]),
    ).fetchone()
    if not snap or snap[0] != evidence_record(db, owner, refs["snapshot"])["digest"]:
        raise RecordError("SNAPSHOT_CHANGED")
    for row in frame.rows:
        if (
            row.symbol not in frame.symbols
            or row.event_time > frame.as_of
            or (row.available_at is not None and row.available_at > frame.as_of)
            or (row.available_at is None and frame.purpose != "RECONSTRUCTION")
        ):
            raise RecordError("TIME_OR_SCOPE_VIOLATION")
    warnings.extend(frame.warnings)
    stats = read("compare", "T03", {plan_row[0], refs["snapshot"]})
    req = stats["request"]
    if req["quotes_ref"] != refs["snapshot"] or any(
        req.get(field) != spec.get(field) for field in ("original_ref", "comparison_ref")
    ):
        raise RecordError("SNAPSHOT_MISMATCH")
    groups = {}
    for name in ("original", "comparison"):
        key = req[name + "_ref"]
        if key is None:
            continue
        members = {m.symbol for m in plan.members if m.group_key == key}
        if name == "comparison" and key == "a01:reason" and frame.comparison is not None:
            members = set(frame.comparison)
        groups[name] = members
        verified = _independent_stats(frame, members)
        if not members or any(n != len(members) for n in verified["denominators"].values()):
            warnings.append("INCOMPLETE_" + name.upper())
        if verified["n_valid"] or any(verified["denominators"].values()):
            expected.append(
                {
                    "kind": name,
                    "unit": "pct/count",
                    "values": verified,
                    "refs": [refs["snapshot"], refs["compare"]],
                }
            )
        else:
            issues.append("NO_VALID_" + name.upper())
    if "comparison" in groups and len(expected) == 2:
        a, b = groups["original"], groups["comparison"]
        covered = {q.symbol for q in frame.rows if q.kind == "CLOSE"}
        expected.append(
            {
                "kind": "difference",
                "values": {
                    "original_only": sorted(a - b),
                    "comparison_only": sorted(b - a),
                    "missing_symbols": sorted((a | b) - covered),
                },
                "refs": [refs["compare"]],
            }
        )
    if refs.get("review"):
        reviewed = read("review", "T04", {plan_row[0], refs["snapshot"], refs["compare"]})
        if reviewed["request"] != {
            "plan_version_id": task["plan_version_id"],
            "evaluation_ref": refs["snapshot"],
            "metrics_ref": refs["compare"],
        }:
            raise RecordError("REVIEW_MISMATCH")
        decision = datetime.fromisoformat(task["decision_at"]) if task["decision_at"] else None
        checked = review_plan(plan, frame, decision_at=decision)
        if checked["verdict"] in ("PENDING", "INSUFFICIENT"):
            warnings.extend(checked["gaps"])
        if checked == reviewed["result"]:
            expected.append(
                {
                    "kind": "verdict",
                    "values": checked,
                    "refs": [refs["original"], refs["review"]],
                }
            )
        else:
            issues.append("REVIEW_MISMATCH")
    canonical = {c["kind"]: c for c in expected}
    accepted = []
    repair = []
    for claim in claims:
        kind = claim.get("kind")
        if not isinstance(kind, str) or kind not in canonical:
            issues.append("UNSUPPORTED_CLAIM")
            continue
        item = canonical.pop(kind)
        if claim.get("refs") != item["refs"]:
            issues.append("BAD_CITATION")
        elif encode(item) != encode(claim):
            repair.append(item)
            issues.append("VALUE_MISMATCH")
        else:
            accepted.append(item)
    if canonical:
        issues.append("MISSING_CLAIM")
    return {
        "decision": "REPAIR" if repair else "WITHHOLD" if issues else "PASS",
        "claims": accepted,
        "repairs": repair,
        "issues": issues,
        "warnings": sorted(set(warnings)),
        "policy_version": policy_version,
    }
