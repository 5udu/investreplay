"""保存用户确认的长期判断，关联跨会话证据。"""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from ..adapters.records import Data, digest, encode, stamp, transaction
from ..adapters.topic_store import append_observation, topic_record, topic_versions
from ..clock import Clock
from ..domain.plans import RecordError
from ..domain.topics import CreateTopic, Hypothesis, RecordObservation, ReviseTopic
from .behavior import summarize_followups


class Topics:
    """课题对话之外的独立版本记录。"""

    def __init__(self, home: Path, owner: str, clock: Clock) -> None:
        self.home, self.owner, self.clock = home, owner, clock

    def _write(
        self,
        key: str,
        operation: str,
        body: Data,
        action: Callable[[Connection, str], Data],
    ) -> Data:
        now = stamp(self.clock.now())
        fingerprint = digest(encode(body))
        with transaction(self.home, write=True) as db:
            row = db.execute(
                "SELECT * FROM command_receipt WHERE owner_id=? AND request_id=?",
                (self.owner, key),
            ).fetchone()
            if row:
                if row["operation"] != operation or row["payload_digest"] != fingerprint:
                    raise RecordError("IDEMPOTENCY_CONFLICT")
                return json.loads(row["result_json"])
            output = action(db, now)
            db.execute(
                "INSERT INTO command_receipt VALUES (?,?,?,?,?,?)",
                (self.owner, key, operation, fingerprint, encode(output), now),
            )
            return output

    def list(self) -> list[Data]:
        """按创建时间列出个人课题。"""
        with transaction(self.home) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,title,created_at FROM research_topic WHERE owner_id=?
                ORDER BY rowid DESC LIMIT 100""",
                    (self.owner,),
                )
            ]

    def create(self, request: CreateTopic, key: str) -> Data:
        """登记用户确认的初版判断，可关联当前会话。"""

        def action(db: Connection, at: str) -> Data:
            topic = uuid4().hex
            db.execute(
                "INSERT INTO research_topic VALUES (?,?,?,?)",
                (topic, self.owner, request.title, at),
            )
            self._add_version(db, topic, 1, request.initial, at)
            if request.session_id:
                self._link(db, topic, request.session_id, at)
            return {"id": topic, "title": request.title, "version": 1}

        return self._write(key, "topic-create", request.model_dump(mode="json"), action)

    def _require_result(self, db: Connection, result: str, at: str) -> Data:
        row = db.execute(
            """SELECT r.id,t.kind,r.created_at,t.evaluation_at FROM result r
            JOIN task t ON t.id=r.task_id JOIN conversation c ON c.id=t.conversation_id
            WHERE c.owner_id=? AND r.id=? AND r.created_at<=?""",
            (self.owner, result, at),
        ).fetchone()
        if not row:
            raise RecordError("RESULT_NOT_FOUND", 404)
        return dict(row)

    def _add_version(
        self,
        db: Connection,
        topic: str,
        version: int,
        spec: Hypothesis,
        at: str,
    ) -> None:
        if spec.evidence_result_id:
            self._require_result(db, spec.evidence_result_id, at)
        db.execute(
            "INSERT INTO hypothesis_version VALUES (?,?,?,?)",
            (topic, version, spec.model_dump_json(), at),
        )

    def revise(self, topic: str, request: ReviseTopic, key: str) -> Data:
        """在下一版本保留明确的修订理由和新的结论。"""

        def action(db: Connection, at: str) -> Data:
            topic_record(db, self.owner, topic)
            current = topic_versions(db, topic, at)[-1]["version"]
            if current != request.expected_version:
                raise RecordError("VERSION_CONFLICT")
            if not request.hypothesis.reason:
                raise RecordError("REVISION_REASON_REQUIRED", 422)
            self._add_version(db, topic, current + 1, request.hypothesis, at)
            return {"id": topic, "version": current + 1}

        return self._write(
            key, "topic-revise", {"topic": topic, **request.model_dump(mode="json")}, action
        )

    def _link(self, db: Connection, topic: str, session: str, at: str) -> None:
        if not db.execute(
            "SELECT 1 FROM research_session WHERE id=? AND owner_id=?",
            (session, self.owner),
        ).fetchone():
            raise RecordError("SESSION_NOT_FOUND", 404)
        previous = db.execute(
            "SELECT topic_id FROM research_topic_session WHERE session_id=?", (session,)
        ).fetchone()
        if previous and previous[0] != topic:
            raise RecordError("SESSION_TOPIC_CONFLICT")
        db.execute(
            "INSERT OR IGNORE INTO research_topic_session VALUES (?,?,?)", (session, topic, at)
        )

    def link(self, topic: str, session: str, key: str) -> Data:
        """让新会话延续原课题。"""

        def action(db: Connection, at: str) -> Data:
            topic_record(db, self.owner, topic)
            self._link(db, topic, session, at)
            return {"id": topic, "session_id": session}

        return self._write(key, "topic-link", {"topic": topic, "session": session}, action)

    def observe(self, topic: str, request: RecordObservation, key: str) -> Data:
        """把已发布结果追加为某个判断版本的证据。"""

        def action(db: Connection, at: str) -> Data:
            topic_record(db, self.owner, topic)
            versions = topic_versions(db, topic, at)
            version = next((v for v in versions if v["version"] == request.version), None)
            if not version:
                raise RecordError("VERSION_CONFLICT")
            observed = stamp(request.observed_at)
            if observed > at or observed < version["accepted_at"]:
                raise RecordError("OBSERVATION_TIME_INVALID", 422)
            result = self._require_result(db, request.result_id, at)
            return append_observation(
                db,
                topic,
                request.version,
                request.result_id,
                observed,
                at,
                {
                    "result_id": result["id"],
                    "kind": result["kind"],
                    "note": request.note,
                    "stance": request.stance,
                },
            )

        return self._write(
            key,
            "topic-observe",
            {"topic": topic, **request.model_dump(mode="json")},
            action,
        )

    def timeline(self, topic: str, as_of: datetime | None = None) -> Data:
        """按历史时点查看判断、观察及修订。"""
        cutoff = stamp(min(as_of or self.clock.now(), self.clock.now()))
        with transaction(self.home) as db:
            record = topic_record(db, self.owner, topic)
            if record["created_at"] > cutoff:
                raise RecordError("TOPIC_NOT_FOUND", 404)
            timeline = {
                **record,
                "versions": topic_versions(db, topic, cutoff),
                "observations": [
                    {
                        **{
                            k: row[k]
                            for k in (
                                "version",
                                "observation_key",
                                "revision",
                                "recorded_at",
                                "observed_at",
                            )
                        },
                        **json.loads(row["payload_json"]),
                    }
                    for row in db.execute(
                        """SELECT * FROM topic_observation WHERE topic_id=? AND recorded_at<=? AND observed_at<=?
                        ORDER BY observed_at,observation_key,revision""",
                        (topic, cutoff, cutoff),
                    )
                ],
            }
            timeline["behavior_summary"] = summarize_followups(timeline["observations"])
            return timeline

    def session_context(self, session: str, at: datetime) -> Data | None:
        """恢复旧判断和已关联结果，排除当时未采纳的状态。"""
        with transaction(self.home) as db:
            row = db.execute(
                """SELECT t.id FROM research_topic_session l
                JOIN research_topic t ON t.id=l.topic_id
                WHERE l.session_id=? AND t.owner_id=? AND l.linked_at<=?""",
                (session, self.owner, stamp(at)),
            ).fetchone()
        if not row:
            return None
        return self.timeline(row[0], at)
