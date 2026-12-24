"""统一的结果读取与核验证据投影。"""

import json
from datetime import datetime
from pathlib import Path

from ..adapters.records import Data, digest, encode, evidence_record, stamp, transaction
from ..domain.market import CN, Snapshot
from ..domain.plans import Plan, RecordError
from ..tools.review_plan import review_plan
from ..workflows.state import WORKFLOWS


def result_view(home: Path, owner: str, result_id: str) -> Data:
    """仅公开 T05 接受的声明及其对应的逐股原始计算明细。"""
    with transaction(home) as db:
        row = db.execute(
            """SELECT r.*,t.kind,t.mode,t.evaluation_at,t.decision_at,t.question,v.plan_id,v.topic,v.trade_date,v.version
             FROM result r JOIN task t ON r.task_id=t.id JOIN conversation c ON c.id=t.conversation_id
             LEFT JOIN plan_version v ON t.plan_version_id=v.id WHERE c.owner_id=? AND r.id=?
             AND t.kind IN (SELECT value FROM json_each(?))""",
            (
                owner,
                result_id,
                json.dumps([k for k, v in WORKFLOWS.items() if v.result_view]),
            ),
        ).fetchone()
        if not row:
            raise RecordError("RESULT_NOT_FOUND", 404)
        if digest(row["report"]) != row["report_digest"]:
            raise RecordError("REPORT_CHANGED")
        checked = json.loads(row["verification_json"])
        refs = checked["references"]
        sources = {k: evidence_record(db, owner, ref) for k, ref in refs.items()}
        if any(
            src["task_id"] != row["task_id"] for k, src in sources.items() if k != "original"
        ):
            raise RecordError("CITATION_MISMATCH")
        if row["kind"] == "EXPERIMENT":
            if set(refs) != {
                k for k in ("score", "audit", "arms", "comparison") if k in checked
            } or any(
                src["quality"] != "EXP_FACT"
                or src["content"]["metric"] != k
                or src["content"]["values"] != checked[k]
                for k, src in sources.items()
            ):
                raise RecordError("CITATION_MISMATCH")
        if row["kind"] in ("TRADE_REVIEW", "EXPERIMENT"):
            return {
                **checked,
                "id": result_id,
                "task_id": row["task_id"],
                "report": row["report"],
                "download": f"/v1/results/{result_id}/report",
            }
        compare = sources["compare"]["content"]["result"]
        facts = {claim["kind"]: claim["values"] for claim in checked["claims"]}
        details = {k: compare[k]["details"] for k in ("original", "comparison") if k in facts}
        return {
            **{
                k: row[k]
                for k in (
                    "id",
                    "task_id",
                    "mode",
                    "evaluation_at",
                    "decision_at",
                    "question",
                    "topic",
                    "trade_date",
                    "version",
                    "plan_id",
                    "next_draft_id",
                    "report",
                )
            },
            "facts": facts,
            "details": details,
            "dataset": sources["snapshot"]["content"]["dataset"],
            "formula": compare["formula_version"],
            "download": f"/v1/results/{result_id}/report",
            **{
                k: checked[k]
                for k in (
                    "claims",
                    "issues",
                    "warnings",
                    "references",
                    "agent",
                    "policy_version",
                )
                if k in checked
            },
        }


def search_results(
    home: Path,
    owner: str,
    as_of: datetime,
    *,
    kind: str | None = None,
    query: str = "",
    limit: int = 20,
) -> list[Data]:
    """在已发布结果内按归属、时间和主题查找，避免将候选混入结果。"""
    with transaction(home) as db:
        return [
            dict(row)
            for row in db.execute(
                """SELECT r.id,t.kind,t.question,t.evaluation_at,r.created_at
                FROM result r JOIN task t ON r.task_id=t.id
                JOIN conversation c ON c.id=t.conversation_id
                LEFT JOIN plan_version p ON p.id=t.plan_version_id
                WHERE c.owner_id=? AND r.created_at<=? AND (t.evaluation_at IS NULL OR t.evaluation_at<=?) AND (? IS NULL OR t.kind=?)
                AND (instr(t.question,?)>0 OR instr(coalesce(p.topic,''),?)>0 OR r.id=?)
                ORDER BY r.created_at DESC,r.rowid DESC LIMIT ?""",
                (owner, stamp(as_of), stamp(as_of), kind, kind, query, query, query, limit),
            )
        ]


