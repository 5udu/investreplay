"""逐题执行并保留独立回执，外部模型仅允许审定的合成输入。"""

import asyncio
from pathlib import Path
from time import perf_counter

import httpx

from research_agent.adapters.records import Data, digest, encode
from research_agent.agent.model import MODEL, Unavailable
from research_agent.agent.runtime.contracts import ModelUnavailable

from .baselines import ARMS, Trial
from .contracts import Budget, Case
from .dataset import ROOT, load

APPROVED = "178e3a1f91bf8081e07c995c7931106138562619a58c2365d7da21c046a40611"


def version() -> str:
    """锁定输出对应的评测代码、模型协议和技能声明。"""
    agent = ROOT.parent / "src/research_agent/agent"
    files = [
        *ROOT.glob("*.py"),
        *agent.rglob("*.py"),
        *(ROOT.parent / "skills").rglob("*.md"),
        ROOT.parent / "skills/catalog.toml",
        ROOT / "labels/v1.json",
    ]
    return digest(
        encode(
            {
                p.relative_to(ROOT.parent).as_posix(): digest(p.read_text("utf8"))
                for p in sorted(files)
            }
        )
    )


async def execute(case: Case, budget: Budget, arm: str, live: bool) -> Data:
    """失败计入原始分母，保留实际用量，禁止记录原始异常正文。"""
    trial = Trial(case, budget, live)
    start = perf_counter()
    answer, trace = None, {}
    try:
        async with asyncio.timeout(budget.timeout):
            answer, stop, trace = await trial.run(arm)
    except (
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        Unavailable,
        ModelUnavailable,
    ) as exc:
        stop = (
            str(exc) if isinstance(exc, (Unavailable, ModelUnavailable)) else type(exc).__name__
        )
    return dict(
        id=case.id,
        group=case.group,
        arm=arm,
        answer=answer,
        stop=stop,
        trace=trace,
        calls=trial.calls,
        visible=[r.id for r in trial.visible],
        usage=trial.usage,
        latency_ms=round((perf_counter() - start) * 1000, 2),
    )


async def collect(directory: Path, live: bool = False) -> Data:
    """创建不可覆盖的运行目录，最多并发执行三条独立任务。"""
    cases, budget, key = load()
    skill_digest = digest(
        encode(
            [
                p.read_text("utf8")
                for p in sorted((ROOT.parent / "skills").rglob("*"))
                if p.is_file()
            ]
        )
    )
    if live and (
        key != APPROVED
        or skill_digest != "361bd6ff4f6e66e3a55b32aa9daf9cf8a907fb424bd1915492dec12cf373d05a"
    ):
        raise ValueError("合成数据已变化，禁止外发")
    directory.mkdir(parents=True, exist_ok=False)
    arms = ARMS if live else ("fixed", "current", "optimized")
    meta = dict(
        dataset=key,
        labels_digest=digest((ROOT / "labels/v1.json").read_text("utf8")),
        version=version(),
        model=MODEL if live else "offline-rule",
        budget=budget.model_dump(),
        arms=list(arms),
    )
    (directory / "run.json").write_text(encode(meta), "utf8")
    lock = asyncio.Semaphore(3)

    async def one(case: Case, arm: str) -> Data:
        async with lock:
            row = await execute(case, budget, arm, live)
            (directory / f"{case.id}-{arm}.json").write_text(encode(row), "utf8")
            return row

    jobs = [
        one(c, a)
        for i, c in enumerate(cases)
        for a in arms[i % len(arms) :] + arms[: i % len(arms)]
    ]
    rows = await asyncio.gather(*jobs)
    return dict(**meta, rows=rows)
