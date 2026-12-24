CREATE TABLE indicator_version (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version>0),
    spec_json TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id,name,version)
);
CREATE TRIGGER indicator_version_fixed BEFORE UPDATE ON indicator_version
BEGIN SELECT RAISE(ABORT,'immutable indicator version'); END;

CREATE TABLE indicator_observation (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    feature TEXT NOT NULL,
    session_date TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('VERIFIED','RECONSTRUCTED')),
    available_at TEXT,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    CHECK(visibility <> 'VERIFIED' OR available_at IS NOT NULL)
);
CREATE INDEX indicator_as_of ON indicator_observation(owner_id, feature, session_date, available_at);
CREATE TRIGGER indicator_observation_fixed BEFORE UPDATE ON indicator_observation
BEGIN SELECT RAISE(ABORT,'immutable indicator observation'); END;
