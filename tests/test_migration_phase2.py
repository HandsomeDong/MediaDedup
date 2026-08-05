from __future__ import annotations

import sqlite3
from pathlib import Path

from mediadedup.db import Database


def test_existing_phase1_database_upgrades_without_data_loss(tmp_path: Path) -> None:
    path = tmp_path / "phase1.db"
    migration_dir = Path(__file__).parents[1] / "src" / "mediadedup" / "db" / "migrations"
    con = sqlite3.connect(path)
    con.executescript((migration_dir / "001_initial.sql").read_text(encoding="utf-8"))
    con.execute("INSERT INTO schema_migration(version) VALUES (1)")
    con.executescript((migration_dir / "002_scan_projects.sql").read_text(encoding="utf-8"))
    con.execute("INSERT INTO schema_migration(version) VALUES (2)")
    con.execute("INSERT INTO root_directory(path,normalized_path) VALUES ('C:/收藏','c:/收藏')")
    con.execute("""INSERT INTO media_item(root_id,path,normalized_path,media_type,extension,file_size)
                   VALUES (1,'C:/收藏/a.jpg','c:/收藏/a.jpg','image','.jpg',123)""")
    con.commit(); con.close()
    database = Database(path); database.migrate()
    with database.connect() as upgraded:
        assert upgraded.execute("SELECT file_size FROM media_item WHERE id=1").fetchone()[0] == 123
        assert upgraded.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0] == 6
        assert upgraded.execute("SELECT COUNT(*) FROM media_quality").fetchone()[0] == 0
        assert upgraded.execute("SELECT COUNT(*) FROM project_incremental_batch").fetchone()[0] == 0
        assert upgraded.execute("SELECT COUNT(*) FROM project_scan_exclusion").fetchone()[0] == 0
