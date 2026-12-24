CREATE TABLE experiment_version (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    family_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 1),
    parent_id TEXT,
    template TEXT NOT NULL CHECK(template IN ('BREADTH_GROUP','SIGNAL_AUDIT','BREADTH_AB')),
    spec_json TEXT NOT NULL,
    manifest_ref TEXT NOT NULL REFERENCES evidence(id),
    spec_digest TEXT NOT NULL,
    change_reason TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id,family_id,version),
    UNIQUE(owner_id,family_id,id),
    FOREIGN KEY(owner_id,family_id,parent_id)
        REFERENCES experiment_version(owner_id,family_id,id),
    CHECK((version=1 AND parent_id IS NULL AND change_reason IS NULL)
       OR (version>1 AND parent_id IS NOT NULL AND parent_id<>id
           AND change_reason IS NOT NULL AND length(trim(change_reason))>0))
);
CREATE INDEX experiment_match ON experiment_version(owner_id,spec_digest);
CREATE TRIGGER experiment_fixed BEFORE UPDATE ON experiment_version
BEGIN SELECT RAISE(ABORT,'immutable experiment'); END;
CREATE TRIGGER experiment_keep BEFORE DELETE ON experiment_version
BEGIN SELECT RAISE(ABORT,'immutable experiment'); END;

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
    experiment_version_id TEXT REFERENCES experiment_version(id),
    CHECK((kind='PLAN_REVIEW' AND experiment_version_id IS NULL AND trade_version_id IS NULL
        AND mode IN ('ADOPTED','RECONSTRUCTION')
        AND (mode <> 'ADOPTED' OR decision_at IS NOT NULL)
        AND ((status='WAITING' AND plan_version_id IS NULL AND wait_id IS NOT NULL)
          OR (status='QUEUED' AND plan_version_id IS NOT NULL AND wait_id IS NULL)))
       OR (kind='TRADE_REVIEW' AND experiment_version_id IS NULL AND mode='TRADE' AND trade_version_id IS NOT NULL
        AND plan_version_id IS NULL AND status='QUEUED' AND wait_id IS NULL
        AND registered_graph IS NOT NULL)
       OR (kind='EXPERIMENT' AND mode='EXPERIMENT' AND experiment_version_id IS NOT NULL
        AND trade_version_id IS NULL AND plan_version_id IS NULL AND decision_at IS NULL
        AND status='QUEUED' AND wait_id IS NULL AND registered_graph IS NOT NULL))
);
INSERT INTO task_new(id,conversation_id,parent_task_id,thread_id,kind,question,decision_at,
    evaluation_at,mode,query_json,plan_version_id,status,revision,wait_id,candidates_json,created_at,trade_version_id,registered_graph)
SELECT id,conversation_id,parent_task_id,thread_id,kind,question,decision_at,
    evaluation_at,mode,query_json,plan_version_id,status,revision,wait_id,candidates_json,created_at,trade_version_id,registered_graph
FROM task;
DROP TABLE task;
ALTER TABLE task_new RENAME TO task;
CREATE INDEX task_history ON task(conversation_id,created_at);
CREATE UNIQUE INDEX trade_task_link ON task(id,trade_version_id);
CREATE TRIGGER task_identity_fixed BEFORE UPDATE OF kind,trade_version_id,registered_graph,experiment_version_id ON task
BEGIN SELECT RAISE(ABORT,'immutable task identity'); END;
CREATE INDEX experiment_runs ON task(experiment_version_id,created_at);
