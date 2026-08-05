ALTER TABLE duplicate_match ADD COLUMN coverage_ratio REAL;
ALTER TABLE duplicate_match ADD COLUMN time_scale_ratio REAL;
ALTER TABLE duplicate_match ADD COLUMN average_frame_similarity REAL;
ALTER TABLE duplicate_match ADD COLUMN local_inlier_count INTEGER;
ALTER TABLE duplicate_match ADD COLUMN local_inlier_ratio REAL;
ALTER TABLE duplicate_match ADD COLUMN overlap_ratio REAL;
ALTER TABLE duplicate_match ADD COLUMN recommendation_media_id INTEGER REFERENCES media_item(id) ON DELETE SET NULL;
ALTER TABLE duplicate_match ADD COLUMN recommendation_reason TEXT;
ALTER TABLE video_feature ADD COLUMN crop_hashes_blob BLOB;

CREATE TABLE media_quality (
    media_id INTEGER PRIMARY KEY REFERENCES media_item(id) ON DELETE CASCADE,
    sharpness REAL,
    compression_score REAL,
    black_border_ratio REAL NOT NULL DEFAULT 0,
    watermark_score REAL NOT NULL DEFAULT 0,
    has_audio INTEGER,
    reencode_score REAL,
    is_corrupt INTEGER NOT NULL DEFAULT 0,
    quality_version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE quarantine_item (
    id INTEGER PRIMARY KEY,
    media_id INTEGER REFERENCES media_item(id) ON DELETE SET NULL,
    original_path TEXT NOT NULL,
    quarantine_path TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('quarantined','restored','missing','failed')),
    operation_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    restored_at TEXT,
    note TEXT
);
CREATE INDEX idx_quarantine_status ON quarantine_item(status, operation_at);

CREATE TABLE file_audit_log (
    id INTEGER PRIMARY KEY,
    action TEXT NOT NULL,
    source_path TEXT NOT NULL,
    destination_path TEXT,
    success INTEGER NOT NULL,
    error_message TEXT,
    quarantine_item_id INTEGER REFERENCES quarantine_item(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_file_audit_created ON file_audit_log(created_at);
