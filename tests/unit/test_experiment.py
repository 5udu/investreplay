"""独立手算、时点、控制配额和补查边界。"""

from copy import deepcopy

import pytest

from research_agent.agent.experiment import menu, observe
from research_agent.domain.plans import RecordError
from research_agent.experiments.breadth import band
from research_agent.experiments.controls import sample
from research_agent.experiments.ledger import affordable, fees, replay
from research_agent.experiments.signal import select
from research_agent.tools.verify_experiment import verify_ledger


def _bar(price=1000, close=1000, prev=940, **extra):
    return dict(open=price, close=close, prev=prev, **extra)


def _signal(day="d1", code="a", score=48):
    return dict(entry=day, code=code, signal_id=code, breadth_T=score)


def test_a38_a40_open_projection():
    row = dict(date="d0", entry_date="d1", code="990001")
    scores = {"d0": 50}
    expected = select([row], scores, ["d0", "d1"])
    assert expected[0]["breadth_T"] == 50
    assert (
        select([{**row, "future_return": 100, "exit_date": "later"}], scores, ["d0", "d1"])
        == expected
    )
    with pytest.raises(RecordError, match="CALENDAR_MISMATCH"):
        select([row], scores, ["d0", "holiday", "d1"])


def test_a41_a44():
    assert list(map(band, [None, 24.9999, 25, 49.9999, 50, 60])) == [
        "MISSING",
        "WEAK",
        "MID",
        "MID",
        "STRONG",
        "STRONG",
    ]
    assert fees(100000) == 501
    assert [affordable(x, 1000) for x in (100500, 100501)] == [0, 100]
    assert fees(50000, True) == 526
    assert fees(2400000, True) == 1824


def test_a44_close_exit_no_reentry():
    days = ["d1", "d2"]
    sig = [_signal(), _signal("d2", "b")]
    raw = {
        "a": {"d1": _bar(close=1100, prev=1000), "d2": _bar(1122, 1130, 1100)},
        "b": {"d2": _bar()},
    }
    r = replay(days, sig, raw, {"a", "b"})
    assert [e["event"] for e in r["events"]] == ["BUY", "HELD_AT_AUCTION", "SELL_CLOSE"]
    verify_ledger(r, days, raw, 1000000, sig, {"a", "b"})


def test_a45_delayed_exit_and_missing_mark():
    days = ["a", "b", "c", "d"]
    raw = {
        "a": {
            "a": _bar(),
            "b": _bar(close=910, prev=1000, blocked=True),
            "c": _bar(halt=True),
            "d": _bar(),
        }
    }
    sig = [_signal("a")]
    r = replay(days, sig, raw, {"a"})
    assert [e["event"] for e in r["events"]] == [
        "BUY",
        "SELL_BLOCKED",
        "SELL_BLOCKED",
        "SELL_OPEN",
    ]
    assert r["stats"]["open_qty"] == 0
    raw["a"]["c"] = {"halt": True}
    partial = replay(days[:3], sig, raw, {"a"})
    assert partial["stats"]["equity_fen"] is None and partial["stats"]["open_qty"] == 900
    assert "MARK_MISSING" in partial["stats"]["issues"]
    assert partial["events"][:2] == r["events"][:2]


def test_a46_a48_release_and_tamper():
    days = ["d1", "d2"]
    sig = [_signal(), _signal("d2", "b", 58)]
    raw = {
        "a": {"d1": _bar(), "d2": _bar(1020, 1100, 1000)},
        "b": {"d2": _bar(2000, 1900, 1880)},
    }
    a, b = (replay(days, sig, raw, keep) for keep in ({"a", "b"}, {"b"}))
    assert [x["equity_fen"] for x in a["daily"]] == [999491, 1088486]
    assert [x["equity_fen"] for x in b["daily"]] == [1000000, 959492]
    assert [x["fee_fen"] for x in a["events"]] == [509, 0, 1005]
    assert b["stats"]["end_cash_fen"] == 199492 and b["stats"]["open_qty"] == 400
    assert b["stats"]["net_return_pct"] - a["stats"]["net_return_pct"] == pytest.approx(
        -12.8994
    )
    for path, keep in [(a, {"a", "b"}), (b, {"b"})]:
        verify_ledger(path, days, raw, 1000000, sig, keep)
        broken = deepcopy(path)
        broken["events"][-1]["fee_fen"] -= 1
        with pytest.raises(RecordError, match="LEDGER_MISMATCH"):
            verify_ledger(broken, days, raw, 1000000, sig, keep)


def test_a47_reproducible_draws():
    pool = [_signal("2026-03-0" + str(i), str(i)) for i in range(1, 4)] + [
        _signal("2026-04-01", "4"),
        _signal("2026-04-02", "5"),
    ]
    kept = {"1", "3", "5"}
    for i in range(500):
        mask = sample(pool, kept, 20261223, i)
        assert len(mask) == 3 and len(mask & {"4", "5"}) == 1
        assert sample(pool[::-1], kept, 20261223, i) == mask


@pytest.mark.parametrize(
    ("total", "seal", "expected"),
    [(25, 18, ["inspect_missing_score"]), (7, 18, []), (25, None, [])],
)
def test_a49_dependent_action(total, seal, expected):
    view = {"difference": total, "date_count": 7, "missing_count": seal}
    done = {"inspect_date_window": observe(view, {}, "inspect_date_window")}
    assert menu(view, done) == expected
    for bad in ("inspect_date_window", "shell", "inspect_ledger_event"):
        with pytest.raises(RecordError, match="ACTION_DENIED"):
            observe(view, done, bad)


def test_public_signal_and_breadth_constraints():
    """分母剔除空值，重复标的和同日多信号不能悄悄覆盖。"""
    from research_agent.experiments.breadth import compute_breadth

    day = "2026-01-05"
    data = {
        "observations": b"date,code,change_pct\n2026-01-05,a,1\n2026-01-05,b,0\n2026-01-05,c,\n",
        "daily": b"date,breadth\n2026-01-05,50\n",
    }
    assert compute_breadth(data, day, day)["scores"][0]["breadth"] == 50
    data["daily"] = b"date,breadth\n2026-01-05,80\n"
    assert not compute_breadth(data, day, day)["verified"]
    data["observations"] += b"2026-01-05,c,1\n"
    with pytest.raises(RecordError, match="DUPLICATE_OBSERVATION"):
        compute_breadth(data, day, day)
    sig = dict(date="d0", entry_date="d1", code="990001")
    with pytest.raises(RecordError, match="DUPLICATE_SIGNAL"):
        select([sig, sig], {}, ["d0", "d1"])
