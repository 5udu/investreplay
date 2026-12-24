"""A13 在临时目录使用相同的合成原件、行情和问题，实测必须显式启用。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ..adapters.records import Data, digest, encode, transaction
from ..settings import Settings, load_settings
from ..workflows.demo import seed
from ..workflows.store import RunStore
from .router import Ask, ask


def profile(settings: Settings, provider: str) -> Settings:
    """仅用于隔离演示的预算，费用按统一上界估算，不代表供应商账单。"""
    config = settings.model_dump()
    config["agent"] = {
        "provider": provider,
        "fen_per_million_tokens": 2000 if provider == "deepseek" else 0,
    }
    config["limits"].update(
        max_steps=24,
        max_model_calls=0 if provider == "off" else 3,
        max_tokens=0 if provider == "off" else 16000,
        max_supplements=1,
        max_cost_fen=100 if provider == "deepseek" else 0,
    )
    return Settings.model_validate(config)


def question(**changes: object) -> Ask:
    """演示问题不包含交易记录或个人素材。"""
    return Ask.model_validate_json(
        encode(
            {
                "request_id": "agent-example",
                "question": "核对昨天的合成观察组预案，是否触发后失效？",
                "decision_at": "2026-12-21T17:00:00+08:00",
                "evaluation_at": "2026-12-22T16:00:00+08:00",
                "dataset": "json",
                **changes,
            }
        )
    )


def verified(store: RunStore) -> Data:
    """读取已提交结果，演示不使用候选输出代替正式结论。"""
    with transaction(store.home) as db:
        row = db.execute(
            "SELECT verification_json FROM result WHERE task_id=?", (store.id,)
        ).fetchone()
        if not row:
            raise ValueError("演示未生成结果")
        return json.loads(row[0])


async def evaluate(*, live: bool = False) -> str:
    """比较完整指标和条件轨迹，忽略各隔离实例单独生成的证据编号。"""
    lines = [
        "# D05 主 Agent 对照评测",
        "",
        "合成预案与合成报价，临时证据编号仅用于展示。",
        "",
        "| 模式 | 核对 | 解释 | 调用 | 已知令牌 | 计价估算上界（分） | 未结算预留（分） | 模型耗时（毫秒） |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    baseline = None
    reports = []
    with TemporaryDirectory() as tmp:
        for provider in ["off", "mock", "deepseek"] if live else ["off", "mock"]:
            source, _ = seed(Path(tmp) / provider, profile(load_settings(), provider))
            response = await ask(
                source.home,
                source.owner,
                source.clock,
                source.settings,
                question(share_aggregates=provider == "deepseek"),
            )
            store = RunStore(
                source.home, source.owner, source.clock, source.settings, response["id"]
            )
            data = verified(store)
            values = {claim["kind"]: claim["values"] for claim in data["claims"]}
            if baseline is None:
                baseline = values
            if baseline != values or values["verdict"]["verdict"] != "INVALIDATED":
                raise ValueError("合成核对不一致")
            agent = data["agent"]
            usage = response["usage"]
            lines.append(
                f"| {provider} | {response['status']} | {agent['status']} | {usage['model_calls']} | {usage['tokens']} | {usage['cost_fen']} | {usage.get('reserved_fen', 0)} | {usage.get('model_ms', 0)} |"
            )
            if provider != "off":
                reports.append(
                    f"## {agent['model']}\n\n"
                    + store.report().replace("# 观察预案核对", "", 1).strip()
                )
    lines.extend(
        [
            "",
            f"全部模式的程序指标和条件轨迹一致。结果指纹 `{digest(encode(baseline))}`。",
            "金额按演示预算单价逐次向上取整，仅用于风控，无法据此确认实际扣费。模拟响应不消耗供应商令牌。",
        ]
    )
    if not live:
        lines.append("本次未调用真实模型。")
    return "\n".join(lines) + "\n\n" + "\n\n".join(reports)
