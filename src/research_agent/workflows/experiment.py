"""experiment-v1。图只保留任务和回执，按完整业务步骤恢复。"""

import asyncio
import json
from pathlib import Path
from time import monotonic
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    transaction,
)
from ..adapters.research_sources import inputs, read_blob, write_blob
from ..agent.experiment import context, investigate
from ..application.experiments import version
from ..application.trades import save_evidence
from ..domain.experiments import implementation
from ..domain.plans import RecordError
from ..reports.experiment import account_parquet, build, render
from ..storage import local_path
from ..tools.run_experiment import Experiment
from .review import ReviewWorkflow
from .store import RunStore, _release


class ExperimentState(TypedDict):
    task_id: str
    input_digest: str
    refs: dict[str, str]


def artifact(store: RunStore, ref: str, step: str) -> Data:
    """校验步骤证据和文件摘要，拒绝跨任务引用。"""
    with transaction(store.home) as db:
        row = evidence_record(db, store.owner, ref)
        if (
            row["task_id"] != store.id
            or row["quality"] != "EXP_STEP"
            or row["content"]["step"] != step
        ):
            raise RecordError("CITATION_MISMATCH")
    return json.loads(read_blob(store.home, row["content"]["blob"], "artifacts/experiment"))


class ExperimentWorkflow(ReviewWorkflow):
    """沿用原有领取、预算、租约续期、取消及终态规则。"""

    runner = "experiment"

    def _check(self) -> None:
        s = self.store
        if s.clock.now() >= s.deadline:
            raise RecordError("BUDGET_EXHAUSTED")
        if monotonic() >= self.next_check:
            self.next_check = monotonic() + 0.2
            with transaction(s.home) as db:
                lease = db.execute(
                    "SELECT lease_token FROM workflow_run WHERE task_id=?", (s.id,)
                ).fetchone()
                if lease[0] != s.token:
                    raise RecordError("LEASE_LOST")

    def _run_step(self, step: str) -> str:
        s = self.store
        ref, attempt = s.reserve(step)
        if ref:
            self.prior[step] = artifact(s, ref, step)
            return ref
        value = self.engine.run(step, self.prior)
        key = write_blob(s.home, encode(value).encode(), "artifacts/experiment")
        with transaction(s.home, write=True) as db:
            ref = save_evidence(
                db,
                s.owner,
                stamp(s.clock.now()),
                "EXP_STEP",
                {"step": step, "blob": key},
                parents=(self.v["manifest_ref"],),
                task_id=s.id,
            )
            s.receipt(db, step, attempt, ref)
        self.prior[step] = value
        return ref

    def _steps(self) -> list[str]:
        stages = ["manifest", "scores"]
        if self.v["template"] != "BREADTH_GROUP":
            stages.append("audit")
        if self.v["template"] == "BREADTH_AB":
            stages += ["arm_A", "arm_B"] + [f"control_{n:03d}" for n in range(0, 500, 50)]
        return stages + ["aggregate", "verify"]

    def _publish_experiment(self, refs: dict[str, str], agent: Data) -> None:
        s = self.store
        now = stamp(s.clock.now())
        out = build(self.v, self.prior, agent)
        if "arms" in out:
            out["account_file"] = write_blob(
                s.home, account_parquet(self.prior, self.v["id"]), "artifacts/experiment"
            )
        rid = str(uuid4())
        with transaction(s.home, write=True) as db:
            s.guard(db)
            if s.clock.now() >= s.deadline:
                raise RecordError("BUDGET_EXHAUSTED")
            record_event(db, s.id, "CHECKING", "verify", now)
            claims = []
            out["references"] = {}
            for fact, stage in (
                ("score", "scores"),
                ("audit", "audit"),
                ("arms", "arm_A"),
                ("comparison", "aggregate"),
            ):
                if fact not in out:
                    continue
                parents = [refs[stage]]
                if fact == "arms":
                    parents.append(refs["arm_B"])
                if fact == "comparison":
                    parents = list(refs.values())
                content = {
                    "metric": fact,
                    "values": out[fact],
                    "method": out["spec"]["method"],
                    "window": out["spec"]["window"],
                    "scope": out["scope"],
                    "manifest": out["spec"]["manifest_digest"],
                }
                ref = save_evidence(
                    db, s.owner, now, "EXP_FACT", content, task_id=s.id, parents=tuple(parents)
                )
                out["references"][fact] = ref
                claims.append((str(uuid4()), fact, ref))
            md = render(out)
            db.execute(
                "INSERT INTO result VALUES(?,?,?,?,?,NULL,?)",
                (rid, s.id, md, digest(md), encode(out), now),
            )
            for cid, fact, ref in claims:
                db.execute(
                    "INSERT INTO claim VALUES(?,?,?,?)", (cid, rid, fact, encode(out[fact]))
                )
                db.execute("INSERT INTO claim_evidence VALUES(?,?)", (cid, ref))
            record_event(db, s.id, "PARTIAL" if out["issues"] else "COMPLETED", "publish", now)
            _release(db, s.id)

    async def _invoke(self) -> None:
        s = self.store
        with transaction(s.home) as db:
            self.v = version(db, s.owner, s.spec.experiment_version_id)
            if (
                self.v["spec"]["implementation"] != implementation()
                or self.v["spec_digest"] != s.spec.confirmed_digest
            ):
                raise RecordError("FROZEN_INPUT_CONFLICT")
            receipts = dict(
                db.execute(
                    "SELECT step_key,output_ref FROM step_run WHERE task_id=? AND status='DONE'",
                    (s.id,),
                )
            )
        data = await asyncio.to_thread(inputs, s.home, self.v["manifest"])
        self.next_check = 0
        self.engine = Experiment(data, self.v["spec"], self._check)
        self.prior = {}
        stages = self._steps()
        graph = StateGraph(ExperimentState)

        async def calculate(state: ExperimentState) -> Data:
            refs = dict(state["refs"])
            step = next(k for k in stages if k not in refs)
            if step == "arm_A" and not (
                self.prior["audit"]["verified"] and self.prior["scores"]["verified"]
            ):
                # 基准对账有差异时只出审计报告，保留差异证据。
                step = "aggregate"
            ref = await asyncio.to_thread(self._run_step, step)
            refs[step] = ref
            return {"refs": refs}

        def route(state: ExperimentState) -> str:
            if "verify" in state["refs"]:
                return "publish"
            if "aggregate" in state["refs"]:
                return "verify"
            return "calculate"

        async def verify(state: ExperimentState) -> Data:
            ref = await asyncio.to_thread(self._run_step, "verify")
            return {"refs": {**state["refs"], "verify": ref}}

        async def publish(state: ExperimentState) -> Data:
            agent = await investigate(s, context(self.prior))
            await asyncio.to_thread(self._publish_experiment, state["refs"], agent)
            return {}

        graph.add_node("calculate", calculate)
        graph.add_node("verify", verify)
        graph.add_node("publish", publish)
        graph.add_edge(START, "calculate")
        graph.add_conditional_edges("calculate", route)
        graph.add_edge("verify", "publish")
        graph.add_edge("publish", END)
        cfg = {"configurable": {"thread_id": s.thread_id}, "recursion_limit": 40}
        path = local_path(s.home, Path("checkpoints.sqlite"))
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            app = graph.compile(checkpointer=saver)
            current = await app.aget_state(cfg)
            request = None
            if current.values:
                if (
                    current.values.get("input_digest") != s.fingerprint
                    or current.values.get("task_id") != s.id
                    or not current.next
                ):
                    raise RecordError("CHECKPOINT_CONFLICT")
                for step, ref in current.values.get("refs", {}).items():
                    if step not in stages or receipts.get(step) != ref:
                        raise RecordError("CHECKPOINT_CONFLICT")
                    self.prior[step] = await asyncio.to_thread(artifact, s, ref, step)
            elif receipts:
                raise RecordError("CHECKPOINT_CONFLICT")
            else:
                request = {"task_id": s.id, "input_digest": s.fingerprint, "refs": {}}
            await app.ainvoke(request, cfg, durability="sync")
