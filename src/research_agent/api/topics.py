"""课题、版本与个人观察的工作台接口。"""

from fastapi import FastAPI
from pydantic import AwareDatetime

from ..adapters.records import Data, encode
from ..application.followups import FollowRule, Followups
from ..application.topics import Topics
from ..domain.plans import Key
from ..domain.topics import CreateTopic, RecordObservation, ReviseTopic
from ..settings import StrictModel
from .research import WriteKey


class Active(StrictModel):
    """是否继续执行下一轮时间窗核对。"""

    active: bool


def mount_topics(app: FastAPI, topics: Topics, followups: Followups) -> None:
    """装配长期课题的入口。"""

    @app.get("/v1/topics")
    def list_topics() -> Data:
        return {"items": topics.list()}

    @app.post("/v1/topics", status_code=201)
    def create(body: CreateTopic, key: WriteKey) -> Data:
        return topics.create(body, key)

    @app.get("/v1/topics/{topic_id}/timeline")
    def timeline(topic_id: Key, as_of: AwareDatetime | None = None) -> Data:
        return topics.timeline(topic_id, as_of)

    @app.post("/v1/topics/{topic_id}/versions", status_code=201)
    def revise(topic_id: Key, body: ReviseTopic, key: WriteKey) -> Data:
        return topics.revise(topic_id, body, key)

    @app.post("/v1/topics/{topic_id}/sessions/{session_id}")
    def link(topic_id: Key, session_id: Key, key: WriteKey) -> Data:
        return topics.link(topic_id, session_id, key)

    @app.post("/v1/topics/{topic_id}/observations", status_code=201)
    def observe(topic_id: Key, body: Data, key: WriteKey) -> Data:
        return topics.observe(
            topic_id, RecordObservation.model_validate_json(encode(body)), key
        )

    @app.get("/v1/topics/{topic_id}/followups")
    def list_followups(topic_id: Key) -> Data:
        return {"items": followups.list(topic_id)}

    @app.post("/v1/topics/{topic_id}/followups", status_code=201)
    def enable(topic_id: Key, body: Data, key: WriteKey) -> Data:
        return followups.enable(topic_id, FollowRule.model_validate_json(encode(body)), key)

    @app.post("/v1/followups/{rule_id}")
    def state(rule_id: Key, body: Active, key: WriteKey) -> Data:
        return followups.set_active(rule_id, body.active, key)
