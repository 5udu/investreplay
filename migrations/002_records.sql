-- 业务时间统一存为固定六位小数的 UTC 字符串。版本与事件只能追加。
CREATE TABLE conversation (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE task (
    id TEXT PRIMARY KEY NOT NULL,
    conversation_id TEXT NOT NULL REFERENCES conversation(id),
    parent_task_id TEXT REFERENCES task(id),
    thread_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'PLAN_REVIEW',
    question TEXT NOT NULL,
    decision_at TEXT,
    evaluation_at TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode IN ('ADOPTED','RECONSTRUCTION')),
    query_json TEXT NOT NULL,
    plan_version_id TEXT REFERENCES plan_version(id),
    status TEXT NOT NULL CHECK(status IN ('WAITING','QUEUED')),
    revision INTEGER NOT NULL DEFAULT 1,
    wait_id TEXT UNIQUE,
    candidates_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK(mode <> 'ADOPTED' OR decision_at IS NOT NULL),
    CHECK((status='WAITING' AND plan_version_id IS NULL AND wait_id IS NOT NULL)
       OR (status='QUEUED' AND plan_version_id IS NOT NULL AND wait_id IS NULL))
);
CREATE INDEX task_history ON task(conversation_id,created_at);

-- D02 的短原文和输入快照直接保存在库内，与采纳操作共用事务和备份。
CREATE TABLE evidence (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    task_id TEXT REFERENCES task(id),
    locator_json TEXT NOT NULL,
    content_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('LOCAL','RETROSPECTIVE')),
    quality TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE evidence_edge (
    child_id TEXT NOT NULL REFERENCES evidence(id),
    parent_id TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY (child_id,parent_id),
    CHECK(child_id<>parent_id)
);

CREATE TABLE plan_version (
    id TEXT PRIMARY KEY NOT NULL,
    plan_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version>=1),
    parent_version_id TEXT REFERENCES plan_version(id),
    source_task_id TEXT REFERENCES task(id),
    origin TEXT NOT NULL CHECK(origin IN ('MANUAL','SYSTEM','RECONSTRUCTION')),
    trade_date TEXT NOT NULL,
    topic TEXT NOT NULL,
    thesis TEXT NOT NULL,
    original_text TEXT NOT NULL,
    trigger_json TEXT,
    invalidate_json TEXT,
    observe_window TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    change_reason TEXT,
    evidence_id TEXT NOT NULL UNIQUE REFERENCES evidence(id),
    created_at TEXT NOT NULL,
    UNIQUE(plan_id,version),
    CHECK((version=1 AND parent_version_id IS NULL)
       OR (version>1 AND parent_version_id IS NOT NULL AND change_reason IS NOT NULL))
);
CREATE INDEX plan_lookup ON plan_version(owner_id,trade_date,topic,created_at);
CREATE TABLE plan_member (
    plan_version_id TEXT NOT NULL REFERENCES plan_version(id),
    symbol TEXT NOT NULL,
    group_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    inclusion_reason TEXT NOT NULL,
    source_evidence_id TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(plan_version_id,group_key,symbol),
    UNIQUE(plan_version_id,position)
);
CREATE INDEX member_lookup ON plan_member(symbol,plan_version_id);
CREATE TABLE plan_action (
    id TEXT PRIMARY KEY NOT NULL,
    plan_version_id TEXT NOT NULL REFERENCES plan_version(id),
    action TEXT NOT NULL CHECK(action IN ('ADOPT','DISCARD','REPLACE')),
    actor_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    operation_id TEXT NOT NULL UNIQUE,
    successor_id TEXT REFERENCES plan_version(id),
    UNIQUE(plan_version_id,action),
    CHECK((action='REPLACE')=(successor_id IS NOT NULL))
);
CREATE INDEX action_history ON plan_action(plan_version_id,occurred_at);
CREATE TABLE command_receipt (
    owner_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_id,request_id)
);

CREATE TRIGGER plan_version_no_update BEFORE UPDATE ON plan_version
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_version');
END;
CREATE TRIGGER plan_version_no_delete BEFORE DELETE ON plan_version
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_version');
END;
CREATE TRIGGER plan_member_no_update BEFORE UPDATE ON plan_member
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_member');
END;
CREATE TRIGGER plan_member_no_delete BEFORE DELETE ON plan_member
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_member');
END;
CREATE TRIGGER plan_action_no_update BEFORE UPDATE ON plan_action
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_action');
END;
CREATE TRIGGER plan_action_no_delete BEFORE DELETE ON plan_action
BEGIN
    SELECT RAISE(ABORT, 'immutable plan_action');
END;
CREATE TRIGGER evidence_no_update BEFORE UPDATE ON evidence
BEGIN
    SELECT RAISE(ABORT, 'immutable evidence');
END;
CREATE TRIGGER evidence_no_delete BEFORE DELETE ON evidence
BEGIN
    SELECT RAISE(ABORT, 'immutable evidence');
END;
CREATE TRIGGER evidence_edge_no_update BEFORE UPDATE ON evidence_edge
BEGIN
    SELECT RAISE(ABORT, 'immutable evidence_edge');
END;
CREATE TRIGGER evidence_edge_no_delete BEFORE DELETE ON evidence_edge
BEGIN
    SELECT RAISE(ABORT, 'immutable evidence_edge');
END;
CREATE TRIGGER command_receipt_no_update BEFORE UPDATE ON command_receipt
BEGIN
    SELECT RAISE(ABORT, 'immutable command_receipt');
END;
CREATE TRIGGER command_receipt_no_delete BEFORE DELETE ON command_receipt
BEGIN
    SELECT RAISE(ABORT, 'immutable command_receipt');
END;
