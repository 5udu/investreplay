CREATE TABLE topic_follow_rule (
    id TEXT PRIMARY KEY NOT NULL,
    owner_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    indicator_id TEXT NOT NULL REFERENCES indicator_version(id),
    start_date TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1)),
    created_at TEXT NOT NULL,
    cursor_date TEXT,
    FOREIGN KEY(topic_id,version) REFERENCES hypothesis_version(topic_id,version),
    UNIQUE(topic_id,version,indicator_id,start_date)
);
CREATE INDEX topic_follow_active ON topic_follow_rule(owner_id,active,start_date);
