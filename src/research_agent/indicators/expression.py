"""对固定特征引用和常数做三值逻辑评价。"""

import operator
import re
from decimal import Decimal

from ..adapters.records import Data
from ..domain.indicators import Condition, IndicatorSpec
from ..domain.plans import RecordError

_OPS = {
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
    "eq": operator.eq,
}
_INPUTS = {
    "RHI-P": "RHI-P",
    "RHI-C": "RHI-C",
    "RHI-P-HOT": "RHI-P-HOT",
    "偏热线": "RHI-P-HOT",
    "STEI": "STEI-CLOSE",
    "收盘STEI": "STEI-CLOSE",
    "STEI-CLOSE": "STEI-CLOSE",
    "STEI-0945": "STEI-0945",
    "STEI-1000": "STEI-1000",
    "早盘STEI": "STEI-1000",
}
_OPERATOR = {
    "<": "lt",
    "低于": "lt",
    "小于": "lt",
    "<=": "le",
    "≤": "le",
    "不高于": "le",
    "大于": "gt",
    ">": "gt",
    "高于": "gt",
    "达到": "ge",
    ">=": "ge",
    "≥": "ge",
    "不低于": "ge",
    "等于": "eq",
    "=": "eq",
}


def draft(name: str, formula: str) -> IndicatorSpec:
    """解析简单中文条件。分时输入缺少明确时点时要求补充。"""
    raw = "".join(formula.upper().split()).strip("。")
    if "早盘STEI" in raw:
        raise RecordError("INDICATOR_TIME_REQUIRED", 422)
    has_or = bool(re.search(r"或者|或", raw))
    has_and = bool(re.search(r"并且|且|同时", raw))
    if has_or and has_and:
        raise RecordError("INDICATOR_FORMULA_UNSUPPORTED", 422)
    fields = "|".join(re.escape(k) for k in sorted(_INPUTS, key=len, reverse=True))
    operators = "|".join(re.escape(k) for k in sorted(_OPERATOR, key=len, reverse=True))
    pattern = re.compile(rf"({fields})({operators})({fields}|\d+(?:\.\d+)?)")
    conditions = []
    for term in re.split(r"[，,]?(?:并且|且|同时|或者|或)", raw):
        match = pattern.fullmatch(term)
        if not match:
            raise RecordError("INDICATOR_FORMULA_UNSUPPORTED", 422)
        feature, op, right = match.groups()
        conditions.append(
            Condition(
                feature=_INPUTS[feature],
                op=_OPERATOR[op],
                other=_INPUTS.get(right),
                threshold=None if right in _INPUTS else Decimal(right),
            )
        )
    return IndicatorSpec(
        name=name,
        description=formula,
        aggregation="any" if has_or else "all",
        conditions=conditions,
    )


def evaluate(spec: IndicatorSpec, inputs: dict[str, Data]) -> Data:
    """返回每个条件的取值与数据缺口。"""
    checks = []
    for term in spec.conditions:
        left = inputs.get(term.feature)
        right = inputs.get(term.other) if term.other else None
        target = Decimal(right["value"]) if right else term.threshold
        matched = None
        if left and target is not None:
            matched = _OPS[term.op](Decimal(left["value"]), target)
        checks.append(
            {
                "condition": term.model_dump(mode="json"),
                "left": left,
                "right": right,
                "matched": matched,
            }
        )
    flags = [step["matched"] for step in checks]
    value = None if None in flags else all(flags) if spec.aggregation == "all" else any(flags)
    return {"value": value, "checks": checks, "coverage": sum(f is not None for f in flags)}
