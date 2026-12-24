"""本地确定研究对象与时间。只有受控的意图关键词可以交给模型。"""

import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pydantic import AwareDatetime, Field

from ..adapters.records import Data, candidates, digest, encode, stamp, task_record, transaction
from ..application.tasks import follow_up, register_task
from ..clock import Clock
from ..domain.market import CN, Dataset
from ..domain.plans import FollowUp, Key, Mode, Query, RecordError, Search, TaskRequest, Text
from ..settings import Settings, StrictModel
from ..tools.find_research import resolve
from ..workflows.review import ReviewWorkflow
from ..workflows.state import PendingSelection, ReviewSpec
from ..workflows.store import RunStore
from .method import load_method

WORDS = (
    "核对",
    "验证",
    "复盘",
    "预案",
    "计划",
    "观察",
    "触发",
    "失效",
    "成立",
    "命中",
    "表现",
    "兑现",
    "对照",
    "名单",
    "涨幅",
    "缺报",
    "反证",
    "回流",
    "原因",
)
DATE = r"\d{4}-\d{2}-\d{2}"
HOUR = r"(?:[01]?\d|2[0-3])[:：][0-5]\d"


class Ask(StrictModel):
    """业务输入。显式授权仅限当次问题的匿名汇总。"""

    request_id: Key
    question: Text = Field(max_length=2000)
    parent_task_id: Key | None = None
    dataset: Dataset | None = None
    mode: Mode | None = None
    decision_at: AwareDatetime | None = None
    evaluation_at: AwareDatetime | None = None
    original_ref: Text | None = None
    comparison_ref: Text | None = None
    topic: Text | None = None
    plan_version_id: Key | None = None
    share_aggregates: bool = False


def _clarify(*fields: str) -> Data:
    return {"status": "CLARIFY", "required": list(fields)}


def _follow(
    db: sqlite3.Connection, owner: str, now: datetime, req: Ask
) -> tuple[Data, ReviewSpec] | Data:
    if req.model_fields_set - {
        "question",
        "request_id",
        "parent_task_id",
        "evaluation_at",
        "share_aggregates",
    }:
        return _clarify("evaluation_only")
    parent = task_record(db, owner, req.parent_task_id)
    if parent["kind"] != "PLAN_REVIEW":
        raise RecordError("WORKFLOW_NOT_READY")
    row = db.execute(
        "SELECT spec_json FROM workflow_run WHERE task_id=?", (parent["id"],)
    ).fetchone()
    if not row or parent["status"] not in {"COMPLETED", "PARTIAL"}:
        return _clarify("completed_parent")
    spec = ReviewSpec.model_validate_json(row[0])
    previous = datetime.fromisoformat(parent["evaluation_at"]).astimezone(CN)
    match = re.fullmatch(
        rf"(?:请|那|只|把|再|如果|将|评价|截止|时间|日期|时点|换成|改成|改为|换到|改到|截至|看|调整到|到|\s)*({DATE})?\s*({HOUR}|收盘)?(?:呢|看看|呢？|？|\?)?",
        "".join(req.question.split()),
    )
    if not match:
        return _clarify("evaluation_only")
    day, hour = match.groups()
    at = req.evaluation_at
    if day or hour:
        wall = (
            previous.timetz()
            if not hour
            else time.fromisoformat(
                "15:00" if hour == "收盘" else hour.replace("：", ":").zfill(5)
            )
        )
        parsed = datetime.combine(date.fromisoformat(day) if day else previous.date(), wall, CN)
        if at and at != parsed:
            return _clarify("evaluation_at")
        at = parsed
    if not at or at > now or at == previous:
        return _clarify("evaluation_at")
    task = follow_up(
        db,
        owner,
        stamp(now),
        FollowUp(parent_task_id=parent["id"], evaluation_at=at),
        question=req.question,
    )
    # 追问不继承生成新草稿的副作用。
    return task, spec.model_copy(
        update={"trade_date": at.astimezone(CN).date(), "next_draft": False}
    )


