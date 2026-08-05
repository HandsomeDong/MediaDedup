from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageOps

from mediadedup.config import MatchingConfig
from mediadedup.features.local_image import verify_local_features
from mediadedup.features.video import extract_video_features, merge_sample_timestamps, scene_change_timestamps
from mediadedup.matching.video_matcher import ordered_sequence_match
from mediadedup.services.quarantine import QuarantineService
from conftest import make_video


def test_orb_ransac_verifies_crop_watermark_border_and_rotation(source_image: Path, tmp_path: Path) -> None:
    config = MatchingConfig()
    with Image.open(source_image) as image:
        crop = tmp_path / "裁剪.png"; image.crop((35, 25, image.width - 28, image.height - 20)).save(crop)
        border = tmp_path / "黑边.png"; ImageOps.expand(image, border=(35, 22, 35, 22), fill="black").save(border)
        watermark = tmp_path / "水印.png"; marked = image.copy(); draw = ImageDraw.Draw(marked)
        draw.rectangle((390, 330, 625, 405), fill=(255, 255, 255)); draw.text((405, 355), "WATERMARK", fill=(10, 10, 10)); marked.save(watermark)
        rotated = tmp_path / "旋转.png"; image.rotate(4, resample=Image.Resampling.BICUBIC, expand=False).save(rotated)
    results = {path.name: verify_local_features(source_image, path, config) for path in (crop, border, watermark, rotated)}
    assert all(result.verified for result in results.values())
    assert results["裁剪.png"].inlier_count >= config.local_min_inliers
    assert results["黑边.png"].overlap_ratio < 0.95
    assert results["水印.png"].watermark_score > 0.005
    assert abs(results["旋转.png"].rotation_degrees) >= 2


def test_orb_rejects_same_subject_in_different_composition(source_image: Path, tmp_path: Path) -> None:
    with Image.open(source_image) as image:
        other = Image.new("RGB", image.size, "white")
        other.paste(image.crop((130, 80, 390, 340)).resize((120, 120)), (480, 30))
        path = tmp_path / "同主体不同画面.png"; other.save(path)
    result = verify_local_features(source_image, path, MatchingConfig())
    assert not result.verified or result.overlap_ratio < 0.35


def test_orb_rejects_different_images_with_same_corner_watermark(tmp_path: Path) -> None:
    left = Image.new("RGB", (720, 480), "#172a46")
    right = Image.new("RGB", (720, 480), "#e7c58d")
    left_draw, right_draw = ImageDraw.Draw(left), ImageDraw.Draw(right)
    for offset in range(0, 620, 55):
        left_draw.ellipse((offset, 35 + offset % 130, offset + 95, 210 + offset % 110),
                          fill=(30 + offset % 180, 80, 180))
        right_draw.rectangle((25 + offset, 40 + (offset * 3) % 250, 115 + offset, 145 + (offset * 3) % 250),
                             fill=(210, 70 + offset % 150, 35))
    watermark = Image.new("RGB", (170, 82), "white")
    mark = ImageDraw.Draw(watermark)
    mark.rectangle((2, 2, 167, 79), outline="black", width=3)
    for x in range(8, 165, 16):
        mark.line((x, 6, 168 - x // 3, 75), fill="#345678", width=2)
    mark.ellipse((8, 12, 55, 60), outline="red", width=4)
    mark.text((60, 18), "MEDIA", fill="black")
    mark.text((58, 45), "SAME LOGO", fill="black")
    position = (720 - watermark.width - 8, 480 - watermark.height - 8)
    left.paste(watermark, position); right.paste(watermark, position)
    left_path, right_path = tmp_path / "主体甲.png", tmp_path / "主体乙.png"
    left.save(left_path); right.save(right_path)

    result = verify_local_features(left_path, right_path, MatchingConfig())
    assert result.ratio_matches >= MatchingConfig().local_min_matches
    assert not result.verified
    assert result.transform_type in {"shared_corner_overlay", "localized_match_only"}
    assert min(result.left_inlier_hull_ratio, result.right_inlier_hull_ratio) < MatchingConfig().local_min_hull_ratio


def test_scene_and_uniform_timestamps_are_deduplicated_and_bounded() -> None:
    merged = merge_sample_timestamps([0, 1000, 2000, 3000], [950, 1500, 2900, 5000], 5)
    assert len(merged) <= 5
    assert merged == sorted(set(merged))
    assert 950 not in merged and 2900 not in merged


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_ffmpeg_scene_change_sampling_detects_cut(tmp_path: Path) -> None:
    path = tmp_path / "明显场景切换.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=red:size=320x240:rate=12:duration=1.5",
                    "-f", "lavfi", "-i", "color=blue:size=320x240:rate=12:duration=1.5", "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p", "-c:v", "libx264", str(path)], check=True)
    timestamps = scene_change_timestamps(path, threshold=0.20, max_candidates=8)
    assert timestamps and any(1200 <= value <= 1800 for value in timestamps)


