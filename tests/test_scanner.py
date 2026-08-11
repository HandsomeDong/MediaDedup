from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path

from PIL import Image

from mediadedup.services.scanner import ScanService
from mediadedup.services.inventory import inspect_file
from conftest import make_video
import pytest


def test_full_and_incremental_scan_find_duplicates(database, config, source_image: Path, tmp_path: Path) -> None:
    scanner = ScanService(database, config)
    scanner.scan([source_image])
    copy = tmp_path / "copy with space.png"; shutil.copyfile(source_image, copy)
    scanner.incremental_scan([copy])
    matches = database.list_matches()
    assert matches and matches[0]["similarity_level"] == "exact"


def test_same_directory_candidates_can_be_skipped(database, config, source_image: Path, tmp_path: Path) -> None:
    config.matching.compare_same_directory_files = False
    scanner = ScanService(database, config)
    scanner.scan([source_image])

    same_directory = tmp_path / "同目录副本.png"
    shutil.copyfile(source_image, same_directory)
    scanner.incremental_scan([same_directory])
    assert database.list_matches() == []

    other_directory = tmp_path / "另一个目录"
    other_directory.mkdir()
    nested_copy = other_directory / "跨目录副本.png"
    shutil.copyfile(source_image, nested_copy)
    scanner.incremental_scan([nested_copy])
    assert any(row["similarity_level"] == "exact" for row in database.list_matches())


def test_changed_and_unchanged_scan(database, config, source_image: Path) -> None:
    scanner = ScanService(database, config)
    scanner.scan([source_image]); scanner.scan([source_image])
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM image_feature").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM scan_job WHERE status='completed'").fetchone()[0] == 2


def test_inventory_file_failure_and_unsupported_files_do_not_abort_job(
        database, config, source_image: Path, tmp_path: Path, monkeypatch) -> None:
    import mediadedup.services.scanner as scanner_module
    directory = tmp_path / "mixed"; directory.mkdir()
    broken = directory / "broken.jpg"; broken.write_bytes(b"broken")
    good = directory / "good.png"; shutil.copyfile(source_image, good)
    unsupported = directory / "installer.exe"; unsupported.write_bytes(b"not media")
    original = scanner_module.inspect_file

    def inspect(path: Path):
        if path == broken:
            raise OverflowError("simulated oversized timestamp")
        return original(path)

    monkeypatch.setattr(scanner_module, "inspect_file", inspect)
    job_id = ScanService(database, config).scan([directory])
    with database.connect() as con:
        job = con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()
        paths = {row[0] for row in con.execute("SELECT path FROM media_item")}
        errors = con.execute("SELECT category,stage,message FROM error_event").fetchall()
    assert job["status"] == "completed"
    assert paths == {str(good)}
    assert any(row["category"] == "scan" and row["stage"] == "inventory"
               and "oversized timestamp" in row["message"] for row in errors)


