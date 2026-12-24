"""课题、判断和验证记录的数据库访问。"""

import json
from sqlite3 import Connection

from ..domain.plans import RecordError
from .records import Data, digest, encode


def topic_record(db: Connection, owner: str, topic: str) -> Data:
    """读取由当前用户拥有的课题。"""
    row = db.execute(
        "SELECT id,title,created_at FROM research_topic WHERE id=? AND owner_id=?",
        (topic, owner),
    ).fetchone()
    if not row:
        raise RecordError("TOPIC_NOT_FOUND", 404)
    return dict(row)


def topic_versions(db: Connection, topic: str, as_of: str) -> list[Data]:
    """只读取截止时间已确认的判断版本。"""
    return [
        {
            "version": row["version"],
            "accepted_at": row["accepted_at"],
            **json.loads(row["spec_json"]),
        }
        for row in db.execute(
            """SELECT * FROM hypothesis_version
            WHERE topic_id=? AND accepted_at<=? ORDER BY version""",
            (topic, as_of),
        )
    ]


def append_observation(
    db: Connection,
    topic: str,
    version: int,
    key: str,
    observed_at: str,
    recorded_at: str,
    payload: Data,
) -> Data:
    """相同输入复用观察结果。证据变化时另存修订。"""
    fingerprint = digest(encode([observed_at, payload]))
    previous = db.execute(
        """SELECT revision,input_digest FROM topic_observation
        WHERE topic_id=? AND version=? AND observation_key=? ORDER BY revision DESC LIMIT 1""",
        (topic, version, key),
    ).fetchone()
    revision = previous["revision"] if previous else 0
    if not previous or previous["input_digest"] != fingerprint:
        revision += 1
        db.execute(
            "INSERT INTO topic_observation VALUES (?,?,?,?,?,?,?,?)",
            (
                topic,
                version,
                key,
                revision,
                observed_at,
                recorded_at,
                encode(payload),
                fingerprint,
            ),
        )
    return {"key": key, "revision": revision, "version": version, **payload}
