"""本地维护入口。命令行不接收模型动作或用户材料中的配置。"""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from pydantic import ValidationError

from .application import market
from .application.records import OPERATIONS, ResearchRecords
from .audit import Event, audit
from .backup import create_backup, restore_backup
from .clock import Clock, SystemClock
from .domain.plans import RecordError
from .samples import load_sample
from .settings import load_settings, runtime_home
from .storage import MigrationResult, migrate, prepare_home


def initialize(home: Path, clock: Clock) -> MigrationResult:
    """校验配置，准备运行目录并执行可重入的数据库迁移。"""
    load_settings()
    prepare_home(home)
    result = migrate(home, clock)
    audit(
        home / "logs", Event.READY, schema_version=result.version, applied_count=result.applied
    )
    return result


def main(argv: list[str] | None = None) -> int:
    """执行本地初始化、备份或恢复，失败返回非零退出码。"""
    parser = argparse.ArgumentParser(prog="research-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="初始化或核验本地运行目录")
    commands.add_parser("serve", help="启动本机投研工作台")
    commands.add_parser("sample", help="校验 A01 输入，仅展示日期与行数")
    records = commands.add_parser("records", help="本地研究记录，从标准输入读取 UTF-8 JSON")
    records.add_argument("operation", choices=OPERATIONS)
    trade = commands.add_parser("trade", help="预览、登记、查阅交易版本与准备核对任务")
    trade.add_argument(
        "operation",
        choices=[
            "preview",
            "register",
            "show",
            "task",
            "answer",
            "review",
            "constraints",
            "follow",
        ],
    )
    commands.add_parser("review-a01", help="离线复算 A01 并输出分组明细，不写业务库")
    quotes = commands.add_parser(
        "market", help="按已登记任务执行 T02、T03、T04，标准输入为 JSON"
    )
    quotes.add_argument("operation", choices=market.OPERATIONS)
    quotes.add_argument("task_id")
    flow = commands.add_parser("workflow", help="离线核对与任务控制")
    flow.add_argument("action", choices=["run", "resume", "status", "cancel", "report"])
    flow.add_argument("task_id")
    flow.add_argument("--after", type=int, default=0)
    flow.add_argument("--revision", type=int)
    commands.add_parser("demo", help="在隔离目录演示合成预案和 A01 历史核对")
    commands.add_parser("ask", help="从标准输入读取自然语言核对问题及本地授权")
    commands.add_parser("mcp-readonly", help="通过 MCP stdio 提供本地报告查询")
    indicator = commands.add_parser("indicator-import", help="导入明确指定的历史指标 CSV")
    indicator.add_argument("file", type=Path)
    indicator.add_argument(
        "--format",
        default="normalized",
        choices=["normalized", "rhi-archive", "stei-close", "stei-0945", "stei-1000"],
    )
    example = commands.add_parser("agent-demo", help="在隔离库对照主 Agent 与离线结果")
    example.add_argument(
        "--live", action="store_true", help="允许向 DeepSeek 发送合成案例摘要，最多三次"
    )
    commands.add_parser("backup", help="备份业务库、快照和成果")
    restore = commands.add_parser("restore", help="恢复到全新的运行目录")
    restore.add_argument("backup_id")
    restore.add_argument("--target", type=Path, required=True)
    from .application import experiment_cli

    experiment_cli.configure(commands)
    args = parser.parse_args(argv)
    try:
        home = runtime_home()
        if args.command in ("experiment", "research"):
            return experiment_cli.execute(args, home)
        if args.command == "serve":
            import uvicorn

            from .api import create_app

            settings = load_settings()
            clock = SystemClock()
            initialize(home, clock)
            uvicorn.run(
                create_app(home, settings, clock),
                host=settings.server.host,
                port=settings.server.port,
                access_log=False,
            )
        elif args.command == "mcp-readonly":
            from .api.mcp import serve_stdio

            sys.stdin.reconfigure(encoding="utf-8")
            sys.stdout.reconfigure(encoding="utf-8")
            serve_stdio(home, "local", clock, sys.stdin, sys.stdout)
        elif args.command == "indicator-import":
            from .adapters.indicator_sources import read_observations
            from .application.indicators import Indicators

            data = read_observations(args.file, args.format)
            print(json.dumps(Indicators(home, "local", clock).ingest(data)))
        elif args.command == "ask":
            from .agent.router import Ask, ask

            request = Ask.model_validate_json(sys.stdin.buffer.read().decode("utf-8-sig"))
            response = asyncio.run(ask(home, "local", SystemClock(), load_settings(), request))
            print(json.dumps(response))
            if response["status"] == "FAILED":
                return 1
        elif args.command == "agent-demo":
            from .agent.demo import evaluate

            print(asyncio.run(evaluate(live=args.live)))
        elif args.command == "demo":
            from .workflows.demo import demo

            print(asyncio.run(demo()))
        elif args.command == "workflow":
            from .workflows.review import ReviewWorkflow
            from .workflows.state import ReviewSpec
            from .workflows.store import RunStore

            store = RunStore(home, "local", SystemClock(), load_settings(), args.task_id)
            if args.action == "report":
                print(store.report())
                return 0
            if args.action == "cancel":
                response = store.cancel(args.revision)
            elif args.action == "status":
                response = store.status(args.after)
            else:
                if store.status()["kind"] == "TRADE_REVIEW":
                    from .workflows.trade import TradeWorkflow

                    response = asyncio.run(TradeWorkflow(store).run())
                    print(json.dumps(response))
                    return int(response["status"] == "FAILED")
                spec = (
                    ReviewSpec.model_validate_json(sys.stdin.buffer.read().decode("utf-8-sig"))
                    if args.action == "run"
                    else None
                )
                response = asyncio.run(ReviewWorkflow(store).run(spec))
            print(json.dumps(response))
            if response["status"] == "FAILED":
                return 1
        elif args.command == "review-a01":
            print(json.dumps(market.preview_a01(load_settings())))
        elif args.command == "market":
            service = market.MarketService(home, "local", SystemClock(), load_settings())
            raw = sys.stdin.buffer.read().decode("utf-8-sig")
            print(json.dumps(service.execute(args.task_id, args.operation, raw)))
        elif args.command in ("records", "trade"):
            load_settings()
            raw = sys.stdin.buffer.read().decode("utf-8-sig")
            operation = "trade-" + args.operation if args.command == "trade" else args.operation
            review = operation == "trade-review"
            result = ResearchRecords(home, "local", SystemClock()).execute(
                "trade-task" if review else operation, raw
            )
            if review:
                from .workflows.store import RunStore
                from .workflows.trade import TradeWorkflow

                store = RunStore(home, "local", SystemClock(), load_settings(), result["id"])
                result = asyncio.run(TradeWorkflow(store).run())
                if result["result"]:
                    result["report"] = store.report()
                if result["status"] == "FAILED":
                    print(json.dumps(result))
                    return 1
            # Windows 管道编码不固定，转义中文后由接收端 JSON 解析器还原。
            print(json.dumps(result))
        elif args.command == "sample":
            data = load_sample(load_settings(), "a01")
            print(
                json.dumps(
                    {
                        "sample_date": data.sample_date.isoformat(),
                        "evaluation_date": data.evaluation_date.isoformat(),
                        "rows": len(data.rows),
                        "scope": "retrospective_only",
                    }
                )
            )
        elif args.command == "init":
            result = initialize(home, SystemClock())
            print(
                json.dumps({"schema_version": result.version, "applied_count": result.applied})
            )
        else:
            load_settings()
            if not (home / "research.sqlite").is_file():
                raise ValueError("尚未初始化")
            prepare_home(home)
            if args.command == "backup":
                backup_id = create_backup(home)
                audit(home / "logs", Event.BACKUP)
                print(json.dumps({"backup_id": backup_id}))
            else:
                restore_backup(home, args.backup_id, args.target)
                audit(home / "logs", Event.RESTORE)
                print(json.dumps({"restored": True}))
    except RecordError as exc:
        print(json.dumps({"code": exc.code, "status": exc.status}), file=sys.stderr)
        return 1
    except ValidationError as exc:
        # 只展示已登记的错误类别，未知键和字段值都可能含有凭据。
        kinds = sorted({item["type"] for item in exc.errors(include_input=False)})
        print("输入校验失败，请核对本地配置及样例格式", kinds, file=sys.stderr)
        return 2
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(
            f"{args.command} 操作失败 ({type(exc).__name__})，请检查配置、路径和数据库版本",
            file=sys.stderr,
        )
        return 1
    return 0