def test_retry_errors_deletes_only_successful_original_records(
        database, config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recovered = tmp_path / "recovered.jpg"; recovered.write_bytes(b"retry")
    still_broken = tmp_path / "still-broken.jpg"; still_broken.write_bytes(b"retry")
    original_job = database.create_job("full", [tmp_path])
    database.record_error(original_job, None, recovered, "feature", ValueError("old recovered"))
    database.record_error(original_job, None, still_broken, "feature", ValueError("old broken"))
    scanner = ScanService(database, config)

    def retry(paths):
        assert set(paths) == {recovered, still_broken}
        retry_job = database.create_job("incremental", paths)
        database.record_error(retry_job, None, still_broken, "feature", ValueError("still broken"))
        return retry_job

    monkeypatch.setattr(scanner, "incremental_scan", retry)
    retry_job = scanner.retry_errors(original_job)

    old = database.list_error_events(20, category="scan", resolved=None, job_id=original_job)
    new = database.list_error_events(20, category="scan", resolved=None, job_id=retry_job)
    assert [Path(row["path"]) for row in old] == [still_broken]
    assert int(old[0]["retry_count"]) == 1
    assert [Path(row["path"]) for row in new] == [still_broken]


def test_project_scan_saves_project_and_file_information(database, config, source_image: Path, tmp_path: Path) -> None:
    project_dir = tmp_path / "收藏项目"; project_dir.mkdir()
    target = project_dir / "项目 图片.png"; shutil.copyfile(source_image, target)
    project_id = database.create_project("桌面壁纸", project_dir)
    job_id = ScanService(database, config).scan_project(project_id)
    project = database.get_project(project_id)
    assert project["total_count"] == 1
    assert project["image_count"] == 1
    assert project["last_scan_job_id"] == job_id
    assert project["scan_state"] == "completed"
    assert project["scan_progress_done"] == project["scan_progress_total"]
    assert project["current_scan_path"] is None
    with database.connect() as con:
        row = con.execute("""SELECT m.path,pm.is_available FROM scan_project_media pm
                             JOIN media_item m ON m.id=pm.media_id WHERE pm.project_id=?""", (project_id,)).fetchone()
    assert row["path"] == str(target) and row["is_available"] == 1


def test_project_missing_file_becomes_unavailable_on_next_full_scan(database, config, source_image: Path, tmp_path: Path) -> None:
    project_dir = tmp_path / "可移动项目"; project_dir.mkdir()
    target = project_dir / "later missing.png"; shutil.copyfile(source_image, target)
    project_id = database.create_project("移动硬盘收藏", project_dir)
    scanner = ScanService(database, config); scanner.scan_project(project_id)
    target.unlink(); scanner.scan_project(project_id)
    with database.connect() as con:
        assert con.execute("SELECT is_available FROM scan_project_media WHERE project_id=?", (project_id,)).fetchone()[0] == 0


def test_project_scan_and_add_skip_persisted_file_and_folder_exclusions(
        database, config, source_image: Path, tmp_path: Path) -> None:
    project_dir = tmp_path / "排除扫描项目"; project_dir.mkdir()
    keep = project_dir / "保留.png"; shutil.copyfile(source_image, keep)
    excluded_file = project_dir / "单文件排除.png"; shutil.copyfile(source_image, excluded_file)
    excluded_folder = project_dir / "整个目录排除"; excluded_folder.mkdir()
    excluded_nested = excluded_folder / "内部.png"; shutil.copyfile(source_image, excluded_nested)
    project_id = database.create_project("扫描排除", project_dir)
    scanner = ScanService(database, config)
    assert scanner.add_project_exclusions(project_id, [excluded_file], "file") == 1
    assert scanner.add_project_exclusions(project_id, [excluded_folder], "folder") == 1
    scanner.scan_project(project_id)
    with database.connect() as con:
        paths = {row[0] for row in con.execute("""SELECT m.path FROM scan_project_media pm
            JOIN media_item m ON m.id=pm.media_id WHERE pm.project_id=? AND pm.is_available=1""", (project_id,))}
    assert paths == {str(keep)}
    scanner.add_paths_to_project(project_id, [excluded_file, excluded_folder])
    with database.connect() as con:
        paths_after_add = {row[0] for row in con.execute("""SELECT m.path FROM scan_project_media pm
            JOIN media_item m ON m.id=pm.media_id WHERE pm.project_id=? AND pm.is_available=1""", (project_id,))}
    assert paths_after_add == {str(keep)}


def test_project_exclusion_rejects_outside_path_and_project_root(database, config, tmp_path: Path) -> None:
    project_dir = tmp_path / "项目目录"; project_dir.mkdir()
    outside = tmp_path / "外部.jpg"; outside.write_bytes(b"outside")
    project_id = database.create_project("范围校验", project_dir)
    scanner = ScanService(database, config)
    with pytest.raises(ValueError, match="项目目录内"):
        scanner.add_project_exclusions(project_id, [outside], "file")
    with pytest.raises(ValueError, match="不能是项目根目录"):
        scanner.add_project_exclusions(project_id, [project_dir], "folder")
    assert database.list_project_exclusions(project_id) == []


def test_edited_image_match_has_local_metrics_and_keep_recommendation(database, config, source_image: Path, tmp_path: Path) -> None:
    scanner = ScanService(database, config); scanner.scan([source_image])
    edited = tmp_path / "裁剪加水印.jpg"
    with Image.open(source_image) as image:
        image = image.crop((20, 15, image.width - 18, image.height - 12)).resize((520, 340))
        image.save(edited, quality=62)
    scanner.incremental_scan([edited])
    matches = database.list_matches()
    assert matches
    detail = database.get_match(matches[0]["id"])
    assert detail["recommendation_reason"]
    assert detail["recommendation_media_id"] in {detail["left_media_id"], detail["right_media_id"]}
    assert detail["local_inlier_count"] is None or detail["local_inlier_count"] >= config.matching.local_min_inliers


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_end_to_end_video_reencode_and_inner_clip_matches(database, config, tmp_path: Path) -> None:
    original = tmp_path / "长视频原片.mp4"; make_video(original, 6)
    reencoded = tmp_path / "重编码.mp4"; make_video(reencoded, 6, source=original, size="160x120")
    clip = tmp_path / "中间片段.mp4"; make_video(clip, 2.5, start=2, source=original)
    scanner = ScanService(database, config)
    scanner.scan([original]); scanner.incremental_scan([reencoded]); scanner.incremental_scan([clip])
    matches = database.list_matches()
    types = {row["duplicate_type"] for row in matches}
    assert len(matches) >= 2
    assert "reencoded_or_resized" in types or "intro_or_outro_added_removed" in types
    assert "clip_inside_longer_video" in types
    clip_match = next(database.get_match(row["id"]) for row in matches if row["duplicate_type"] == "clip_inside_longer_video")
    assert clip_match["coverage_ratio"] >= config.matching.video_min_sequence_ratio
    assert clip_match["left_start_ms"] is not None and clip_match["right_start_ms"] is not None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_same_directory_video_candidates_can_be_skipped(database, config, tmp_path: Path) -> None:
    config.matching.compare_same_directory_files = False
    original = tmp_path / "same-folder-original.mp4"
    make_video(original, 3)
    scanner = ScanService(database, config)
    scanner.scan([original])

    same_directory = tmp_path / "same-folder-copy.mp4"
    shutil.copyfile(original, same_directory)
    scanner.incremental_scan([same_directory])
    assert database.list_matches() == []

    other_directory = tmp_path / "other-video-folder"
    other_directory.mkdir()
    nested_copy = other_directory / "nested-video-copy.mp4"
    shutil.copyfile(original, nested_copy)
    scanner.incremental_scan([nested_copy])
    assert any(row["similarity_level"] == "exact" for row in database.list_matches())


def test_pause_prevents_new_feature_task_until_resume(database, config, source_image: Path) -> None:
    scanner = ScanService(database, config); item = inspect_file(source_image)
    scanner.controller.pause()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(scanner._extract, 1, item, True)
        with pytest.raises(TimeoutError): future.result(timeout=0.15)
        scanner.controller.resume()
        result = future.result(timeout=5)
    assert result[0] == 1 and result[2] is not None


def test_suspended_project_scan_is_persisted_and_resumable(
        database, config, source_image: Path, tmp_path: Path) -> None:
    project_dir = tmp_path / "退出后恢复"; project_dir.mkdir()
    target = project_dir / "待恢复.png"; shutil.copyfile(source_image, target)
    project_id = database.create_project("可恢复项目", project_dir)
    scanner = ScanService(database, config)
    scanner.controller.suspend()
    paused_job = scanner.scan_project(project_id)
    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (paused_job,)).fetchone()[0] == "paused"
    assert database.get_project(project_id)["scan_state"] == "paused"

    resumed_job = scanner.resume_job(paused_job)
    # Inventory-phase recovery now resumes the durable job itself instead of
    # cancelling it and creating a visually confusing replacement job.
    assert resumed_job == paused_job
    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (resumed_job,)).fetchone()[0] == "completed"
        assert con.execute("SELECT scan_status FROM media_item WHERE path=?", (str(target),)).fetchone()[0] == "featured"


