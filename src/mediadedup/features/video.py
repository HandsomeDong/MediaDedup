from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .hashing import dhash, phash
from .image import decode_jpeg_bytes

FEATURE_VERSION = 2


class FFmpegUnavailableError(RuntimeError):
    pass


def detect_ffmpeg() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise FFmpegUnavailableError("未找到 ffmpeg/ffprobe，请安装并加入 PATH")
    return ffmpeg, ffprobe


def _run(command: list[str], timeout: int = 120) -> subprocess.CompletedProcess[bytes]:
    startupinfo = None
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=timeout, startupinfo=startupinfo)


def _fraction(value: str | None) -> float | None:
    if not value or value == "0/0":
        return None
    numerator, _, denominator = value.partition("/")
    return float(numerator) / float(denominator or 1)


def _input_options(path: Path) -> list[str]:
    # Temporary uploads are always named *.upload. Do not let FFmpeg
    # interpret a disguised playlist or redirect it to a network resource.
    if path.suffix == ".upload":
        return ["-protocol_whitelist", "file", "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpegts"]
    return []


def probe_video(path: Path) -> dict[str, object]:
    _, ffprobe = detect_ffmpeg()
    result = _run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                   *_input_options(path), str(path)])
    data = json.loads(result.stdout.decode("utf-8", errors="replace"))
    video = next((stream for stream in data.get("streams", []) if stream.get("codec_type") == "video"), None)
    if not video:
        raise ValueError("文件不包含视频流")
    audio = any(stream.get("codec_type") == "audio" for stream in data.get("streams", []))
    duration = video.get("duration") or data.get("format", {}).get("duration") or 0
    tags = video.get("tags", {})
    rotation = int(tags.get("rotate", 0) or 0)
    for side in video.get("side_data_list", []):
        rotation = int(side.get("rotation", rotation) or rotation)
    return {
        "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
        "duration_ms": int(float(duration) * 1000), "fps": _fraction(video.get("avg_frame_rate")),
        "bitrate": int(video.get("bit_rate") or data.get("format", {}).get("bit_rate") or 0),
        "codec": str(video.get("codec_name") or "unknown"), "has_audio": audio, "rotation": rotation,
    }


