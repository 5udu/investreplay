-- task 保留原计划绑定状态，运行状态独立保存。执行租约不得进入图或对外回执。
CREATE TABLE workflow_run (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES task(id),
    status TEXT NOT NULL CHECK(status IN ('QUEUED','PLANNING','WAITING','RUNNING','CHECKING',
        'COMPLETED','PARTIAL','FAILED','CANCELLED')),
    graph_version TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    stage TEXT NOT NULL,
    stop_reason TEXT,
    lease_token TEXT,
    lease_until TEXT,
    deadline TEXT,
    steps_used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX workflow_lease ON workflow_run(status,lease_until);
CREATE TABLE task_event (
    task_id TEXT NOT NULL REFERENCES workflow_run(task_id),
    seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    code TEXT,
    occurred_at TEXT NOT NULL,
    PRIMARY KEY(task_id,seq)
);
CREATE TABLE step_run (
    task_id TEXT NOT NULL REFERENCES workflow_run(task_id),
    step_key TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    operation_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('RESERVED','DONE','ERROR')),
    output_ref TEXT REFERENCES evidence(id),
    error_code TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    PRIMARY KEY(task_id,step_key,attempt),
    CHECK(status!='DONE' OR output_ref IS NOT NULL)
);
CREATE UNIQUE INDEX once_per_step ON step_run(operation_id) WHERE status='DONE';
CREATE TABLE result (
    id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL UNIQUE REFERENCES workflow_run(task_id),
    report TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    verification_json TEXT NOT NULL,
    next_draft_id TEXT REFERENCES plan_version(id),
    created_at TEXT NOT NULL
);
CREATE TABLE claim (
    id TEXT PRIMARY KEY NOT NULL,
    result_id TEXT NOT NULL REFERENCES result(id),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE claim_evidence (
    claim_id TEXT NOT NULL REFERENCES claim(id),
    evidence_id TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(claim_id,evidence_id)
);
CREATE TRIGGER result_fixed BEFORE UPDATE ON result
BEGIN SELECT RAISE(ABORT, 'immutable result'); END;
CREATE TRIGGER result_keep BEFORE DELETE ON result
BEGIN SELECT RAISE(ABORT, 'immutable result'); END;
