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
    con.execute("UPDATE media_item SET quick_signature=X'0102',scan_status='inventoried' WHERE id=1")
    con.execute("""INSERT INTO image_feature(media_id,phash,dhash,ahash,aspect_ratio,color_histogram,feature_version)
                   VALUES (1,zeroblob(8),zeroblob(8),zeroblob(8),1.0,zeroblob(128),1)""")
    con.commit(); con.close()
    database = Database(path); database.migrate()
    with database.connect() as upgraded:
        assert upgraded.execute("SELECT file_size FROM media_item WHERE id=1").fetchone()[0] == 123
        assert upgraded.execute("SELECT MAX(version) FROM schema_migration").fetchone()[0] == 14
        job_columns = {row[1] for row in upgraded.execute("PRAGMA table_info(scan_job)")}
        assert {"storage_state", "wait_started_at", "next_retry_at", "retry_count",
                "last_storage_error", "heartbeat_at"} <= job_columns
        assert upgraded.execute("SELECT COUNT(*) FROM media_quality").fetchone()[0] == 0
        assert upgraded.execute("SELECT COUNT(*) FROM project_incremental_batch").fetchone()[0] == 0
        assert upgraded.execute("SELECT COUNT(*) FROM project_scan_exclusion").fetchone()[0] == 0
        assert upgraded.execute("SELECT COUNT(*) FROM scan_job_item").fetchone()[0] == 0
        assert upgraded.execute("SELECT scan_status FROM media_item WHERE id=1").fetchone()[0] == "featured"


def test_relative_paths_and_scan_errors_are_backfilled_from_v11(tmp_path: Path) -> None:
    path = tmp_path / "v11.db"
    migration_dir = Path(__file__).parents[1] / "src" / "mediadedup" / "db" / "migrations"
    con = sqlite3.connect(path)
    for version in range(1, 12):
        migration = next(migration_dir.glob(f"{version:03d}_*.sql"))
        con.executescript(migration.read_text(encoding="utf-8"))
        con.execute("INSERT INTO schema_migration(version) VALUES (?)", (version,))
    con.execute("INSERT INTO root_directory(path,normalized_path) VALUES (?,?)",
                (r"C:\collection", r"c:\collection"))
    con.execute("""INSERT INTO scan_project(name,path,normalized_path,root_id)
                   VALUES ('portable',?,?,1)""", (r"C:\collection", r"c:\collection"))
    con.execute("""INSERT INTO media_item(root_id,path,normalized_path,media_type,extension)
                   VALUES (1,?,?, 'image','.jpg')""",
                (r"C:\collection\album\a.jpg", r"c:\collection\album\a.jpg"))
    con.execute("INSERT INTO scan_project_media(project_id,media_id) VALUES (1,1)")
    con.execute("""INSERT INTO scan_error(media_id,path,stage,error_type,message)
                   VALUES (1,?,'feature','ValueError','broken')""",
                (r"C:\collection\album\a.jpg",))
    con.commit(); con.close()

    database = Database(path); database.migrate()
    with database.connect() as upgraded:
        member = upgraded.execute(
            "SELECT relative_path,normalized_relative_path FROM scan_project_media").fetchone()
        assert member["relative_path"] == r"album\a.jpg"
        assert member["normalized_relative_path"] == r"album\a.jpg"
        event = upgraded.execute("SELECT * FROM error_event").fetchone()
        assert event["category"] == "scan" and event["message"] == "broken"
