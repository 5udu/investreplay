"""本地受信任入口，读取和写命令分派。工具层不持有写命令入口。"""

import json
from pathlib import Path

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    stamp,
    task_record,
    transaction,
    versions,
)
from ..clock import Clock
from ..domain.plans import (
    Change,
    Choose,
    Command,
    Create,
    FollowUp,
    History,
    RecordError,
    Reference,
    Search,
    TaskRequest,
)
from ..domain.trades import (
    Answer,
    Constraints,
    Preview,
    Register,
    TradeFollow,
    TradeLookup,
    TradeReviewSpec,
)
from ..settings import Settings, load_settings
from ..tools.find_research import find_research
from .plans import change_plan, create_plan
from .tasks import choose_version, follow_up, register_task
from .trade_context import save_constraints
from .trade_tasks import answer_review, follow_review, register_review
from .trades import linked_trades, preview_trade, register_trade, show_trade

_WRITES = {
    "create": Create,
    "import": Create,
    "change": Change,
    "task": TaskRequest,
    "choose": Choose,
    "follow": FollowUp,
    "trade-register": Register,
    "trade-task": TradeReviewSpec,
    "trade-api": TradeReviewSpec,
    "trade-follow-api": TradeFollow,
    "trade-follow": TradeFollow,
    "trade-constraints": Constraints,
    "trade-answer": Answer,
}
OPERATIONS = (
    *(k for k in _WRITES if not k.startswith("trade-")),
    "find",
    "history",
    "evidence",
    "get-task",
)


class ResearchRecords:
    """每个实例绑定本地身份、业务库和时钟，身份不从研究材料中推断。"""

    def __init__(
        self, home: Path, owner: str, clock: Clock, settings: Settings | None = None
    ) -> None:
        if not owner.strip():
            raise ValueError("缺少本地身份")
        self.home = home
        self.owner = owner
        self.clock = clock
        self.settings = settings

    def execute(self, operation: str, payload: str) -> Data:
        """执行一条本地 JSON 命令。

        Args:
            operation: 本地操作者选择的指令名。
            payload: 读请求参数，或带请求编号的写请求。

        Raises:
            RecordError: 资源不可见、权限不足或状态冲突。
            ValueError: 输入格式不符合契约。
        """
        if operation in _WRITES:
            return self._write(operation, Command.model_validate_json(payload))
        if operation == "find":
            search = Search.model_validate_json(payload)
            return find_research(
                self.home, self.owner, search.filters, as_of=search.as_of, mode=search.mode
            )
        with transaction(self.home) as db:
            if operation == "trade-preview":
                return preview_trade(
                    db,
                    self.owner,
                    Preview.model_validate_json(payload),
                    (self.settings or load_settings()).trade,
                )
            if operation == "trade-show":
                lookup = TradeLookup.model_validate_json(payload)
                if lookup.plan_version_id:
                    return linked_trades(db, self.owner, lookup.plan_version_id)
                return show_trade(db, self.owner, lookup.id)
            if operation == "history":
                request = History.model_validate_json(payload)
                return {
                    "versions": versions(db, self.owner, request.plan_id, stamp(request.as_of))
                }
            if operation == "get-task":
                return task_record(db, self.owner, Reference.model_validate_json(payload).id)
            if operation == "evidence":
                return evidence_record(
                    db, self.owner, Reference.model_validate_json(payload).id
                )
        raise RecordError("UNKNOWN_COMMAND", 422)

    def _write(self, operation: str, command: Command) -> Data:
        # 用外层操作指定唯一模式，避免将导入材料误解析为控制命令。
        body = _WRITES[operation].model_validate_json(encode(command.body))
        fingerprint = digest(encode(command.body))
        key = (self.owner, command.request_id)
        with transaction(self.home, write=True) as db:
            prior = db.execute(
                """SELECT * FROM command_receipt
                WHERE owner_id=? AND request_id=?""",
                key,
            ).fetchone()
            if prior:
                if prior["operation"] != operation or prior["payload_digest"] != fingerprint:
                    raise RecordError("IDEMPOTENCY_CONFLICT")
                return json.loads(prior["result_json"])
            now = stamp(self.clock.now())
            if isinstance(body, Create):
                if (operation == "import") != (body.source is not None):
                    raise RecordError("SOURCE_MISMATCH", 422)
                result = create_plan(db, self.owner, now, body)
            elif isinstance(body, Change):
                result = change_plan(db, self.owner, now, body)
            elif isinstance(body, TaskRequest):
                result = register_task(db, self.owner, now, body)
            elif isinstance(body, Choose):
                result = choose_version(db, self.owner, body, now)
            elif isinstance(body, FollowUp):
                result = follow_up(db, self.owner, now, body)
            elif isinstance(body, Register):
                result = register_trade(
                    db, self.owner, now, body, (self.settings or load_settings()).trade
                )
            elif isinstance(body, TradeReviewSpec):
                result = register_review(
                    db, self.owner, now, body, self.settings or load_settings()
                )
            elif isinstance(body, TradeFollow):
                result = follow_review(
                    db, self.owner, now, body, self.settings or load_settings()
                )
            elif isinstance(body, Constraints):
                result = save_constraints(db, self.owner, now, body)
            elif isinstance(body, Answer):
                result = answer_review(db, self.owner, now, body)
            else:
                raise RecordError("UNKNOWN_COMMAND", 422)
            if operation in ("trade-api", "trade-follow-api"):
                result = {k: result[k] for k in ("id", "status", "revision", "limits")}
            db.execute(
                """INSERT INTO command_receipt
                (owner_id,request_id,operation,payload_digest,result_json,created_at)
                VALUES(?,?,?,?,?,?)""",
                (*key, operation, fingerprint, encode(result), now),
            )
            return result
