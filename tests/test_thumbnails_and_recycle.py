from __future__ import annotations

import io
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from conftest import make_video
from mediadedup.models import InventoryItem, MatchResult, MediaType
from mediadedup.platform import normalize_path
from mediadedup.services.recycle_bin import RecycleBinService
from mediadedup.services.scanner import ScanService
from mediadedup.services.thumbnails import ThumbnailCache


def test_thumbnail_cache_creates_two_distinct_image_privacy_variants(source_image: Path, tmp_path: Path) -> None:
    cache = ThumbnailCache(tmp_path / "缩略图缓存", 4)
    blurred = cache.get(source_image, size=(160, 120), blurred=True)
    clear = cache.get(source_image, size=(160, 120), blurred=False)
    assert blurred.exists() and clear.exists() and blurred != clear
    with Image.open(clear) as image:
        assert image.width <= 160 and image.height <= 120


def test_thumbnail_cache_recovers_truncated_jpeg(tmp_path: Path) -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (96, 64), "#52739a").save(encoded, "JPEG", quality=90)
    source = tmp_path / "truncated.jpg"
    source.write_bytes(encoded.getvalue()[:-10])

    thumbnail = ThumbnailCache(tmp_path / "thumbs", 4).get(
        source, size=(160, 120), blurred=False,
    )

    with Image.open(thumbnail) as image:
        assert image.format == "JPEG" and image.size == (96, 64)


def test_thumbnail_cache_applies_exif_orientation_without_reserializing_metadata(tmp_path: Path) -> None:
    source = tmp_path / "oriented.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (80, 40), "#52739a").save(source, exif=exif)

    thumbnail = ThumbnailCache(tmp_path / "thumbs", 4).get(
        source, size=(160, 120), blurred=False,
    )

    with Image.open(thumbnail) as image:
        assert image.size == (40, 80)


