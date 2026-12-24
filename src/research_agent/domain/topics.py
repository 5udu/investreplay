"""个人研究课题的声明、反证与结果关联。"""

from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints

from ..settings import StrictModel
from .plans import Key

ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)
]


class Hypothesis(StrictModel):
    """由用户明确采纳并按版本保存的判断。"""

    conditions: ShortText | None = None
    conclusion: ShortText | None = None
    applies_to: ShortText | None = None
    statement: ShortText
    falsifier: ShortText
    reason: ShortText | None = None
    evidence_result_id: Key | None = None


class CreateTopic(StrictModel):
    """课题可以从当前会话或工作台建立。"""

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]
    initial: Hypothesis
    session_id: Key | None = None


class ReviseTopic(StrictModel):
    """以已读版本为前置条件创建修订。"""

    expected_version: int = Field(gt=0)
    hypothesis: Hypothesis


class RecordObservation(StrictModel):
    """一条明确关联的已有核验结果。"""

    version: int = Field(gt=0)
    result_id: Key
    observed_at: AwareDatetime
    stance: Literal["support", "against", "inference", "unverified"] = "unverified"
    note: ShortText | None = None
