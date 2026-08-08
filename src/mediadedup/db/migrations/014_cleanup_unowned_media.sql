-- Scanner versions before schema 12 inventoried executables, text files and
-- other unsupported entries before failing. They can never have features or
-- duplicate results, so remove these stale rows without touching legacy media.
DELETE FROM media_item WHERE media_type='unsupported';