def _first(
    db: sqlite3.Connection, owner: str, now: datetime, req: Ask, settings: Settings
) -> tuple[Data, ReviewSpec | PendingSelection] | Data:
    q = req.question
    lookup = bool(re.search("查找|找回|列出|查询|找出", q)) and not re.search(
        "核对|表现|兑现|触发|成立|失效|涨幅|命中|验证|复盘", q
    )
    if not any(w in q for w in WORDS) or re.search(
        "下单|买入|卖出|交易指令|请采纳|删除|修改预案|回测", q
    ):
        return _clarify("plan_review")
    mode = req.mode or "ADOPTED"
    if ("重建" in q and mode != "RECONSTRUCTION") or (
        mode == "RECONSTRUCTION" and req.decision_at
    ):
        return _clarify("mode")
    missing = [
        key
        for key in (("decision_at",) if lookup else ("dataset", "decision_at"))
        if not getattr(req, key) and (key != "decision_at" or mode == "ADOPTED")
    ]
    at = req.evaluation_at
    today = now.astimezone(CN).date()
    if lookup and not at:
        at = now
    times = re.findall(HOUR, q)
    if len(times) > 1:
        return _clarify("evaluation_at")
    if times:
        wall = time.fromisoformat(times[0].replace("：", ":").zfill(5))
        if at and at.astimezone(CN).time() != wall:
            return _clarify("evaluation_at")
        if not at and re.search("今天|今日", q):
            at = datetime.combine(today, wall, CN)
    if not at and ("今天收盘" in q or "今日收盘" in q):
        at = datetime.combine(today, time(15), CN)
    if not at or at > now:
        missing.append("evaluation_at")
    if missing:
        return _clarify(*missing)
    day = at.astimezone(CN).date()
    if ("今天" in q or "今日" in q) and day != today:
        return _clarify("evaluation_at")
    if "收盘" in q and at.astimezone(CN).hour < 15:
        return _clarify("evaluation_at")
    cutoff = req.decision_at or now
    if cutoff > now or (not lookup and cutoff > at and mode == "ADOPTED"):
        return _clarify("decision_at")
    original_day = None
    if "昨天" in q or "昨日" in q:
        original_day = today - timedelta(days=1)
    elif "上一交易日" in q or "上个交易日" in q:
        sessions = settings.sources.sessions
        if day not in sessions or sessions.index(day) == 0:
            return _clarify("previous_session")
        original_day = sessions[sessions.index(day) - 1]
    explicit = re.findall(DATE, q)
    if explicit:
        if (
            len(explicit) != 1
            or original_day
            or not re.search(rf"{DATE}\s*的?.*?(?:预案|计划|名单)", q)
        ):
            return _clarify("plan_date")
        original_day = date.fromisoformat(explicit[0])
    symbols = sorted(set(re.findall(r"(?:SH|SZ|BJ)\d{6}", q.upper())))
    if len(symbols) > 1 or (not symbols and re.search(r"\d{6}", q)):
        return _clarify("symbol")
    filters = Query(trade_date=original_day, symbols=symbols)
    visible = candidates(db, owner, Search(filters=filters, as_of=cutoff, mode=mode))
    topics = {item["topic"] for item in visible if item["topic"] in q}
    if len(topics) > 1 or (req.topic and topics and req.topic not in topics):
        return _clarify("topic")
    topic = req.topic or next(iter(topics), None)
    # 明确给出的未知题材不能静默退回同日唯一的其他计划。
    if not topic and not symbols:
        named = re.search(
            r"(?:昨日|昨天|上一交易日|上个交易日|"
            + DATE
            + r")的?([\u4e00-\u9fff]{1,24}?)的?(?:预案|计划|名单|方向|板块|表现)",
            q,
        )
        if named and named[1] not in {"的", "原", "观察", "原始", "我", "我做的"}:
            topic = named[1]
    if not topic and not symbols and not original_day and not req.plan_version_id:
        return _clarify("topic")
    if req.plan_version_id:
        if symbols or original_day or topic:
            return _clarify("version_or_filters")
        filters = Query(plan_version_id=req.plan_version_id)
    else:
        filters = filters.model_copy(update={"topic": topic})
    if lookup:
        return resolve(db, owner, Search(filters=filters, as_of=cutoff, mode=mode))
    choices = candidates(db, owner, Search(filters=filters, as_of=cutoff, mode=mode))
    group = req.original_ref
    selection = None
    if not group and choices:
        groups = [
            {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT group_key FROM plan_member WHERE plan_version_id=?",
                    (v["plan_version_id"],),
                )
            }
            for v in choices
        ]
        if any(len(g) != 1 for g in groups):
            return _clarify("original_ref")
        if all(g == groups[0] for g in groups):
            group = next(iter(groups[0]))
        else:
            selection = PendingSelection(
                dataset=req.dataset,
                trade_date=day,
                comparison_ref=req.comparison_ref,
                groups_by_version={
                    c["plan_version_id"]: next(iter(g))
                    for c, g in zip(choices, groups, strict=True)
                },
            )
    if req.comparison_ref is None and "对照" in q:
        return _clarify("comparison_ref")
    task = register_task(
        db,
        owner,
        stamp(now),
        TaskRequest(
            question=q,
            filters=filters,
            mode=mode,
            decision_at=req.decision_at,
            evaluation_at=at,
        ),
    )
    return task, selection or ReviewSpec(
        dataset=req.dataset,
        trade_date=day,
        original_ref=group or topic or "未定位",
        comparison_ref=req.comparison_ref,
    )