def result_facts(
    home: Path,
    owner: str,
    result_id: str,
    as_of: datetime,
    *,
    focus: str = "all",
    evaluation_at: datetime | None = None,
) -> Data:
    """生成预算有限的、可引用的事实投影，说明缺失项与研究范围。"""
    with transaction(home) as db:
        row = db.execute(
            """SELECT t.kind,t.decision_at,t.evaluation_at FROM result r
            JOIN task t ON r.task_id=t.id JOIN conversation c ON c.id=t.conversation_id
            WHERE r.id=? AND c.owner_id=? AND r.created_at<=?""",
            (result_id, owner, stamp(as_of)),
        ).fetchone()
        if not row:
            raise RecordError("RESULT_NOT_FOUND", 404)
        if row["evaluation_at"] and datetime.fromisoformat(row["evaluation_at"]) > as_of:
            raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
        if evaluation_at and row["kind"] != "PLAN_REVIEW":
            raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
    result = result_view(home, owner, result_id)
    refs = result["references"]
    facts: list[Data] = []

    def add(label: str, value: str, ref: str) -> None:
        facts.append({"label": label, "value": value, "evidence_id": refs[ref]})

    if row["kind"] == "PLAN_REVIEW":
        verdict = result["facts"].get("verdict")
        if verdict and evaluation_at:
            verdict = _review_at(home, owner, row, refs, evaluation_at)
        if verdict:
            if focus == "all" or evaluation_at:
                labels = {
                    "INVALIDATED": "触发后失效",
                    "CONFIRMED": "成立",
                    "PENDING": "尚待观察",
                    "NOT_TRIGGERED": "未触发",
                    "INSUFFICIENT": "证据不足",
                    "MIXED": "部分条件满足",
                }
                add("评价结论", labels.get(verdict["verdict"], verdict["verdict"]), "review")
            operators = {"gt": ">", "ge": "≥", "lt": "<", "le": "≤", "eq": "="}
            for name, label in (("trigger", "触发"), ("invalidate", "失效")):
                if focus not in ("all", name) or not (branch := verdict.get(name)):
                    continue
                for check in branch["checks"]:
                    condition = check["condition"]
                    when = datetime.fromisoformat(condition["window"]).astimezone(CN)
                    unit = "%" if condition["unit"] == "pct" else "只"
                    actual = check["actual"]
                    observed = (
                        f"实际 {actual}{unit}" if actual is not None else "当时无可用结果"
                    )
                    value = (
                        f"{when:%m-%d %H:%M} 规则 {operators[condition['operator']]} "
                        f"{condition['threshold']}{unit}，{observed}"
                    )
                    if check["matched"] is not None:
                        value += "，满足" if check["matched"] else "，未满足"
                    add(label, value, "review")
        if focus == "all" and not evaluation_at and result["facts"].get("original"):
            stats = result["facts"]["original"]
            add("原组成分覆盖", f"{stats['n_valid']}/{stats['n_total']}", "compare")
    elif row["kind"] == "TRADE_REVIEW":
        if "decision" in refs:
            decision = result["decision"]
            add("事前条件", str(decision.get("trigger", "未知")), "decision")
        execution = result.get("execution", {})
        if "execution" in refs:
            for field, label in (
                ("total_fen", "合计损益"),
                ("realized_fen", "已实现损益"),
                ("unrealized_fen", "未实现损益"),
            ):
                if execution.get(field) is not None:
                    add(label, f"{execution[field] / 100:.2f} 元", "execution")
            add("交易来源", result["source_kind"], "execution")
    elif row["kind"] == "EXPERIMENT":
        if result.get("arms"):
            for arm in ("A", "B"):
                stats = result["arms"][arm]
                if stats["net_return_pct"] is not None:
                    add(
                        f"模拟账户 {arm}",
                        f"净收益 {stats['net_return_pct']:.4f}%，买入 {stats['buys']} 次",
                        "arms",
                    )
        if result.get("comparison"):
            compare = result["comparison"]
            if compare.get("first_divergence"):
                add("首次分歧", str(compare["first_divergence"]), "comparison")
            if result.get("scope"):
                add("研究范围", str(result["scope"]), "comparison")
        elif "audit" in refs:
            add("已核对信号数", str(result["audit"]["signals"]), "audit")
        elif "score" in refs:
            add("指标结果", "查看逐日分档及覆盖", "score")
    return {
        "result_id": result_id,
        "kind": row["kind"],
        "facts": facts[:24],
        "issues": result.get("issues", []),
        "evaluation_at": stamp(evaluation_at) if evaluation_at else row["evaluation_at"],
    }


def _review_at(home: Path, owner: str, row: Data, refs: Data, at: datetime) -> Data:
    if not row["decision_at"] or not row["evaluation_at"]:
        raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
    decision = datetime.fromisoformat(row["decision_at"])
    if not decision < at <= datetime.fromisoformat(row["evaluation_at"]):
        raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
    with transaction(home) as db:
        plan = Plan.model_validate_json(
            encode(evidence_record(db, owner, refs["original"])["content"])
        )
        frame = Snapshot.model_validate_json(
            encode(evidence_record(db, owner, refs["snapshot"])["content"])
        )
    if frame.trade_date != at.astimezone(CN).date():
        raise RecordError("HISTORICAL_SCOPE_UNAVAILABLE", 422)
    known = [
        quote
        for quote in frame.rows
        if quote.available_at is not None
        and quote.event_time <= at
        and quote.available_at <= at
    ]
    return review_plan(
        plan, frame.model_copy(update={"as_of": at, "rows": known}), decision_at=decision
    )
