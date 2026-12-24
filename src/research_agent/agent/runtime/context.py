"""按授权后的工具观察生成可追踪的模型输入。"""

from ...adapters.records import Data, digest, encode
from ...domain.plans import RecordError
from ..skill_loader import Skill

VERSION = "context-2"


def build_context(
    question: str,
    result_id: str | None,
    skill: Skill,
    schema: Data,
    observations: list[Data],
    limit: int,
    cutoff: str | None,
) -> Data:
    """保留事实原序以便引用。只压缩重复的非事实观察，超限时拒绝调用。"""
    compact = []
    seen = set()
    for observation in observations:
        result = observation["result"]
        key = digest(encode([observation["tool"], result]))
        if key in seen and "facts" not in result:
            result = {"duplicate": key}
        seen.add(key)
        compact.append({"tool": observation["tool"], "result": result})
    context = dict(
        question=question,
        result_id=result_id,
        as_of=cutoff,
        skill_name=skill.name,
        skill=skill.body,
        tools=schema,
        observations=compact,
        policy="仅核验工具 facts 为事实。课题、假设、反证、模型推断及未验证信息分别保留，旧结论不得作为当前事实。",
    )
    if limit and len(encode(context).encode()) > limit:
        raise RecordError("CONTEXT_BUDGET")
    return context


def memory_view(topic: Data, question: str) -> Data:
    """按问题匹配和修订时间选取历史材料，不改变持久记录。"""

    def rank(row: Data) -> int:
        text = encode(row)
        return sum(question[i : i + 2] in text for i in range(len(question) - 1))

    def select(rows: list[Data]) -> list[Data]:
        if len(rows) <= 12:
            return rows
        chosen = sorted(range(len(rows) - 1), key=lambda i: (rank(rows[i]), i), reverse=True)[
            :11
        ]
        return [rows[i] for i in sorted(chosen)] + rows[-1:]

    versions = select(topic["versions"])
    observations = select(topic["observations"])
    return {
        **topic,
        "versions": versions,
        "observations": observations,
        "knowledge": {
            "hypotheses": [v["statement"] for v in versions],
            "falsifiers": [v["falsifier"] for v in versions],
            "counterevidence": [o for o in observations if o.get("stance") == "against"],
            "inferences": [o for o in observations if o.get("stance") == "inference"],
            "unverified": [
                o for o in observations if o.get("stance", "unverified") == "unverified"
            ],
            "conflicting_versions": sorted(
                {o["version"] for o in observations if o.get("stance") == "against"}
                & {o["version"] for o in observations if o.get("stance") == "support"}
            ),
        },
    }
