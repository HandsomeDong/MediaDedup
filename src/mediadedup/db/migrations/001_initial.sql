CREATE TABLE IF NOT EXISTS schema_migration (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE root_directory (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    normalized_path TEXT NOT NULL UNIQUE,
    device_or_volume_id TEXT,
    is_online INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE scan_job (
    id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    roots_json TEXT NOT NULL,
    total_count INTEGER NOT NULL DEFAULT 0,
    processed_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    checkpoint_path TEXT,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE media_item (
    id INTEGER PRIMARY KEY,
    root_id INTEGER REFERENCES root_directory(id),
    path TEXT NOT NULL,
    normalized_path TEXT NOT NULL UNIQUE,
    media_type TEXT NOT NULL,
    extension TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    modified_time_ns INTEGER NOT NULL DEFAULT 0,
    created_time_ns INTEGER NOT NULL DEFAULT 0,
    device_or_volume_id TEXT,
    file_identity TEXT,
    width INTEGER,
    height INTEGER,
    duration_ms INTEGER,
    fps REAL,
    bitrate INTEGER,
    codec TEXT,
    quick_signature BLOB,
    full_hash BLOB,
    scan_status TEXT NOT NULL DEFAULT 'inventoried',
    feature_version INTEGER NOT NULL DEFAULT 0,
    is_available INTEGER NOT NULL DEFAULT 1,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_media_identity ON media_item(device_or_volume_id, file_identity);
CREATE INDEX idx_media_quick ON media_item(quick_signature) WHERE quick_signature IS NOT NULL;
CREATE INDEX idx_media_type_duration ON media_item(media_type, duration_ms);
CREATE INDEX idx_media_status ON media_item(scan_status);

CREATE TABLE image_feature (
    media_id INTEGER PRIMARY KEY REFERENCES media_item(id) ON DELETE CASCADE,
    phash BLOB NOT NULL,
    dhash BLOB NOT NULL,
    ahash BLOB NOT NULL,
    aspect_ratio REAL NOT NULL,
    color_histogram BLOB NOT NULL,
    border_flags INTEGER NOT NULL DEFAULT 0,
    feature_version INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE image_hash_bucket (
    media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    hash_kind TEXT NOT NULL,
    segment_no INTEGER NOT NULL,
    segment_value INTEGER NOT NULL,
    PRIMARY KEY(media_id, hash_kind, segment_no)
);
CREATE INDEX idx_image_bucket_lookup ON image_hash_bucket(hash_kind, segment_no, segment_value);

CREATE TABLE video_feature (
    media_id INTEGER PRIMARY KEY REFERENCES media_item(id) ON DELETE CASCADE,
    timestamps_blob BLOB NOT NULL,
    phashes_blob BLOB NOT NULL,
    dhashes_blob BLOB NOT NULL,
    colors_blob BLOB NOT NULL,
    representative_hashes BLOB NOT NULL,
    has_audio INTEGER NOT NULL DEFAULT 0,
    rotation INTEGER NOT NULL DEFAULT 0,
    feature_version INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE video_hash_bucket (
    media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    segment_no INTEGER NOT NULL,
    segment_value INTEGER NOT NULL,
    PRIMARY KEY(media_id, segment_no, segment_value)
);
CREATE INDEX idx_video_bucket_lookup ON video_hash_bucket(segment_no, segment_value);

CREATE TABLE duplicate_match (
    id INTEGER PRIMARY KEY,
    left_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    right_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    similarity REAL NOT NULL,
    similarity_level TEXT NOT NULL,
    duplicate_type TEXT NOT NULL,
    evidence TEXT NOT NULL,
    left_start_ms INTEGER,
    left_end_ms INTEGER,
    right_start_ms INTEGER,
    right_end_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(left_media_id, right_media_id)
);

CREATE TABLE ignore_pair (
    left_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    right_media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    reason TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(left_media_id, right_media_id)
);

CREATE TABLE scan_error (
    id INTEGER PRIMARY KEY,
    scan_job_id INTEGER REFERENCES scan_job(id) ON DELETE CASCADE,
    media_id INTEGER REFERENCES media_item(id) ON DELETE SET NULL,
    path TEXT NOT NULL,
    stage TEXT NOT NULL,
    error_type TEXT NOT NULL,
    message TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE app_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
