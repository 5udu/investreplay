-- 仅由专用重建事务执行。旧任务保留所有原字段，空图版本对应旧版预案工作流。
CREATE TABLE trade_version (
    id TEXT PRIMARY KEY NOT NULL,
    trade_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version>=1),
    parent_id TEXT REFERENCES trade_version(id),
    source_kind TEXT NOT NULL CHECK(source_kind IN ('REAL','PAPER','REPLAY')),
    proof_kind TEXT NOT NULL CHECK(proof_kind IN ('SELF_REPORT','MARKET_PROXY')),
    source_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    intent_at TEXT,
    recorded_at TEXT NOT NULL,
    saved_at TEXT,
    evidence_id TEXT NOT NULL UNIQUE REFERENCES evidence(id),
    input_digest TEXT NOT NULL,
    change_reason TEXT,
    UNIQUE(trade_id,version),
    UNIQUE(owner_id,source_key,version),
    CHECK((version=1 AND parent_id IS NULL AND change_reason IS NULL)
       OR (version>1 AND parent_id IS NOT NULL AND length(trim(change_reason))>0)),
    CHECK((source_kind='REPLAY')=(proof_kind='MARKET_PROXY'))
);
CREATE INDEX trade_lookup ON trade_version(owner_id,symbol,recorded_at);
CREATE TABLE execution_event (
    trade_version_id TEXT NOT NULL REFERENCES trade_version(id),
    event_key TEXT NOT NULL,
    order_key TEXT,
    event_type TEXT NOT NULL CHECK(event_type IN ('OBSERVE','ORDER','FILL','CANCEL','FEE')),
    side TEXT CHECK(side IN ('BUY','SELL')),
    occurred_at TEXT NOT NULL,
    available_at TEXT,
    qty INTEGER CHECK(qty>0),
    price TEXT,
    amount_fen INTEGER CHECK(amount_fen>=0),
    fee_fen INTEGER CHECK(fee_fen>=0),
    evidence_id TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(trade_version_id,event_key)
);

CREATE TABLE task_new (
    id TEXT PRIMARY KEY NOT NULL,
    conversation_id TEXT NOT NULL REFERENCES conversation(id),
    parent_task_id TEXT REFERENCES task(id),
    thread_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'PLAN_REVIEW',
    question TEXT NOT NULL,
    decision_at TEXT,
    evaluation_at TEXT NOT NULL,
    mode TEXT NOT NULL,
    query_json TEXT NOT NULL,
    plan_version_id TEXT REFERENCES plan_version(id),
    status TEXT NOT NULL CHECK(status IN ('WAITING','QUEUED')),
    revision INTEGER NOT NULL DEFAULT 1,
    wait_id TEXT UNIQUE,
    candidates_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    trade_version_id TEXT REFERENCES trade_version(id),
    registered_graph TEXT,
    CHECK((kind='PLAN_REVIEW' AND trade_version_id IS NULL
        AND mode IN ('ADOPTED','RECONSTRUCTION')
        AND (mode <> 'ADOPTED' OR decision_at IS NOT NULL)
        AND ((status='WAITING' AND plan_version_id IS NULL AND wait_id IS NOT NULL)
          OR (status='QUEUED' AND plan_version_id IS NOT NULL AND wait_id IS NULL)))
       OR (kind='TRADE_REVIEW' AND mode='TRADE' AND trade_version_id IS NOT NULL
        AND plan_version_id IS NULL AND status='QUEUED' AND wait_id IS NULL
        AND registered_graph IS NOT NULL))
);
INSERT INTO task_new(id,conversation_id,parent_task_id,thread_id,kind,question,decision_at,
    evaluation_at,mode,query_json,plan_version_id,status,revision,wait_id,candidates_json,created_at)
SELECT id,conversation_id,parent_task_id,thread_id,kind,question,decision_at,
    evaluation_at,mode,query_json,plan_version_id,status,revision,wait_id,candidates_json,created_at
FROM task;
DROP TABLE task;
ALTER TABLE task_new RENAME TO task;
CREATE INDEX task_history ON task(conversation_id,created_at);
CREATE UNIQUE INDEX trade_task_link ON task(id,trade_version_id);
CREATE TRIGGER task_identity_fixed BEFORE UPDATE OF kind,trade_version_id,registered_graph ON task
BEGIN SELECT RAISE(ABORT,'immutable task identity'); END;

CREATE TABLE trade_binding (
    task_id TEXT PRIMARY KEY NOT NULL,
    trade_version_id TEXT NOT NULL,
    plan_version_id TEXT REFERENCES plan_version(id),
    selection_reason TEXT NOT NULL CHECK(selection_reason IN ('UNIQUE','SELECTED','SKIPPED','NO_ORIGINAL','NO_DECISION_TIME')),
    scope_ref TEXT NOT NULL REFERENCES evidence(id),
    constraint_ref TEXT REFERENCES evidence(id),
    bound_at TEXT NOT NULL,
    FOREIGN KEY(task_id,trade_version_id) REFERENCES task(id,trade_version_id),
    CHECK((plan_version_id IS NOT NULL)=(selection_reason IN ('UNIQUE','SELECTED')))
);
CREATE INDEX trade_plan_lookup ON trade_binding(plan_version_id,trade_version_id);
CREATE TABLE task_wait (
    wait_id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL REFERENCES task(id),
    kind TEXT NOT NULL,
    options_ref TEXT NOT NULL REFERENCES evidence(id),
    issued_revision INTEGER NOT NULL,
    answer_ref TEXT REFERENCES evidence(id),
    resolved_at TEXT,
    CHECK((answer_ref IS NULL)=(resolved_at IS NULL))
);
CREATE UNIQUE INDEX one_open_wait ON task_wait(task_id) WHERE resolved_at IS NULL;
CREATE TRIGGER wait_fixed BEFORE UPDATE ON task_wait
WHEN OLD.answer_ref IS NOT NULL OR NEW.answer_ref IS NULL OR NEW.task_id<>OLD.task_id
 OR NEW.wait_id<>OLD.wait_id OR NEW.kind<>OLD.kind OR NEW.options_ref<>OLD.options_ref
 OR NEW.issued_revision<>OLD.issued_revision
BEGIN SELECT RAISE(ABORT,'immutable wait'); END;
CREATE TRIGGER wait_keep BEFORE DELETE ON task_wait
BEGIN SELECT RAISE(ABORT,'immutable wait'); END;
CREATE TRIGGER trade_version_no_update BEFORE UPDATE ON trade_version
BEGIN SELECT RAISE(ABORT,'immutable trade_version'); END;
CREATE TRIGGER trade_version_no_delete BEFORE DELETE ON trade_version
BEGIN SELECT RAISE(ABORT,'immutable trade_version'); END;
CREATE TRIGGER execution_event_no_update BEFORE UPDATE ON execution_event
BEGIN SELECT RAISE(ABORT,'immutable execution_event'); END;
CREATE TRIGGER execution_event_no_delete BEFORE DELETE ON execution_event
BEGIN SELECT RAISE(ABORT,'immutable execution_event'); END;
CREATE TRIGGER trade_binding_no_update BEFORE UPDATE ON trade_binding
BEGIN SELECT RAISE(ABORT,'immutable trade_binding'); END;
CREATE TRIGGER trade_binding_no_delete BEFORE DELETE ON trade_binding
BEGIN SELECT RAISE(ABORT,'immutable trade_binding'); END;
