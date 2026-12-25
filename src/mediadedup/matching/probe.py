"""A read-only query has no source row in the target index."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from mediadedup.db import Database
from mediadedup.features.signatures import full_hash

PROBE_ID = 0  # Library IDs and the one-based in-memory file IDs start at 1.


def candidate_file(con: sqlite3.Connection, row: sqlite3.Row, project_id: int | None,
                   quick_signature: bytes | None) -> tuple[Path, bytes | None]:
    path = (Database.available_project_path(con, project_id, row["media_id"]) if project_id is not None
            else Path(row["path"]))
    digest = row["full_hash"]
    # Large files commonly have only a quick signature. Confirm the bytes
    # without backfilling the library or treating a quick hit as proof.
    if digest is None and quick_signature and quick_signature == row["quick_signature"]:
        try:
            digest = full_hash(path)
        except OSError:
            pass  # The existing visual index can still provide a match.
    return path, digest
