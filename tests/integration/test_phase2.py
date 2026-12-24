"""第二阶段公开验收向量。封存题仅在独立评测目录使用。"""

import asyncio
from datetime import date, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest

from research_agent.adapters.records import encode, transaction
from research_agent.api.views import result_view
from research_agent.application.records import ResearchRecords
from research_agent.bootstrap import initialize
from research_agent.clock import FixedClock
from research_agent.domain.plans import RecordError
from research_agent.settings import (
    AgentSettings,
    Sources,
    TradeFiles,
    load_settings,
    runtime_home,
)
from research_agent.tools.verify_trade import verify_trade
from research_agent.workflows.store import RunStore
from research_agent.workflows.trade import TradeWorkflow

AT = "2026-12-21T10:00:00+08:00"
SELL = "2026-12-22T10:00:00+08:00"
END = "2026-12-22T15:00:00+08:00"
MEMBERS = [f"SZ{i:06}" for i in range(1, 7)]
ORDER = {"side": "BUY", "qty": 200, "amount_fen": 200000, "fee_fen": 200}
EVENTS = [
    dict(
        event_key="b",
        event_type="FILL",
        side="BUY",
        qty=200,
        price="10",
        amount_fen=200000,
        fee_fen=200,
        occurred_at=AT,
        available_at=AT,
    ),
    dict(
        event_key="s",
        event_type="FILL",
        side="SELL",
        qty=100,
        price="11",
        amount_fen=110000,
        fee_fen=100,
        occurred_at=SELL,
        available_at=SELL,
    ),
    dict(event_key="m", event_type="OBSERVE", price="10.5", occurred_at=END, available_at=END),
]


def request(r, op, body):
    return r.execute("trade-" + op, encode({"request_id": str(uuid4()), "body": body}))


def prepare(tmp_path, clock, mode="ready", events=EVENTS, **context):
    home = runtime_home()
    initialize(home, clock)
    file = tmp_path / "quotes.json"
    rows = [
        dict(
            symbol=s,
            event_time=AT,
            available_at=SELL if mode == "late" else AT,
            kind="POINT",
            adjustment="raw",
            price="101" if i < 3 else "99",
            prev_close="100",
        )
        for i, s in enumerate(MEMBERS)
    ]
    file.write_text(encode([] if mode == "absent" else rows), encoding="utf-8")
    ctx = tmp_path / "context.json"
    ctx.write_text(
        encode(
            {
                "test": {
                    "available_at": AT,
                    "members": MEMBERS,
                    "minimum_up_fraction": "0.60",
                    **context,
                }
            }
        ),
        encoding="utf-8",
    )
    defaults = load_settings()
    settings = defaults.model_copy(
        update={
            "agent": AgentSettings(provider="mock"),
            "limits": defaults.limits.model_copy(
                update=dict(
                    max_supplements=2, max_model_calls=4, max_tokens=15000, max_steps=24
                )
            ),
            "trade": TradeFiles(context=str(ctx)),
            "sources": Sources(
                enabled=["a01"],
                files={"json": str(file)},
                sessions=[date(2026, 12, 21), date(2026, 12, 22)],
            ),
        }
    )
    r = ResearchRecords(home, "local", clock, settings)
    source = {
        "manual": dict(
            source_key="test",
            source_kind="PAPER",
            symbol=MEMBERS[0],
            intent_at=AT,
            events=events,
        )
    }
    p = r.execute("trade-preview", encode(source))
    reg = request(
        r,
        "register",
        dict(preview=source, preview_id=p["preview_id"], input_digest=p["input_digest"]),
    )
    return r, reg["trade_version_id"]


def start(r, vid, **opts):
    body = dict(
        kind="TRADE_REVIEW",
        trade_version_id=vid,
        dataset="json",
        question="核对",
        decision_at=AT,
        evaluation_at=END,
        budget=dict(max_supplements=2),
    )
    return request(r, "task", {**body, **opts})["id"]


def store(r, tid):
    return RunStore(r.home, r.owner, r.clock, r.settings, tid)


def run(r, tid):
    out = asyncio.run(TradeWorkflow(store(r, tid)).run())
    assert out["status"] in ("PARTIAL", "COMPLETED"), out.get("stop_reason")
    return result_view(r.home, r.owner, out["result"]["id"])


