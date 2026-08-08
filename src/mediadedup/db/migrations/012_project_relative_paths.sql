ALTER TABLE scan_project_media ADD COLUMN relative_path TEXT;
ALTER TABLE scan_project_media ADD COLUMN normalized_relative_path TEXT;

-- Existing project members were stored with an absolute media path.  Backfill
-- only rows that are safely below the recorded project root; unresolved legacy
-- rows stay nullable and are repaired by the next successful project scan.
UPDATE scan_project_media
SET relative_path = (
        SELECT substr(m.path, length(p.path) + 2)
        FROM media_item m, scan_project p
        WHERE m.id = scan_project_media.media_id
          AND p.id = scan_project_media.project_id
          AND substr(m.normalized_path, 1, length(p.normalized_path)) = p.normalized_path
          AND substr(m.normalized_path, length(p.normalized_path) + 1, 1) IN ('/', '\')
    ),
    normalized_relative_path = (
        SELECT substr(m.normalized_path, length(p.normalized_path) + 2)
        FROM media_item m, scan_project p
        WHERE m.id = scan_project_media.media_id
          AND p.id = scan_project_media.project_id
          AND substr(m.normalized_path, 1, length(p.normalized_path)) = p.normalized_path
          AND substr(m.normalized_path, length(p.normalized_path) + 1, 1) IN ('/', '\')
    );

CREATE UNIQUE INDEX idx_project_media_relative_path
    ON scan_project_media(project_id, normalized_relative_path)
    WHERE normalized_relative_path IS NOT NULL;