def register(
    home: Path,
    owner: str,
    clock: Clock,
    settings: Settings,
    req: Ask,
    *,
    api: bool = False,
    conversation_id: str | None = None,
    budget: Data | None = None,
) -> Data:
    """只登记任务。HTTP 执行器从同事务提交的回执恢复派发，不领取命令行任务。"""
    if not owner.strip():
        raise RecordError("OWNER_REQUIRED", 403)
    operation = "api_task" if api else "ask"
    fingerprint = digest(
        encode([req.model_dump_json(), conversation_id, budget])
        if api
        else req.model_dump_json()
    )
    with transaction(home, write=True) as db:
        if not db.execute("SELECT 1 FROM schema_migrations WHERE version=5").fetchone():
            raise RecordError("INIT_REQUIRED", 503)
        prior = db.execute(
            "SELECT * FROM command_receipt WHERE owner_id=? AND request_id=?",
            (owner, req.request_id),
        ).fetchone()
        if prior:
            if prior["operation"] != operation or prior["payload_digest"] != fingerprint:
                raise RecordError("IDEMPOTENCY_CONFLICT")
            return json.loads(prior["result_json"])
        else:
            now = clock.now()
            if budget:
                if any(
                    value > getattr(settings.limits, name) for name, value in budget.items()
                ):
                    raise RecordError("BUDGET_EXCEEDED", 422)
                settings = settings.model_copy(
                    update={"limits": settings.limits.model_copy(update=budget)}
                )
            if conversation_id and (
                not req.parent_task_id
                or task_record(db, owner, req.parent_task_id)["conversation_id"]
                != conversation_id
            ):
                raise RecordError("CONVERSATION_MISMATCH")
            resolved = (
                _follow(db, owner, now, req)
                if req.parent_task_id
                else _first(db, owner, now, req, settings)
            )
            if isinstance(resolved, dict):
                return resolved
            task, spec = resolved
            task_id = task["id"]
            provider = settings.agent.provider
            if provider == "deepseek" and not req.share_aggregates:
                provider = "off"
            words = [w for w in WORDS if w in task["question"]]
            if req.parent_task_id:
                prior_focus = db.execute(
                    "SELECT keywords_json FROM agent_request WHERE task_id=?",
                    (req.parent_task_id,),
                ).fetchone()
                if prior_focus:
                    inherited = json.loads(prior_focus[0])
                    words = [w for w in WORDS if w in inherited]
            db.execute(
                "INSERT INTO agent_request VALUES(?,?,?,?,?,?)",
                (
                    task_id,
                    spec.model_dump_json(),
                    load_method().fingerprint,
                    provider,
                    encode(words),
                    digest(
                        settings.agent.model_dump_json() + settings.limits.model_dump_json()
                    ),
                ),
            )
            receipt = {"id": task_id}
            if api:
                receipt.update(
                    status=task["status"],
                    revision=task["revision"],
                    limits=settings.limits.model_dump(),
                )
            db.execute(
                "INSERT INTO command_receipt VALUES(?,?,?,?,?,?)",
                (
                    owner,
                    req.request_id,
                    operation,
                    fingerprint,
                    encode(receipt),
                    stamp(now),
                ),
            )
            return receipt


async def ask(home: Path, owner: str, clock: Clock, settings: Settings, req: Ask) -> Data:
    """命令行直接领取登记成功的任务，查找与澄清原样返回。"""
    registered = register(home, owner, clock, settings, req)
    if "id" not in registered:
        return registered
    return await ReviewWorkflow(RunStore(home, owner, clock, settings, registered["id"])).run()
