-- 小规模原组快照及结果保存在 evidence 中，完整输入与业务库一起备份。
CREATE TABLE snapshot (
    id TEXT PRIMARY KEY NOT NULL REFERENCES evidence(id),
    task_id TEXT NOT NULL REFERENCES task(id),
    source_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK(purpose IN ('DECISION','EVALUATION','RECONSTRUCTION')),
    trade_date TEXT NOT NULL,
    as_of TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    adjustment TEXT,
    schema_version TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    UNIQUE(task_id, purpose, content_digest)
);
CREATE INDEX snapshot_lookup ON snapshot(task_id,source_id,trade_date,as_of);
CREATE TABLE plan_review (
    id TEXT PRIMARY KEY NOT NULL REFERENCES evidence(id),
    task_id TEXT NOT NULL UNIQUE REFERENCES task(id),
    plan_version_id TEXT NOT NULL REFERENCES plan_version(id),
    evaluation_snapshot_id TEXT NOT NULL REFERENCES snapshot(id),
    metrics_ref TEXT NOT NULL REFERENCES evidence(id),
    verdict TEXT NOT NULL CHECK(verdict IN
       ('CONFIRMED','INVALIDATED','NOT_TRIGGERED','PENDING','MIXED','INSUFFICIENT')),
    created_at TEXT NOT NULL
);
CREATE TRIGGER snapshot_fixed BEFORE UPDATE ON snapshot
BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END;
CREATE TRIGGER snapshot_keep BEFORE DELETE ON snapshot
BEGIN SELECT RAISE(ABORT, 'immutable snapshot'); END;
CREATE TRIGGER review_fixed BEFORE UPDATE ON plan_review
BEGIN SELECT RAISE(ABORT, 'immutable review'); END;
CREATE TRIGGER review_keep BEFORE DELETE ON plan_review
BEGIN SELECT RAISE(ABORT, 'immutable review'); END;
