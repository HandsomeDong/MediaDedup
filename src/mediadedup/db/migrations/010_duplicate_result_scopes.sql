CREATE TABLE project_duplicate_match (
    project_id INTEGER NOT NULL REFERENCES scan_project(id) ON DELETE CASCADE,
    duplicate_match_id INTEGER NOT NULL REFERENCES duplicate_match(id) ON DELETE CASCADE,
    source_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('project_full','project_add','project_unexclude')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(project_id, duplicate_match_id)
);

CREATE INDEX idx_project_duplicate_match_match
    ON project_duplicate_match(duplicate_match_id);
CREATE INDEX idx_project_duplicate_match_job
    ON project_duplicate_match(source_job_id);
CREATE INDEX idx_duplicate_match_scope_order
    ON duplicate_match(updated_at DESC, id DESC);
