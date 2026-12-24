"""登记时冻结本地约束、原候选及授权时点的行情，恢复不重读源文件。"""

import json
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection

from ..adapters.market import read_market
from ..adapters.records import Data, encode, evidence_record, stamp
from ..domain.investigation import ResearchContext
from ..domain.market import CN
from ..domain.plans import RecordError
from ..domain.trades import Constraints, TradeReviewSpec
from ..settings import Settings
from ..storage import local_path
from .trades import save_evidence


def save_constraints(db: Connection, owner: str, now: str, cmd: Constraints) -> Data:
    """一份完整替换的约束快照。首次可用时间始终由本地时钟注入。"""
    ref = save_evidence(db, owner, now, "TRADE_CONSTRAINT", cmd.model_dump(mode="json"))
    db.execute(
        "INSERT INTO constraint_version VALUES(?,?,?,?,?)",
        (
            ref,
            owner,
            stamp(cmd.effective_from),
            stamp(cmd.effective_until) if cmd.effective_until else None,
            now,
        ),
    )
    return {"constraint_ref": ref, "available_at": now}


def _context(settings: Settings, key: str) -> ResearchContext:
    if not settings.trade.context:
        return ResearchContext()
    path = Path(settings.trade.context)
    try:
        items = json.loads(
            local_path(path.parent, Path(path.name)).read_text(encoding="utf-8-sig")
        )
        return ResearchContext.model_validate_json(encode(items.get(key, {})))
    except (OSError, ValueError, AttributeError) as exc:
        raise RecordError("INVALID_TRADE_CONTEXT", 422) from exc


def freeze(
    db: Connection,
    owner: str,
    settings: Settings,
    spec: TradeReviewSpec,
    trade: Data,
    choices: list[str],
) -> Data:
    """只冻结原组及当时可见范围，分开存放决策和评价行情。"""
    at = spec.decision_at
    c = _context(settings, trade["source_key"])
    known = bool(at and c.available_at and c.available_at <= at)
    members = set(c.members) if known else set()
    symbol = trade["symbol"]
    scope = {symbol, *members}
    plans = {}
    for pid in choices:
        eid = db.execute("SELECT evidence_id FROM plan_version WHERE id=?", (pid,)).fetchone()[
            0
        ]
        plan = evidence_record(db, owner, eid)["content"]
        groups = {}
        for m in plan["members"]:
            groups.setdefault(m["group_key"], []).append(m["symbol"])
        groups = {k: v for k, v in groups.items() if symbol in v}
        for values in groups.values():
            scope.update(values)
        plans[pid] = {
            "groups": groups,
            "trigger": plan["trigger"],
            "invalidate": plan["invalidate"],
            "ref": eid,
        }
    ref = None
    if at:
        row = db.execute(
            """SELECT id FROM constraint_version WHERE owner_id=? AND available_at<=?
          AND effective_from<=? AND (effective_until IS NULL OR effective_until>?)
          ORDER BY available_at DESC,rowid DESC LIMIT 1""",
            (owner, stamp(at), stamp(at), stamp(at)),
        ).fetchone()
        ref = row[0] if row else None
    quotes = {"decision": [], "evaluation": []}
    days = {}
    if spec.dataset in settings.sources.files:
        for purpose, cut in (("decision", at), ("evaluation", spec.evaluation_at)):
            if not cut:
                continue
            day = cut.astimezone(CN).date()
            if day not in settings.sources.sessions:
                continue
            if day not in days:
                days[day] = read_market(settings, spec.dataset, day, sorted(scope))[0]
            for q in days[day]:
                if (
                    q.event_time > cut
                    or not q.available_at
                    or q.available_at > cut
                    or q.adjustment != "raw"
                    or q.status != "TRADED"
                ):
                    continue
                quotes[purpose].append(q.model_dump(mode="json"))
    # 卖出依据只截取卖出当刻已经可见的本股报价，跨日退出也单独取数。
    exits = []
    for event in trade["events"]:
        if event["event_type"] != "FILL" or event["side"] != "SELL":
            continue
        when = datetime.fromisoformat(event["occurred_at"])
        if when > spec.evaluation_at:
            continue
        day = when.astimezone(CN).date()
        if spec.dataset in settings.sources.files and day in settings.sources.sessions:
            if day not in days:
                days[day] = read_market(settings, spec.dataset, day, sorted(scope))[0]
            exits.extend(
                q.model_dump(mode="json")
                for q in days[day]
                if q.symbol == symbol
                and q.event_time == when
                and q.available_at
                and q.available_at <= when
                and q.adjustment == "raw"
                and q.status == "TRADED"
            )
    return {
        "exits": exits,
        "plans": plans,
        "constraint_ref": ref,
        "members": sorted(members),
        "quotes": quotes,
        "minimum": c.minimum_up_fraction if known else None,
        "order": c.order.model_dump(mode="json") if known and c.order else None,
        "fees": [
            f.model_dump(mode="json") for f in c.fees if f.available_at <= spec.evaluation_at
        ],
    }
