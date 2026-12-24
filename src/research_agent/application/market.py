"""D03 以任务授权为边界，把快照、统计、条件轨迹与原始证据关联。"""

import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    stamp,
    task_record,
    transaction,
)
from ..clock import Clock
from ..domain.market import CompareRequest, ReviewRequest, Snapshot, SnapshotRequest, close_at
from ..domain.plans import Member, Plan, RecordError
from ..samples import load_sample
from ..settings import Settings
from ..tools.compare_groups import compare_groups
from ..tools.get_snapshot import get_snapshot, manifest
from ..tools.review_plan import review_plan

OPERATIONS = ("snapshot", "decision", "compare", "review")


def preview_a01(settings: Settings) -> Data:
    """离线重放 A01 输入，不写入个人研究库，也不读取预期答案。"""
    sample = load_sample(settings, "a01")
    plan = Plan(
        trade_date=sample.sample_date,
        topic="机器人",
        thesis="核对原组",
        original_text="合成示例重建",
        observe_window=sample.evaluation_date.isoformat(),
        members=[
            Member(symbol=s, group_key="机器人", inclusion_reason="原梯队")
            for s in sample.original_members
        ],
    )
    frame = get_snapshot(
        settings,
        SnapshotRequest(dataset="a01", scope_ref="original", trade_date=sample.evaluation_date),
        scope_ref="original",
        symbols=sample.original_members,
        as_of=close_at(sample.evaluation_date),
        purpose="RECONSTRUCTION",
    )
    result = compare_groups(
        plan,
        frame,
        CompareRequest(quotes_ref="a01", original_ref="机器人", comparison_ref="a01:reason"),
    )
    return {
        "snapshot": manifest(frame),
        "metrics": result,
        "review": review_plan(plan, frame, decision_at=None),
    }


def _load_plan(db: sqlite3.Connection, owner: str, task: Data) -> tuple[Plan, str]:
    if task["status"] != "QUEUED":
        raise RecordError("UNRESOLVED_TASK")
    row = db.execute(
        """SELECT evidence_id,origin FROM plan_version
        WHERE id=? AND owner_id=?""",
        (task["plan_version_id"], owner),
    ).fetchone()
    if not row or (row["origin"] == "RECONSTRUCTION") != (task["mode"] == "RECONSTRUCTION"):
        raise RecordError("PLAN_SCOPE_MISMATCH", 403)
    record = evidence_record(db, owner, row["evidence_id"])
    return Plan.model_validate_json(encode(record["content"])), row["evidence_id"]


def _read(db: sqlite3.Connection, owner: str, task_id: str, ref: str, kind: str) -> Data:
    record = evidence_record(db, owner, ref)
    if record["task_id"] != task_id or record["quality"] != kind:
        raise RecordError("REFERENCE_SCOPE_MISMATCH", 403)
    return record["content"]


