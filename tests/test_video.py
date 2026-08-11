from __future__ import annotations

import shutil
from types import SimpleNamespace
from pathlib import Path

import numpy as np
import pytest

from mediadedup.features import video as video_module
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


def test_empty_ffmpeg_output_is_a_recoverable_frame_error(monkeypatch: pytest.MonkeyPatch,
                                                           tmp_path: Path) -> None:
    monkeypatch.setattr(video_module, "_run", lambda *_args, **_kwargs: SimpleNamespace(stdout=b""))

    with pytest.raises(ValueError, match="没有输出视频帧"):
        video_module._frame_at("ffmpeg", tmp_path / "video.mp4", 1500)


def test_video_frame_retries_mjpeg_missing_eoi(monkeypatch: pytest.MonkeyPatch,
                                                tmp_path: Path) -> None:
    source_frame = np.full((24, 32, 3), 127, dtype=np.uint8)
    encoded, jpeg = video_module.cv2.imencode(".jpg", source_frame)
    assert encoded and jpeg.tobytes().endswith(b"\xff\xd9")
    truncated = jpeg.tobytes()[:-2]
    original_imdecode = video_module.cv2.imdecode
    decoded_tails: list[bytes] = []

    def strict_imdecode(buffer: np.ndarray, flags: int):
        raw = buffer.tobytes()
        decoded_tails.append(raw[-2:])
        if not raw.endswith(b"\xff\xd9"):
            return None
        return original_imdecode(buffer, flags)

    monkeypatch.setattr(video_module, "_run", lambda *_args, **_kwargs: SimpleNamespace(stdout=truncated))
    monkeypatch.setattr("mediadedup.features.image.cv2.imdecode", strict_imdecode)

    decoded = video_module._frame_at("ffmpeg", tmp_path / "video.mp4", 1500)

    assert decoded_tails == [truncated[-2:], b"\xff\xd9"]
    assert decoded.shape == source_frame.shape


def test_video_sampling_retries_a_nearby_timestamp(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    metadata = {"width": 320, "height": 240, "duration_ms": 5000, "fps": 24.0,
                "bitrate": 500_000, "codec": "h264", "has_audio": False, "rotation": 0}
    calls: list[int] = []

    monkeypatch.setattr(video_module, "detect_ffmpeg", lambda: ("ffmpeg", "ffprobe"))
    monkeypatch.setattr(video_module, "probe_video", lambda _path: metadata)
    monkeypatch.setattr(video_module, "sample_timestamps", lambda *_args, **_kwargs: [1000])

    def frame_at(_ffmpeg: str, _path: Path, timestamp_ms: int) -> np.ndarray:
        calls.append(timestamp_ms)
        if timestamp_ms == 1000:
            raise ValueError("empty frame")
        return np.full((24, 32, 3), 127, dtype=np.uint8)

    monkeypatch.setattr(video_module, "_frame_at", frame_at)

    _, feature = extract_video_features(tmp_path / "video.mp4", max_frames=1)

    assert calls == [1000, 0]
    assert feature.timestamps_ms == [0]
