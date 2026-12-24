"""单主流程，复用已授权的 T01–T04 和独立校验器 T05。"""

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    task_record,
    transaction,
)
from ..agent.controller import interpret, verify_explanation
from ..application.market import MarketService, _save
from ..application.plans import create_plan
from ..domain.market import CN
from ..domain.plans import Create, Plan, Query, RecordError
from ..reports.offline import render
from ..storage import local_path
from ..tools.find_research import find_research
from ..tools.verify_result import make_candidate, verify_result
from .state import ReviewSpec, ReviewState
from .store import RunStore, _release


def _has_observation(claim: Data) -> bool:
    """收盘前也可交付已核实的条件轨迹，盘后完全缺数仍然失败。"""
    if claim["kind"] != "verdict":
        return claim["kind"] in ("original", "comparison")
    values = claim["values"]
    if values["verdict"] != "INSUFFICIENT":
        # PENDING 由原计划的观察窗口及评价截止点共同证明。
        return True
    return any(
        check["actual"] is not None
        for key in ("trigger", "invalidate")
        for check in (values[key] or {}).get("checks", [])
    )


class ReviewWorkflow:
    """一次运行只绑定一个任务。检查点丢失时可由已提交的步骤回执重放。"""

    runner = "plan"

    def __init__(self, store: RunStore) -> None:
        self.store = store

    def _task(self) -> Data:
        with transaction(self.store.home) as db:
            return task_record(db, self.store.owner, self.store.id)

    def _resolve(self, state: ReviewState) -> ReviewState:
        task = self._task()
        if not task["plan_version_id"]:
            # 选择先由 D02 在业务库按 wait_id 记录。图恢复时重新检查，不信任外部答案。
            interrupt({"wait_id": task["wait_id"], "reason": "AMBIGUOUS"})
            task = self._task()
        vid = task["plan_version_id"]
        if not vid or vid not in task["candidates"]:
            raise RecordError("NOT_A_CANDIDATE", 403)
        return {"plan_version_id": vid}

    def _original(self, state: ReviewState, attempt: int) -> str:
        store = self.store
        task = self._task()
        cutoff = task["created_at"] if task["mode"] == "RECONSTRUCTION" else task["decision_at"]
        lookup = find_research(
            store.home,
            store.owner,
            Query(plan_version_id=state["plan_version_id"]),
            as_of=datetime.fromisoformat(cutoff),
            mode=task["mode"],
        )
        if lookup["resolution"] != "MATCH":
            raise RecordError("MISSING_ORIGINAL")
        ref = lookup["evidence_ids"][0]
        with transaction(store.home, write=True) as db:
            evidence_record(db, store.owner, ref)
            store.receipt(db, "original", attempt, ref)
        return ref

    def _call(self, step: str, state: ReviewState, attempt: int) -> str:
        if step == "original":
            return self._original(state, attempt)
        store = self.store
        spec = store.spec
        if step in ("decision", "snapshot"):
            args = {
                "scope_ref": state["plan_version_id"],
                "dataset": spec.dataset,
                "trade_date": (
                    spec.decision_date if step == "decision" else spec.trade_date
                ).isoformat(),
            }
        elif step == "compare":
            args = {
                "original_ref": spec.original_ref,
                "quotes_ref": state["snapshot"],
                "comparison_ref": spec.comparison_ref,
            }
        elif step == "review":
            args = {
                "plan_version_id": state["plan_version_id"],
                "evaluation_ref": state["snapshot"],
                "metrics_ref": state["compare"],
            }
        else:
            raise RecordError("UNKNOWN_TOOL", 403)

        def commit(db: sqlite3.Connection, ref: str) -> None:
            store.receipt(db, step, attempt, ref)

        service = MarketService(
            store.home, store.owner, store.clock, store.settings, on_commit=commit
        )
        return service.execute(store.id, step, encode(args))["evidence_ids"][0]

    async def _tool(self, step: str, state: ReviewState) -> ReviewState:
        store = self.store
        if step == "decision" and store.spec.decision_date is None:
            return {}
        while True:
            try:
                ref, attempt = store.reserve(step)
            except RecordError as exc:
                if exc.code == "LEASE_LOST":
                    raise
                return {"stop": exc.code}
            if ref:
                return {step: ref}
            try:
                remaining = (store.deadline - store.clock.now()).total_seconds()
                ref = await asyncio.wait_for(
                    asyncio.to_thread(self._call, step, state, attempt), remaining
                )
                return {step: ref}
            except (RecordError, TimeoutError) as exc:
                code = exc.code if isinstance(exc, RecordError) else "TOOL_TIMEOUT"
                completed = store.error(step, attempt, code)
                if completed:
                    return {step: completed}
                if code == "SOURCE_UNAVAILABLE" and attempt < 2:
                    continue
                return {"stop": code}

    async def _interpret(self, state: ReviewState) -> ReviewState:
        store = self.store
        refs = {
            k: state[k]
            for k in ("original", "decision", "snapshot", "compare", "review")
            if state.get(k)
        }
        with transaction(store.home) as db:
            task = task_record(db, store.owner, store.id)
            content = {"refs": refs, "claims": make_candidate(db, store.owner, refs)}
        proposal = await interpret(store, task, refs, content["claims"])
        if proposal:
            content["agent"] = proposal
        with transaction(store.home, write=True) as db:
            store.guard(db)
            now = stamp(store.clock.now())
            ref = _save(db, store.owner, task, "CANDIDATE", content, list(refs.values()), now)
            record_event(db, store.id, "CHECKING", "verify", now)
        return {"candidate": ref}

    def _verify(self, state: ReviewState) -> ReviewState:
        store = self.store
        with transaction(store.home) as db:
            task = task_record(db, store.owner, store.id)
            candidate = evidence_record(db, store.owner, state["candidate"])
            if candidate["quality"] != "CANDIDATE" or candidate["task_id"] != store.id:
                raise RecordError("CITATION_MISMATCH")
            content = candidate["content"]
            refs = content["refs"]
            if any(state.get(k) != v for k, v in refs.items()):
                raise RecordError("CITATION_MISMATCH")
            result = verify_result(db, store.owner, task, refs, content["claims"])
            if result["decision"] == "REPAIR":
                fixed = verify_result(
                    db, store.owner, task, refs, result["claims"] + result["repairs"]
                )
                fixed["issues"] = sorted(set(fixed["issues"] + result["issues"]))
                fixed["repaired"] = True
                result = fixed
            result["references"] = refs
            if "agent" in content:
                result["agent"] = verify_explanation(db, store, task, result, content["agent"])
        with transaction(store.home, write=True) as db:
            store.guard(db)
            ref = _save(
                db,
                store.owner,
                task,
                "T05",
                result,
                [state["candidate"]],
                stamp(store.clock.now()),
            )
        return {"verified": ref}

    def _publish(self, state: ReviewState) -> ReviewState:
        store = self.store
        with transaction(store.home, write=True) as db:
            store.guard(db)
            task = task_record(db, store.owner, store.id)
            check = evidence_record(db, store.owner, state["verified"])
            if (
                check["task_id"] != store.id
                or check["quality"] != "T05"
                or check["parents"] != [state["candidate"]]
            ):
                raise RecordError("CITATION_MISMATCH")
            verified = check["content"]
            for name, ref in verified["references"].items():
                if state.get(name) != ref:
                    raise RecordError("CITATION_MISMATCH")
                evidence_record(db, store.owner, ref)
            reason = state.get("stop")
            if not any(_has_observation(c) for c in verified["claims"]):
                raise RecordError(reason or "NO_VERIFIABLE_RESULT")
            partial = bool(
                reason
                or verified["issues"]
                or task["mode"] == "RECONSTRUCTION"
                or any(code.startswith("INCOMPLETE_") for code in verified["warnings"])
                or any(
                    c["kind"] == "verdict"
                    and c["values"]["verdict"] in ("PENDING", "INSUFFICIENT")
                    for c in verified["claims"]
                )
            )
            status = "PARTIAL" if partial else "COMPLETED"
            now = stamp(store.clock.now())
            draft = None
            if store.spec.next_draft and not partial:
                source = evidence_record(db, store.owner, state["original"])["content"]
                plan = Plan.model_validate_json(encode(source))
                # 下一张卡只继承名单，不把过期的触发时点或判断带入下一日。
                card = Plan(
                    trade_date=store.clock.now().astimezone(CN).date(),
                    topic=plan.topic,
                    members=[m for m in plan.members if m.group_key == store.spec.original_ref],
                    thesis="复核原组后继续观察，条件待补充",
                    observe_window="待指定",
                    original_text="由已核验报告生成的未采纳观察草稿",
                )
                draft = create_plan(
                    db, store.owner, now, Create(plan=card, source_task_id=store.id)
                )
            report = render(task, verified, reason)
            rid = str(uuid4())
            db.execute(
                """INSERT INTO result(id,task_id,report,report_digest,verification_json,next_draft_id,created_at)
                VALUES(?,?,?,?,?,?,?)""",
                (
                    rid,
                    store.id,
                    report,
                    digest(report),
                    encode(verified),
                    draft["plan_version_id"] if draft else None,
                    now,
                ),
            )
            for claim in verified["claims"]:
                cid = str(uuid4())
                db.execute(
                    "INSERT INTO claim VALUES(?,?,?,?)",
                    (cid, rid, claim["kind"], encode(claim)),
                )
                db.executemany(
                    "INSERT INTO claim_evidence VALUES(?,?)", [(cid, r) for r in claim["refs"]]
                )
            record_event(
                db,
                store.id,
                status,
                "publish",
                now,
                reason or ("EVIDENCE_LIMITED" if partial else None),
            )
            _release(db, store.id)
        return {}

    def _graph(self, saver: AsyncSqliteSaver):
        graph = StateGraph(ReviewState)
        graph.add_node("resolve_plan", self._resolve)
        graph.add_edge(START, "resolve_plan")
        sequence = ["original", "decision", "snapshot", "compare", "review"]

        def node(step: str):
            async def execute(state: ReviewState) -> ReviewState:
                return await self._tool(step, state)

            return execute

        def route(next_node: str):
            def select(state: ReviewState) -> str:
                if state.get("stop"):
                    return "interpret" if state.get("compare") else END
                return next_node

            return select

        graph.add_edge("resolve_plan", "run_original")
        for i, key in enumerate(sequence):
            graph.add_node("run_" + key, node(key))
            target = "interpret" if i == len(sequence) - 1 else "run_" + sequence[i + 1]
            graph.add_conditional_edges("run_" + key, route(target))
        graph.add_node("interpret", self._interpret)
        graph.add_node("verify", self._verify)
        graph.add_node("publish", self._publish)
        graph.add_edge("interpret", "verify")
        graph.add_edge("verify", "publish")
        graph.add_edge("publish", END)
        return graph.compile(checkpointer=saver)

    async def _invoke(self) -> None:
        store = self.store
        # 首次执行和重启共用同一个校验入口。只认已提交回执中的证据。
        with transaction(store.home) as db:
            receipts = {
                r[0]: r[1]
                for r in db.execute(
                    "SELECT step_key,output_ref FROM step_run WHERE task_id=? AND status='DONE'",
                    (store.id,),
                )
            }
            for step, ref in receipts.items():
                evidence = evidence_record(db, store.owner, ref)
                if step != "original" and evidence["task_id"] != store.id:
                    raise RecordError("CITATION_MISMATCH")
                if step in ("snapshot", "decision"):
                    snapshot = db.execute(
                        "SELECT content_digest FROM snapshot WHERE id=? AND task_id=?",
                        (ref, store.id),
                    ).fetchone()
                    if not snapshot or snapshot[0] != evidence["digest"]:
                        raise RecordError("SNAPSHOT_CHANGED")
        for suffix in ("", "-wal", "-shm", "-journal"):
            local_path(store.home, Path("checkpoints.sqlite" + suffix))
        config = {"configurable": {"thread_id": store.thread_id}}
        async with AsyncSqliteSaver.from_conn_string(
            str(store.home / "checkpoints.sqlite")
        ) as saver:
            graph = self._graph(saver)
            current = await graph.aget_state(config)
            request = None
            if not current.values:
                request = {"task_id": store.id, "input_digest": store.fingerprint}
            elif (
                current.values.get("input_digest") != store.fingerprint
                or current.values.get("task_id") != store.id
                or any(
                    current.values.get(key) and current.values[key] != receipts.get(key)
                    for key in ("original", "decision", "snapshot", "compare", "review")
                )
                or (
                    current.values.get("plan_version_id")
                    and current.values["plan_version_id"] != self._task()["plan_version_id"]
                )
            ):
                raise RecordError("VERSION_CONFLICT")
            elif current.interrupts:
                selected = self._task()["plan_version_id"]
                if not selected:
                    store.release("WAITING", "resolve_plan", "AMBIGUOUS")
                    return
                request = Command(resume=selected)
            elif not current.next:
                if current.values.get("stop"):
                    store.release("FAILED", "stopped", current.values["stop"])
                    return
                raise RecordError("CHECKPOINT_CONFLICT")
            output = await graph.ainvoke(request, config, durability="sync")
            if output.get("__interrupt__"):
                store.release("WAITING", "resolve_plan", "AMBIGUOUS")
            elif output.get("stop"):
                store.release("FAILED", "stopped", output["stop"])

    async def run(self, spec: ReviewSpec | None = None) -> Data:
        """运行、等待或恢复。未预期的中断保留可重试状态并向调用方抛出。"""
        store = self.store
        if not store.claim(spec, runner=self.runner):
            return store.status()
        invocation = asyncio.create_task(self._invoke())
        try:
            while not invocation.done():
                done, _ = await asyncio.wait({invocation}, timeout=10)
                if not done:
                    await asyncio.to_thread(store.renew)
            await invocation
        except RecordError as exc:
            if exc.code != "LEASE_LOST":
                store.release("FAILED", "blocked", exc.code)
        except BaseException:
            store.release("QUEUED", "interrupted", "RUN_INTERRUPTED")
            raise
        finally:
            if not invocation.done():
                invocation.cancel()
                await asyncio.gather(invocation, return_exceptions=True)
        return store.status()
