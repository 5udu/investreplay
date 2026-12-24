"""D03 数据与金融计算回归。只在临时环境写入业务记录。"""

import csv
import json
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest
from pydantic import ValidationError

from research_agent.adapters.records import evidence_record, transaction
from research_agent.application.market import MarketService, preview_a01
from research_agent.application.records import ResearchRecords
from research_agent.backup import create_backup, restore_backup
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.domain.market import SnapshotRequest
from research_agent.domain.plans import Plan, RecordError
from research_agent.settings import Sources, load_settings, runtime_home
from research_agent.tools.get_snapshot import get_snapshot

DATE = "2026-12-22"
DAY = date.fromisoformat(DATE)
S = "SZ990001"
PRIOR = "2026-12-21T16:00:00+08:00"
DECISION = "2026-12-21T17:00:00+08:00"


def at(t):
    return f"{DATE}T{t}:00+08:00"


def quote(price="103", when="15:00", symbol=S, **extra):
    return {
        "symbol": symbol,
        "event_time": at(when),
        "available_at": at(when),
        "kind": "CLOSE" if when == "15:00" else "POINT",
        "adjustment": "raw",
        "prev_close": "100",
        "open": "101",
        "price": price,
        **extra,
    }


def rule(when="10:00", threshold="2", op="ge", **extra):
    return {
        "aggregation": "all",
        "conditions": [
            {
                "subject": S,
                "metric": "return_pct",
                "unit": "pct",
                "window": at(when),
                "operator": op,
                "threshold": threshold,
                **extra,
            }
        ],
    }


def card(symbols=(S,), **changes):
    members = [{"symbol": s, "group_key": "原组", "inclusion_reason": "预案"} for s in symbols]
    return {
        "trade_date": "2026-12-21",
        "topic": "机器人",
        "thesis": "次日核对",
        "original_text": "观察卡",
        "members": members,
        "trigger": rule(),
        "invalidate": rule("14:30", "0", "lt"),
        "observe_window": DATE,
        **changes,
    }


def settings(path, source="json"):
    return load_settings().model_copy(
        update={
            "sources": Sources(
                enabled=["a01"], files={source: str(path)}, sessions=[date(2026, 12, 21), DAY]
            )
        }
    )


def snapshot(
    path, rows, *, source="json", cut="16:00", purpose="EVALUATION", fields=None, day=DAY
):
    if rows is not None:
        path.write_text(json.dumps(rows), encoding="utf8")
    req = {"dataset": source, "scope_ref": "original", "trade_date": day}
    if fields is not None:
        req["fields"] = fields
    return get_snapshot(
        settings(path, source),
        SnapshotRequest(**req),
        scope_ref="original",
        symbols=[S],
        purpose=purpose,
        as_of=datetime.fromisoformat(at(cut)),
    )


def setup_review(tmp_path, clock, plan, rows, cut="16:00"):
    home = runtime_home()
    initialize(home, clock)
    path = tmp_path / "quotes.json"
    path.write_text(json.dumps(rows), encoding="utf8")

    def write(op, data, now=clock):
        return ResearchRecords(home, "local", now).execute(
            op, json.dumps({"request_id": str(uuid4()), "body": data})
        )

    first = FixedClock(datetime.fromisoformat(PRIOR))
    v = write("create", {"plan": plan}, first)
    write(
        "change",
        {
            "plan_id": v["plan_id"],
            "target_version": 1,
            "expected_version": 1,
            "action": "ADOPT",
        },
        first,
    )
    vid = v["plan_version_id"]
    task = write(
        "task",
        {
            "filters": {"plan_version_id": vid},
            "question": "核对",
            "decision_at": DECISION,
            "evaluation_at": at(cut),
        },
    )
    service = MarketService(home, "local", clock, settings(path))

    def run(op, **args):
        return service.execute(task["id"], op, json.dumps(args))

    return run, vid, task["id"]


def pipeline(run, vid, **options):
    ref = run("snapshot", scope_ref=vid, dataset="json", trade_date=DATE)["data"][
        "snapshot_ref"
    ]
    metrics = run("compare", original_ref="原组", quotes_ref=ref, **options)["data"]
    review = run(
        "review", plan_version_id=vid, evaluation_ref=ref, metrics_ref=metrics["metrics_ref"]
    )
    return ref, metrics, review["data"]


