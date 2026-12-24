CREATE TABLE investigation_step(
    task_id TEXT NOT NULL REFERENCES workflow_run(task_id),
    phase TEXT NOT NULL CHECK(phase IN ('DECISION','EVALUATION')),
    round_no INTEGER NOT NULL CHECK(round_no IN (1,2)),
    action_key TEXT NOT NULL,
    tool TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    observation_ref TEXT NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(task_id,round_no),
    UNIQUE(task_id,action_key)
);
CREATE TRIGGER observation_fixed BEFORE UPDATE ON investigation_step
BEGIN SELECT RAISE(ABORT,'immutable observation'); END;
