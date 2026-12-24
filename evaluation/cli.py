"""运行合成评测或离线复核回执。"""

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path

from research_agent.settings import runtime_home

from .report import report
from .runner import collect


def main() -> None:
    """默认离线，显式开启真实模型后才会发生费用。"""
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live", action="store_true")
    group.add_argument("--rescore", type=Path)
    args = parser.parse_args()
    directory = args.rescore or runtime_home() / "evaluation" / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )
    if not args.rescore:
        asyncio.run(collect(directory, args.live))
    result = report(directory)
    print(directory)
    for arm, data in result["summary"].items():
        print(arm, data["successes"], "/", data["n"], data["tokens"], "tokens")


if __name__ == "__main__":
    main()
