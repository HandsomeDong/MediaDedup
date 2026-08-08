from __future__ import annotations

from pathlib import Path

import pytest

from mediadedup.models import InventoryItem, MediaType
from mediadedup.models import MatchResult
from mediadedup.platform import normalize_path


def test_migration_creates_required_tables_and_wal(database) -> None:
    required = {"media_item", "scan_job", "image_feature", "video_feature", "duplicate_match",
                "ignore_pair", "scan_error", "root_directory", "app_setting", "scan_project", "scan_project_media",
                "media_quality", "quarantine_item", "file_audit_log", "project_incremental_batch",
                "project_incremental_item", "project_incremental_match", "project_scan_exclusion",
                "scan_job_item", "project_duplicate_match", "error_event"}
    with database.connect() as con:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert required <= tables
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        columns = {row[1] for row in con.execute("PRAGMA table_info(duplicate_match)")}
        assert {"coverage_ratio", "time_scale_ratio", "average_frame_similarity", "overlap_ratio",
                "recommendation_media_id"} <= columns
        project_columns = {row[1] for row in con.execute("PRAGMA table_info(scan_project)")}
        assert {"scan_state", "current_job_id", "scan_progress_done", "scan_progress_total",
                "current_scan_path", "last_scan_error"} <= project_columns
        job_columns = {row[1] for row in con.execute("PRAGMA table_info(scan_job)")}
        assert {"storage_state", "wait_started_at", "next_retry_at", "retry_count",
                "last_storage_error", "heartbeat_at"} <= job_columns
        member_columns = {row[1] for row in con.execute("PRAGMA table_info(scan_project_media)")}
        assert {"relative_path", "normalized_relative_path"} <= member_columns
    database.migrate()  # migrations are repeatable, not destructive


def test_unchanged_file_is_skipped_and_changed_file_requeued(database, tmp_path: Path) -> None:
    path = tmp_path / "same.jpg"; path.write_bytes(b"abc")
    stat = path.stat()
    item = InventoryItem(path, normalize_path(path), ".jpg", MediaType.IMAGE, 3, stat.st_mtime_ns, stat.st_ctime_ns, "v", "f")
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "v")
    media_id, changed = database.upsert_media(root, item); assert changed
    with database.transaction() as con: con.execute("UPDATE media_item SET scan_status='featured' WHERE id=?", (media_id,))
    _, changed = database.upsert_media(root, item); assert not changed
    with database.connect() as con:
        assert con.execute("SELECT scan_status FROM media_item WHERE id=?", (media_id,)).fetchone()[0] == "featured"
    item.file_size = 4
    _, changed = database.upsert_media(root, item); assert changed


def test_renamed_file_detected_by_identity(database, tmp_path: Path) -> None:
    first = tmp_path / "first.jpg"; second = tmp_path / "second.jpg"
    item1 = InventoryItem(first, normalize_path(first), ".jpg", MediaType.IMAGE, 10, 1, 1, "volume", "identity")
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    media_id, _ = database.upsert_media(root, item1)
    with database.transaction() as con: con.execute("UPDATE media_item SET scan_status='featured' WHERE id=?", (media_id,))
    item2 = InventoryItem(second, normalize_path(second), ".jpg", MediaType.IMAGE, 10, 1, 1, "volume", "identity")
    renamed_id, changed = database.upsert_media(root, item2)
    assert renamed_id == media_id and not changed
    with database.connect() as con: assert con.execute("SELECT path FROM media_item WHERE id=?", (media_id,)).fetchone()[0] == str(second)


def test_offline_root_does_not_mark_media_deleted(database, tmp_path: Path) -> None:
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "portable", True)
    item = InventoryItem(tmp_path / "a.jpg", normalize_path(tmp_path / "a.jpg"), ".jpg", MediaType.IMAGE)
    media_id, _ = database.upsert_media(root_id, item)
    database.set_root_online(root_id, False)
    with database.connect() as con:
        assert con.execute("SELECT is_online FROM root_directory WHERE id=?", (root_id,)).fetchone()[0] == 0
        assert con.execute("SELECT is_available FROM media_item WHERE id=?", (media_id,)).fetchone()[0] == 1


def test_interrupted_job_is_resumable(database, tmp_path: Path) -> None:
    job = database.create_job("full", [tmp_path]); database.update_job(job, "paused", 4, 0, 10)
    assert [row["id"] for row in database.resumable_jobs()] == [job]


def test_project_job_resume_keeps_project_id(database, config, tmp_path: Path, monkeypatch) -> None:
    project_dir = tmp_path / "恢复项目"; project_dir.mkdir()
    project_id = database.create_project("恢复测试", project_dir)
    job = database.create_job("project_full", [project_dir], project_id); database.update_job(job, "paused")
    from mediadedup.services.scanner import ScanService
    scanner = ScanService(database, config)
    captured = {}
    monkeypatch.setattr(scanner, "scan", lambda roots, mode, progress, saved_project_id, **kwargs: captured.update(
        roots=roots, mode=mode, project_id=saved_project_id, **kwargs) or 99)
    assert scanner.resume_job(job) == 99
    assert captured["project_id"] == project_id and captured["mode"] == "project_full"
    assert captured["existing_job_id"] == job


