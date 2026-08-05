-- SQLite does not create indexes for child-side foreign keys automatically.
-- These indexes keep project/orphan-media deletion proportional to the rows
-- being removed instead of repeatedly scanning every relationship table.
CREATE INDEX IF NOT EXISTS idx_media_root_id ON media_item(root_id);
CREATE INDEX IF NOT EXISTS idx_scan_job_project_id ON scan_job(project_id);
CREATE INDEX IF NOT EXISTS idx_scan_job_target_project_id ON scan_job(target_project_id);
CREATE INDEX IF NOT EXISTS idx_scan_project_last_job_id ON scan_project(last_scan_job_id);
CREATE INDEX IF NOT EXISTS idx_project_media_media_id ON scan_project_media(media_id);
CREATE INDEX IF NOT EXISTS idx_scan_job_item_media_id ON scan_job_item(media_id);
CREATE INDEX IF NOT EXISTS idx_scan_error_job_id ON scan_error(scan_job_id);
CREATE INDEX IF NOT EXISTS idx_scan_error_media_id ON scan_error(media_id);
CREATE INDEX IF NOT EXISTS idx_duplicate_right_media_id ON duplicate_match(right_media_id);
CREATE INDEX IF NOT EXISTS idx_duplicate_recommendation_media_id ON duplicate_match(recommendation_media_id);
CREATE INDEX IF NOT EXISTS idx_ignore_right_media_id ON ignore_pair(right_media_id);
CREATE INDEX IF NOT EXISTS idx_incremental_item_media_id ON project_incremental_item(media_id);
CREATE INDEX IF NOT EXISTS idx_incremental_match_duplicate_id ON project_incremental_match(duplicate_match_id);
CREATE INDEX IF NOT EXISTS idx_incremental_match_source_media_id ON project_incremental_match(source_media_id);
CREATE INDEX IF NOT EXISTS idx_incremental_match_project_media_id ON project_incremental_match(project_media_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_media_id ON quarantine_item(media_id);
