"""本机工作台的只读投影，结果和证据始终按归属与引用读取。"""

import json
from datetime import datetime
from pathlib import Path

from ..adapters.records import Data, evidence_record, stamp, transaction, versions
from ..application.evidence import result_view as result_view
from ..domain.plans import RecordError


def task_view(state: Data) -> Data:
    """不返回检查点、线程、内部查询或执行令牌。"""
    visible = (
        "id",
        "conversation_id",
        "parent_task_id",
        "question",
        "status",
        "revision",
        "usage",
        "wait_reason",
        "wait_id",
        "choices",
        "decision_at",
        "evaluation_at",
        "mode",
        "kind",
        "experiment_version_id",
        "trade_version_id",
        "allow_skip",
        "graph_version",
        "plan_version_id",
        "result",
        "stage",
        "stop_reason",
        "created_at",
    )
    events = state["events"]
    return {
        **{k: state[k] for k in visible if k in state},
        "task_id": state["id"],
        "last_seq": events[-1]["seq"] if events else 0,
        "progress": progress(state),
    }


def progress(state: Data) -> int:
    """已提交的步骤数，不假设模型调用次数。"""
    return sum(e["code"] == "DONE" for e in state["events"])


def history(home: Path, owner: str) -> list[Data]:
    """返回研究任务摘要，按登记顺序倒序排列。"""
    with transaction(home) as db:
        return [
            dict(row)
            for row in db.execute(
                """SELECT t.id,t.question,t.evaluation_at,t.created_at,t.mode,t.kind,
           coalesce(w.status,t.status) status,t.revision,t.conversation_id,t.plan_version_id,v.topic
           FROM task t JOIN conversation c ON c.id=t.conversation_id
           LEFT JOIN workflow_run w ON w.task_id=t.id LEFT JOIN plan_version v ON v.id=t.plan_version_id
           WHERE c.owner_id=? AND (w.status IN ('COMPLETED','PARTIAL','CANCELLED','FAILED')
             OR t.id IN (SELECT json_extract(result_json,'$.id') FROM command_receipt
                         WHERE owner_id=c.owner_id AND operation IN ('experiment-api','api_task','trade-api','trade-follow-api')))
           ORDER BY t.created_at DESC,t.rowid DESC""",
                (owner,),
            )
        ]


def plan_list(home: Path, owner: str, at: datetime) -> list[Data]:
    """最新版本和当前有效版本分别列出，避免将未采纳的修订当成原版。"""
    with transaction(home) as db:
        out = []
        cutoff = stamp(at)
        for row in db.execute(
            """SELECT plan_id FROM plan_version WHERE owner_id=? AND created_at<=?
            GROUP BY plan_id ORDER BY max(created_at) DESC""",
            (owner, cutoff),
        ):
            items = versions(db, owner, row[0], cutoff)
            last = items[-1]
            active = next((v for v in items if v["state"] == "ADOPTED"), None)
            out.append(
                {
                    **{
                        key: last[key]
                        for key in (
                            "plan_id",
                            "id",
                            "version",
                            "trade_date",
                            "topic",
                            "state",
                            "origin",
                            "thesis",
                        )
                    },
                    "active": {
                        key: active[key]
                        for key in ("id", "version", "topic", "trade_date", "adopted_at")
                    }
                    if active
                    else None,
                }
            )
        return out


def plan_history(home: Path, owner: str, plan_id: str, at: datetime) -> Data:
    """按当时可见版本列出预案及截止时点前已发布的核对。"""
    with transaction(home) as db:
        cutoff = stamp(at)
        items = versions(db, owner, plan_id, cutoff)
        for item in items:
            item["reviews"] = [
                dict(r)
                for r in db.execute(
                    """SELECT t.id,t.question,t.evaluation_at,r.id result_id
               FROM task t JOIN conversation c ON t.conversation_id=c.id JOIN result r ON r.task_id=t.id
               WHERE c.owner_id=? AND t.plan_version_id=? AND r.created_at<=? ORDER BY r.created_at DESC""",
                    (owner, item["id"], cutoff),
                )
            ]
        return {"versions": items}


def evidence(home: Path, owner: str, ref: str) -> Data:
    """禁止展示内部候选解释，限制来源字段，避免暴露本机路径。"""
    with transaction(home) as db:
        row = evidence_record(db, owner, ref)
        if row["quality"].startswith("EXP_"):
            if row["quality"] != "EXP_FACT":
                raise RecordError("EVIDENCE_NOT_FOUND", 404)
            return {k: row[k] for k in ("id", "quality", "content", "digest", "created_at")}
        if row["quality"] in ("TRADE_DECISION_SEAL", "TRADE_EXECUTION", "TRADE_OBSERVATION"):
            result = db.execute(
                "SELECT verification_json FROM result WHERE task_id=?", (row["task_id"],)
            ).fetchone()
            if not result:
                raise RecordError("EVIDENCE_NOT_FOUND", 404)
            checked = json.loads(result[0])
            name = next((k for k, v in checked["references"].items() if v == ref), None)
            if not name:
                raise RecordError("EVIDENCE_NOT_FOUND", 404)
            if name == "execution":
                content = {
                    "execution": checked["execution"],
                    "timeline": checked["timeline"],
                    "comparison": checked["comparison"],
                    "deviation": checked["deviation"],
                    "exits": checked["exits"],
                }
            elif name == "decision":
                content = {"decision": checked["decision"], "replay": checked["replay"]}
            else:
                content = {
                    k: v for k, v in row["content"]["observation"].items() if k != "fees"
                }
            return {
                "id": ref,
                "quality": row["quality"],
                "content": content,
                "digest": row["digest"],
                "created_at": row["created_at"],
            }
        if row["quality"] in ("CANDIDATE", "T05") or row["quality"].startswith("TRADE_"):
            raise RecordError("EVIDENCE_NOT_FOUND", 404)
        return {
            **{
                k: row[k]
                for k in (
                    "id",
                    "quality",
                    "parents",
                    "content",
                    "created_at",
                    "digest",
                    "visibility",
                )
            },
            "locator": {
                k: v
                for k, v in row["locator"].items()
                if k in ("tool", "version", "plan_version_id")
            },
        }