def sample_timestamps(duration_ms: int, max_frames: int = 24) -> list[int]:
    seconds = duration_ms / 1000
    if seconds <= 0:
        return [0]
    if seconds < 30:
        count = min(max_frames, 8, max(2, int(seconds) + 1))
    elif seconds < 300:
        count = min(max_frames, 12)
    elif seconds < 1800:
        count = min(max_frames, 16)
    else:
        count = min(max_frames, 24)
    margin = min(500, duration_ms // 20)
    if count == 1:
        return [duration_ms // 2]
    return [int(margin + index * (duration_ms - 2 * margin) / (count - 1)) for index in range(count)]


def scene_change_timestamps(path: Path, threshold: float = 0.32, max_candidates: int = 64) -> list[int]:
    """Decode a low-resolution stream and return FFmpeg scene-cut timestamps only."""
    ffmpeg, _ = detect_ffmpeg()
    filter_value = f"scale=160:-2,select=gt(scene\\,{threshold:.4f}),showinfo"
    try:
        result = _run([ffmpeg, "-v", "info", *_input_options(path), "-i", str(path), "-an", "-vf", filter_value,
                       "-vsync", "vfr", "-f", "null", "-"], timeout=600)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr
    except subprocess.SubprocessError:
        return []
    else:
        stderr = result.stderr
    values = [int(float(value) * 1000) for value in re.findall(rb"pts_time:([0-9]+(?:\.[0-9]+)?)", stderr)]
    if len(values) <= max_candidates:
        return values
    indexes = np.linspace(0, len(values) - 1, max_candidates, dtype=int)
    return [values[index] for index in indexes]


def merge_sample_timestamps(uniform: list[int], scenes: list[int], max_frames: int,
                            dedupe_window_ms: int = 350) -> list[int]:
    selected = list(uniform)
    for timestamp in scenes:
        if not any(abs(timestamp - existing) <= dedupe_window_ms for existing in selected):
            selected.append(timestamp)
    selected.sort()
    if len(selected) <= max_frames:
        return selected
    # Keep coverage across the entire duration while retaining scene boundaries.
    indexes = np.linspace(0, len(selected) - 1, max_frames, dtype=int)
    return [selected[index] for index in indexes]


def _frame_at(ffmpeg: str, path: Path, timestamp_ms: int) -> np.ndarray:
    result = _run([ffmpeg, "-v", "error", "-ss", f"{timestamp_ms / 1000:.3f}", *_input_options(path), "-i", str(path),
                   "-frames:v", "1", "-vf", "scale=160:160:force_original_aspect_ratio=decrease",
                   "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], timeout=60)
    if not result.stdout:
        raise ValueError(f"FFmpeg 在 {timestamp_ms}ms 没有输出视频帧")
    frame = decode_jpeg_bytes(result.stdout)
    if frame is None:
        raise ValueError(f"无法解码 {timestamp_ms}ms 视频帧")
    return frame


def _nearby_timestamps(timestamp_ms: int, duration_ms: int) -> list[int]:
    """Return the requested timestamp followed by nearby recovery points."""
    upper = max(0, duration_ms - 1)
    values: list[int] = []
    for offset in (0, -1000, 1000, -2000, 2000):
        candidate = min(upper, max(0, timestamp_ms + offset))
        if candidate not in values:
            values.append(candidate)
    return values


def _color(frame: np.ndarray) -> bytes:
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    means = hsv.reshape(-1, 3).mean(axis=0)
    return bytes(int(np.clip(value, 0, 255)) for value in means)


def _black_border_ratio(frame: np.ndarray) -> float:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    band_y, band_x = max(1, height // 8), max(1, width // 8)
    edge = np.zeros_like(gray, dtype=bool)
    edge[:band_y] = True; edge[-band_y:] = True; edge[:, :band_x] = True; edge[:, -band_x:] = True
    return float(((gray < 14) & edge).sum() / max(1, gray.size))


def _crop_black_bars(frame: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    rows = gray.mean(axis=1); columns = gray.mean(axis=0)
    valid_rows = np.flatnonzero(rows > 10); valid_columns = np.flatnonzero(columns > 10)
    if len(valid_rows) < gray.shape[0] * 0.45 or len(valid_columns) < gray.shape[1] * 0.45:
        return frame
    return frame[valid_rows[0]:valid_rows[-1] + 1, valid_columns[0]:valid_columns[-1] + 1]


@dataclass(slots=True)
class VideoFeatures:
    timestamps_ms: list[int]
    phashes: list[int]
    dhashes: list[int]
    colors: bytes
    representative_hashes: list[int]
    has_audio: bool
    rotation: int
    black_border_ratio: float = 0.0
    crop_hashes: list[tuple[int, int]] | None = None
    feature_version: int = FEATURE_VERSION

    def pack_timestamps(self) -> bytes:
        return struct.pack(f"<{len(self.timestamps_ms)}I", *self.timestamps_ms)

    def pack_hashes(self, values: list[int]) -> bytes:
        return b"".join(value.to_bytes(8, "big") for value in values)

    def pack_crop_hashes(self) -> bytes:
        return b"".join(value.to_bytes(8, "big") for pair in (self.crop_hashes or []) for value in pair)

    def representative_variants(self) -> list[int]:
        if not self.crop_hashes or not self.phashes:
            return []
        indexes = sorted({0, len(self.phashes) // 4, len(self.phashes) // 2, len(self.phashes) * 3 // 4, len(self.phashes) - 1})
        return [value for index in indexes for value in self.crop_hashes[index]]


def unpack_u64s(blob: bytes) -> list[int]:
    return [int.from_bytes(blob[offset:offset + 8], "big") for offset in range(0, len(blob), 8)]


def unpack_timestamps(blob: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(blob) // 4}I", blob)) if blob else []


def unpack_crop_hashes(blob: bytes | None) -> list[tuple[int, int]]:
    values = unpack_u64s(blob or b"")
    return [(values[index], values[index + 1]) for index in range(0, len(values) - 1, 2)]


def _crop_hashes(gray: np.ndarray) -> tuple[int, int]:
    height, width = gray.shape
    x_margin = width // 4
    y_margin = height // 4
    vertical_crop = gray[:, x_margin:width - x_margin] if width - 2 * x_margin >= 16 else gray
    horizontal_crop = gray[y_margin:height - y_margin, :] if height - 2 * y_margin >= 16 else gray
    return phash(vertical_crop), phash(horizontal_crop)


def extract_video_features(path: Path, max_frames: int = 24, scene_threshold: float = 0.32,
                           scene_max_candidates: int = 0,
                           scene_change_enabled: bool = False,
                           checkpoint: Callable[[], None] | None = None) -> tuple[dict[str, object], VideoFeatures]:
    ffmpeg, _ = detect_ffmpeg()
    if checkpoint: checkpoint()
    metadata = probe_video(path)
    uniform = sample_timestamps(int(metadata["duration_ms"]), max_frames)
    scenes = scene_change_timestamps(path, scene_threshold, scene_max_candidates) if scene_change_enabled else []
    if checkpoint: checkpoint()
    timestamps = merge_sample_timestamps(uniform, scenes, max_frames)
    phashes: list[int] = []
    dhashes: list[int] = []
    colors = bytearray()
    successful: list[int] = []
    border_ratios: list[float] = []
    crop_hashes: list[tuple[int, int]] = []
    for timestamp in timestamps:
        if checkpoint: checkpoint()
        frame: np.ndarray | None = None
        sampled_timestamp = timestamp
        for candidate in _nearby_timestamps(timestamp, int(metadata["duration_ms"])):
            try:
                frame = _frame_at(ffmpeg, path, candidate)
            except (subprocess.SubprocessError, ValueError):
                continue
            sampled_timestamp = candidate
            break
        if frame is None:
            continue
        border_ratios.append(_black_border_ratio(frame))
        normalized_frame = _crop_black_bars(frame)
        gray = cv2.cvtColor(normalized_frame, cv2.COLOR_BGR2GRAY)
        successful.append(sampled_timestamp)
        phashes.append(phash(gray))
        dhashes.append(dhash(gray))
        crop_hashes.append(_crop_hashes(gray))
        colors.extend(_color(normalized_frame))
    if not phashes:
        raise ValueError("所有采样帧均无法解码")
    indexes = sorted({0, len(phashes) // 4, len(phashes) // 2, len(phashes) * 3 // 4, len(phashes) - 1})
    representatives = [phashes[index] for index in indexes]
    return metadata, VideoFeatures(successful, phashes, dhashes, bytes(colors), representatives,
                                   bool(metadata["has_audio"]), int(metadata["rotation"]),
                                   float(np.mean(border_ratios)) if border_ratios else 0.0, crop_hashes)
