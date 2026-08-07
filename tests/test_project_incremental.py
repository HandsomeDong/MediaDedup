from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from mediadedup.features.video import extract_video_features, sample_timestamps
from mediadedup.services.scanner import ScanService
from conftest import make_video


def test_extreme_sampling_exact_limits() -> None:
    assert len(sample_timestamps(2_000, 24)) == 3
    assert len(sample_timestamps(10_000, 24)) == 8
    assert len(sample_timestamps(29_000, 24)) == 8
    assert len(sample_timestamps(30_000, 24)) == 12
    assert len(sample_timestamps(299_000, 24)) == 12
    assert len(sample_timestamps(300_000, 24)) == 16
    assert len(sample_timestamps(1_799_000, 24)) == 16
    assert len(sample_timestamps(1_800_000, 24)) == 24
    assert len(sample_timestamps(24 * 60 * 60 * 1000, 24)) == 24


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_extreme_extraction_does_not_run_scene_detection(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "极简 视频.mp4"; make_video(video, duration=2)
    monkeypatch.setattr("mediadedup.features.video.scene_change_timestamps",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("scene scan called")))
    _, feature = extract_video_features(video, 24, scene_change_enabled=False)
    assert 2 <= len(feature.timestamps_ms) <= 8


def test_project_relative_incremental_only_records_target_project(database, config, source_image: Path,
                                                                  tmp_path: Path) -> None:
    first_root = tmp_path / "项目 一"; second_root = tmp_path / "项目 二"
    first_root.mkdir(); second_root.mkdir()
    first_file = first_root / "项目一原图.png"; second_file = second_root / "项目二原图.png"
    shutil.copyfile(source_image, first_file); shutil.copyfile(source_image, second_file)
    first_id = database.create_project("第一项目", first_root)
    second_id = database.create_project("第二项目", second_root)
    scanner = ScanService(database, config)
    scanner.scan_project(first_id); scanner.scan_project(second_id)
    external = tmp_path / "外部 待查重.png"; shutil.copyfile(source_image, external)
    batch_id = scanner.project_incremental_scan(first_id, [external])
    rows = database.list_incremental_matches(batch_id)
    assert rows and {Path(row["project_path"]).parent for row in rows} == {first_root}
    assert all(second_root not in Path(row["project_path"]).parents for row in rows)
    batch = database.list_incremental_batches(first_id)[0]
    assert batch["id"] == batch_id and batch["status"] == "completed" and batch["duplicate_count"] >= 1
    scopes = database.list_duplicate_scopes(config.matching.display_similarity_threshold)
    compare_scope = next(row for row in scopes["batches"] if int(row["id"]) == batch_id)
    assert int(compare_scope["total_count"]) >= 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_project_relative_video_exact_match_is_scoped(database, config, tmp_path: Path) -> None:
    source = tmp_path / "视频源.mp4"; make_video(source, duration=2)
    first_root = tmp_path / "视频项目甲"; second_root = tmp_path / "视频项目乙"
    first_root.mkdir(); second_root.mkdir()
    first = first_root / "甲.mp4"; second = second_root / "乙.mp4"
    shutil.copyfile(source, first); shutil.copyfile(source, second)
    first_id = database.create_project("视频甲", first_root)
    second_id = database.create_project("视频乙", second_root)
    scanner = ScanService(database, config); scanner.scan_project(first_id); scanner.scan_project(second_id)
    external = tmp_path / "外部视频.mp4"; shutil.copyfile(source, external)
    batch_id = scanner.project_incremental_scan(first_id, [external])
    rows = database.list_incremental_matches(batch_id)
    assert rows and all(Path(row["project_path"]).parent == first_root for row in rows)


def test_add_paths_to_project_is_additive_and_rejects_outside(database, config, source_image: Path,
                                                              tmp_path: Path) -> None:
    project_root = tmp_path / "中文 项目"; project_root.mkdir()
    original = project_root / "原有.png"; shutil.copyfile(source_image, original)
    project_id = database.create_project("追加项目", project_root)
    scanner = ScanService(database, config); scanner.scan_project(project_id)
    nested = project_root / "新增 文件夹"; nested.mkdir()
    added = nested / "新增.png"; shutil.copyfile(source_image, added)
    nested_two = project_root / "第二个新增文件夹"; nested_two.mkdir()
    added_two = nested_two / "新增二.png"; shutil.copyfile(source_image, added_two)
    first_batch_id = scanner.add_paths_to_project(project_id, [nested])
    batch_id = scanner.add_paths_to_project(project_id, [nested_two])
    project = database.get_project(project_id)
    assert project["total_count"] == 3
    with database.connect() as con:
        rows = list(con.execute("""SELECT m.path,pm.is_available FROM scan_project_media pm
            JOIN media_item m ON m.id=pm.media_id WHERE pm.project_id=? ORDER BY m.path""", (project_id,)))
    assert {Path(row["path"]) for row in rows} == {original, added, added_two}
    assert all(row["is_available"] == 1 for row in rows)
    assert database.list_incremental_batches(project_id)[0]["id"] == batch_id
    with database.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM image_feature").fetchone()[0] == 3
        assert con.execute("""SELECT COUNT(*) FROM project_incremental_match
            WHERE batch_id IN (?,?)""", (first_batch_id, batch_id)).fetchone()[0] == 0
    scopes = database.list_duplicate_scopes(config.matching.display_similarity_threshold)
    project_scope = next(row for row in scopes["projects"] if int(row["id"]) == project_id)
    assert int(project_scope["total_count"]) >= 1
    outside = tmp_path / "项目外.png"; shutil.copyfile(source_image, outside)
    before = len(database.list_incremental_batches(project_id))
    with database.connect() as con:
        database_counts = tuple(con.execute("""SELECT
            (SELECT COUNT(*) FROM media_item),(SELECT COUNT(*) FROM image_feature),
            (SELECT COUNT(*) FROM scan_job),(SELECT COUNT(*) FROM project_incremental_batch)""").fetchone())
    with pytest.raises(ValueError, match="不在.*项目目录"):
        scanner.add_paths_to_project(project_id, [outside])
    assert len(database.list_incremental_batches(project_id)) == before
    with database.connect() as con:
        after_counts = tuple(con.execute("""SELECT
            (SELECT COUNT(*) FROM media_item),(SELECT COUNT(*) FROM image_feature),
            (SELECT COUNT(*) FROM scan_job),(SELECT COUNT(*) FROM project_incremental_batch)""").fetchone())
    assert after_counts == database_counts


