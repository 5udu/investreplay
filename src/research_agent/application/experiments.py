"""D16 研究方案管理。预览、派生和确认共享现有命令回执。"""

import json
import re
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..adapters.records import (
    Data,
    digest,
    encode,
    evidence_record,
    record_event,
    stamp,
    task_record,
    transaction,
)
from ..adapters.research_sources import freeze
from ..clock import Clock
from ..domain.experiments import (
    GRAPH,
    Confirm,
    Draft,
    ExperimentRunSpec,
    Fork,
    implementation,
    method_version,
)
from ..domain.plans import RecordError
from ..settings import Limits, Settings


def version(db: Connection, owner: str, ref: str) -> Data:
    """读取实验版本并校验归属、父材料及计算摘要。"""
    row = db.execute(
        "SELECT * FROM experiment_version WHERE owner_id=? AND id=?", (owner, ref)
    ).fetchone()
    if not row:
        raise RecordError("VERSION_NOT_FOUND", 404)
    v = dict(row)
    spec = json.loads(v.pop("spec_json"))
    evidence = evidence_record(db, owner, v["manifest_ref"])
    if (
        evidence["quality"] != "EXP_SET"
        or evidence["content"]["digest"] != spec["manifest_digest"]
        or fingerprint(spec) != v["spec_digest"]
    ):
        raise RecordError("FROZEN_INPUT_CONFLICT")
    runs = [
        dict(r)
        for r in db.execute(
            """SELECT t.id,w.status,w.stop_reason,t.created_at,r.id result_id
        FROM task t JOIN workflow_run w ON w.task_id=t.id LEFT JOIN result r ON r.task_id=t.id
        WHERE t.experiment_version_id=? ORDER BY t.rowid DESC""",
            (ref,),
        )
    ]
    return {**v, "spec": spec, "runs": runs, "manifest": evidence["content"]}


def fingerprint(spec: Data) -> str:
    """问法与追问来源不影响计算身份。"""
    return digest(
        encode({k: v for k, v in spec.items() if k not in ("question", "parent_task_id")})
    )


def infer(question: str) -> str | None:
    """将常用中文研究问题映射到受控模板。"""
    q = question.lower()
    signal = any(x in q for x in ("signal", "信号", "策略"))
    score = any(x in q for x in ("市场广度", "广度", "breadth", "强档", "弱档", "分档"))
    if score and signal:
        return "BREADTH_AB"
    if score:
        return "BREADTH_GROUP"
    if signal:
        return "SIGNAL_AUDIT"
    return None


