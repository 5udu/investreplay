"""本地 Markdown 报告，只渲染已校验的指标和有限枚举。"""

from datetime import datetime

from ..adapters.records import Data
from ..domain.market import CN

_UNITS = {"pct": "%", "count": " 只"}
_METRICS = {"n_up": "上涨家数", "return_pct": "涨幅", "mean_return_pct": "等权涨幅"}
_OPERATORS = {"ge": "≥", "gt": ">", "le": "≤", "lt": "<", "eq": "="}
_REASONS = {
    "RETROSPECTIVE_ONLY": "事后材料只能用于重建，不能认定个人预案命中。",
    "SOURCE_OPEN_RETURNS": "开盘相关指标采用归档数据中的原始百分数。",
    "A01_ORIGINAL_SCOPE_ONLY": "合成教学样例仅覆盖原组 19 只，不能代表全市场。",
    "NOT_DUE": "尚未到达全部观察时点。",
    "NO_VALID_ORIGINAL": "当前时点没有可核验的原组日终指标。",
    "NO_VALID_COMPARISON": "当前时点没有可核验的对照组日终指标。",
    "INCOMPLETE_POINT": "指定时点缺少有效行情，无法判断条件是否满足。",
    "INCOMPLETE_ORIGINAL": "原组部分指标缺数，请按各自有效数解读。",
    "INCOMPLETE_COMPARISON": "对照组部分指标缺数，请按各自有效数解读。",
    "UNSTRUCTURED_CONDITION": "原文未给出可执行条件，不补写阈值。",
    "BUDGET_EXHAUSTED": "研究预算已用完，未完成部分不作判断。",
    "VALUE_MISMATCH": "待核验数字与原始报价不符，已重新计算。",
    "BAD_CITATION": "引用与结论不匹配，相关结论已扣留。",
}

_LABELS = {
    "CONFIRMED": "成立",
    "INVALIDATED": "触发后失效",
    "MIXED": "部分成立",
    "NOT_TRIGGERED": "未触发",
    "PENDING": "尚待观察",
    "INSUFFICIENT": "证据不足",
}


def render(task: Data, verified: Data, reason: str | None) -> str:
    """生成可独立归档的固定模板报告。"""
    claims = {c["kind"]: c["values"] for c in verified["claims"]}
    lines = [
        "# 观察预案核对",
        "",
        f"任务 `{task['id']}`，原版本 `{task['plan_version_id']}`。",
        f"评价截止时间 {datetime.fromisoformat(task['evaluation_at']).astimezone(CN):%Y-%m-%d %H:%M:%S}（北京时间）。",
        "",
    ]
    if task["mode"] == "RECONSTRUCTION":
        lines.extend(["**历史重建。没有个人事前采纳证明，不能据此计算个人命中率。**", ""])
    lines.extend(["## 已核验事实", ""])
    for key, label in (("original", "原组"), ("comparison", "对照组")):
        if key not in claims:
            continue
        v = claims[key]
        lines.extend(
            [
                f"### {label}",
                "",
                f"收盘有效 {v['n_valid']} / {v['n_total']} 只。",
                "",
                "| 指标 | 数值 | 有效数 |",
                "|---|---:|---:|",
            ]
        )
        for name, title in (
            ("n_up", "收涨家数"),
            ("n_loss_ge_5pct", "跌幅至少 5% 家数"),
            ("mean_close_pct", "平均收盘涨幅"),
            ("median_close_pct", "收盘中位数"),
            ("mean_open_pct", "平均开盘溢价"),
            ("mean_from_open_pct", "开盘至收盘均值"),
        ):
            value = (
                "缺失"
                if v[name] is None
                else str(v[name]) + ("%" if name.endswith("_pct") else "")
            )
            lines.append(f"| {title} | {value} | {v['denominators'][name]} |")
        lines.append("")
    if "difference" in claims:
        d = claims["difference"]
        for key, label in (
            ("original_only", "原组独有"),
            ("comparison_only", "对照组独有"),
            ("missing_symbols", "缺失收盘报价"),
        ):
            lines.append(f"- {label}　{', '.join(d[key]) or '无'}")
    lines.extend(["", "## 条件核对", ""])
    if "verdict" in claims:
        v = claims["verdict"]
        lines.append(f"**{_LABELS[v['verdict']]}**")
        for key, label in (("trigger", "触发"), ("invalidate", "失效")):
            if v[key]:
                for c in v[key]["checks"]:
                    term = c["condition"]
                    outcome = {None: "未知", True: "满足", False: "未满足"}[c["matched"]]
                    unit = _UNITS[term["unit"]]
                    actual = c["actual"] + unit if c["actual"] is not None else "缺失"
                    when = datetime.fromisoformat(term["window"]).astimezone(CN)
                    lines.append(
                        f"- {label}条件　{when:%m-%d %H:%M}　{_METRICS[term['metric']]} "
                        f"{_OPERATORS[term['operator']]} {term['threshold']}{unit}，实际 {actual}，{outcome}。"
                    )
    else:
        lines.append("条件结论尚未核验，不判定命中。")
    agent = verified.get("agent")
    if agent:
        lines.extend(
            [
                "",
                "## 主 Agent 解读",
                "",
                f"方法 `{agent['method']}`，模型 `{agent['model']}`，状态 `{agent['status']}`。",
            ]
        )
        if agent["provider"] == "mock":
            lines.append("模拟响应，仅验证流程。")
        for check in agent["checks"]:
            values = check["values"]
            if check["name"] == "coverage":
                detail = f"快照内有盘中有效报价的标的共 {values['intraday_symbols']} 只"
            else:
                detail = f"原组独有 {values['original_only']} 只，对照组独有 {values['comparison_only']} 只"
            lines.append(f"- 补查　{detail}。证据 `{check['ref']}`")
        if agent["status"] == "ACCEPTED":
            for label, item in zip(("解读", "反证与限制"), agent["items"], strict=True):
                refs = " ".join(f"`{ref}`" for ref in item["refs"])
                lines.append(
                    f"- {label}　{item['text']} 指标 `{item['metric_ref']}`，证据 {refs}"
                )
        elif agent["status"] != "MODEL_OFF":
            lines.append("未获得可核验的模型解释，仅交付程序核对结果。")
    lines.extend(
        [
            "",
            "## 限制与证据",
            "",
            "按固定名单等权计算，涨跌幅未扣交易费用。"
            + (
                "离线运行未调用模型，未生成定性分析。"
                if not agent or agent["status"] == "MODEL_OFF"
                else ""
            ),
        ]
    )
    for code in dict.fromkeys([reason, *verified["issues"], *verified["warnings"]]):
        if code:
            lines.append(f"- {_REASONS.get(code, '')} `{code}`")
    lines.extend(["", f"T05 校验策略 `{verified['policy_version']}`。"])
    for key, ref in verified["references"].items():
        lines.append(f"- {key}　`{ref}`")
    return "\n".join(lines) + "\n"
