from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from mediadedup.features.video import extract_video_features, probe_video
from mediadedup.matching.video_matcher import ordered_sequence_match
from conftest import make_video

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="FFmpeg unavailable")


def test_video_probe_reencode_resize_trim_and_clip(tmp_path: Path) -> None:
    original = tmp_path / "原始 视频.mp4"; make_video(original, 5)
    reencoded = tmp_path / "reencoded.mp4"; make_video(reencoded, 5, source=original)
    resized = tmp_path / "resized.mp4"; make_video(resized, 5, source=original, size="160x120")
    trimmed = tmp_path / "trimmed.mp4"; make_video(trimmed, 3.5, start=1, source=original)
    clip = tmp_path / "inner clip.mp4"; make_video(clip, 2, start=2, source=original)
    assert probe_video(original)["width"] == 320
    _, base = extract_video_features(original, 12)
    for path in (reencoded, resized, trimmed, clip):
        _, feature = extract_video_features(path, 12)
        match = ordered_sequence_match(base.timestamps_ms, base.phashes, feature.timestamps_ms, feature.phashes, 14)
        assert match.matched >= 2


def test_corrupt_video(tmp_path: Path) -> None:
    broken = tmp_path / "损坏 视频.mp4"; broken.write_bytes(b"broken")
    with pytest.raises(Exception): probe_video(broken)

