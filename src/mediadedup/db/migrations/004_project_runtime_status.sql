ALTER TABLE scan_project ADD COLUMN scan_state TEXT NOT NULL DEFAULT 'idle';
ALTER TABLE scan_project ADD COLUMN current_job_id INTEGER REFERENCES scan_job(id) ON DELETE SET NULL;
ALTER TABLE scan_project ADD COLUMN scan_progress_done INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_project ADD COLUMN scan_progress_total INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_project ADD COLUMN current_scan_path TEXT;
ALTER TABLE scan_project ADD COLUMN last_scan_error TEXT;

CREATE INDEX idx_project_scan_state ON scan_project(scan_state);