def test_a01():
    expected = json.loads(
        (Path(__file__).parents[1] / "fixtures/a01_expected.json").read_text(encoding="utf8")
    )
    result = preview_a01(load_settings())
    stats = result["metrics"]
    for key, name in [("original", "original"), ("comparison", "regrouped")]:
        assert {k: stats[key][k] for k in expected[name]} == expected[name]
    assert stats["original_only"] == expected["original_only"]
    assert stats["comparison_only"] == expected["regrouped_only"]
    assert stats["missing_symbols"] == expected["missing_symbols"]
    assert result["review"]["verdict"] == expected["verdict"]


def test_a05_cutoff_projection_and_unknown(tmp_path):
    rows = [
        quote("103", "10:00"),
        quote("777", "10:00", available_at=at("14:30")),
        quote("888", "11:00", available_at=None),
        quote("999"),
    ]
    path = tmp_path / "source.json"
    early = snapshot(path, rows, cut="11:30", purpose="DECISION", fields=["price"])
    assert len(early.rows) == 1 and early.rows[0].price == 103 and early.rows[0].open is None
    late = snapshot(path, rows, cut="14:30")
    assert len(late.rows) == 1 and late.rows[0].price == 777
    assert len(snapshot(path, rows, purpose="RECONSTRUCTION").rows) == 3
    assert snapshot(path, [quote(available_at=None)]).rows == []
    with pytest.raises(ValidationError):
        snapshot(path, rows, fields=["next_oo"])
    with pytest.raises(RecordError, match="INVALID_QUOTE_SCHEMA"):
        snapshot(path, [quote(next_oo="10")])
    with pytest.raises(RecordError, match="SESSION_NOT_REGISTERED"):
        snapshot(path, rows, day=date(2026, 12, 20))
    with pytest.raises(RecordError, match="FUTURE_SESSION"):
        snapshot(path, rows, day=date(2026, 12, 23))
    with pytest.raises(RecordError, match="UNKNOWN_AVAILABILITY"):
        snapshot(path, None, source="duckdb", purpose="DECISION")


def test_csv_and_conflicts(tmp_path):
    path = tmp_path / "quotes.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(quote()))
        writer.writeheader()
        writer.writerows([quote(), quote()])
    assert len(snapshot(path, None, source="csv").rows) == 1
    path.write_text("symbol,price\nSZ990001,103\n", encoding="utf8")
    with pytest.raises(RecordError, match="MISSING_COLUMN_event_time"):
        snapshot(path, None, source="csv")
    with pytest.raises(RecordError, match="QUOTE_CONFLICT"):
        snapshot(path, [quote(), quote("99")])
    with pytest.raises(RecordError, match="ADJUSTMENT_CONFLICT"):
        snapshot(path, [quote(), quote("99", "10:00", adjustment="qfq")])


def test_report(tmp_path):
    path = tmp_path / "q.md"
    text = """# 2026 年 12 月 22 日 A 股盘后核对表
## 1 只昨日涨停股的分时反馈
|代码|名称|昨日首项|昨收|开盘|09:35|10:00|11:30|14:30|收盘涨幅|收盘价|
|---|---|---|---|---|---|---|---|---|---|---|
|990001|测试|机器人|100|+1.00%|+2%|+3%|+4%|-1%|+3%|103|
"""
    path.write_text(text, encoding="utf8")
    result = snapshot(path, None, source="report", purpose="RECONSTRUCTION")
    assert result.rows[0].price == 103 and result.rows[0].available_at is None
    path.write_text(text.replace("|昨收|", "|其他|"), encoding="utf8")
    with pytest.raises(RecordError, match="MISSING_COLUMN_昨收"):
        snapshot(path, None, source="report", purpose="RECONSTRUCTION")


