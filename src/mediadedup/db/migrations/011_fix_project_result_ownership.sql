-- Project add/unexclude batches are durable task journals, not independent
-- duplicate-result scopes. Older builds linked the same project decision to
-- both places; remove only the erroneous batch-side association.
DELETE FROM project_incremental_match
WHERE batch_id IN (
    SELECT id FROM project_incremental_batch WHERE mode <> 'compare'
);

UPDATE project_incremental_item
SET match_count = 0
WHERE batch_id IN (
    SELECT id FROM project_incremental_batch WHERE mode <> 'compare'
);

UPDATE project_incremental_batch
SET duplicate_count = 0
WHERE mode <> 'compare';