def _save(
    db: sqlite3.Connection,
    owner: str,
    task: Data,
    kind: str,
    content: Data,
    parents: list[str],
    now: str,
) -> str:
    raw = encode(content)
    fingerprint = digest(raw)
    ref = str(uuid5(NAMESPACE_URL, encode([owner, task["id"], kind, parents, fingerprint])))
    existing = db.execute("SELECT id FROM evidence WHERE id=?", (ref,)).fetchone()
    if existing:
        _read(db, owner, task["id"], ref, kind)
        return ref
    db.execute(
        """INSERT INTO evidence
        (id,owner_id,task_id,locator_json,content_json,digest,visibility,quality,created_at)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            ref,
            owner,
            task["id"],
            encode({"tool": kind, "version": "1"}),
            raw,
            fingerprint,
            "RETROSPECTIVE" if task["mode"] == "RECONSTRUCTION" else "LOCAL",
            kind,
            now,
        ),
    )
    db.executemany(
        "INSERT INTO evidence_edge(child_id,parent_id) VALUES(?,?)",
        [(ref, parent) for parent in parents],
    )
    return ref


def _result(tool: str, ref: str, data: Data, status: str = "OK") -> Data:
    return {
        "tool": tool,
        "tool_version": "1",
        "status": status,
        "data": data,
        "evidence_ids": [ref],
        "warnings": data.get("warnings", []),
    }


class MarketService:
    """单任务行情与计算服务。身份、时钟和来源由本地应用注入。"""

    def __init__(
        self,
        home: Path,
        owner: str,
        clock: Clock,
        settings: Settings,
        *,
        on_commit: Callable[[sqlite3.Connection, str], None] | None = None,
    ) -> None:
        self.home = home
        self.owner = owner
        self.clock = clock
        self.settings = settings
        self.on_commit = on_commit

    def _commit(self, db: sqlite3.Connection, task: Data, ref: str) -> None:
        # 在工具事务内最后校验执行权，取消后的迟到写入随事务一起回滚。
        if self.on_commit is not None:
            self.on_commit(db, ref)
        elif (
            db.execute("SELECT 1 FROM schema_migrations WHERE version=4").fetchone()
            and db.execute(
                "SELECT 1 FROM workflow_run WHERE task_id=?", (task["id"],)
            ).fetchone()
        ):
            raise RecordError("WORKFLOW_MANAGED")

    def execute(self, task_id: str, operation: str, payload: str) -> Data:
        """执行一次受控工具调用，重复提交相同输入沿用原结果。

        Raises:
            RecordError: 来源、用途、时点、版本或引用校验失败。
            ValueError: 工具参数不符合契约。
        """
        with transaction(self.home) as db:
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone():
                raise RecordError("INIT_REQUIRED", 503)
            task = task_record(db, self.owner, task_id)
            if self.on_commit is not None and task["status"] == "RUNNING":
                task = {**task, "status": "QUEUED"}
            plan, plan_evidence = _load_plan(db, self.owner, task)
        if operation in ("snapshot", "decision"):
            return self._snapshot(
                task,
                plan,
                plan_evidence,
                operation,
                SnapshotRequest.model_validate_json(payload),
            )
        if operation == "compare":
            return self._compare(
                task, plan, plan_evidence, CompareRequest.model_validate_json(payload)
            )
        if operation == "review":
            return self._review(
                task, plan, plan_evidence, ReviewRequest.model_validate_json(payload)
            )
        raise RecordError("UNKNOWN_COMMAND", 422)

    def _snapshot(
        self, task: Data, plan: Plan, original: str, op: str, req: SnapshotRequest
    ) -> Data:
        if op == "decision" and task["mode"] != "ADOPTED":
            raise RecordError("RETROSPECTIVE_ONLY", 403)
        purpose = (
            "DECISION"
            if op == "decision"
            else ("RECONSTRUCTION" if task["mode"] == "RECONSTRUCTION" else "EVALUATION")
        )
        cutoff = datetime.fromisoformat(
            task["decision_at" if op == "decision" else "evaluation_at"]
        )
        if cutoff > self.clock.now():
            raise RecordError("CUTOFF_NOT_REACHED", 422)
        frame = get_snapshot(
            self.settings,
            req,
            scope_ref=task["plan_version_id"],
            symbols=[m.symbol for m in plan.members],
            purpose=purpose,
            as_of=cutoff,
        )
        info = manifest(frame)
        now = stamp(self.clock.now())
        content = frame.model_dump(mode="json", exclude_none=False)
        # 授权外字段即使为空也不进入证据或外部工具上下文。
        for row in content["rows"]:
            for name in list(row):
                if row[name] is None and name != "available_at":
                    del row[name]
        with transaction(self.home, write=True) as db:
            ref = _save(db, self.owner, task, "T02", content, [original], now)
            db.execute(
                """INSERT INTO snapshot(id,task_id,source_id,purpose,trade_date,as_of,
                ingested_at,adjustment,schema_version,content_digest,manifest_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                (
                    ref,
                    task["id"],
                    req.dataset,
                    purpose,
                    req.trade_date.isoformat(),
                    stamp(cutoff),
                    now,
                    frame.rows[0].adjustment if frame.rows else None,
                    "1",
                    digest(encode(content)),
                    encode(info),
                ),
            )
            self._commit(db, task, ref)
        status = "PARTIAL" if info["missing_symbols"] else "OK" if frame.rows else "EMPTY"
        return _result("T02", ref, {"snapshot_ref": ref, **info}, status)

    def _frame(self, db: sqlite3.Connection, task: Data, ref: str) -> Snapshot:
        content = _read(db, self.owner, task["id"], ref, "T02")
        frame = Snapshot.model_validate_json(encode(content))
        purpose = "EVALUATION" if task["mode"] == "ADOPTED" else "RECONSTRUCTION"
        if (
            frame.purpose != purpose
            or frame.scope_ref != task["plan_version_id"]
            or stamp(frame.as_of) != task["evaluation_at"]
        ):
            raise RecordError("SNAPSHOT_PURPOSE_MISMATCH", 403)
        return frame

    def _compare(self, task: Data, plan: Plan, original: str, req: CompareRequest) -> Data:
        with transaction(self.home) as db:
            frame = self._frame(db, task, req.quotes_ref)
        result = compare_groups(plan, frame, req)
        content = {"request": req.model_dump(mode="json"), "result": result}
        with transaction(self.home, write=True) as db:
            ref = _save(
                db,
                self.owner,
                task,
                "T03",
                content,
                [original, req.quotes_ref],
                stamp(self.clock.now()),
            )
            self._commit(db, task, ref)
        partial = any(
            g is not None
            and (not g["n_total"] or any(n != g["n_total"] for n in g["denominators"].values()))
            for g in (result["original"], result["comparison"])
        )
        return _result(
            "T03", ref, {"metrics_ref": ref, **result}, "PARTIAL" if partial else "OK"
        )

    def _review(self, task: Data, plan: Plan, original: str, req: ReviewRequest) -> Data:
        if req.plan_version_id != task["plan_version_id"]:
            raise RecordError("PLAN_SCOPE_MISMATCH", 403)
        with transaction(self.home) as db:
            frame = self._frame(db, task, req.evaluation_ref)
            metrics = _read(db, self.owner, task["id"], req.metrics_ref, "T03")
            if metrics["request"]["quotes_ref"] != req.evaluation_ref:
                raise RecordError("SNAPSHOT_MISMATCH", 409)
        decision = datetime.fromisoformat(task["decision_at"]) if task["decision_at"] else None
        result = review_plan(plan, frame, decision_at=decision)
        content = {"request": req.model_dump(mode="json"), "result": result}
        now = stamp(self.clock.now())
        with transaction(self.home, write=True) as db:
            ref = _save(
                db,
                self.owner,
                task,
                "T04",
                content,
                [original, req.evaluation_ref, req.metrics_ref],
                now,
            )
            prior = db.execute(
                "SELECT id FROM plan_review WHERE task_id=?", (task["id"],)
            ).fetchone()
            if prior and prior["id"] != ref:
                raise RecordError("REVIEW_ALREADY_FROZEN")
            if not prior:
                db.execute(
                    """INSERT INTO plan_review
                    (id,task_id,plan_version_id,evaluation_snapshot_id,metrics_ref,verdict,created_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        ref,
                        task["id"],
                        req.plan_version_id,
                        req.evaluation_ref,
                        req.metrics_ref,
                        result["verdict"],
                        now,
                    ),
                )
            self._commit(db, task, ref)
        return _result(
            "T04",
            ref,
            {"review_ref": ref, **result},
            "PARTIAL" if result["verdict"] in ("INSUFFICIENT", "PENDING") else "OK",
        )
