CREATE TABLE strategy_version (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    parent_id TEXT REFERENCES strategy_version(id),
    spec_json TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX strategy_version_owner ON strategy_version(owner_id,created_at);
CREATE TRIGGER strategy_version_fixed BEFORE UPDATE ON strategy_version
BEGIN SELECT RAISE(ABORT,'immutable strategy version'); END;

CREATE TABLE strategy_result (
    version_id TEXT PRIMARY KEY NOT NULL REFERENCES strategy_version(id),
    result_json TEXT NOT NULL,
    result_digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE research_work_item (
    id TEXT PRIMARY KEY NOT NULL REFERENCES strategy_version(id),
    owner_id TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('QUEUED','RUNNING','COMPLETED','FAILED','CANCELLED')),
    lease_token TEXT,
    lease_until TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX research_work_queue ON research_work_item(owner_id,state,lease_until);
