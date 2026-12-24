CREATE TABLE trade_version_new (
    id TEXT PRIMARY KEY NOT NULL,
    trade_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version>=1),
    parent_id TEXT REFERENCES trade_version(id),
    source_kind TEXT NOT NULL CHECK(source_kind IN ('REAL','PAPER','REPLAY')),
    proof_kind TEXT NOT NULL CHECK(proof_kind IN ('SELF_REPORT','MARKET_PROXY','FILL_FILE','PAPER_LEDGER')),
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
    CHECK(proof_kind!='FILL_FILE' OR source_kind='REAL'),
    CHECK(proof_kind!='PAPER_LEDGER' OR source_kind='PAPER'),
    CHECK((source_kind='REPLAY')=(proof_kind='MARKET_PROXY'))
);
INSERT INTO trade_version_new(id,trade_id,owner_id,version,parent_id,source_kind,proof_kind,source_key,symbol,intent_at,recorded_at,saved_at,evidence_id,input_digest,change_reason)
SELECT id,trade_id,owner_id,version,parent_id,source_kind,proof_kind,source_key,symbol,intent_at,recorded_at,saved_at,evidence_id,input_digest,change_reason FROM trade_version;
DROP TABLE trade_version;
ALTER TABLE trade_version_new RENAME TO trade_version;
CREATE INDEX trade_lookup ON trade_version(owner_id,symbol,recorded_at);
CREATE TRIGGER trade_version_no_update BEFORE UPDATE ON trade_version
BEGIN SELECT RAISE(ABORT,'immutable trade_version'); END;
CREATE TRIGGER trade_version_no_delete BEFORE DELETE ON trade_version
BEGIN SELECT RAISE(ABORT,'immutable trade_version'); END;

CREATE TABLE constraint_version(
    id TEXT PRIMARY KEY NOT NULL REFERENCES evidence(id),
    owner_id TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_until TEXT,
    available_at TEXT NOT NULL
);
CREATE INDEX constraint_history ON constraint_version(owner_id,available_at,effective_from);
CREATE TABLE trade_context(
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES task(id),
    evidence_id TEXT NOT NULL REFERENCES evidence(id),
    constraint_ref TEXT REFERENCES constraint_version(id),
    limits_json TEXT NOT NULL
);
CREATE TRIGGER trade_context_fixed BEFORE UPDATE ON trade_context
BEGIN SELECT RAISE(ABORT,'immutable trade context'); END;
