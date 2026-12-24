"""页面、Markdown、表格统一使用程序核验后的事实投影。"""

import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory

from ..adapters.records import Data, encode


def account_parquet(prior: Data, version_id: str) -> bytes:
    """同一文件保留逐日估值和逐笔流水，整数分与股票代码按原类型写出。"""
    import duckdb
    import pandas as pd

    rows = []
    for name, arm in (
        ("A", prior["arm_A"]),
        ("B", prior["arm_B"]),
        ("FULL", prior["arm_A"]["full"]),
    ):
        for kind in ("daily", "events"):
            rows.extend(
                {"version_id": version_id, "arm": name, "kind": kind, **r} for r in arm[kind]
            )
    with TemporaryDirectory() as tmp, duckdb.connect() as db:
        dest = Path(tmp) / "accounts.parquet"
        frame = pd.DataFrame(rows).convert_dtypes()
        db.from_df(frame).to_parquet(str(dest))
        return dest.read_bytes()


def tables(p: Data) -> dict[str, list[Data]]:
    """按登记名称导出数据，不接收任意文件路径。"""
    a = p.get("audit", {})
    g = p["aggregate"]
    result = {"scores": p["scores"]["scores"], "groups": p["scores"]["groups"]}
    if a:
        result.update(differences=a["differences"], signals=a["signals"])
    if "arm_A" in p:
        result.update(
            months=g["months"], extremes=g["extremes"], decisions=p["arm_A"]["signals"]
        )
        result["controls"] = [
            x for k, b in sorted(p.items()) if k.startswith("control_") for x in b["draws"]
        ]
        for k, arm in (("A", p["arm_A"]), ("B", p["arm_B"]), ("FULL", p["arm_A"]["full"])):
            result["ledger_" + k] = arm["events"]
            result["equity_" + k] = arm["daily"]
    return result


def csv_bytes(rows: list[Data], meta: Data) -> bytes:
    """明确单位、来源和缺失，转义可能触发表格公式的外部文本。"""
    buf = io.StringIO(newline="")
    fields = list(dict.fromkeys([*meta, *(k for row in rows for k in row)]))
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()

    def value(x: object) -> object:
        if isinstance(x, (dict, list)):
            return encode(x)
        if isinstance(x, str) and x.lstrip().startswith(("=", "@", "+", "-")):
            return "'" + x
        return x

    for row in rows:
        writer.writerow({k: value(v) for k, v in {**meta, **row}.items()})
    return buf.getvalue().encode("utf-8-sig")


def build(v: Data, p: Data, agent: Data) -> Data:
    """区分对账、样本资格与账户可比性。"""
    spec = v["spec"]
    score = p["scores"]
    a = p.get("audit")
    agg = p["aggregate"]
    issues = []
    if not score["verified"]:
        issues.append("SCORE_MISMATCH")
    out = dict(
        kind="EXPERIMENT",
        version_id=v["id"],
        family_id=v["family_id"],
        version=v["version"],
        template=v["template"],
        spec=spec,
        agent=agent,
        issues=issues,
        score={
            "days": len(score["scores"]),
            "valid": score["valid"],
            "max_error": score["max_error"],
            "groups": score["groups"],
        },
        tables=list(tables(p)),
        scope="归档样本 · 模拟账户 · 教学研究",
        sources={
            k: {"version": x["version"], "digest": x["digest"]}
            for k, x in v["manifest"]["roles"].items()
        },
    )
    if a:
        if not a["verified"]:
            issues.append("AUDIT_MISMATCH")
        out["audit"] = {
            "verified": a["verified"],
            "signals": len(a["signals"]),
            "missing": len(a["differences"]),
        }
    if "arm_A" in p:
        out["arms"] = {
            "A": p["arm_A"]["stats"],
            "B": p["arm_B"]["stats"],
            "FULL": p["arm_A"]["full"]["stats"],
        }
        out["comparison"] = {
            **agg,
            **{k: p["arm_A"][k] for k in ("common_start", "pool_count", "kept")},
        }
        for name in ("A", "B", "FULL"):
            issues.extend(name + "_" + x for x in out["arms"][name]["issues"])
        if agg["valid_draws"] != spec["controls"]["draws"]:
            issues.append("INCOMPLETE_CONTROLS")
    if issues:
        out["conclusion"] = "存在未核实项目，暂不发布完整比较结论。"
    elif "comparison" in out:
        delta = agg["delta_pp"]
        out["conclusion"] = f"过滤版扣费收益相对基准变化 {delta:+.4f} 个百分点。"
    elif a:
        out["conclusion"] = "已核查信号日期和广度覆盖。缺失项不参与主对照。"
    else:
        out["conclusion"] = "已复算 市场广度 分档，仅描述当日横截面。"
    return out


