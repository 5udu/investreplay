-- 运行库的身份与版本历史独立保存，业务表由后续迁移追加。
CREATE TABLE app_metadata (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
);
INSERT INTO app_metadata(key, value) VALUES ('application', 'research_agent');
