"""单笔复核图。封存决策、核算执行、独立核验和发布分别有持久化边界。"""

from datetime import datetime
from pathlib import Path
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
from ..agent.investigation import Investigation
from ..application.trades import save_evidence
from ..domain.plans import RecordError
from ..reports.trade import focus_text, render
from ..storage import local_path
from ..tools.review_trade import events_as_of, reconcile_fees, review_trade
from ..tools.trade_checks import conditions, points
from ..tools.verify_trade import verify_trade
from .review import ReviewWorkflow
from .store import _release


def _comparison(value: Data) -> str:
    if not value:
        return "本次未执行对照。"
    if value.get("kind") == "CASH":
        return "假设不参与，新增交易损益为 0 元，不计入实际账目。"
    if value.get("kind") == "PRICE_ONLY":
        return f"原候选 {value['symbol']} 区间价格变化 {value['change_pct']}%。未证明同等资金、费用与成交条件，不推算可得收益。"
    return "候选不在原范围或缺少匹配报价，无法核实替代结果。"


class TradeWorkflow(ReviewWorkflow):
    """复用主工作流的领取、续租、取消和中断处理。"""

    runner = "trade"

    def _inputs(self) -> None:
        s = self.store
        self.task = self._task()
        binding = self.task["binding"]
        if not binding:
            raise RecordError("UNRESOLVED_BINDING")
        with transaction(s.home) as db:
            source = db.execute(
                "SELECT evidence_id FROM trade_version WHERE id=? AND owner_id=?",
                (s.spec.trade_version_id, s.owner),
            ).fetchone()
            if not source:
                raise RecordError("TRADE_NOT_FOUND", 404)
            self.source_ref = source[0]
            trade = evidence_record(db, s.owner, self.source_ref)
            scope = evidence_record(db, s.owner, binding["scope_ref"])["content"]
            if trade["digest"] != scope["source_digest"] or trade["quality"] != "TRADE_VERSION":
                raise RecordError("EVIDENCE_CHANGED")
            self.trade = trade["content"]
            ctx = {}
            if scope.get("context_ref"):
                frozen = evidence_record(db, s.owner, scope["context_ref"])
                if frozen["task_id"] != s.id or frozen["quality"] != "TRADE_CONTEXT":
                    raise RecordError("FROZEN_INPUT_CONFLICT")
                ctx = frozen["content"]
            self.ctx = ctx
            self.constraints = (
                evidence_record(db, s.owner, ctx["constraint_ref"])["content"]
                if ctx.get("constraint_ref")
                else None
            )
            self.plan = ctx.get("plans", {}).get(binding["plan_version_id"], {})
            groups = self.plan.get("groups", {})
            self.group = s.spec.group or (next(iter(groups)) if len(groups) == 1 else None)
            choice = db.execute(
                "SELECT answer_ref FROM task_wait WHERE task_id=? AND kind='GROUP_SELECTION'",
                (s.id,),
            ).fetchone()
            if choice:
                self.group = evidence_record(db, s.owner, choice[0])["content"][
                    "selected_group"
                ]
            self.parent_decision = None
            if ctx.get("parent_decision_ref"):
                parent = evidence_record(db, s.owner, ctx["parent_decision_ref"])
                if (
                    parent["task_id"] != self.task["parent_task_id"]
                    or parent["quality"] != "TRADE_DECISION_SEAL"
                ):
                    raise RecordError("FROZEN_INPUT_CONFLICT")
                self.parent_decision = parent["content"]["decision"]
                self.group = self.parent_decision.get("group")
        self.members = groups.get(self.group, [])
        if not groups:
            self.members = ctx.get("members", [])
        self.loop = Investigation(s)

    def _save(self, step: str, content: Data, parents: list[str]) -> str:
        s = self.store
        old, attempt = s.reserve(step)
        if old:
            return old
        with transaction(s.home, write=True) as db:
            ref = save_evidence(
                db,
                s.owner,
                stamp(s.clock.now()),
                "TRADE_" + step.upper(),
                content,
                task_id=s.id,
                parents=tuple(dict.fromkeys(parents)),
            )
            s.receipt(db, step, attempt, ref)
            return ref

    def _read(self, ref: str, step: str) -> Data:
        s = self.store
        with transaction(s.home) as db:
            item = evidence_record(db, s.owner, ref)
            if item["task_id"] != s.id or item["quality"] != "TRADE_" + step.upper():
                raise RecordError("CHECKPOINT_CONFLICT")
            return item["content"]

    async def _seal(self, state: dict) -> dict:
        """该节点只从冻结决策资料构造工具输入，不接收执行事件、收益和原始问题。"""
        task = self.task
        ctx = self.ctx
        if self.parent_decision:
            saved = dict(
                decision=self.parent_decision, steps=[], calls=0, focus=None, status="MODEL_OFF"
            )
            return {
                **state,
                "decision_ref": self._save(
                    "decision_seal", saved, [ctx["parent_decision_ref"]]
                ),
            }
        at = task["decision_at"]
        groups = self.plan.get("groups", {})
        quotes = ctx.get("quotes", {}).get("decision", [])
        view = {
            "at": at,
            "members": self.members,
            "quotes": quotes,
            "minimum": ctx.get("minimum"),
            "symbol": self.trade["symbol"],
            "constraints": self.constraints,
            "order": ctx.get("order"),
        }
        stop = await self.loop.investigate("DECISION", view)
        peer = view.get("member_attribution") or view.get("peer_snapshot", {})
        checks = view.get("constraint_check", {})
        decision = {
            "at": at,
            "binding": task["binding"]["selection_reason"],
            "plan_version_id": task["binding"]["plan_version_id"],
            "group": self.group,
            "trigger": conditions(self.plan.get("trigger"), quotes, groups, at),
            "invalidate": conditions(self.plan.get("invalidate"), quotes, groups, at),
            "peer": {
                **peer,
                "basis": "剔除本股后" if "member_attribution" in view else "未剔除本股",
            }
            if peer.get("denominator")
            else None,
            "peer_condition": peer.get("condition", "UNKNOWN"),
            "constraints": {k: v for k, v in checks.items() if k != "state"},
            "stop": stop,
        }
        refs = [task["binding"]["scope_ref"], *[r["ref"] for r in self.loop.steps]]
        if self.plan:
            refs.append(self.plan["ref"])
        if ctx.get("constraint_ref"):
            refs.append(ctx["constraint_ref"])
        saved = {
            "decision": decision,
            "steps": self.loop.steps,
            "calls": self.loop.calls,
            "focus": self.loop.focus,
            "status": self.loop.status,
        }
        return {**state, "decision_ref": self._save("decision_seal", saved, refs)}

    async def _execute_trade(self, state: dict) -> dict:
        """从已封存引用恢复共享轮次，按评价时点筛选执行证据。"""
        s = self.store
        spec = s.spec
        sealed = self._read(state["decision_ref"], "decision_seal")
        loop = self.loop
        loop.steps = sealed["steps"]
        loop.calls, loop.focus, loop.status = sealed["calls"], sealed["focus"], sealed["status"]
        events = events_as_of(
            self.trade["events"], spec.evaluation_at, retrospective=spec.retrospective
        )
        quotes = self.ctx.get("quotes", {})
        missing = [e["event_key"] for e in reconcile_fees(events) if e["fee_fen"] is None]
        view = {
            "missing": missing,
            "fees": self.ctx.get("fees", []),
            "alternative": spec.alternative,
            "at": self.task["decision_at"],
            "end": self.task["evaluation_at"],
            "members": self.members,
            "symbol": self.trade["symbol"],
            "initial": quotes.get("decision", []),
            "final": quotes.get("evaluation", []),
        }
        if (
            spec.alternative
            and spec.alternative != "CASH"
            and (
                spec.alternative not in self.members or spec.alternative == self.trade["symbol"]
            )
        ):
            view["alternative_check"] = {"state": "OUT_OF_SCOPE"}
        stop = await loop.investigate("EVALUATION", view)
        if view.get("alternative_check", {}).get("state") == "OUT_OF_SCOPE":
            stop = "OUT_OF_SCOPE"
        fixes = view.get("execution_check", {}).get("fees", {})
        events = [{**e, "fee_fen": fixes.get(e["event_key"], e["fee_fen"])} for e in events]
        x = review_trade(events)
        verify_trade(events, x)
        order = self.ctx.get("order")
        deviation = None
        if order and events:
            side = "buy" if order["side"] == "BUY" else "sell"
            deviation = {
                "side": order["side"],
                "qty": x["bought_qty" if side == "buy" else "sold_qty"] - order["qty"],
                "amount_fen": x[side + "_amount_fen"] - order["amount_fen"],
            }
        exits = []
        symbol = self.trade["symbol"]
        for event in events:
            if event["event_type"] == "FILL" and event["side"] == "SELL":
                at = event["occurred_at"]
                quote = points(self.ctx.get("exits", []), at, [symbol]).get(symbol, {})
                exits.append(
                    dict(
                        at=at,
                        qty=event["qty"],
                        price=event["price"],
                        market_price=quote.get("price"),
                    )
                )
        agent = await loop.summary(sealed["decision"], x)
        content = {
            "events": events,
            "execution": x,
            "comparison": view.get("alternative_check", {}),
            "exits": exits,
            "deviation": deviation,
            "steps": loop.steps,
            "evaluation_stop": stop,
            "agent": agent,
        }
        refs = [
            self.source_ref,
            state["decision_ref"],
            *[r["ref"] for r in loop.steps if r["phase"] == "EVALUATION"],
        ]
        return {**state, "execution_ref": self._save("execution", content, refs)}

    def _publish_trade(self, state: dict) -> dict:
        """最终结果和引用同事务发布，取消与迟到回复不能再次生成结果。"""
        s = self.store
        sealed = self._read(state["decision_ref"], "decision_seal")
        result = self._read(state["execution_ref"], "execution")
        events = result.pop("events")
        x = result["execution"]
        # 用交易原件和已提交的补查凭证核对输入，避免仅在同一份汇总上重复验算。
        original = events_as_of(
            self.trade["events"], s.spec.evaluation_at, retrospective=s.spec.retrospective
        )
        fixes = {}
        for step in result["steps"]:
            item = self._read(step["ref"], "observation")
            if item["tool"] != step["tool"] or item["phase"] != step["phase"]:
                raise RecordError("CITATION_MISMATCH")
            if step["tool"] == "execution_check":
                fixes = item["observation"].get("fees", {})
        if events != [
            {**e, "fee_fen": fixes.get(e["event_key"], e["fee_fen"])} for e in original
        ]:
            raise RecordError("TRADE_MISMATCH")
        verify_trade(events, x)
        d = sealed["decision"]
        limitations = []
        if not events:
            limitations.append("截止时点没有可见事件，不能推定未参与或空仓。")
        if s.spec.retrospective and any(
            not e["available_at"]
            or datetime.fromisoformat(e["available_at"]) > s.spec.evaluation_at
            for e in events
        ):
            limitations.append("事后重建包含迟到或可见时间未知的凭证，仅用于还原执行。")
        if self.trade["proof_kind"] == "SELF_REPORT":
            limitations.append("手录自述仅作估算，缺少独立成交凭据。")
        if self.trade["source_kind"] != "REAL":
            limitations.append("模拟或回放，不能记为个人实盘收益。")
        if d["binding"] not in ("UNIQUE", "SELECTED"):
            limitations.append("缺少已关联的事前预案，不能判断预案命中。")
        if d["trigger"] == "UNKNOWN":
            limitations.append("入场触发条件或对应时点的报价不足。")
        if d["peer_condition"] == "UNKNOWN":
            limitations.append("缺少可验证的同组条件，方向判断保留未知。")
        if not d["constraints"] or all(v == "UNKNOWN" for v in d["constraints"].values()):
            limitations.append("缺少当时的约束或计划用量，仓位可行性未知。")
        if s.spec.alternative and not result["comparison"]:
            limitations.append("本次未完成指定的假设对照，请查看补查额度与停止原因。")
        if x["sold_qty"]:
            limitations.append("仅核算实际退出，未用退出后的涨跌判断卖点。")
        if (
            d["peer_condition"] == "NOT_MET"
            or d["invalidate"] == "MET"
            or "NOT_MET" in d["constraints"].values()
        ):
            limitations.append(
                "存在未满足的事前条件或已触发的失效条件，后续盈利不能消除这项反证。"
            )
        for gap in x["issues"]:
            limitations.append(
                {
                    "BUY_FEE_UNKNOWN": "缺买费，净成本待核。",
                    "SELL_FEE_UNKNOWN": "缺卖费，已实现净额待核。",
                    "MARK_MISSING": "缺估值，持仓浮盈待核。",
                }[gap]
            )
        refs = {"decision": state["decision_ref"], "execution": state["execution_ref"]}
        refs.update({r["tool"]: r["ref"] for r in result["steps"]})
        timeline = [
            {
                k: e[k]
                for k in (
                    "event_type",
                    "side",
                    "occurred_at",
                    "available_at",
                    "price",
                    "qty",
                    "amount_fen",
                    "fee_fen",
                )
            }
            for e in events
        ]
        data = {
            **result,
            "kind": "TRADE_REVIEW",
            "decision": d,
            "focus_text": focus_text(result["agent"], d, x),
            "references": refs,
            "symbol": self.trade["symbol"],
            "source_kind": self.trade["source_kind"],
            "proof_kind": self.trade["proof_kind"],
            "trade_version_id": s.spec.trade_version_id,
            "saved_at": self.trade["saved_at"],
            "evaluation_at": self.task["evaluation_at"],
            "replay": self.trade.get("replay_context")
            if s.spec.retrospective and events
            else None,
            "timeline": timeline,
            "limitations": limitations,
            "comparison_text": _comparison(result["comparison"]),
            "actual_total_fen": x["total_fen"]
            if self.trade["proof_kind"] == "FILL_FILE"
            else None,
        }
        report = render(data)
        now = stamp(s.clock.now())
        rid = str(uuid4())
        status = (
            "PARTIAL"
            if not events
            or x["issues"]
            or d["trigger"] == "UNKNOWN"
            or self.trade["proof_kind"] == "SELF_REPORT"
            else "COMPLETED"
        )
        with transaction(s.home, write=True) as db:
            s.guard(db)
            if s.clock.now() >= s.deadline:
                raise RecordError("BUDGET_EXHAUSTED")
            record_event(db, s.id, "CHECKING", "verify", now)
            db.execute(
                "INSERT INTO result VALUES(?,?,?,?,?,NULL,?)",
                (rid, s.id, report, digest(report), encode(data), now),
            )
            for kind in ("decision", "execution", "comparison"):
                cid = str(uuid4())
                db.execute(
                    "INSERT INTO claim VALUES(?,?,?,?)", (cid, rid, kind, encode(data[kind]))
                )
                db.execute(
                    "INSERT INTO claim_evidence VALUES(?,?)",
                    (cid, refs.get(kind, refs["execution"])),
                )
            record_event(
                db,
                s.id,
                status,
                "publish",
                now,
                "EVIDENCE_LIMITED" if status == "PARTIAL" else None,
            )
            _release(db, s.id)
        return state

    async def _invoke(self) -> None:
        s = self.store
        self._inputs()
        graph = StateGraph(dict)
        graph.add_sequence(
            [
                ("seal", self._seal),
                ("execution", self._execute_trade),
                ("publish", self._publish_trade),
            ]
        )
        graph.add_edge(START, "seal")
        graph.add_edge("publish", END)
        path = local_path(s.home, Path("checkpoints.sqlite"))
        config = {"configurable": {"thread_id": s.thread_id}}
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            app = graph.compile(checkpointer=saver)
            current = await app.aget_state(config)
            if not current.values:
                with transaction(s.home) as db:
                    if db.execute(
                        "SELECT 1 FROM step_run WHERE task_id=? AND status='DONE'", (s.id,)
                    ).fetchone():
                        raise RecordError("CHECKPOINT_CONFLICT")
            if current.values and (
                current.values.get("digest") != s.fingerprint or not current.next
            ):
                raise RecordError("CHECKPOINT_CONFLICT")
            await app.ainvoke(
                None if current.values else {"digest": s.fingerprint}, config, durability="sync"
            )
