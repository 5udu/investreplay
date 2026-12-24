CREATE TABLE research_material (
    id TEXT PRIMARY KEY NOT NULL REFERENCES evidence(id),
    owner_id TEXT NOT NULL,
    source_key TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 1),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    search_text TEXT NOT NULL,
    available_at TEXT,
    recorded_at TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    UNIQUE(owner_id,source_key,version)
);
CREATE INDEX material_lookup ON research_material(owner_id,kind,recorded_at);
CREATE TRIGGER material_fixed BEFORE UPDATE ON research_material
BEGIN SELECT RAISE(ABORT,'immutable material'); END;
CREATE TRIGGER material_keep BEFORE DELETE ON research_material
BEGIN SELECT RAISE(ABORT,'immutable material'); END;