def test_add_paths_rejects_offline_project(database, config, tmp_path: Path) -> None:
    root = tmp_path / "移动硬盘"; root.mkdir()
    project_id = database.create_project("离线追加", root)
    root.rmdir()
    with pytest.raises(FileNotFoundError, match="项目路径不存在"):
        ScanService(database, config).add_paths_to_project(project_id, [root / "不存在.jpg"])


def test_project_add_rechecks_globally_known_files_for_project_scope(
        database, config, source_image: Path, tmp_path: Path) -> None:
    root = tmp_path / "已有特征后建项目"; root.mkdir()
    left = root / "左.png"; right = root / "右.png"
    shutil.copyfile(source_image, left); shutil.copyfile(source_image, right)
    scanner = ScanService(database, config)
    scanner.incremental_scan([left, right])
    database.clear_matches()  # Simulate removing old unscoped result rows before upgrade.
    project_id = database.create_project("已有特征项目", root)

    scanner.add_paths_to_project(project_id, [root])

    scopes = database.list_duplicate_scopes(config.matching.display_similarity_threshold)
    project_scope = next(row for row in scopes["projects"] if int(row["id"]) == project_id)
    assert int(project_scope["total_count"]) >= 1


def test_interrupted_project_add_job_resumes_with_additive_semantics(database, config, tmp_path: Path,
                                                                     monkeypatch) -> None:
    root = tmp_path / "恢复追加"; root.mkdir()
    project_id = database.create_project("恢复追加项目", root)
    batch_id = database.create_incremental_batch(project_id, "add", [root])
    job_id = database.create_job("project_add", [root], target_project_id=project_id)
    database.set_incremental_batch_job(batch_id, job_id); database.update_job(job_id, "paused")
    scanner = ScanService(database, config); captured = {}
    monkeypatch.setattr(scanner, "scan", lambda roots, mode, progress=None, project_id=None,
                        target_project_id=None, add_project_id=None, batch_id=None, **kwargs: captured.update(
                            roots=roots, target=target_project_id, add=add_project_id, batch=batch_id) or 88)
    assert scanner.resume_job(job_id) == 88
    assert captured["target"] == project_id and captured["add"] == project_id and captured["batch"] == batch_id


def test_cancel_nested_exclusions_scans_effective_parent_once(database, config, tmp_path: Path,
                                                               monkeypatch) -> None:
    root = tmp_path / "取消排除 项目"; parent = root / "父目录"; child = parent / "子目录"
    child.mkdir(parents=True)
    project_id = database.create_project("取消排除", root)
    parent_id = database.add_project_exclusion(project_id, Path("父目录"), "folder")
    child_id = database.add_project_exclusion(project_id, Path("父目录/子目录"), "folder")
    scanner = ScanService(database, config); captured = {}
    monkeypatch.setattr(
        scanner, "scan",
        lambda roots, mode, *args, **kwargs: captured.update(roots=list(roots), mode=mode, kwargs=kwargs) or 77,
    )

    batch_id = scanner.remove_exclusions_and_scan(project_id, [parent_id, child_id])

    assert batch_id > 0
    assert captured["roots"] == [parent.resolve()]
    assert captured["mode"] == "project_unexclude"
    assert captured["kwargs"]["existing_job_id"] > 0
    with database.connect() as con:
        durable = con.execute("""SELECT b.scan_job_id,j.mode FROM project_incremental_batch b
            JOIN scan_job j ON j.id=b.scan_job_id WHERE b.id=?""", (batch_id,)).fetchone()
    assert int(durable["scan_job_id"]) == captured["kwargs"]["existing_job_id"]
    assert durable["mode"] == "project_unexclude"
    assert database.list_project_exclusions(project_id) == []


def test_cancel_exclusion_offline_keeps_rule(database, config, tmp_path: Path) -> None:
    root = tmp_path / "离线排除"; excluded = root / "仍保留"
    excluded.mkdir(parents=True)
    project_id = database.create_project("离线取消排除", root)
    exclusion_id = database.add_project_exclusion(project_id, Path("仍保留"), "folder")
    shutil.rmtree(root)

    with pytest.raises(FileNotFoundError, match="项目路径不存在"):
        ScanService(database, config).remove_exclusions_and_scan(project_id, [exclusion_id])

    rows = database.list_project_exclusions(project_id)
    assert [int(row["id"]) for row in rows] == [exclusion_id]
