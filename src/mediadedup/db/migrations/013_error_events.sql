CREATE TABLE error_event (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    operation TEXT NOT NULL,
    stage TEXT,
    project_id INTEGER REFERENCES scan_project(id) ON DELETE SET NULL,
    scan_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL,
    media_id INTEGER REFERENCES media_item(id) ON DELETE SET NULL,
    path TEXT,
    destination_path TEXT,
    error_type TEXT NOT NULL,
    message TEXT NOT NULL,
    details TEXT,
    retryable INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    first_occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_error_event_open ON error_event(resolved, created_at DESC);
CREATE INDEX idx_error_event_job ON error_event(scan_job_id, resolved);
CREATE INDEX idx_error_event_project ON error_event(project_id, resolved);

INSERT INTO error_event(category,operation,stage,scan_job_id,media_id,path,error_type,
                        message,retryable,retry_count,resolved,first_occurred_at,
                        last_occurred_at,created_at,updated_at)
SELECT 'scan','scan_file',stage,scan_job_id,media_id,path,error_type,message,
       CASE WHEN scan_job_id IS NOT NULL THEN 1 ELSE 0 END,
       retry_count,resolved,created_at,created_at,created_at,created_at
FROM scan_error;
