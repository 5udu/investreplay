"""交易调查策略。主图跨阶段共享调用账本，模型只见工具菜单与已核验状态。"""

from ..adapters.records import Data, digest, encode, transaction
from ..domain.investigation import TradeAction
from ..domain.plans import RecordError
from ..workflows.store import RunStore
from .gateway import available, perform
from .model import Model, Unavailable
from .trade_method import load_trade_method


def _finding(name: str, obs: Data) -> str:
    """只展示已提交观察的统计，不带账户、成交键和文件路径。"""
    if obs["state"] == "CONFLICT":
        return "凭证相互冲突"
    if name == "peer_snapshot" and "valid" in obs:
        return f"报价覆盖 {obs['valid']}/{obs['total']}，无法判定"
    if obs["state"] == "SOURCE_MISSING":
        return "缺少可用证据"
    if name in ("peer_snapshot", "member_attribution"):
        return f"{'剔除后' if name == 'member_attribution' else '原组'}上涨 {obs['up']}/{obs['denominator']}"
    if name == "constraint_check":
        return f"{sum(v == 'NOT_MET' for v in obs.values())} 项未满足，{sum(v == 'UNKNOWN' for v in obs.values())} 项未知"
    if name == "execution_check":
        return f"补齐 {len(obs['fees'])} 笔费用，已重算"
    return "仅用于假设对照"


class Investigation:
    """单任务两阶段的限额与观察记录。已提交工具通过稳定键复用。"""

    def __init__(self, store: RunStore):
        self.store = store
        self.method = load_trade_method()
        self.model = Model(store, self.method)
        self.model.summary_hold = 2048
        self.steps = []
        self.calls = 0
        self.focus = None
        self.status = "MODEL_OFF"
        self.cap = (
            store.settings.limits.max_supplements if store.version == "trade-review-v2" else 0
        )
        self.use_model = store.spec.engine == "model" and store.spec.share_aggregates
        with transaction(store.home) as db:
            auth = db.execute(
                "SELECT * FROM agent_request WHERE task_id=?", (store.id,)
            ).fetchone()
        if self.use_model and (
            auth["provider"] == "off"
            or auth["provider"] != store.settings.agent.provider
            or auth["method_digest"] != self.method.fingerprint
            or auth["policy_digest"] != digest(encode(store.settings.limits.model_dump()))
        ):
            self.use_model = False
            self.status = "POLICY_CHANGED"

    async def investigate(self, phase: str, view: Data) -> str:
        """按实际反馈更新缺口。只有多条路径才请求模型选择，低预算保留总结。"""
        stop = "SUFFICIENT"

        def menu() -> list[str]:
            return [n for n in available(phase, view) if n in self.method.tools]

        async def select() -> str:
            nonlocal stop
            allowed = menu()
            if not allowed or stop != "SUFFICIENT":
                return "finish"
            if len(self.steps) >= self.cap:
                stop = "LIMIT_REACHED"
                return "finish"
            with transaction(self.store.home) as db:
                used = db.execute(
                    "SELECT steps_used FROM workflow_run WHERE task_id=?", (self.store.id,)
                ).fetchone()[0]
            # 为本轮工具之外的决策封存、执行核算及已启动的总结留下步骤。
            remaining = self.store.max_steps - used
            mandatory = 2 if phase == "DECISION" else 1
            if (
                remaining <= mandatory + int(self.focus is not None)
                or self.store.clock.now() >= self.store.deadline
            ):
                stop = "LIMIT_REACHED"
                return "finish"
            if not self.use_model or len(allowed) == 1:
                return allowed[0]
            if remaining < mandatory + 3 + int(self.focus is None):
                stop = "SUMMARY_RESERVED"
                return "finish"
            if self.focus is None:
                self.focus = (
                    await self.model.parse_intent(
                        ["对照" if "peer_snapshot" in allowed else "核对"]
                    )
                ).focus
                self.status = "ACTIVE"
            if self.focus == "clarify":
                stop = "FOCUS_UNCLEAR"
                return "finish"
            if self.calls + 3 > self.store.settings.limits.max_model_calls:
                stop = "SUMMARY_RESERVED"
                return "finish"
            proposal = await self.model._call(
                f"action_{self.calls}",
                TradeAction,
                "只返回一个 name 字段，从 allowed 选一个，或 finish。",
                {
                    "allowed": allowed,
                    "focus": self.focus,
                    "phase": phase,
                    "prior": [[s["tool"], s["state"]] for s in self.steps],
                },
                {"name": allowed[0]},
            )
            self.calls += 1
            if proposal.name == "finish":
                stop = "MODEL_FINISH"
            elif proposal.name not in allowed:
                stop = "DUPLICATE_ACTION" if proposal.name in view else "ACTION_DENIED"
            return proposal.name if stop == "SUFFICIENT" else "finish"

        def act(name: str) -> str:
            nonlocal stop
            if name not in menu() or len(self.steps) >= self.cap:
                raise RecordError("ACTION_DENIED")
            ref, obs = perform(self.store, phase, view, name, len(self.steps) + 1)
            view[name] = obs
            self.steps.append(
                {
                    "phase": phase,
                    "tool": name,
                    "state": obs["state"],
                    "ref": ref,
                    "finding": _finding(name, obs),
                }
            )
            if obs["state"] not in ("SUFFICIENT", "READY"):
                stop = obs["state"]
            return ref

        if not menu():
            return stop
        if self.use_model and len(menu()) > 1 and self.cap > len(self.steps):
            from .langchain_runner import run_loop

            try:
                await run_loop(self.method.tools, select, act)
            except Unavailable as exc:
                self.status = str(exc)
                stop = (
                    "SUMMARY_RESERVED"
                    if self.focus and str(exc) == "MODEL_BUDGET"
                    else str(exc)
                )
        else:
            while (name := await select()) != "finish":
                act(name)
        return stop

    async def summary(self, decision: Data, execution: Data) -> Data:
        """模型只挑选匿名结论键。中文、数值和证据引用均来自程序。"""
        if self.focus is None or self.status not in ("ACTIVE", "MODEL_BUDGET"):
            return {"status": self.status}
        facts = {
            "decision.trigger": decision["trigger"],
            "execution.status": execution["status"],
        }
        counters = {
            "decision.coverage": decision["peer_condition"],
            "execution.coverage": "GAP" if execution["issues"] else "KNOWN",
        }
        try:
            answer = await self.model.summarize(
                {"focus": self.focus, "facts": facts, "counters": counters}
            )
            if answer.metric_ref not in facts or answer.counter_ref not in counters:
                return {"status": "BAD_CITATION"}
            return {"status": "ACCEPTED", **answer.model_dump()}
        except Unavailable as exc:
            return {"status": str(exc)}
