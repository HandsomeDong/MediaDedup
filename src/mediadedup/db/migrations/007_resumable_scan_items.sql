ALTER TABLE scan_job ADD COLUMN phase TEXT NOT NULL DEFAULT 'inventory';

CREATE TABLE scan_job_item (
    job_id INTEGER NOT NULL REFERENCES scan_job(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media_item(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','processing','completed','error')),
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(job_id, media_id)
);

CREATE INDEX idx_scan_job_item_state ON scan_job_item(job_id, state);

-- Older resume scans could overwrite a completed item's status with
-- 'inventoried'. Existing persisted features and signatures prove that the
-- expensive feature stage already completed, so repairing these rows is safe.
UPDATE media_item
SET scan_status='featured', updated_at=CURRENT_TIMESTAMP
WHERE scan_status='inventoried'
  AND quick_signature IS NOT NULL
  AND (
      EXISTS (SELECT 1 FROM image_feature i WHERE i.media_id=media_item.id)
      OR EXISTS (SELECT 1 FROM video_feature v WHERE v.media_id=media_item.id)
  );
