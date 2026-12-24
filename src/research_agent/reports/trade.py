"""仅以本地程序核验的数据生成交易报告。"""

from datetime import datetime
from decimal import Decimal

from ..adapters.records import Data
from ..domain.market import CN

LABELS = {
    "REAL": "实盘",
    "PAPER": "模拟",
    "REPLAY": "历史回放",
    "SELF_REPORT": "手录估算",
    "MARKET_PROXY": "行情代理",
    "FILL_FILE": "成交文件",
    "PAPER_LEDGER": "模拟账本",
    "MET": "满足",
    "NOT_MET": "未满足",
    "UNKNOWN": "未知",
    "OPEN": "持仓",
    "UNAVAILABLE": "暂无可见凭证",
    "CLOSED": "已平仓",
    "PARTIAL_EXIT": "部分退出",
    "MISSED": "未参与",
    "CANCELLED": "已撤单",
    "UNFILLED": "未成交",
}


def money(value: int | None) -> str:
    """金额保留两位，未知不补零。"""
    return f"{Decimal(value) / 100:,.2f} 元" if value is not None else "待核"


def wall(raw: str | None) -> str:
    """报告按北京时间展示。"""
    return (
        datetime.fromisoformat(raw).astimezone(CN).strftime("%Y-%m-%d %H:%M:%S")
        if raw
        else "未知"
    )


def focus_text(agent: Data, decision: Data, execution: Data) -> str | None:
    """把通过核对的两项模型选择还原为带范围的本地事实。"""
    if agent["status"] != "ACCEPTED":
        return None
    values = {
        "decision.trigger": "入场条件" + LABELS[decision["trigger"]],
        "execution.status": "执行状态为" + LABELS[execution["status"]],
        "decision.coverage": "同组条件" + LABELS[decision["peer_condition"]],
        "execution.coverage": "执行核算仍有缺项"
        if execution["issues"] or execution["status"] == "UNAVAILABLE"
        else "本次核算未发现缺费或缺估值",
    }
    return f"{values[agent['metric_ref']]}，{values[agent['counter_ref']]}。"


def render(data: Data) -> str:
    """导出时不含原始问题、账户标识、来源路径或模型原文。"""
    d = data["decision"]
    x = data["execution"]
    lines = [
        f"# {data['symbol']} · 单笔复核",
        f"{LABELS[data['source_kind']]} · {LABELS[data['proof_kind']]} · {LABELS[x['status']]}",
        f"决策 {wall(d['at'])}　评价 {wall(data['evaluation_at'])}　原件保存 {wall(data['saved_at'])}（北京时间）",
        "## 决策与反证",
        f"原预案 {d['binding']}　触发 {LABELS[d['trigger']]}　失效 {LABELS[d['invalidate']]}　同组条件 {LABELS[d['peer_condition']]}",
    ]
    if data.get("focus_text"):
        lines.append("解读重点　" + data["focus_text"])
    if d["plan_version_id"]:
        lines.append(f"原预案版本 {d['plan_version_id']}")
    if d["peer"]:
        r = d["peer"]
        lines.append(
            f"同分钟{r['basis']}上涨 {r['up']}/{r['denominator']}，占 {r['up'] / r['denominator']:.1%}。"
        )
    if d["constraints"]:
        lines.append(
            "约束核对　" + " / ".join(f"{k} {LABELS[v]}" for k, v in d["constraints"].items())
        )
    if data.get("replay"):
        r = data["replay"]
        lines.append(
            f"合成教学回放，事后重建。预警 {r['alert_time']} 上涨 {r['alert_pct']}%，{wall(r['as_of'])} 剔除本股后 {r['up']}/{r['denominator']}，占 {r['up'] / r['denominator']:.1%}。缺同轮全市场快照，不能判断市场主线或主动回流。"
        )
    lines.extend(data["limitations"])
    lines.extend(
        [
            "## 执行与核算",
            f"买入 {x['bought_qty']} 股，卖出 {x['sold_qty']} 股，剩余 {x['remaining_qty']} 股。估值时间 {wall(x['mark_at'])}。"
            if data["timeline"]
            else "成交数量与持仓均待核。",
            f"入场成本 {money(x['buy_cost_fen'])}，剩余成本 {money(x['remaining_cost_fen'])}，市值 {money(x['market_fen'])}。",
            f"毛损益 {money(x['gross_fen'])}，已实现 {money(x['realized_fen'])}，未实现 {money(x['unrealized_fen'])}，合计 {money(x['total_fen'])}。",
            "按累计卖出数量分摊含费成本，四舍五入到分。未预扣未来卖费。",
        ]
    )
    if data["deviation"]:
        diff = data["deviation"]
        lines.append(
            f"实际相对计划的差额（{'买入' if diff['side'] == 'BUY' else '卖出'}）　{diff['qty']:+} 股，未含费金额差 {money(diff['amount_fen'])}。"
        )
    for sale in data["exits"]:
        lines.append(
            f"退出 {wall(sale['at'])}　成交 {sale['price']} 元，同刻可见报价 {sale['market_price'] or '未知'}。"
        )
    for row in data["timeline"]:
        lines.append(
            f"- {wall(row['occurred_at'])} {row['event_type']} {row['side'] or ''} {row['qty'] or '—'} 股，价格 {row['price'] or '—'}，费用 {money(row['fee_fen'])}"
        )
    lines += ["## 假设对照", data["comparison_text"], "## 调查记录"]
    lines.extend(
        f"- {s['phase']} · {s['tool']} · {s['finding']} · {s['ref']}" for s in data["steps"]
    )
    lines.extend(
        [
            f"决策停止 {d['stop']}，评价停止 {data['evaluation_stop']}，解读 {data['agent']['status']}。",
            "## 证据引用",
        ]
    )
    lines.extend(f"- {k} · {v}" for k, v in data["references"].items())
    return "\n\n".join(lines) + "\n"
