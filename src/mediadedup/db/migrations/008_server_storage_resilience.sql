ALTER TABLE scan_job ADD COLUMN storage_state TEXT;
ALTER TABLE scan_job ADD COLUMN wait_started_at TEXT;
ALTER TABLE scan_job ADD COLUMN next_retry_at TEXT;
ALTER TABLE scan_job ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_job ADD COLUMN last_storage_error TEXT;
ALTER TABLE scan_job ADD COLUMN heartbeat_at TEXT;

ALTER TABLE root_directory ADD COLUMN health_state TEXT NOT NULL DEFAULT 'not_configured';
ALTER TABLE root_directory ADD COLUMN last_probe_at TEXT;
ALTER TABLE root_directory ADD COLUMN last_probe_error TEXT;

CREATE INDEX idx_scan_job_runtime_status ON scan_job(status, next_retry_at);
CREATE INDEX idx_root_health_state ON root_directory(health_state);
