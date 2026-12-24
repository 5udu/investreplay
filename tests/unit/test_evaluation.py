"""D07 评分口径的反例，使用虚构小样本，不需要外部材料或模型。"""

from fractions import Fraction

import pytest

from evaluation.cases import Case, reference, rounded
from evaluation.score import score, summarize


def test_reference_missing_flat_and_rounding():
    case = Case("", "", [], [1, 2, 3], 0, {1: ("100", "100"), 2: ("100", "98.99")})
    result = reference(case, 2)
    assert result["A"] == result["B"] == [2, 0, "-0.51"]
    assert result["missing"] == list(range(3, 11))
    assert result["only"] == list(range(4, 11))
    assert rounded(Fraction(1, 200), 2) == "0.01"


def test_one_wrong_field_and_wrong_location():
    target = {"A": [8, 3, "0.13"], "B": [8, 3, "0.13"], "only": [1], "missing": []}
    answer = {**target, "A": [8, 3, "0.14"], "only": [2], "missing": [3], "confirm": True}
    items = [
        {"reference": target, "display": target, "results": {"direct": result}}
        for result in (
            {"seconds": 3, "answer": answer},
            {"seconds": 1, "state": "INVALID"},
            {"seconds": 2, "answer": {**target, "only": [], "confirm": False}},
        )
    ]
    result = summarize(items, "direct")
    assert result["seconds"] == {"p50": 2, "p95": 3}
    assert result["correct_fields"] == 11 and result["recomputed"] == 1
    assert result["complete"] == 0 and result["no_false_confirmation"] == 1
    assert result["events"]["only"] == dict(tp=1, fp=0, fn=1, tn=0, unanswered=1, exact=0)
    assert result["events"]["missing"]["fp"] == 1
    with pytest.raises(ValueError, match="题集不全"):
        score(items)