def test_interrupted_project_runtime_state_becomes_paused(database, tmp_path: Path) -> None:
    directory = tmp_path / "中断状态"; directory.mkdir()
    project_id = database.create_project("中断项目", directory)
    job = database.create_job("project_full", [directory], project_id)
    database.set_project_scan_state(project_id, "scanning", job_id=job, done=12, total=50,
                                    current_path=directory / "当前文件.jpg")
    assert database.recover_interrupted_jobs() == 1
    project = database.get_project(project_id)
    assert project["scan_state"] == "paused"
    assert project["scan_progress_done"] == 12 and project["scan_progress_total"] == 50


def test_pending_item_is_requeued_after_process_restart(database, tmp_path: Path) -> None:
    path = tmp_path / "pending.jpg"; path.write_bytes(b"data"); stat = path.stat()
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "v")
    item = InventoryItem(path, normalize_path(path), ".jpg", MediaType.IMAGE, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    media_id, first = database.upsert_media(root, item)
    _, after_restart = database.upsert_media(root, item)
    assert first and after_restart
    with database.transaction() as con: con.execute("UPDATE media_item SET scan_status='featured' WHERE id=?", (media_id,))
    _, after_feature = database.upsert_media(root, item)
    assert not after_feature


def test_project_create_relocate_and_delete_never_deletes_files(database, tmp_path: Path) -> None:
    first = tmp_path / "项目一"; second = tmp_path / "新位置"; first.mkdir(); second.mkdir()
    media = first / "保留文件.jpg"; media.write_bytes(b"keep")
    project_id = database.create_project("我的收藏", first)
    assert database.get_project(project_id)["path"] == str(first)
    database.update_project_path(project_id, second)
    assert database.get_project(project_id)["path"] == str(second)
    database.delete_project(project_id)
    assert database.get_project(project_id) is None
    assert media.read_bytes() == b"keep"


def test_deleting_last_project_prunes_historical_unowned_media(database, tmp_path: Path) -> None:
    project_root = tmp_path / "project"; project_root.mkdir()
    project_id = database.create_project("last", project_root)
    orphan = tmp_path / "old-standalone.jpg"; orphan.write_bytes(b"old")
    stat = orphan.stat()
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    database.upsert_media(root_id, InventoryItem(
        orphan, normalize_path(orphan), ".jpg", MediaType.IMAGE,
        stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    database.delete_project(project_id)
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM media_item").fetchone()[0] == 0
    assert orphan.read_bytes() == b"old"


def test_deleting_one_project_preserves_other_project_media(database, tmp_path: Path) -> None:
    first = tmp_path / "first"; second = tmp_path / "second"
    first.mkdir(); second.mkdir()
    first_id = database.create_project("first", first)
    second_id = database.create_project("second", second)
    path = second / "keep.jpg"; path.write_bytes(b"keep")
    stat = path.stat()
    media_id, _ = database.upsert_media(
        int(database.get_project(second_id)["root_id"]),
        InventoryItem(path, normalize_path(path), ".jpg", MediaType.IMAGE,
                      stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    job_id = database.create_job("project_full", [second], second_id)
    database.link_project_media(second_id, media_id, job_id, path)
    database.update_job(job_id, "completed")
    database.delete_project(first_id)
    assert database.resolve_media_path(media_id, second_id) == path


def test_project_relocation_keeps_relative_membership_and_media_id(database, tmp_path: Path) -> None:
    old_root = tmp_path / "old"; old_root.mkdir()
    nested = old_root / "album"; nested.mkdir()
    old_path = nested / "photo.jpg"; old_path.write_bytes(b"image")
    project_id = database.create_project("movable", old_root)
    job_id = database.create_job("project_full", [old_root], project_id)
    stat = old_path.stat()
    item = InventoryItem(old_path, normalize_path(old_path), ".jpg", MediaType.IMAGE,
                         stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    root_id = int(database.get_project(project_id)["root_id"])
    media_id, _ = database.upsert_media(root_id, item)
    database.link_project_media(project_id, media_id, job_id, old_path)
    database.update_job(job_id, "completed")

    new_root = tmp_path / "new"
    old_root.rename(new_root)
    database.update_project_path(project_id, new_root)
    new_path = new_root / "album" / "photo.jpg"
    assert database.resolve_media_path(media_id, project_id) == new_path
    assert database.project_media_id_for_path(project_id, new_path) == media_id
    with database.connect() as con:
        member = con.execute("SELECT relative_path,normalized_relative_path FROM scan_project_media").fetchone()
        assert Path(member["relative_path"]) == Path("album/photo.jpg")
        assert con.execute("SELECT path FROM media_item WHERE id=?", (media_id,)).fetchone()[0] == str(old_path)


def test_project_relocation_is_blocked_while_job_is_resumable(database, tmp_path: Path) -> None:
    root = tmp_path / "root"; root.mkdir()
    destination = tmp_path / "destination"; destination.mkdir()
    project_id = database.create_project("busy", root)
    job_id = database.create_job("project_full", [root], project_id)
    database.update_job(job_id, "paused")
    with pytest.raises(RuntimeError):
        database.update_project_path(project_id, destination)
    assert database.get_project(project_id)["path"] == str(root)


def test_unified_error_events_include_file_audit_failures(database, tmp_path: Path) -> None:
    source = tmp_path / "missing.jpg"
    database.record_audit("recycle", source, None, False, "access denied")
    rows = database.list_error_events(category="file_operation")
    assert len(rows) == 1
    assert rows[0]["operation"] == "recycle"
    assert rows[0]["message"] == "access denied"
    assert database.set_error_resolved(int(rows[0]["id"]))
    assert database.clear_resolved_error_events() == 1


def test_project_rename_changes_only_name_and_rejects_duplicates(database, tmp_path: Path) -> None:
    first = tmp_path / "项目甲"; second = tmp_path / "项目乙"
    first.mkdir(); second.mkdir()
    first_id = database.create_project("原名称", first)
    database.create_project("另一个项目", second)

    assert database.rename_project(first_id, "  新名称  ")
    renamed = database.get_project(first_id)
    assert renamed["name"] == "新名称"
    assert renamed["path"] == str(first.resolve())

    with pytest.raises(ValueError, match="已存在"):
        database.rename_project(first_id, "另一个项目")
    with pytest.raises(ValueError, match="不能为空"):
        database.rename_project(first_id, "   ")


def test_project_exclusions_are_project_scoped_and_cascade_on_delete(database, tmp_path: Path) -> None:
    root = tmp_path / "排除项目"; root.mkdir()
    project_id = database.create_project("排除测试", root)
    first_id = database.add_project_exclusion(project_id, Path("缓存/封面.jpg"), "file")
    duplicate_id = database.add_project_exclusion(project_id, Path("缓存/封面.jpg"), "file")
    folder_id = database.add_project_exclusion(project_id, Path("临时目录"), "folder")
    assert first_id == duplicate_id
    rows = database.list_project_exclusions(project_id)
    assert {row["path_type"] for row in rows} == {"file", "folder"}
    assert database.remove_project_exclusions(project_id, [folder_id]) == 1
    assert [row["id"] for row in database.list_project_exclusions(project_id)] == [first_id]
    database.delete_project(project_id)
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM project_scan_exclusion").fetchone()[0] == 0


def test_delete_one_or_clear_all_matches_never_deletes_media(database, tmp_path: Path) -> None:
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "v")
    ids = []
    paths = []
    for index in range(3):
        path = tmp_path / f"保留-{index}.jpg"; path.write_bytes(bytes([index]))
        paths.append(path)
        item = InventoryItem(path, normalize_path(path), ".jpg", MediaType.IMAGE, 1, index + 1, index + 1)
        ids.append(database.upsert_media(root, item)[0])
    database.save_match(MatchResult(ids[0], ids[1], "exact", 1.0, "byte_identical", "test"))
    database.save_match(MatchResult(ids[0], ids[2], "same_source", 0.9, "recompressed", "test"))
    matches = database.list_matches(); assert len(matches) == 2
    assert database.delete_match(matches[0]["id"])
    assert len(database.list_matches()) == 1
    assert database.clear_matches() == 1
    assert database.list_matches() == []
    assert all(path.exists() for path in paths)


def test_matches_are_newest_first_and_filter_by_similarity(database, tmp_path: Path) -> None:
    root = database.upsert_root(tmp_path, normalize_path(tmp_path), "v")
    ids = []
    for index in range(3):
        path = tmp_path / f"排序-{index}.jpg"; path.write_bytes(bytes([index]))
        ids.append(database.upsert_media(root, InventoryItem(path, normalize_path(path), ".jpg",
            MediaType.IMAGE, 1, index + 1, index + 1))[0])
    database.save_match(MatchResult(ids[0], ids[1], "possible_edit", 0.61, "edit", "older"))
    newer = database.save_match(MatchResult(ids[0], ids[2], "same_source", 0.91, "resize", "newer"))
    rows = database.list_matches(minimum_similarity=0.8)
    assert [row["id"] for row in rows] == [newer]
    assert database.list_matches()[0]["evidence"] == "newer"


def test_scan_errors_can_be_deleted_individually_or_all(database, tmp_path: Path) -> None:
    with database.transaction() as con:
        con.executemany("""INSERT INTO scan_error(path,stage,error_type,message)
            VALUES (?,'feature','ValueError',?)""", [
                (str(tmp_path / "一.jpg"), "one"),
                (str(tmp_path / "二.jpg"), "two"),
            ])
    with database.connect() as con:
        ids = [row[0] for row in con.execute("SELECT id FROM scan_error ORDER BY id")]
    assert database.delete_scan_error(ids[0])
    assert database.clear_scan_errors() == 1
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM scan_error").fetchone()[0] == 0