def render(out: Data) -> str:
    """用固定事实和反证生成本地 Markdown。"""
    s = out["spec"]
    st = out["score"]
    lines = [
        f"# {out['template']} · 第 {out['version']} 版",
        out["scope"],
        out["conclusion"],
        f"实验 {out['version_id']} · {s['window']['start_date']} 至 {s['window']['last_session']} · {s['method']}",
        f"材料摘要 {s['manifest_digest']}",
        f"## 市场广度 逐股复算\n\n有效 {st['valid']} / {st['days']} 日。最大分数差 {st['max_error']:.9g}。分档按未舍入值。",
    ]
    for g in st["groups"]:
        change = g["mean_change_pct"]
        label = "缺报" if change is None else f"{change:.4f}%"
        lines.append(f"{g['band']} 共 {g['days']} 日，当日等权变动均值 {label}。")
    if a := out.get("audit"):
        lines.append(f"信号审计 · 共 {a['signals']} 条，缺广度或不在窗口内 {a['missing']} 条。")
    if c := out.get("comparison"):
        lines.extend(
            [
                "## 双账户与反证",
                f"共同入场窗口从 {c['common_start']} 开始。{c['pool_count']} 个有分信号中，市场广度 ≥ {s['filter']['threshold']} 保留 {c['kept']} 个。首次分歧 {c['first_divergence'] or '无'}。",
                "初始各 10,000 元。整手单仓，竞价前有仓不买，分项费用到分。收盘估值保留未平仓头寸。FULL 仅作全期参考。",
            ]
        )
        for k, x in out["arms"].items():
            if x["equity_fen"] is None:
                lines.append(f"{k} 账目不完整，保留已核实事件。")
                continue
            lines.append(
                f"{k} 期末 {x['equity_fen'] / 100:,.2f} 元，净收益 {x['net_return_pct']:.4f}%，最大回撤 {x['max_drawdown_pct']:.4f}%，买入 {x['buys']} 次，占仓 {x['occupied_days']} 日，费用 {x['fees_fen'] / 100:.2f} 元，未平仓 {x['open_qty']} 股。"
            )
        if c["percentile"] is not None:
            lines.append(
                f"按月等数量随机过滤 {c['valid_draws']} 组，种子 {s['controls']['seed']}。收益不高于 B 的占 {c['percentile']}%。相对 A 的差值分位数（百分点）{encode(c['quantiles'])}。"
            )
        if c["months"]:
            m = max(c["months"], key=lambda r: abs(r["change_fen"]))
            lines.append(
                f"差额变化最大月份 {m['month']}，当月变化 {m['change_fen'] / 100:+.2f} 元。随机对照匹配信号数，实际成交数可以不同。"
            )
        lines.append(
            "前一交易日收盘后确定信号，次日开盘模拟买入，再下一交易日收盘退出，受阻则顺延至下一开盘。结果仅覆盖归档候选，不能证明真实竞价可成交或样本外有效。"
        )
    if out["issues"]:
        lines.append("待核实项目 " + ", ".join(out["issues"]))
    lines.extend(
        [
            "## 补查与来源",
            f"停止原因 {out['agent']['stop']}，模型状态 {out['agent']['model']}。",
        ]
    )
    for k, x in out["agent"]["observations"].items():
        lines.append(k + " " + encode(x))
    for k, ref in out["references"].items():
        lines.append(f"{k} · {ref}")
    return "\n\n".join(lines) + "\n"
