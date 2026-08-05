ALTER TABLE scan_job ADD COLUMN target_project_id INTEGER REFERENCES scan_project(id) ON DELETE SET NULL;

CREATE TABLE project_incremental_batch (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES scan_project(id) ON DELETE CASCADE,
    scan_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL,
    mode TEXT NOT NULL CHECK(mode IN ('compare','add')),
    status TEXT NOT NULL CHECK(status IN ('running','completed','cancelled','failed')),
    roots_json TEXT NOT NULL,
    total_count INTEGER NOT NULL DEFAULT 0,
    duplicate_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);

CREATE TABLE project_incremental_item (
    batch_id INTEGER NOT NULL REFERENCES project_incremental_batch(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    source_path TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('unique','duplicate','added','missing','error')),
    match_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(batch_id,media_id)
);

CREATE TABLE project_incremental_match (
    batch_id INTEGER NOT NULL REFERENCES project_incremental_batch(id) ON DELETE CASCADE,
    duplicate_match_id INTEGER NOT NULL REFERENCES duplicate_match(id) ON DELETE CASCADE,
    source_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    project_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    PRIMARY KEY(batch_id,duplicate_match_id)
);

CREATE INDEX idx_incremental_batch_project ON project_incremental_batch(project_id,created_at);
CREATE INDEX idx_incremental_match_batch ON project_incremental_match(batch_id);
