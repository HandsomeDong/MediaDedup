CREATE TABLE project_scan_exclusion (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES scan_project(id) ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    normalized_relative_path TEXT NOT NULL,
    path_type TEXT NOT NULL CHECK(path_type IN ('file','folder')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(project_id, normalized_relative_path)
);

CREATE INDEX idx_project_scan_exclusion_project
    ON project_scan_exclusion(project_id);