def test_duckdb_read_only(tmp_path):
    path = tmp_path / "q.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("""CREATE TABLE stock_daily(ts_code VARCHAR,trade_date DATE,open DOUBLE,
         close DOUBLE,volume DOUBLE,source VARCHAR,adj_type VARCHAR,fetched_at TIMESTAMP)""")
        db.execute("""INSERT INTO stock_daily VALUES
        ('990001','2026-12-21',9,10,1,'x','qfq',NULL),
        ('990001','2026-12-22',10,11,1,'x','qfq',NULL),
        ('990001','2026-12-22',8,9,1,'x','raw',NULL)""")
    before = path.read_bytes()
    row = snapshot(path, None, source="duckdb", purpose="RECONSTRUCTION").rows[0]
    assert row.price == 11 and row.prev_close == 10
    assert before == path.read_bytes()


def test_a06_coverage(tmp_path, clock):
    members = [S, "SZ000001", "SZ000002", "SZ000003", "SZ000004"]
    plan = card(members)
    for s in [S, "SH600000"]:
        plan["members"].append({"symbol": s, "group_key": "对照", "inclusion_reason": "补充"})
    rows = [
        quote("95"),
        quote("100", symbol=members[1]),
        quote(symbol=members[2], prev_close="0"),
        quote(symbol=members[3], status="NO_TRADE"),
        quote(symbol="SH600000", open=None),
    ]
    run, vid, _ = setup_review(tmp_path, clock, plan, rows)
    _, m, _ = pipeline(run, vid, comparison_ref="对照")
    group = m["original"]
    assert group["n_valid"] == 2 and group["n_total"] == 5
    assert m["invalid_price_symbols"] == ["SZ000002"]
    assert group["n_loss_ge_5pct"] == 1 and group["n_up"] == 0
    assert group["mean_close_pct"] == "-2.500000"
    assert group["denominators"]["mean_from_open_pct"] == 3
    assert m["comparison"]["denominators"]["mean_open_pct"] == 1
    assert m["comparison_only"] == ["SH600000"] and m["intersection"] == [S]
    assert m["missing_symbols"] == [members[4]] and m["no_trade_symbols"] == [members[3]]
    gaps = {r["symbol"]: r["gaps"] for r in group["details"]}
    assert gaps[members[2]]["close_pct"] == "INVALID_PRICE"


def test_empty_group(tmp_path, clock):
    run, vid, _ = setup_review(tmp_path, clock, card([], trigger=None, invalidate=None), [])
    _, m, r = pipeline(run, vid)
    assert m["original"]["n_total"] == 0 and m["original"]["mean_close_pct"] is None
    assert r["verdict"] == "INSUFFICIENT"


@pytest.mark.parametrize(
    ("rows", "cut", "verdict"),
    [
        ([quote("103", "10:00"), quote("99", "14:30")], "16:00", "INVALIDATED"),
        ([quote("101", "10:00"), quote("99", "14:30")], "16:00", "NOT_TRIGGERED"),
        ([quote("102", "10:00"), quote("100", "14:30")], "16:00", "CONFIRMED"),
        ([quote()], "16:00", "INSUFFICIENT"),
        ([quote("103", "10:00")], "09:45", "PENDING"),
        ([quote("103", "10:00")], "16:00", "INSUFFICIENT"),
    ],
)
def test_a07(tmp_path, clock, rows, cut, verdict):
    run, vid, _ = setup_review(tmp_path, clock, card(), rows, cut)
    _, _, r = pipeline(run, vid)
    assert r["verdict"] == verdict
    if verdict == "INVALIDATED":
        assert r["trajectory"] == ["TRIGGERED", "INVALIDATED"]


@pytest.mark.parametrize(("aggregation", "verdict"), [("all", "MIXED"), ("any", "CONFIRMED")])
def test_group_rules(tmp_path, clock, aggregation, verdict):
    conditions = rule(threshold="1", subject="原组", metric="mean_return_pct")["conditions"]
    conditions += rule(threshold="2", subject="原组", metric="n_up", unit="count")["conditions"]
    plan = card(
        (S, "SZ000001"),
        trigger={"aggregation": aggregation, "conditions": conditions},
        invalidate=None,
    )
    run, vid, _ = setup_review(
        tmp_path, clock, plan, [quote("103", "10:00"), quote("99", "10:00", "SZ000001")]
    )
    _, _, r = pipeline(run, vid)
    assert r["verdict"] == verdict
    assert [c["matched"] for c in r["trigger"]["checks"]] == [True, False]


def test_no_expressions_or_nonmembers():
    for invalid in [
        rule(op="eval"),
        rule(subject="SH600000"),
        rule(unit="count"),
        rule(when="10:00", window="10:00"),
    ]:
        with pytest.raises(ValidationError):
            Plan.model_validate_json(json.dumps(card(trigger=invalid)))


def test_frozen_refs_and_recovery(tmp_path, clock):
    run, vid, task = setup_review(
        tmp_path, clock, card(), [quote(), quote("103", "10:00"), quote("99", "14:30")]
    )
    ref, m, r = pipeline(run, vid)
    assert pipeline(run, vid) == (ref, m, r)
    path = tmp_path / "quotes.json"
    path.write_text(json.dumps([quote("80")]), encoding="utf8")
    changed = run("snapshot", scope_ref=vid, dataset="json", trade_date=DATE)["data"][
        "snapshot_ref"
    ]
    assert ref != changed
    with pytest.raises(RecordError, match="SNAPSHOT_MISMATCH"):
        run("review", plan_version_id=vid, evaluation_ref=changed, metrics_ref=m["metrics_ref"])
    with pytest.raises(RecordError, match="REVIEW_ALREADY_FROZEN"):
        pipeline(run, vid)
    with pytest.raises(RecordError, match="SCOPE_MISMATCH"):
        run("snapshot", scope_ref="foreign", dataset="json", trade_date=DATE)
    restored = tmp_path / "restored"
    restore_backup(runtime_home(), create_backup(runtime_home()), restored)
    with transaction(restored) as db:
        result = evidence_record(db, "local", r["review_ref"])
        assert result["content"]["result"]["verdict"] == "INVALIDATED"
        assert ref in result["parents"] and m["metrics_ref"] in result["parents"]
        assert (
            db.execute("SELECT count(*) FROM plan_review WHERE task_id=?", (task,)).fetchone()[
                0
            ]
            == 1
        )
    service = MarketService(restored, "local", clock, settings(path))
    replay = service.execute(
        task, "compare", json.dumps({"quotes_ref": ref, "original_ref": "原组"})
    )
    assert replay["data"] == m


def test_decision_data_cannot_be_reused_or_read_by_other_task(tmp_path, clock):
    row = quote(
        event_time="2026-12-21T15:00:00+08:00",
        available_at="2026-12-21T15:05:00+08:00",
        ingested_at=at("16:00"),
    )
    newer = {**row, "price": "777", "available_at": "2026-12-21T17:01:00+08:00"}
    run, vid, task = setup_review(tmp_path, clock, card(), [row, newer, quote()])
    decision = run(
        "decision", scope_ref=vid, dataset="json", trade_date="2026-12-21", fields=["price"]
    )
    ref = decision["data"]["snapshot_ref"]
    with transaction(runtime_home()) as db:
        data = evidence_record(db, "local", ref)["content"]
        assert len(data["rows"]) == 1
        stored = data["rows"][0]
        assert stored["price"] == "103" and "open" not in stored and "ingested_at" not in stored
    with pytest.raises(RecordError, match="SNAPSHOT_PURPOSE_MISMATCH"):
        run("compare", original_ref="原组", quotes_ref=ref)
    foreign = MarketService(runtime_home(), "other", clock, settings(tmp_path / "quotes.json"))
    with pytest.raises(RecordError, match="TASK_NOT_FOUND"):
        foreign.execute(task, "compare", "{}")
    run2, _, _ = setup_review(tmp_path, clock, card(), [quote()])
    with pytest.raises(RecordError, match="REFERENCE_SCOPE_MISMATCH"):
        run2("compare", original_ref="原组", quotes_ref=ref)


def test_unavailable_sources_and_time_boundaries(tmp_path):
    path = tmp_path / "quotes.json"
    with pytest.raises(RecordError, match="SOURCE_UNAVAILABLE"):
        snapshot(path, None)
    with pytest.raises(RecordError, match="INVALID_QUOTE_SCHEMA"):
        snapshot(path, [quote("102", "09:20")])
    with pytest.raises(RecordError, match="INVALID_QUOTE_SCHEMA"):
        snapshot(path, [quote(available_at=at("11:30"))])
    no_data = snapshot(path, [quote(available_at=None)])
    assert "UNKNOWN_AVAILABILITY_EXCLUDED" in no_data.warnings
    with pytest.raises(RecordError, match="SOURCE_NOT_AUTHORIZED"):
        get_snapshot(
            load_settings(),
            SnapshotRequest(dataset="json", trade_date=DAY, scope_ref="a"),
            scope_ref="a",
            symbols=[S],
            purpose="DECISION",
            as_of=datetime.fromisoformat(at("16:00")),
        )


def test_rule_versions_and_uncertain_order(tmp_path, clock):
    plan = card(invalidate=rule("10:00", "4", "lt"))
    assert Plan.model_validate_json(json.dumps(plan)).rule_version == "point-v1"
    run, vid, _ = setup_review(tmp_path, clock, plan, [quote("103", "10:00")])
    _, _, review = pipeline(run, vid)
    assert review["verdict"] == "INSUFFICIENT" and "ORDER_UNCERTAIN" in review["gaps"]


def test_text_plan_keeps_original_wording(tmp_path, clock):
    plan = card(trigger="同时走强", invalidate=None)
    run, vid, _ = setup_review(tmp_path, clock, plan, [quote()])
    _, _, review = pipeline(run, vid)
    assert review["verdict"] == "INSUFFICIENT" and review["gaps"] == ["UNSTRUCTURED_CONDITION"]