def test_video_thumbnail_retries_a_nearby_timestamp_when_frame_is_empty(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "video.mp4"
    source.write_bytes(b"placeholder")
    cache = ThumbnailCache(tmp_path / "thumbs", 4)
    timestamps: list[str] = []

    def fake_run(command, **_kwargs):
        timestamps.append(command[command.index("-ss") + 1])
        if len(timestamps) == 2:
            Image.new("RGB", (32, 24), "#52739a").save(command[-1], "JPEG")
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr("mediadedup.services.thumbnails.shutil.which", lambda _name: "ffmpeg")
    monkeypatch.setattr("mediadedup.services.thumbnails.subprocess.run", fake_run)

    frame = cache._extract_video_frame(source, (160, 120), 1500)

    assert frame.exists()
    assert timestamps == ["1.500", "0.500"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_video_thumbnail_is_generated_on_demand_at_requested_time(tmp_path: Path) -> None:
    video = tmp_path / "中文 视频.mp4"
    make_video(video, duration=2)
    cache = ThumbnailCache(tmp_path / "视频缩略图", 4)
    first = cache.get(video, size=(180, 120), blurred=False, timestamp_ms=400)
    second = cache.get(video, size=(180, 120), blurred=False, timestamp_ms=1200)
    assert first.exists() and second.exists() and first != second
    with Image.open(first) as image:
        assert image.format == "JPEG" and image.width <= 180 and image.height <= 120


def _add_media(database, root_id: int, path: Path, identity: str) -> int:
    stat = path.stat()
    item = InventoryItem(path, normalize_path(path), path.suffix, MediaType.IMAGE, stat.st_size,
                         stat.st_mtime_ns, stat.st_ctime_ns, "volume", identity)
    return database.upsert_media(root_id, item)[0]


def test_recycle_bin_deletes_media_record_cascades_links_and_audits(database, tmp_path: Path) -> None:
    left = tmp_path / "文件 A.jpg"; right = tmp_path / "文件 B.jpg"
    left.write_bytes(b"same"); right.write_bytes(b"same")
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    left_id = _add_media(database, root_id, left, "left")
    right_id = _add_media(database, root_id, right, "right")
    project_dir = tmp_path / "项目"; project_dir.mkdir()
    project_id = database.create_project("回收站测试", project_dir)
    job_id = database.create_job("project_full", [project_dir], project_id)
    database.link_project_media(project_id, left_id, job_id)
    database.save_match(MatchResult(left_id, right_id, "exact", 1.0, "byte_identical", "test"))
    recycled = tmp_path / "模拟回收站" / left.name

    def fake_trash(value: str) -> None:
        recycled.parent.mkdir()
        Path(value).replace(recycled)

    RecycleBinService(database, fake_trash).recycle(left, left_id)
    assert not left.exists() and recycled.exists() and right.exists()
    assert database.list_matches() == []
    with database.connect() as con:
        assert con.execute("SELECT 1 FROM media_item WHERE id=?", (left_id,)).fetchone() is None
        assert con.execute("SELECT 1 FROM scan_project_media WHERE media_id=?", (left_id,)).fetchone() is None
        audit = con.execute("SELECT action,success FROM file_audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(audit) == ("recycle_bin", 1)


def test_linux_policy_permanently_deletes_and_cleans_database(database, tmp_path: Path) -> None:
    source = tmp_path / "Linux 永久删除.jpg"
    source.write_bytes(b"content")
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    media_id = _add_media(database, root_id, source, "linux-delete")

    service = RecycleBinService(database, permanent_delete=True)
    assert service.deletion_mode == "permanent"
    service.recycle(source, media_id)

    assert not source.exists()
    with database.connect() as con:
        assert con.execute("SELECT 1 FROM media_item WHERE id=?", (media_id,)).fetchone() is None
        audit = con.execute("SELECT action,success FROM file_audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(audit) == ("permanent_delete", 1)


def test_recycle_bin_failure_keeps_database_available_and_audits(database, tmp_path: Path) -> None:
    source = tmp_path / "不能删除.jpg"; source.write_bytes(b"data")
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    media_id = _add_media(database, root_id, source, "failure")

    def fail_trash(_value: str) -> None:
        raise OSError("recycle unavailable")

    with pytest.raises(OSError, match="recycle unavailable"):
        RecycleBinService(database, fail_trash).recycle(source, media_id)
    assert source.exists()
    with database.connect() as con:
        assert con.execute("SELECT is_available FROM media_item WHERE id=?", (media_id,)).fetchone()[0] == 1
        audit = con.execute("SELECT success,error_message FROM file_audit_log ORDER BY id DESC LIMIT 1").fetchone()
        assert audit[0] == 0 and "recycle unavailable" in audit[1]


def test_batch_recycle_deduplicates_media_and_continues_after_failure(database, tmp_path: Path) -> None:
    first = tmp_path / "批量成功.jpg"; failed = tmp_path / "批量失败.jpg"
    first.write_bytes(b"first"); failed.write_bytes(b"failed")
    root_id = database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    first_id = _add_media(database, root_id, first, "batch-first")
    failed_id = _add_media(database, root_id, failed, "batch-failed")
    recycled = tmp_path / "模拟批量回收站" / first.name
    calls = []

    def partial_trash(value: str) -> None:
        path = Path(value); calls.append(path)
        if path == failed:
            raise OSError("模拟单项失败")
        recycled.parent.mkdir(); path.replace(recycled)

    result = RecycleBinService(database, partial_trash).recycle_many(
        [(first, first_id), (first, first_id), (failed, failed_id)])
    assert result.successful == [first]
    assert len(result.failures) == 1 and result.failures[0][0] == failed
    assert calls == [first, failed]
    with database.connect() as con:
        assert con.execute("SELECT 1 FROM media_item WHERE id=?", (first_id,)).fetchone() is None
        assert con.execute("SELECT 1 FROM media_item WHERE id=?", (failed_id,)).fetchone() is not None
    assert recycled.exists() and failed.exists()


def test_project_folder_recycle_removes_files_features_matches_and_updates_stats(
        database, config, source_image: Path, tmp_path: Path) -> None:
    root = tmp_path / "待清理项目"; root.mkdir()
    folder = root / "删除 文件夹"; folder.mkdir()
    first = folder / "一.png"; second = folder / "二.png"; keep = root / "保留.png"
    for path in (first, second, keep): shutil.copyfile(source_image, path)
    project_id = database.create_project("项目清库", root)
    ScanService(database, config).scan_project(project_id)
    recycled = tmp_path / "模拟回收站" / folder.name

    def fake_trash(value: str) -> None:
        recycled.parent.mkdir(exist_ok=True)
        Path(value).replace(recycled)

    result = RecycleBinService(database, fake_trash).recycle_project_paths(project_id, [folder])
    assert result.moved_targets == 1 and result.deleted_media_records == 2
    assert recycled.is_dir() and not folder.exists() and keep.exists()
    project = database.get_project(project_id)
    assert project["total_count"] == 1
    with database.connect() as con:
        paths = [Path(row[0]) for row in con.execute("SELECT path FROM media_item")]
        assert paths == [keep]
        assert con.execute("SELECT COUNT(*) FROM image_feature").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM duplicate_match").fetchone()[0] == 0
        audit = con.execute("SELECT action,success FROM file_audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(audit) == ("project_recycle", 1)


def test_project_recycle_rejects_root_and_outside_without_trash_or_database_change(
        database, tmp_path: Path) -> None:
    root = tmp_path / "安全项目"; root.mkdir()
    inside = root / "保留.jpg"; inside.write_bytes(b"inside")
    outside = tmp_path / "外部.jpg"; outside.write_bytes(b"outside")
    project_id = database.create_project("安全删除", root)
    calls: list[str] = []
    service = RecycleBinService(database, lambda value: calls.append(value))
    with pytest.raises(ValueError, match="项目根目录"):
        service.recycle_project_paths(project_id, [root])
    with pytest.raises(ValueError, match="不在当前项目目录"):
        service.recycle_project_paths(project_id, [outside])
    assert calls == [] and root.exists() and outside.exists()