def test_feature_phase_resume_uses_same_job_and_only_pending_items(
        database, config, source_image: Path, tmp_path: Path, monkeypatch) -> None:
    project_dir = tmp_path / "真正续扫"; project_dir.mkdir()
    completed_path = project_dir / "已经完成.png"; pending_path = project_dir / "尚未完成.png"
    shutil.copyfile(source_image, completed_path); shutil.copyfile(source_image, pending_path)
    scanner = ScanService(database, config)
    scanner.scan([completed_path])
    with database.connect() as con:
        completed_row = con.execute("SELECT id,root_id FROM media_item WHERE path=?", (str(completed_path),)).fetchone()
        completed_id, root_id = int(completed_row["id"]), int(completed_row["root_id"])
    pending_id = database.upsert_media(root_id, inspect_file(pending_path))[0]
    project_id = database.create_project("续扫项目", project_dir)
    job_id = database.create_job("project_full", [project_dir], project_id)
    database.link_project_media(project_id, completed_id, job_id)
    database.link_project_media(project_id, pending_id, job_id)
    database.add_scan_job_items(job_id, [(completed_id, completed_path), (pending_id, pending_path)])
    database.set_scan_job_items_state(job_id, [completed_id], "completed")
    database.set_job_phase(job_id, "features")
    database.update_job(job_id, "paused", processed=1, failed=0, total=2)
    database.set_project_scan_state(project_id, "paused", job_id=job_id, done=1, total=2)

    monkeypatch.setattr(scanner, "inventory", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("feature resume must not enumerate the project again")))
    extracted = []
    original_extract = scanner._extract
    monkeypatch.setattr(scanner, "_extract", lambda media_id, item, changed: (
        extracted.append(media_id), original_extract(media_id, item, changed))[1])
    assert scanner.resume_job(job_id) == job_id
    assert extracted == [pending_id]
    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()[0] == "completed"
        states = dict(con.execute("SELECT media_id,state FROM scan_job_item WHERE job_id=?", (job_id,)))
    assert states == {completed_id: "completed", pending_id: "completed"}


def test_scan_similarity_threshold_filters_non_exact_but_keeps_exact(database, config,
                                                                     source_image: Path, tmp_path: Path) -> None:
    scanner = ScanService(database, config); scanner.scan([source_image])
    compressed = tmp_path / "高阈值裁剪.jpg"
    with Image.open(source_image) as image:
        image.crop((80, 45, image.width - 55, image.height - 35)).save(compressed, quality=55)
    config.matching.display_similarity_threshold = 0.999
    scanner.incremental_scan([compressed])
    assert database.list_matches() == []
    exact = tmp_path / "高阈值精确副本.png"; shutil.copyfile(source_image, exact)
    scanner.incremental_scan([exact])
    assert database.list_matches() and database.list_matches()[0]["similarity_level"] == "exact"