def test_alignment_reports_speed_coverage_similarity_and_bound() -> None:
    hashes = [index * 0x0101010101010101 for index in range(40)]
    left_times = [index * 1000 for index in range(40)]
    right_times = [2500 + int(index * 1040) for index in range(40)]
    match = ordered_sequence_match(left_times, hashes, right_times, hashes, 0, max_cells=20_000)
    assert match.coverage_ratio == 1.0
    assert 1.03 < match.time_scale_ratio < 1.05
    assert match.average_similarity == 1.0
    large = ordered_sequence_match(list(range(1000)), hashes * 25, list(range(1000)), hashes * 25, 0, max_cells=20_000)
    assert large.evaluated_cells <= 20_000


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg unavailable")
def test_video_scene_sampling_speed_change_vertical_crop_and_black_bars(tmp_path: Path) -> None:
    original = tmp_path / "场景原片.mp4"; make_video(original, 5, size="320x240")
    speed = tmp_path / "轻微变速.mp4"
    vertical = tmp_path / "竖屏裁剪.mp4"
    blackbar = tmp_path / "加黑边.mp4"
    outro = tmp_path / "添加片尾.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "setpts=1.04*PTS",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", str(speed)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "crop=135:240:92:0,scale=180:320",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", str(vertical)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "pad=400:300:40:30:black",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", str(blackbar)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "tpad=stop_mode=add:stop_duration=2:color=black",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", str(outro)], check=True)
    _, base = extract_video_features(original, 16)
    _, speed_feature = extract_video_features(speed, 16)
    _, vertical_feature = extract_video_features(vertical, 16)
    _, black_feature = extract_video_features(blackbar, 16)
    _, outro_feature = extract_video_features(outro, 16)
    assert len(base.timestamps_ms) <= 16
    assert ordered_sequence_match(base.timestamps_ms, base.phashes, speed_feature.timestamps_ms, speed_feature.phashes, 16).matched >= 3
    assert ordered_sequence_match(base.timestamps_ms, base.phashes, vertical_feature.timestamps_ms,
                                  vertical_feature.phashes, 18, left_variants=base.crop_hashes,
                                  right_variants=vertical_feature.crop_hashes).matched >= 2
    assert black_feature.black_border_ratio > base.black_border_ratio
    outro_match = ordered_sequence_match(base.timestamps_ms, base.phashes, outro_feature.timestamps_ms,
                                         outro_feature.phashes, 16, left_variants=base.crop_hashes,
                                         right_variants=outro_feature.crop_hashes)
    assert outro_match.matched >= 3 and outro_match.right_range[1] < outro_feature.timestamps_ms[-1]


def test_quarantine_restore_collision_and_audit(database, config, tmp_path: Path) -> None:
    source = tmp_path / "待隔离 文件.jpg"; source.write_bytes(b"media")
    service = QuarantineService(database, tmp_path / "隔离区")
    item_id = service.quarantine(source)
    row = database.get_quarantine(item_id)
    assert not source.exists() and Path(row["quarantine_path"]).exists()
    source.write_bytes(b"new occupant")
    restored = service.restore(item_id)
    assert restored.name == "待隔离 文件 (1).jpg"
    assert restored.read_bytes() == b"media" and source.read_bytes() == b"new occupant"
    with database.connect() as con:
        audits = list(con.execute("SELECT action,success FROM file_audit_log ORDER BY id"))
    assert [(row["action"], row["success"]) for row in audits] == [("quarantine", 1), ("restore", 1)]
