"""公开题的输入、标签和事件隔离检查。"""

import json

import pytest

from evaluation.trade.check import ROOT, check_archive, check_inputs


def test_trade_holdout_manifest():
    assert check_archive()["synthetic"] == 12


def test_trade_holdout_contamination():
    one, two = json.loads((ROOT / "inputs.json").read_text(encoding="utf8"))[:2]
    with pytest.raises(ValueError, match="字段"):
        check_inputs([dict(one, expected={})])
    with pytest.raises(ValueError, match="日期"):
        check_inputs([dict(one, decision_at="2026-12-16T10:00:00+08:00")])
    two["trade"]["events"][0]["event_key"] = one["trade"]["events"][0]["event_key"]
    with pytest.raises(ValueError, match="事件"):
        check_inputs([one, two])
