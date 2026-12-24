CREATE TABLE research_session (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX research_session_owner ON research_session(owner_id, created_at);

CREATE TABLE research_run (
    id TEXT PRIMARY KEY NOT NULL,
    session_id TEXT NOT NULL REFERENCES research_session(id),
    request_key TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    question TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('QUEUED','RUNNING','COMPLETED','PARTIAL','FAILED','CANCELLED')),
    created_at TEXT NOT NULL,
    lease_token TEXT,
    lease_until TEXT,
    output_json TEXT,
    UNIQUE(session_id, request_key)
);
CREATE INDEX research_run_pending ON research_run(state, lease_until);
CREATE UNIQUE INDEX research_run_active ON research_run(session_id)
    WHERE state IN ('QUEUED','RUNNING');

CREATE TABLE research_run_event (
    seq INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES research_run(id),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX research_run_event_run ON research_run_event(run_id, seq);

CREATE TABLE research_model_call (
    run_id TEXT NOT NULL REFERENCES research_run(id),
    step INTEGER NOT NULL,
    input_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('RESERVED','DONE','UNKNOWN')),
    tokens INTEGER NOT NULL,
    cost_fen INTEGER NOT NULL,
    response TEXT,
    PRIMARY KEY(run_id, step)
);
