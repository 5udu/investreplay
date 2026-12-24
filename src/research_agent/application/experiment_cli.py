"""研究材料和实验的本地命令入口。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from ..adapters.records import stamp
from ..adapters.research_sources import register, search
from ..clock import SystemClock
from ..settings import load_settings, resource_root
from ..workflows.store import RunStore
from .experiments import Experiments


def configure(commands: argparse._SubParsersAction) -> None:
    """增加独立的材料和实验子命令。"""
    research = commands.add_parser("research").add_subparsers(dest="action", required=True)
    source = research.add_parser("register").add_mutually_exclusive_group(required=True)
    source.add_argument("--root", type=Path)
    source.add_argument("--demo", action="store_true")
    research.add_parser("search").add_argument("q", nargs="?", default="")
    exp = commands.add_parser("experiment").add_subparsers(dest="action", required=True)
    exp.add_parser("draft")
    run = exp.add_parser("run")
    run.add_argument("version")
    run.add_argument("digest")
    run.add_argument("--rerun", action="store_true")
    exp.add_parser("show").add_argument("task")
    export = exp.add_parser("export")
    export.add_argument("task")
    export.add_argument("table", nargs="?", default="report")


def execute(args: argparse.Namespace, home: Path) -> int:
    """输出 UTF-8 报告或结构化回执。"""
    from ..workflows.experiment import ExperimentWorkflow

    clock = SystemClock()
    settings = load_settings()
    svc = Experiments(home, "local", clock, settings)
    if args.action == "register":
        out = register(
            home,
            "local",
            stamp(clock.now()),
            resource_root() / "examples" if args.demo else args.root.resolve(),
        )
    elif args.action == "search":
        out = search(home, "local", args.q)
    elif args.action == "draft":
        out = svc.write(
            "experiment-draft",
            str(uuid4()),
            json.loads(sys.stdin.buffer.read().decode("utf-8-sig")),
        )
    else:
        run = args.action == "run"
        if run:
            job = svc.write(
                "experiment-cli",
                str(uuid4()),
                {"confirmed_digest": args.digest, "rerun": args.rerun},
                args.version,
            )
            tid = job["id"]
        else:
            tid = args.task
        store = RunStore(home, "local", clock, settings, tid)
        state = asyncio.run(ExperimentWorkflow(store).run()) if run else store.status()
        out = {
            k: state.get(k) for k in ("id", "status", "stage", "stop_reason", "result", "usage")
        }
        if args.action == "export":
            from ..api.experiments import export
            from ..api.views import result_view

            md = store.report()
            report = result_view(home, "local", state["result"]["id"])
            sys.stdout.buffer.write(
                md.encode() if args.table == "report" else export(store, report, args.table)
            )
            return 0
        if state["result"]:
            out["report"] = store.report()
    print(json.dumps(out))
    return int(out.get("status") == "FAILED")
