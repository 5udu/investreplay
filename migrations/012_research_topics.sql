CREATE TABLE research_topic (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX research_topic_owner ON research_topic(owner_id, created_at);

CREATE TABLE hypothesis_version (
    topic_id TEXT NOT NULL REFERENCES research_topic(id),
    version INTEGER NOT NULL CHECK(version>0),
    spec_json TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    PRIMARY KEY(topic_id,version)
);
CREATE TRIGGER hypothesis_version_fixed BEFORE UPDATE ON hypothesis_version
BEGIN SELECT RAISE(ABORT,'immutable hypothesis version'); END;

CREATE TABLE research_topic_session (
    session_id TEXT PRIMARY KEY NOT NULL REFERENCES research_session(id),
    topic_id TEXT NOT NULL REFERENCES research_topic(id),
    linked_at TEXT NOT NULL
);

CREATE TABLE topic_observation (
    topic_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    observation_key TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    observed_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    PRIMARY KEY(topic_id,version,observation_key,revision),
    FOREIGN KEY(topic_id,version) REFERENCES hypothesis_version(topic_id,version)
);
