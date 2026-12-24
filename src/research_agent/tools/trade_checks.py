"""交易调查的只读工具。决策工具只接收同用途投影。"""

import operator
from datetime import datetime
from decimal import Decimal

from ..adapters.records import Data
from ..domain.plans import RecordError


def points(rows: list[Data], at: str | None, scope: list[str]) -> dict[str, Data]:
    """冻结截止时点同一笔报价的最后可用版本，拒绝同版本歧义。"""
    by_symbol = {}
    if not at:
        return by_symbol
    cut = datetime.fromisoformat(at)
    for q in sorted(rows, key=lambda x: datetime.fromisoformat(x["available_at"])):
        symbol = q["symbol"]
        if (
            symbol not in scope
            or not q.get("available_at")
            or datetime.fromisoformat(q["event_time"]) != cut
            or datetime.fromisoformat(q["available_at"]) > cut
        ):
            continue
        prev = by_symbol.get(symbol)
        if prev and prev["available_at"] == q["available_at"] and prev != q:
            raise RecordError("QUOTE_CONFLICT")
        if q["price"] and Decimal(q["price"]) > 0:
            by_symbol[symbol] = q
    return by_symbol


def conditions(rule: Data | str | None, rows: list[Data], groups: dict, at: str | None) -> str:
    """逐项核对预先登记的阈值，只有条件窗口内全部成员可用时才判断。"""
    if not isinstance(rule, dict) or not at:
        return "UNKNOWN"
    flags = []
    for term in rule["conditions"]:
        if datetime.fromisoformat(term["window"]) > datetime.fromisoformat(at):
            return "UNKNOWN"
        subject = term["subject"]
        members = [subject] if term["metric"] == "return_pct" else groups.get(subject, [])
        snapshots = points(rows, term["window"], members)
        pct = [
            (Decimal(q["price"]) / Decimal(q["prev_close"]) - 1) * 100
            for q in snapshots.values()
            if q["prev_close"] and Decimal(q["prev_close"]) > 0
        ]
        if not members or len(pct) != len(members):
            return "UNKNOWN"
        actual = sum(p > 0 for p in pct) if term["metric"] == "n_up" else sum(pct) / len(pct)
        flags.append(getattr(operator, term["operator"])(actual, Decimal(term["threshold"])))
    ok = all(flags) if rule["aggregation"] == "all" else any(flags)
    return "MET" if ok else "NOT_MET"


def peer_snapshot(view: Data) -> Data:
    """同一时点、同一成员表，缺报时不计算目标比例。"""
    members = view["members"]
    quotes = points(view["quotes"], view["at"], members)
    valid = {
        s: q for s, q in quotes.items() if q["prev_close"] and Decimal(q["prev_close"]) > 0
    }
    if len(valid) != len(members) or not valid:
        return {
            "state": "SOURCE_MISSING",
            "valid": len(valid),
            "total": len(members),
            "missing": sorted(set(members) - set(valid)),
        }
    up = [s for s, q in valid.items() if Decimal(q["price"]) > Decimal(q["prev_close"])]
    return {
        "state": "READY",
        "up": len(up),
        "denominator": len(valid),
        "subject_up": view["symbol"] in up,
    }


def member_attribution(view: Data) -> Data:
    """依赖前一轮快照，剔除本股后重新判断。"""
    previous = view["peer_snapshot"]
    n = previous["denominator"] - int(view["symbol"] in view["members"])
    if n <= 0:
        return {"state": "SOURCE_MISSING"}
    up = previous["up"] - int(previous["subject_up"])
    threshold = view["minimum"]
    verdict = (
        "UNKNOWN"
        if threshold is None
        else "MET"
        if Decimal(up) / n >= Decimal(threshold)
        else "NOT_MET"
    )
    return {
        "state": "SUFFICIENT",
        "up": up,
        "denominator": n,
        "condition": verdict,
        "minimum": threshold,
        "original_denominator": previous["denominator"],
        "excluded": [view["symbol"]] if view["symbol"] in view["members"] else [],
    }


def constraint_check(view: Data) -> Data:
    """以原计划含费金额、权限、可看盘时间及卖出量分别对照。"""
    c = view.get("constraints") or {}
    order = view["order"]

    def verdict(value: bool | None) -> str:
        return "UNKNOWN" if value is None else "MET" if value else "NOT_MET"

    amount = order["amount_fen"]
    fee = order["fee_fen"]

    def limit(name: str) -> str:
        cap = c.get(name)
        if cap is None or order["side"] != "BUY":
            return "UNKNOWN"
        return verdict(False if amount > cap else None if fee is None else amount + fee <= cap)

    windows = c.get("windows")
    now = datetime.fromisoformat(view["at"])
    sellable = c.get("sellable_qty")
    return {
        "state": "SUFFICIENT" if c else "SOURCE_MISSING",
        "cash": limit("cash_fen"),
        "cap": limit("cap_fen"),
        "permission": verdict(c.get("permitted")),
        "window": verdict(
            None
            if windows is None
            else any(
                datetime.fromisoformat(a) <= now <= datetime.fromisoformat(b)
                for a, b in windows
            )
        ),
        "sellable": verdict(
            None if sellable is None or order["side"] != "SELL" else order["qty"] <= sellable
        ),
    }


def execution_check(view: Data) -> Data:
    """仅为当前确有成交的缺费项读取唯一费用凭证。"""
    indexed = {}
    for f in view["fees"]:
        key = f["event_key"]
        if key in view["missing"]:
            if key in indexed and indexed[key] != f["fee_fen"]:
                return {"state": "CONFLICT"}
            indexed[key] = f["fee_fen"]
    return {"state": "SUFFICIENT", "fees": indexed} if indexed else {"state": "SOURCE_MISSING"}


def alternative_check(view: Data) -> Data:
    """只列原候选的可观察价差，不推定成交。"""
    symbol = view["alternative"]
    if symbol == "CASH":
        return {"state": "SUFFICIENT", "kind": "CASH", "hypothetical_fen": 0}
    if symbol not in view["members"] or symbol == view["symbol"]:
        return {"state": "OUT_OF_SCOPE"}
    before = points(view["initial"], view["at"], [symbol]).get(symbol)
    after = points(view["final"], view["end"], [symbol]).get(symbol)
    if not before or not after:
        return {"state": "SOURCE_MISSING"}
    pct = (Decimal(after["price"]) / Decimal(before["price"]) - 1) * 100
    return {
        "state": "SUFFICIENT",
        "kind": "PRICE_ONLY",
        "symbol": symbol,
        "change_pct": str(round(pct, 4)),
        "profit_fen": None,
    }
