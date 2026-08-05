CREATE TABLE scan_project (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    path TEXT NOT NULL,
    normalized_path TEXT NOT NULL UNIQUE,
    root_id INTEGER REFERENCES root_directory(id) ON DELETE SET NULL,
    is_online INTEGER NOT NULL DEFAULT 1,
    total_count INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    image_count INTEGER NOT NULL DEFAULT 0,
    video_count INTEGER NOT NULL DEFAULT 0,
    animated_count INTEGER NOT NULL DEFAULT 0,
    unreadable_count INTEGER NOT NULL DEFAULT 0,
    last_scan_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL,
    last_scanned_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE scan_project_media (
    project_id INTEGER NOT NULL REFERENCES scan_project(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    last_seen_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL,
    is_available INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(project_id, media_id)
);

CREATE INDEX idx_project_media_seen ON scan_project_media(project_id, last_seen_job_id);
CREATE INDEX idx_project_online ON scan_project(is_online);

ALTER TABLE scan_job ADD COLUMN project_id INTEGER REFERENCES scan_project(id) ON DELETE SET NULL;