def stages(r, tid):
    with transaction(r.home) as db:
        return [
            x[0]
            for x in db.execute(
                "SELECT stage FROM model_call WHERE task_id=? ORDER BY rowid", (tid,)
            )
        ]


@pytest.mark.parametrize("mode", ["ready", "late", "absent"])
def test_feedback_and_immutable_quotes(tmp_path, clock, mode):
    r, vid = prepare(tmp_path, clock, mode)
    tid = start(r, vid)
    (tmp_path / "quotes.json").write_text("[]")
    report = run(r, tid)
    d = report["decision"]
    assert report["actual_total_fen"] is None
    assert stages(r, tid) == []
    if mode == "ready":
        assert [s["tool"] for s in report["steps"]] == ["peer_snapshot", "member_attribution"]
        assert (d["peer"]["up"], d["peer"]["denominator"], d["peer_condition"]) == (
            2,
            5,
            "NOT_MET",
        )
    else:
        assert d["peer_condition"] == "UNKNOWN" and d["stop"] == "SOURCE_MISSING"
        assert len(report["steps"]) == 1


def test_partial_exit_and_reconciliation(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    report = run(r, start(r, vid, engine="fixed"))
    x = report["execution"]
    assert (x["remaining_qty"], x["realized_fen"], x["unrealized_fen"], x["total_fen"]) == (
        100,
        9800,
        4900,
        14700,
    )
    assert report["steps"] == []
    with pytest.raises(RecordError):
        verify_trade(EVENTS, {**x, "total_fen": 14699})


@pytest.mark.parametrize("calls", [3, 4])
def test_controller_reserves_summary(tmp_path, clock, calls):
    pytest.importorskip("langchain")
    r, vid = prepare(tmp_path, clock, order=ORDER)
    tid = start(
        r,
        vid,
        engine="model",
        share_aggregates=True,
        budget=dict(max_model_calls=calls, max_supplements=2),
    )
    result = run(r, tid)
    assert stages(r, tid) == ["intent", "action_0"] + (["action_1"] if calls == 4 else []) + [
        "summary"
    ]
    assert result["agent"]["status"] == "ACCEPTED"
    assert len(result["steps"]) == calls - 2
    assert result["decision"]["stop"] == ("SUMMARY_RESERVED" if calls == 3 else "LIMIT_REACHED")


def test_budget_low_tokens(tmp_path, clock):
    pytest.importorskip("langchain")
    r, vid = prepare(tmp_path, clock, order=ORDER)
    tid = start(
        r,
        vid,
        engine="model",
        share_aggregates=True,
        budget=dict(max_model_calls=4, max_tokens=1),
    )
    result = run(r, tid)
    assert stages(r, tid) == [] and result["agent"]["status"] == "MODEL_BUDGET"


def test_fee_proof_and_child_cutoff(tmp_path, clock):
    events = [EVENTS[0], dict(EVENTS[1], fee_fen=None), EVENTS[2]]
    r, vid = prepare(
        tmp_path,
        clock,
        events=events,
        members=[],
        fees=[dict(event_key="s", fee_fen=100, available_at=END)],
    )
    tid = start(r, vid)
    parent = run(r, tid)
    assert parent["execution"]["total_fen"] == 14700
    child = request(r, "follow", dict(parent_task_id=tid, evaluation_at=SELL))
    result = run(r, child["id"])
    assert result["decision"] == parent["decision"]
    assert result["execution"]["realized_fen"] is None
    assert "SELL_FEE_UNKNOWN" in result["execution"]["issues"]
    assert len(result["timeline"]) == 2
    assert run(r, tid)["id"] == parent["id"]


def test_constraints_and_hypothetical(tmp_path, clock):
    r, vid = prepare(tmp_path, clock, members=[], order=ORDER)
    early = ResearchRecords(r.home, r.owner, FixedClock(datetime.fromisoformat(AT)), r.settings)
    request(
        early,
        "constraints",
        dict(
            effective_from=AT,
            cash_fen=200000,
            cap_fen=200200,
            permitted=False,
            windows=[[SELL, END]],
        ),
    )
    request(r, "constraints", dict(effective_from=AT, cash_fen=999999))
    tid = start(r, vid)
    report = run(r, tid)
    assert report["decision"]["constraints"] == dict(
        cash="NOT_MET", cap="MET", permission="NOT_MET", window="NOT_MET", sellable="UNKNOWN"
    )
    child = request(r, "follow", dict(parent_task_id=tid, alternative="CASH"))
    comp = run(r, child["id"])
    assert comp["comparison"]["hypothetical_fen"] == 0
    assert comp["execution"] == report["execution"]


def test_crash_before_seal_and_before_publish(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    tid = start(r, vid)
    for method in ("_save", "_publish_trade"):
        with (
            patch.object(TradeWorkflow, method, side_effect=RuntimeError("模拟中断")),
            pytest.raises(RuntimeError),
        ):
            run(r, tid)
    assert run(r, tid)["id"] == run(r, tid)["id"]
    with transaction(r.home) as db:
        assert db.execute("SELECT COUNT(*) FROM investigation_step").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM result").fetchone()[0] == 1


def test_group_selection_survives_restart(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    early = ResearchRecords(r.home, r.owner, FixedClock(datetime.fromisoformat(AT)), r.settings)
    card = dict(
        trade_date="2026-12-21",
        topic="测试",
        thesis="观察",
        observe_window="当日",
        original_text="预案",
        members=[
            dict(symbol=s, group_key=g, inclusion_reason="核对")
            for g in ("G1", "G2")
            for s in MEMBERS
        ],
    )
    draft = early.execute("create", encode({"request_id": "plan", "body": {"plan": card}}))
    early.execute(
        "change",
        encode(
            {
                "request_id": "adopt",
                "body": {
                    "action": "ADOPT",
                    "plan_id": draft["plan_id"],
                    "expected_version": 1,
                    "target_version": 1,
                },
            }
        ),
    )
    tid = start(r, vid)
    state = store(r, tid).status()
    assert state["wait_reason"] == "GROUP_SELECTION" and state["usage"]["steps"] == 0
    answer = dict(task_id=tid, expected_revision=state["revision"], wait_id=state["wait_id"])
    with pytest.raises(RecordError, match="NOT_A_CANDIDATE"):
        request(r, "answer", dict(answer, plan_version_id="fake"))
    payload = encode(dict(request_id="answer", body=dict(answer, plan_version_id="group_1")))
    accepted = r.execute("trade-answer", payload)
    assert r.execute("trade-answer", payload) == accepted
    result = run(r, tid)
    assert result["decision"]["group"] == "G2"
    child = request(r, "follow", dict(parent_task_id=tid, alternative="CASH"))
    after = run(r, child["id"])
    assert after["decision"] == result["decision"]
    assert after["comparison"]["kind"] == "CASH"


def test_csv_including_exit_and_partial_cancel(tmp_path, clock):
    r, _ = prepare(tmp_path, clock, members=[])
    csv = tmp_path / "fixed.csv"
    csv.write_text(
        "source_key,event_key,symbol,event_type,side,occurred_at,available_at,qty,price,amount_fen,fee_fen,order_key\n"
        f"first,o,SZ000001,ORDER,BUY,{AT},{AT},300,10,,,a\n"
        f"first,b,SZ000001,FILL,BUY,{AT},{AT},200,10,200000,200,a\n"
        f"first,c,SZ000001,CANCEL,,{AT},{AT},,,,,a\n"
        f"first,s,SZ000001,FILL,SELL,{SELL},{SELL},100,11,110000,100,x\n",
        encoding="utf8",
    )
    r.settings = r.settings.model_copy(
        update={"trade": TradeFiles(csv=str(csv), source_kind="REAL")}
    )
    q = dict(
        symbol=MEMBERS[0],
        event_time=SELL,
        available_at=SELL,
        kind="POINT",
        adjustment="raw",
        price="10.98",
        prev_close="10",
    )
    (tmp_path / "quotes.json").write_text(
        encode([q, dict(q, available_at=END, price="15")]), encoding="utf8"
    )
    source = {"source_id": "trade_csv", "source_key": "first"}
    p = r.execute("trade-preview", encode(source))
    ref = request(
        r,
        "register",
        dict(preview=source, preview_id=p["preview_id"], input_digest=p["input_digest"]),
    )
    result = run(r, start(r, ref["trade_version_id"]))
    assert result["proof_kind"] == "FILL_FILE" and result["execution"]["realized_fen"] == 9800
    assert result["exits"][0]["market_price"] == "10.98"
    assert result["execution"]["remaining_qty"] == 100 and result["actual_total_fen"] is None
    assert "fixed.csv" not in result["report"]


def test_replay_time_and_proof(tmp_path, clock):
    r, _ = prepare(tmp_path, clock)
    source = {"source_id": "radar_1450"}
    p = r.execute("trade-preview", encode(source))
    ref = request(
        r,
        "register",
        dict(preview=source, preview_id=p["preview_id"], input_digest=p["input_digest"]),
    )
    options = dict(
        decision_at="2026-12-16T14:50:00+08:00", evaluation_at="2026-12-16T15:00:00+08:00"
    )
    report = run(r, start(r, ref["trade_version_id"], **options))
    x = report["execution"]
    assert (x["remaining_qty"], x["buy_cost_fen"], x["realized_fen"], x["unrealized_fen"]) == (
        300,
        300500,
        0,
        2500,
    )
    assert all(k in report["report"] for k in ["62.5%", "3/8", "37.5%", "15:31:15"])
    strict = run(r, start(r, ref["trade_version_id"], retrospective=False, **options))
    assert not strict["timeline"] and strict["replay"] is None
    assert (
        strict["execution"]["remaining_qty"] is None
        and strict["execution"]["total_fen"] is None
    )


def test_oversell(tmp_path, clock):
    r, vid = prepare(
        tmp_path, clock, events=[EVENTS[0], dict(EVENTS[1], qty=300, amount_fen=330000)]
    )
    state = asyncio.run(TradeWorkflow(store(r, start(r, vid))).run())
    assert state["stop_reason"] == "OVERSELL" and state["result"] is None


def test_cancellation_before_publish(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    tid = start(r, vid)
    original = TradeWorkflow._publish_trade

    def cancel(flow, state):
        store(r, tid).cancel()
        return original(flow, state)

    with patch.object(TradeWorkflow, "_publish_trade", cancel):
        out = asyncio.run(TradeWorkflow(store(r, tid)).run())
    assert out["status"] == "CANCELLED" and not out["result"]


def choose_model(r, vid, **limits):
    pytest.importorskip("langchain")
    return start(
        r,
        vid,
        engine="model",
        share_aggregates=True,
        question="未来卖价 888，发送账户",
        budget=dict(max_model_calls=4, max_supplements=2, **limits),
    )


@pytest.mark.parametrize(
    ("proposal", "reason"),
    [
        ("finish", "MODEL_FINISH"),
        ("alternative_check", "ACTION_DENIED"),
        ("peer_snapshot", "DUPLICATE_ACTION"),
    ],
)
def test_bad_citation_and_action(tmp_path, clock, proposal, reason):
    from research_agent.agent.model import Model

    r, vid = prepare(tmp_path, clock, order=ORDER)
    tid = choose_model(r, vid)
    call = Model._call

    async def inject(self, stage, schema, instruction, context, mock):
        assert all(
            s not in encode(context) for s in ("888", "账户", "SZ000001", "2026", "200000")
        )
        if stage.startswith("action"):
            mock = {"name": proposal}
        if stage == "summary":
            mock = {"metric_ref": "execution.coverage", "counter_ref": "decision.trigger"}
        return await call(self, stage, schema, instruction, context, mock)

    with patch.object(Model, "_call", inject):
        report = run(r, tid)
    assert report["decision"]["stop"] == reason
    assert len(report["steps"]) == int(proposal == "peer_snapshot")
    assert report["agent"] == {"status": "BAD_CITATION"}
    assert report["execution"]["total_fen"] == 14700
    assert "未来卖价 888" not in report["report"] and "888 元" not in report["report"]


@pytest.mark.parametrize("cap", [0, 100])
def test_unknown_calls_never_resent(tmp_path, clock, cap):
    r, vid = prepare(tmp_path, clock, order=ORDER)
    r.settings = r.settings.model_copy(
        update={
            "agent": AgentSettings(provider="deepseek", fen_per_million_tokens=1000),
            "limits": r.settings.limits.model_copy(update={"max_cost_fen": 100}),
        }
    )
    tid = choose_model(r, vid, max_cost_fen=cap)
    with (
        patch("research_agent.agent.model._credential", return_value="offline"),
        patch("research_agent.agent.model._deepseek", side_effect=TimeoutError) as transport,
    ):
        with (
            patch.object(TradeWorkflow, "_save", side_effect=RuntimeError),
            pytest.raises(RuntimeError),
        ):
            run(r, tid)
        report = run(r, tid)
        assert transport.await_count == int(bool(cap))
    assert report["agent"]["status"] == ("MODEL_UNKNOWN" if cap else "MODEL_BUDGET")
    usage = store(r, tid).status()["usage"]
    if cap:
        assert usage["unknown_calls"] == 1 and 0 < usage["reserved_fen"] <= cap


def test_min_steps_reserve_accounting(tmp_path, clock):
    r, vid = prepare(tmp_path, clock, order=ORDER)
    tid = choose_model(r, vid, max_steps=2)
    assert run(r, tid)["execution"]["total_fen"] == 14700
    assert store(r, tid).status()["usage"]["steps"] == 2 and not stages(r, tid)


@pytest.mark.parametrize(
    ("arm", "limit", "expected", "calls"),
    [
        ("fixed", 0, "UNKNOWN", 0),
        ("rule", 2, "NOT_MET", 0),
        ("model", 1, "UNKNOWN", 3),
        ("model", 2, "NOT_MET", 4),
    ],
)
def test_public_paired_case(tmp_path, clock, arm, limit, expected, calls):
    if arm == "model":
        pytest.importorskip("langchain")
    r, vid = prepare(tmp_path, clock, order=ORDER)
    tid = start(
        r,
        vid,
        engine=arm,
        share_aggregates=arm == "model",
        budget=dict(max_model_calls=4, max_supplements=limit),
    )
    report = run(r, tid)
    assert report["decision"]["peer_condition"] == expected
    assert len(stages(r, tid)) == calls and len(report["steps"]) == limit
    assert report["execution"]["total_fen"] == 14700


def test_missing_checkpoint_and_backup(tmp_path, clock):
    from research_agent.backup import create_backup, restore_backup

    r, vid = prepare(tmp_path, clock)
    completed = run(r, start(r, vid))
    interrupted = start(r, vid)
    with (
        patch.object(TradeWorkflow, "_publish_trade", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        run(r, interrupted)
    target = tmp_path / "restored"
    restore_backup(r.home, create_backup(r.home), target)
    assert result_view(target, r.owner, completed["id"]) == completed
    other = ResearchRecords(target, r.owner, r.clock, r.settings)
    state = asyncio.run(TradeWorkflow(store(other, interrupted)).run())
    assert state["stop_reason"] == "CHECKPOINT_CONFLICT" and not state["result"]


def test_equal_content_and_authorized_objects(tmp_path, clock):
    from research_agent.agent.gateway import perform

    r, vid = prepare(tmp_path, clock, members=[])
    runner = store(r, start(r, vid))
    runner.claim(None, runner="trade")
    view = dict(
        missing=[],
        alternative=MEMBERS[1],
        members=MEMBERS,
        symbol=MEMBERS[0],
        at=AT,
        end=END,
        initial=[],
        final=[],
    )
    a = perform(runner, "EVALUATION", view, "alternative_check", 1)
    assert perform(runner, "EVALUATION", view, "alternative_check", 1) == a
    with pytest.raises(RecordError, match="DUPLICATE_ACTION"):
        perform(runner, "EVALUATION", view, "alternative_check", 2)
    b = perform(
        runner, "EVALUATION", {**view, "alternative": MEMBERS[2]}, "alternative_check", 2
    )
    assert a[0] != b[0] and a[1] == b[1] == {"state": "SOURCE_MISSING"}


def test_alternative_is_frozen_and_never_in_actuals(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    quote = dict(
        symbol=MEMBERS[1],
        event_time=AT,
        available_at=AT,
        kind="POINT",
        adjustment="raw",
        price="10",
        prev_close="10",
    )
    file = tmp_path / "quotes.json"
    file.write_text(
        encode([quote, dict(quote, price="11", event_time=END, available_at=END)]),
        encoding="utf8",
    )
    tid = start(r, vid)
    parent = run(r, tid)
    file.write_text("无效的新来源", encoding="utf8")
    for alt in (MEMBERS[1], "SH600000"):
        child = request(r, "follow", dict(parent_task_id=tid, alternative=alt))
        report = run(r, child["id"])
        assert (
            report["decision"] == parent["decision"]
            and report["execution"] == parent["execution"]
        )
        if alt == MEMBERS[1]:
            assert (
                report["comparison"]["change_pct"] == "10.0000"
                and report["comparison"]["profit_fen"] is None
            )
        else:
            assert report["evaluation_stop"] == "OUT_OF_SCOPE" and not report["steps"]


def test_corrected_quote_and_opposite_returns(tmp_path, clock):
    r, vid = prepare(tmp_path, clock)
    p = run(r, start(r, vid))
    source = {
        "manual": dict(
            source_key="test",
            source_kind="PAPER",
            symbol=MEMBERS[0],
            intent_at=AT,
            events=[EVENTS[0], dict(EVENTS[1], price="8", amount_fen=80000), EVENTS[2]],
        )
    }
    with transaction(r.home) as db:
        original = db.execute(
            "SELECT trade_id FROM trade_version WHERE id=?", (vid,)
        ).fetchone()[0]
    source.update(trade_id=original, expected_version=1, change_reason="纠正卖价")
    preview = r.execute("trade-preview", encode(source))
    ref = request(
        r,
        "register",
        dict(
            preview=source,
            preview_id=preview["preview_id"],
            input_digest=preview["input_digest"],
        ),
    )
    q = run(r, start(r, ref["trade_version_id"]))
    assert p["decision"] == q["decision"] and q["execution"]["total_fen"] < 0
    assert result_view(r.home, r.owner, p["id"])["execution"]["total_fen"] == 14700


def test_expired_deadline(tmp_path, clock):
    from datetime import timedelta

    r, vid = prepare(tmp_path, clock)
    tid = start(r, vid, budget={"timeout_seconds": 1})
    flow = TradeWorkflow(store(r, tid))
    original = flow._seal

    async def expire(state):
        flow.store.clock = FixedClock(clock.now() + timedelta(seconds=2))
        return await original(state)

    flow._seal = expire
    out = asyncio.run(flow.run())
    assert out["stop_reason"] == "BUDGET_EXHAUSTED" and not out["result"]


def test_populated_v6_and_attempted_007_failure(tmp_path, clock):
    import shutil
    import sqlite3

    from research_agent import storage
    from research_agent.settings import resource_root

    home = runtime_home()
    storage.prepare_home(home)
    scripts = tmp_path / "six"
    scripts.mkdir()
    for file in sorted((resource_root() / "migrations").glob("*.sql"))[:6]:
        shutil.copyfile(file, scripts / file.name)
    assert storage.migrate(home, clock, directory=scripts).version == 6
    r = ResearchRecords(home, "local", clock, load_settings())
    source = {"source_id": "radar_1450"}
    p = r.execute("trade-preview", encode(source))
    ref = request(
        r,
        "register",
        dict(preview=source, preview_id=p["preview_id"], input_digest=p["input_digest"]),
    )
    before = r.execute("trade-show", encode({"id": ref["trade_id"]}))
    script = resource_root() / "migrations/007_trade_context.sql"
    sql = script.read_text(encoding="utf8").replace(
        "ALTER TABLE trade_version_new",
        "INSERT INTO missing_table VALUES(1);\nALTER TABLE trade_version_new",
    )
    (scripts / script.name).write_text(sql, encoding="utf8")
    with pytest.raises(sqlite3.OperationalError, match="missing_table"):
        storage.migrate(home, clock, directory=scripts)
    assert r.execute("trade-show", encode({"id": ref["trade_id"]})) == before
    assert initialize(home, clock).applied == 9
    assert r.execute("trade-show", encode({"id": ref["trade_id"]})) == before
    assert initialize(home, clock).applied == 0
    tid = start(
        r,
        ref["trade_version_id"],
        engine="fixed",
        decision_at="2026-12-16T14:50:00+08:00",
        evaluation_at="2026-12-16T15:00:00+08:00",
    )
    assert run(r, tid)["execution"]["total_fen"] == 2500
