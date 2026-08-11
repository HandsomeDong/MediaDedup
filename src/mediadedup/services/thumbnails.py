from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
from pathlib import Path

from PIL import Image, ImageFilter

from mediadedup.features.image import load_normalized_image


class ThumbnailCache:
    def __init__(self, directory: Path, max_size_mb: int = 512) -> None:
        self.directory = Path(directory)
        self.max_bytes = max_size_mb * 1024 * 1024
        self._lock = threading.Lock()
        self.directory.mkdir(parents=True, exist_ok=True)

    def _key(self, source: Path, size: tuple[int, int], blurred: bool,
             timestamp_ms: int | None = None) -> Path:
        stat = source.stat()
        raw = f"{source.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{size}|{blurred}|{timestamp_ms}".encode("utf-8")
        return self.directory / f"{hashlib.sha256(raw).hexdigest()}.jpg"

    def get(self, source: Path, size: tuple[int, int] = (320, 240), blurred: bool = True,
            timestamp_ms: int | None = None) -> Path:
        """Return an on-demand image or video thumbnail.

        Video frames are temporary inputs only.  The cache stores the final JPEG,
        never decoded source frames, and its key includes the requested time.
        """
        source = Path(source)
        target = self._key(source, size, blurred, timestamp_ms)
        with self._lock:
            if target.exists():
                os.utime(target, None)
                return target
            extracted = None
            try:
                if timestamp_ms is not None:
                    extracted = self._extract_video_frame(source, size, timestamp_ms)
                rgb, _width, _height, _animated = load_normalized_image(
                    extracted or source, max_side=max(size),
                )
                normalized = Image.fromarray(rgb)
                normalized.thumbnail(size, Image.Resampling.LANCZOS)
                if blurred:
                    normalized = normalized.filter(ImageFilter.GaussianBlur(radius=12))
                normalized.save(target, "JPEG", quality=82, optimize=True)
            finally:
                if extracted is not None:
                    extracted.unlink(missing_ok=True)
            self._evict()
        return target

    def _extract_video_frame(self, source: Path, size: tuple[int, int], timestamp_ms: int | None) -> Path:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("FFmpeg 不可用，无法生成视频缩略图")
        temporary = self.directory / f".{threading.get_ident()}-{source.stat().st_mtime_ns}.frame.jpg"
        requested = max(0, int(timestamp_ms or 0))
        candidates: list[int] = []
        for offset in (0, -1000, 1000, -2000, 2000):
            candidate = max(0, requested + offset)
            if candidate not in candidates:
                candidates.append(candidate)
        startupinfo = None
        creationflags = 0
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            creationflags = subprocess.CREATE_NO_WINDOW
        detail = ""
        for candidate in candidates:
            temporary.unlink(missing_ok=True)
            command = [
                ffmpeg, "-y", "-v", "error", "-ss", f"{candidate / 1000:.3f}",
                "-i", str(source), "-frames:v", "1", "-vf",
                f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=decrease",
                "-q:v", "3", str(temporary),
            ]
            completed = subprocess.run(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
                startupinfo=startupinfo, creationflags=creationflags,
            )
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            if completed.returncode == 0 and temporary.exists() and temporary.stat().st_size > 0:
                try:
                    with Image.open(temporary) as frame:
                        frame.verify()
                    return temporary
                except (OSError, ValueError):
                    pass
        temporary.unlink(missing_ok=True)
        raise RuntimeError(f"无法生成视频缩略图：{detail or 'FFmpeg 未输出有效画面'}")

    def _evict(self) -> None:
        files = sorted((path for path in self.directory.glob("*.jpg") if path.is_file()), key=lambda p: p.stat().st_atime_ns)
        total = sum(path.stat().st_size for path in files)
        for path in files:
            if total <= self.max_bytes:
                break
            size = path.stat().st_size
            path.unlink(missing_ok=True)
            total -= size

    def clear(self) -> None:
        with self._lock:
            for path in self.directory.glob("*.jpg"):
                path.unlink(missing_ok=True)
