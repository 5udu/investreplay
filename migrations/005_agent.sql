-- 每个任务只允许一份授权。重放时继续使用首次登记的模型、方法和输入。
CREATE TABLE agent_request (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES task(id),
    spec_json TEXT NOT NULL,
    method_digest TEXT NOT NULL,
    provider TEXT NOT NULL CHECK(provider IN ('off','mock','deepseek')),
    keywords_json TEXT NOT NULL,
    policy_digest TEXT NOT NULL
);
CREATE TRIGGER agent_request_fixed BEFORE UPDATE ON agent_request
BEGIN SELECT RAISE(ABORT,'immutable agent request'); END;
-- 仅保留经过类型约束的回复。未结算的调用不允许自动重发。
CREATE TABLE model_call (
    task_id TEXT NOT NULL REFERENCES agent_request(task_id),
    stage TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('RESERVED','UNKNOWN','INVALID','DONE')),
    tokens INTEGER NOT NULL,
    cost_fen INTEGER NOT NULL,
    duration_ms INTEGER,
    answer_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(task_id,stage)
);
CREATE TABLE agent_read (
    task_id TEXT NOT NULL REFERENCES agent_request(task_id),
    name TEXT NOT NULL,
    evidence_id TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(task_id,name)
);