class Experiments:
    """所有入口以本地会话归属执行，任务在确认之前不会进入队列。"""

    def __init__(self, home: Path, owner: str, clock: Clock, settings: Settings):
        self.home, self.owner, self.clock, self.settings = home, owner, clock, settings

    def get(self, ref: str) -> Data:
        with transaction(self.home) as db:
            return version(db, self.owner, ref)

    def history(
        self, q: str = "", family_id: str = "", status: str = "", cursor: int = 0
    ) -> Data:
        with transaction(self.home) as db:
            rows = db.execute(
                """SELECT v.id,v.family_id,v.version,v.template,v.parent_id,v.created_at,
                json_extract(v.spec_json,'$.question') question,t.id task_id,coalesce(w.status,'DRAFT') status,
                w.stop_reason,r.id result_id FROM experiment_version v LEFT JOIN task t ON t.experiment_version_id=v.id
                LEFT JOIN workflow_run w ON w.task_id=t.id LEFT JOIN result r ON r.task_id=t.id
                WHERE v.owner_id=? AND (?='' OR v.family_id=?) AND (?='' OR coalesce(w.status,'DRAFT')=?)
                AND instr(lower(v.spec_json||coalesce(w.stop_reason,'')),?) ORDER BY v.rowid DESC,t.rowid DESC LIMIT 41 OFFSET ?""",
                (self.owner, family_id, family_id, status, status, q.lower(), cursor),
            ).fetchall()
        return {
            "items": [dict(r) for r in rows[:40]],
            "next_cursor": cursor + 40 if len(rows) > 40 else None,
        }

    def write(self, op: str, key: str, body: Data, ref: str = "") -> Data:
        """同键异参拒绝，确认与任务登记在同一短事务完成。"""
        owner = self.owner
        now = stamp(self.clock.now())
        fp = digest(encode([op, ref, body]))
        with transaction(self.home, write=True) as db:
            prior = db.execute(
                "SELECT * FROM command_receipt WHERE owner_id=? AND request_id=?", (owner, key)
            ).fetchone()
            if prior:
                if prior["operation"] != op or prior["payload_digest"] != fp:
                    raise RecordError("IDEMPOTENCY_CONFLICT")
                return json.loads(prior["result_json"])
            if op == "experiment-set":
                out = freeze(db, owner, now, body["ids"])
            elif op == "experiment-draft":
                out = self._draft(db, now, Draft.model_validate_json(encode(body)))
            elif op == "experiment-fork":
                old = version(db, owner, ref)
                req = Fork.model_validate(body)
                if old["version"] != req.expected_version or old["template"] != "BREADTH_AB":
                    raise RecordError("VERSION_CONFLICT")
                params = {k: v for k, v in old["spec"].items() if k in Draft.model_fields}
                before = params["filter"]["threshold"]
                if before == req.change.value:
                    raise RecordError("UNCHANGED_VERSION")
                params["filter"] = {**params["filter"], "threshold": req.change.value}
                params["question"] = f"示例策略 · 市场广度 ≥ {req.change.value} 的敏感性"
                params["parent_task_id"] = next(
                    (r["id"] for r in old["runs"] if r["result_id"]), None
                )
                out = self._draft(
                    db, now, Draft.model_validate_json(encode(params)), old, req.reason
                )
                out["change"] = {
                    "field": req.change.field,
                    "before": before,
                    "after": req.change.value,
                }
            elif op in ("experiment-api", "experiment-cli"):
                out = self._confirm(
                    db, now, version(db, owner, ref), Confirm.model_validate(body)
                )
            else:
                raise RecordError("INVALID_INPUT", 422)
            db.execute(
                "INSERT INTO command_receipt VALUES(?,?,?,?,?,?)",
                (owner, key, op, fp, encode(out), now),
            )
            return out

    def _draft(
        self,
        db: Connection,
        now: str,
        req: Draft,
        parent: Data | None = None,
        reason: str | None = None,
    ) -> Data:
        template = req.template or infer(req.question)
        options = [
            r[0]
            for r in db.execute(
                "SELECT id FROM evidence WHERE owner_id=? AND quality='EXP_SET' ORDER BY rowid DESC",
                (self.owner,),
            )
        ]
        mid = req.material_set_id or (options[0] if len(options) == 1 else None)
        if not mid or not template:
            return {
                "status": "NEEDS_INPUT",
                "candidates": options,
                "required": [
                    k for k, v in (("template", template), ("material_set_id", mid)) if not v
                ],
            }
        evidence = evidence_record(db, self.owner, mid)
        manifest = evidence["content"]
        if evidence["quality"] != "EXP_SET" or template not in manifest["templates"]:
            raise RecordError("SOURCE_UNAVAILABLE")
        if req.parent_task_id:
            task_record(db, self.owner, req.parent_task_id)
        params = req.model_dump(mode="json")
        if "window" not in req.model_fields_set:
            daily = evidence_record(db, self.owner, manifest["roles"]["daily"]["id"])["content"]
            if daily.get("start") and daily.get("end"):
                params["window"] = {"start_date": daily["start"], "last_session": daily["end"]}
                Draft.model_validate_json(encode(params))
        if template == "BREADTH_AB" and "filter" not in req.model_fields_set:
            threshold = re.search(
                r"(?:≥|>=|门槛|改成|达到|不低于)\s*(\d+(?:\.\d+)?)", req.question
            )
            if threshold:
                params["filter"]["threshold"] = threshold[1]
                Draft.model_validate_json(encode(params))
        spec = {
            **params,
            "material_set_id": mid,
            "template": template,
            "manifest_digest": manifest["digest"],
            "implementation": implementation(),
            "method": "breadth-v1/signal-v1/ledger-v1/monthly-sha256-v1",
            "precision": "ROUND_HALF_UP",
            "scope": "ARCHIVED_FEATURES",
            "sample": "EXPLORATORY",
            "order": "one predeclared signal per session",
        }
        fp = fingerprint(spec)
        family = parent["family_id"] if parent else str(uuid4())
        n = db.execute(
            "SELECT coalesce(max(version),0)+1 FROM experiment_version WHERE family_id=? AND owner_id=?",
            (family, self.owner),
        ).fetchone()[0]
        ref = str(uuid4())
        db.execute(
            "INSERT INTO experiment_version VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                ref,
                self.owner,
                family,
                n,
                parent["id"] if parent else None,
                template,
                encode(spec),
                mid,
                fp,
                reason,
                now,
            ),
        )
        item = version(db, self.owner, ref)
        item["existing"] = [
            dict(r)
            for r in db.execute(
                """SELECT t.id task_id,r.id result_id FROM experiment_version v
          JOIN task t ON t.experiment_version_id=v.id JOIN result r ON r.task_id=t.id WHERE v.owner_id=? AND v.spec_digest=? ORDER BY t.rowid DESC""",
                (self.owner, fp),
            )
        ]
        return item

    def _confirm(self, db: Connection, now: str, v: Data, req: Confirm) -> Data:
        if (
            v["spec"]["implementation"] != implementation()
            or req.confirmed_digest != v["spec_digest"]
        ):
            raise RecordError("VERSION_CONFLICT")
        limits = self.settings.limits.model_dump()
        for k, val in req.budget.model_dump(exclude_none=True).items():
            limits[k] = min(val, limits[k])
        if (
            limits["max_steps"]
            < {"BREADTH_GROUP": 4, "SIGNAL_AUDIT": 5, "BREADTH_AB": 17}[v["template"]]
        ):
            raise RecordError("BUDGET_EXHAUSTED")
        provider = (
            self.settings.agent.provider
            if req.engine == "model" and req.share_aggregates
            else "off"
        )
        if req.engine == "model" and (
            provider == "off"
            or not limits["max_model_calls"]
            or not limits["max_tokens"]
            or provider == "deepseek"
            and not limits["max_cost_fen"]
        ):
            raise RecordError("MODEL_NOT_AUTHORIZED", 403)
        spec = ExperimentRunSpec(
            experiment_version_id=v["id"],
            confirmed_digest=req.confirmed_digest,
            engine=req.engine,
            share_aggregates=req.share_aggregates,
            budget=Limits(**limits),
            provider=provider,
            method_digest=method_version(),
        )
        for old in v["runs"]:
            if (
                old["status"] not in ("FAILED", "CANCELLED", "PARTIAL", "COMPLETED")
                or old["result_id"]
                and not req.rerun
            ):
                return {**old, "task_id": old["id"], "reused": True, "limits": limits}
        tid, cid, thread = (str(uuid4()) for _ in range(3))
        plan = v["spec"]
        parent = plan["parent_task_id"]
        if parent:
            cid = task_record(db, self.owner, parent)["conversation_id"]
        else:
            db.execute(
                "INSERT INTO conversation VALUES(?,?,?,?)",
                (cid, self.owner, plan["question"], now),
            )
        end = stamp(datetime.fromisoformat(plan["window"]["last_session"] + "T15:00:00+08:00"))
        db.execute(
            """INSERT INTO task(id,conversation_id,parent_task_id,thread_id,kind,question,evaluation_at,
            mode,query_json,status,candidates_json,created_at,experiment_version_id,registered_graph)
            VALUES(?,?,?,?,'EXPERIMENT',?,?,'EXPERIMENT','{}','QUEUED','[]',?,?,?)""",
            (tid, cid, parent, thread, plan["question"], end, now, v["id"], GRAPH),
        )
        payload = spec.model_dump_json()
        fp = digest(encode([self.owner, GRAPH, tid, thread, payload]))
        db.execute(
            "INSERT INTO workflow_run(task_id,status,graph_version,spec_json,input_digest,stage,created_at) VALUES(?,'QUEUED',?,?,?,'bind',?)",
            (tid, GRAPH, payload, fp, now),
        )
        db.execute(
            "INSERT INTO agent_request VALUES(?,?,?,?,?,?)",
            (tid, payload, spec.method_digest, provider, "[]", digest(encode(limits))),
        )
        record_event(db, tid, "QUEUED", "bind", now)
        return {
            "id": tid,
            "task_id": tid,
            "status": "QUEUED",
            "revision": 2,
            "limits": limits,
            "events": f"/v1/tasks/{tid}/events",
        }
