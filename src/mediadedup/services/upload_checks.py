"""One temporary file at a time, with a private, short-lived feature index."""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import struct
import subprocess
import threading
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO, Iterator

import cv2
from PIL import Image

from mediadedup.config import AppConfig, MatchingConfig
from mediadedup.db import Database
from mediadedup.features.image import ImageFeatures, extract_image_features
from mediadedup.features.signatures import quick_signature
from mediadedup.features.video import FFmpegUnavailableError, VideoFeatures, extract_video_features
from mediadedup.matching.image_matcher import ImageMatcher
from mediadedup.matching.probe import PROBE_ID
from mediadedup.matching.video_matcher import VideoMatcher
from mediadedup.models import MatchResult
from mediadedup.services.inventory import ANIMATED_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

IMAGE_TYPES = IMAGE_EXTENSIONS | ANIMATED_EXTENSIONS
MAX_IMAGE_BYTES = 128 * 1024**2
MAX_VIDEO_BYTES = 8 * 1024**3
MAX_FILES = 10_000
MAX_SESSIONS = 8
IDLE_SECONDS = 15 * 60
_TEMP_FILE = re.compile(r"mediadedup-[0-9a-f]{32}\.upload")
logger = logging.getLogger(__name__)


class UploadError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


@dataclass
class UploadBatch:
    project_id: int | None
    compare_within: bool
    count: int
    config: MatchingConfig
    position: int = 0
    busy: bool = False
    last_used: float = field(default_factory=time.monotonic)
    cancelled: threading.Event = field(default_factory=threading.Event)
    index: sqlite3.Connection | None = None

    def checkpoint(self) -> None:
        if self.cancelled.is_set():
            raise UploadError(409, "本次上传已取消")

    def close(self) -> None:
        self.cancelled.set()
        if self.index is not None:
            self.index.close()
            self.index = None

    def _features(self, path: Path, extension: str) -> tuple[ImageFeatures | VideoFeatures, int]:
        cfg = self.config
        try:
            if extension in IMAGE_TYPES:
                # Check the actual media before passing it to the normal image pipeline.
                with Image.open(path) as image:
                    if image.format not in {"JPEG", "PNG", "BMP", "GIF", "WEBP", "TIFF", "HEIF", "HEIC", "AVIF"}:
                        raise ValueError("Unsupported image")
                    if image.width * image.height > 80_000_000:
                        raise UploadError(413, "图片像素过多，请选择小于 8000 万像素的图片")
                return extract_image_features(path), 0
            metadata, video = extract_video_features(path, cfg.video_max_frames, cfg.scene_threshold,
                                                      cfg.scene_max_candidates, cfg.scene_change_enabled,
                                                      self.checkpoint)
            return video, int(metadata["duration_ms"])
        except FFmpegUnavailableError as exc:
            raise UploadError(422, "服务器未安装 FFmpeg，无法检查视频") from exc
        except (OSError, ValueError, EOFError, ArithmeticError, SyntaxError, struct.error, cv2.error,
                Image.DecompressionBombError, subprocess.SubprocessError) as exc:
            raise UploadError(422, "无法解码该媒体，文件可能损坏或格式不受支持") from exc

    def _memory_index(self) -> sqlite3.Connection:
        if self.index is None:
            # One request at a time per batch. Worker threads may change between files.
            self.index = sqlite3.connect(":memory:", check_same_thread=False)
            self.index.row_factory = sqlite3.Row
            self.index.execute("PRAGMA temp_store=MEMORY")
            Database.migrate_connection(self.index)
        return self.index

    def compare(self, db: Database, path: Path, extension: str, digest: bytes) -> dict[str, Any]:
        self.checkpoint()
        quick = quick_signature(path)
        feature, duration = self._features(path, extension)
        self.checkpoint()
        images, videos = ImageMatcher(self.config), VideoMatcher(self.config)
        matches: list[dict[str, Any]] = []
        result: dict[str, Any] = {"file_index": self.position, "matches": matches}

        def find(con: sqlite3.Connection, project_id: int | None) -> None:
            # Earlier uploads have already been unlinked. Only a project has
            # source images available for optional local feature verification.
            current = path if project_id is not None else None
            if isinstance(feature, ImageFeatures):
                found = images.find_matches(con, PROBE_ID, feature, quick, digest, current, project_id)
                limit = self.config.image_candidate_limit
            else:
                found = videos.find_matches(con, PROBE_ID, feature, duration, quick, digest, project_id, current)
                limit = self.config.video_candidate_limit
            if len(found) >= limit:
                result["candidate_limit_reached"] = True
            for match in found:
                if match.level != "exact" and match.score < self.config.display_similarity_threshold:
                    continue
                record = _match_summary(match)
                if project_id is None:
                    record["file_index"] = match.right_id - 1
                else:
                    record["media_id"] = match.right_id
                    record["project_id"] = project_id
                    record["path"] = str(db.available_project_path(con, project_id, match.right_id))
                matches.append(record)

        if self.project_id is not None:
            with closing(db.connect()) as library:
                library.execute("PRAGMA query_only=ON")
                library.execute("BEGIN")
                if not library.execute("SELECT 1 FROM scan_project WHERE id=?", (self.project_id,)).fetchone():
                    raise UploadError(409, "目标项目已被移除，请重新选择")
                find(library, self.project_id)
        self.checkpoint()
        if self.compare_within and self.count > 1:
            index = self._memory_index()
            find(index, None)
            # IDs map back to the browser's File list. Neither names nor
            # physical paths are needed to recall previous candidates.
            media_id = self.position + 1
            with index:
                index.execute("""INSERT INTO media_item
                    (id,path,normalized_path,media_type,extension,duration_ms,quick_signature,full_hash)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (media_id, str(media_id), str(media_id), "video" if isinstance(feature, VideoFeatures) else "image",
                     extension, duration, quick, digest))
                if isinstance(feature, ImageFeatures):
                    images.save_feature(index, media_id, feature)
                else:
                    videos.save_feature(index, media_id, feature)
        self.checkpoint()
        matches.sort(key=lambda item: (item["level"] == "exact", item["similarity"]), reverse=True)
        return result


def _match_summary(match: MatchResult) -> dict[str, Any]:
    return {"level": match.level, "similarity": match.score, "duplicate_type": match.duplicate_type,
            "evidence": match.evidence, "left_range_ms": match.left_range_ms, "right_range_ms": match.right_range_ms,
            "time_scale_ratio": match.time_scale_ratio}


class UploadChecks:
    def __init__(self, db: Database, config: AppConfig, temp: Path):
        self.db = db
        self.config = config
        self.temp = temp
        self._lock = threading.Lock()
        self._batches: dict[str, UploadBatch] = {}
        self._pending_cleanup: set[Path] = set()

    def start(self, project_id: int | None, compare_within: bool, count: int) -> str:
        if project_id is None and (not compare_within or count < 2):
            raise UploadError(400, "请选择已扫描的项目，或至少选择两个媒体文件进行内部查重")
        if project_id is not None:
            with closing(self.db.connect()) as con:
                if not con.execute("SELECT 1 FROM scan_project WHERE id=?", (project_id,)).fetchone():
                    raise UploadError(404, "目标项目不存在")
                if not con.execute("""SELECT 1 FROM scan_project_media pm JOIN media_item m ON m.id=pm.media_id
                        WHERE pm.project_id=? AND pm.is_available=1 AND m.scan_status='featured' LIMIT 1""",
                        (project_id,)).fetchone():
                    raise UploadError(409, "项目还没有可比对的媒体，请先扫描项目或改为内部查重")
        with self._lock:
            if len(self._batches) >= MAX_SESSIONS:
                raise UploadError(429, "同时进行的上传查重过多，请稍后再试")
            token = uuid.uuid4().hex
            self._batches[token] = UploadBatch(project_id, compare_within, count, replace(self.config.matching))
            return token

    @contextmanager
    def claim(self, token: str, position: int) -> Iterator[UploadBatch]:
        with self._lock:
            batch = self._batches.get(token)
            if batch is None:
                raise UploadError(410, "上传查重已结束或过期，请重新开始")
            if batch.busy or batch.position != position:
                raise UploadError(409, "请按选择顺序逐个上传文件")
            batch.busy = True
        try:
            yield batch
        finally:
            with self._lock:
                batch.busy = False
                batch.position += 1
                batch.last_used = time.monotonic()
                if batch.cancelled.is_set() or batch.position >= batch.count:
                    self._batches.pop(token, None)
                    batch.close()

    def cancel(self, token: str) -> None:
        with self._lock:
            batch = self._batches.get(token)
            if batch:
                batch.cancelled.set()
                if not batch.busy:
                    self._batches.pop(token)
                    batch.close()

    def active_count(self) -> int:
        with self._lock:
            return len(self._batches)

    def _safe_directory(self) -> bool:
        return self.temp.is_dir() and self.temp.resolve() == self.temp

    def _remove_copy(self, path: Path) -> None:
        if path.parent != self.temp or not _TEMP_FILE.fullmatch(path.name) or not self._safe_directory():
            raise UploadError(500, "服务器临时目录异常，已停止清理")
        for attempt in range(3):
            try:
                path.unlink(missing_ok=True)
                return
            except OSError as exc:
                if attempt == 2:
                    with self._lock:
                        self._pending_cleanup.add(path)
                    logger.warning("Upload cleanup will be retried: %s", type(exc).__name__)
                    raise UploadError(500, "临时副本暂时无法清理，服务器将自动重试") from exc
                time.sleep(0.05)

    @contextmanager
    def temporary_file(self) -> Iterator[tuple[Path, BinaryIO]]:
        if not self._safe_directory():
            raise UploadError(500, "服务器临时目录不可用")
        # No user-provided name or path is ever parsed by the filesystem.
        # The .upload suffix is also excluded from ordinary library scans.
        path = self.temp / f"mediadedup-{uuid.uuid4().hex}.upload"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                yield path, stream
        finally:
            self._remove_copy(path)

    def maintain(self, *, startup: bool = False, shutdown: bool = False) -> None:
        with self._lock:
            for token, batch in list(self._batches.items()):
                if not batch.busy and (shutdown or time.monotonic() - batch.last_used > IDLE_SECONDS):
                    self._batches.pop(token).close()
            pending, self._pending_cleanup = self._pending_cleanup, set()
        if startup and self._safe_directory():
            # Single-worker startup: recover only our own crash remnants.
            pending.update(p for p in self.temp.iterdir() if _TEMP_FILE.fullmatch(p.name)
                           and not p.is_symlink() and p.is_file())
        for path in pending:
            try:
                self._remove_copy(path)
            except UploadError:
                logger.warning("Could not remove a server upload copy")
