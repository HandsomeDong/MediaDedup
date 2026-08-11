from __future__ import annotations

import logging
import json
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Iterable

from mediadedup.config import AppConfig
from mediadedup.db import Database
from mediadedup.domain.storage import StorageState, StorageUnavailable
from mediadedup.features.image import ImageFeatures, extract_image_features
from mediadedup.features.quality import image_quality, video_quality
from mediadedup.features.signatures import full_hash, quick_signature
from mediadedup.features.video import VideoFeatures, extract_video_features
from mediadedup.matching import ImageMatcher, VideoMatcher
from mediadedup.models import InventoryItem, MediaType, ScanControl
from mediadedup.platform import get_file_identity, normalize_path
from mediadedup.services.inventory import classify, enumerate_files, inspect_file
from mediadedup.infrastructure.storage_health import StorageHealthService

log = logging.getLogger("mediadedup.scanner")


class ScanCancelled(Exception):
    pass


class ScanSuspended(Exception):
    """Stop current workers while preserving a resumable database job."""


class ScanController:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._state = ScanControl.RUNNING

    @property
    def state(self) -> ScanControl:
        with self._condition:
            return self._state

    def pause(self) -> None:
        with self._condition:
            self._state = ScanControl.PAUSED

    def resume(self) -> None:
        with self._condition:
            self._state = ScanControl.RUNNING
            self._condition.notify_all()

    def cancel(self) -> None:
        with self._condition:
            self._state = ScanControl.CANCELLED
            self._condition.notify_all()

    def suspend(self) -> None:
        with self._condition:
            self._state = ScanControl.SUSPENDED
            self._condition.notify_all()

    def checkpoint(self) -> None:
        with self._condition:
            while self._state is ScanControl.PAUSED:
                self._condition.wait(timeout=0.5)
            if self._state is ScanControl.CANCELLED:
                raise ScanCancelled()
            if self._state is ScanControl.SUSPENDED:
                raise ScanSuspended()


class ScanService:
    def __init__(self, database: Database, config: AppConfig,
                 storage_health: StorageHealthService | None = None) -> None:
        self.db = database
        self.config = config
        self.image_matcher = ImageMatcher(config.matching)
        self.video_matcher = VideoMatcher(config.matching)
        self.controller = ScanController()
        self._current_job_id = 0
        self.storage_health = storage_health or StorageHealthService(config.storage.probe_timeout_seconds)
        self._active_storage_root: Path | None = None
        self._active_storage_roots: list[Path] = []
        self._inventory_done = 0
        self._inventory_total = 0
        self._inventory_path: Path | None = None

    def _wait_for_storage(self, root: Path, job_id: int, project_id: int | None = None) -> None:
        started = time.monotonic()
        attempt = 0
        while True:
            self.controller.checkpoint()
            probe = self.storage_health.probe(root)
            if probe.state is StorageState.AVAILABLE:
                if attempt:
                    self.db.update_job_storage_state(job_id, "running", probe.state.value, retry_count=attempt)
                    if project_id is not None:
                        self.db.set_project_scan_state(project_id, "scanning", job_id=job_id,
                                                       current_path="存储已恢复，继续扫描")
                return
            if not probe.state.retryable:
                raise StorageUnavailable(probe)
            elapsed = time.monotonic() - started
            if elapsed >= self.config.storage.max_wait_seconds:
                self.db.update_job_storage_state(job_id, "paused", probe.state.value, probe.error, attempt)
                if project_id is not None:
                    self.db.set_project_scan_state(project_id, "paused", job_id=job_id,
                                                   current_path="等待存储超时，任务已暂停", error=probe.error)
                self.controller.suspend()
                raise ScanSuspended()
            delay = min(self.config.storage.initial_retry_seconds * (2 ** attempt),
                        self.config.storage.max_retry_seconds,
                        max(0.1, self.config.storage.max_wait_seconds - elapsed))
            status = "waiting_for_storage" if attempt == 0 else "retrying"
            self.db.update_job_storage_state(job_id, status, probe.state.value, probe.error, attempt, delay)
            if project_id is not None:
                self.db.set_project_scan_state(project_id, status, job_id=job_id,
                                               current_path=f"存储不可用，{delay:.0f} 秒后重试", error=probe.error)
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                self.controller.checkpoint()
                time.sleep(min(0.25, deadline - time.monotonic()))
            attempt += 1

    def _extract_with_storage_retry(self, media_id: int, item: InventoryItem, changed: bool,
                                    job_id: int, project_id: int | None):
        while True:
            try:
                return self._extract(media_id, item, changed)
            except (OSError, RuntimeError):
                root = (self._root_for(item.path, self._active_storage_roots)
                        if self._active_storage_roots else self._active_storage_root)
                if root is None or self.storage_health.probe(root).state is StorageState.AVAILABLE:
                    raise  # The root is healthy: this is an individual missing/corrupt file.
                self._wait_for_storage(root, job_id, project_id)

    def _root_for(self, path: Path, roots: list[Path]) -> Path:
        matches = []
        for root in roots:
            try:
                if Path(normalize_path(path)).is_relative_to(Path(normalize_path(root))):
                    matches.append(root)
            except ValueError:
                continue
        return max(matches, key=lambda value: len(str(value)), default=path.parent)

    def inventory(self, roots: Iterable[Path], mode: str = "full",
                  progress: Callable[[int, int, str], None] | None = None,
                  project_id: int | None = None, target_project_id: int | None = None,
                  add_project_id: int | None = None,
                  excluded_paths: Iterable[Path] = (),
                  existing_job_id: int | None = None) -> tuple[int, list[tuple[int, InventoryItem, bool]]]:
        inputs = [Path(root) for root in roots]
        if mode == "project_full":
            # A configured NAS root may not currently exist. Preserve the configured root itself so
            # storage health can wait for it instead of accidentally scanning its available parent.
            roots = list({normalize_path(path): path for path in inputs}.values())
        else:
            roots = list({normalize_path(path if path.is_dir() else path.parent):
                          path if path.is_dir() else path.parent for path in inputs}.values())
        self._active_storage_roots = roots
        job_id = existing_job_id or self.db.create_job(mode, inputs, project_id, target_project_id)
        self._current_job_id = job_id
        if existing_job_id is not None:
            self.db.update_job(job_id, "running", processed=0, failed=0, total=0)
            self.db.set_job_phase(job_id, "inventory")
        initial_state = "paused" if self.controller.state is ScanControl.PAUSED else "scanning"
        if initial_state == "paused":
            self.db.update_job(job_id, "paused")
        if project_id is not None:
            self.db.set_project_scan_state(project_id, initial_state, job_id=job_id, done=0, total=0,
                                           current_path="正在枚举文件")
        root_ids: dict[str, int] = {}
        for root in roots:
            self._active_storage_root = root
            self._wait_for_storage(root, job_id, project_id)
            volume, _ = get_file_identity(root)
            root_id = self.db.upsert_root(root, normalize_path(root), volume, True)
            root_ids[normalize_path(root)] = root_id
            self.db.update_root_health(root_id, StorageState.AVAILABLE.value)
        exclusions = [self.config.thumbnail.cache_dir, self.config.quarantine.directory, *excluded_paths]
        def enumeration_error(exc: OSError) -> None:
            failed_path = Path(exc.filename) if exc.filename else None
            if failed_path is not None and any(
                    normalize_path(failed_path) == normalize_path(root) for root in roots):
                raise exc
            self.db.record_error_event(
                "scan", "enumerate_directory", exc, stage="inventory",
                project_id=project_id or add_project_id, job_id=job_id,
                path=failed_path, retryable=True)

        while True:
            try:
                files = [path for path in enumerate_files(
                    inputs, exclusions, self.config.scan.follow_symlinks, enumeration_error)
                    if classify(path) is not MediaType.UNSUPPORTED]
                break
            except OSError:
                for root in roots:
                    self._wait_for_storage(root, job_id, project_id)
        self.db.update_job(job_id, "running", total=len(files))
        self._inventory_done = 0
        self._inventory_total = len(files)
        self._inventory_path = None
        inventory_state = "paused" if self.controller.state is ScanControl.PAUSED else "scanning"
        if inventory_state == "paused":
            self.db.update_job(job_id, "paused", total=len(files))
        if project_id is not None:
            self.db.set_project_scan_state(project_id, inventory_state, job_id=job_id, done=0, total=len(files),
                                           current_path="盘点文件")
        items: list[tuple[int, InventoryItem, bool]] = []
        for index, path in enumerate(files, start=1):
            self.controller.checkpoint()
            self._inventory_path = path
            media_id: int | None = None
            try:
                item = inspect_file(path)
                root = self._root_for(path, roots)
                link_project_id = project_id if project_id is not None else add_project_id
                existing_media_id = (self.db.project_media_id_for_path(link_project_id, path)
                                     if link_project_id is not None else None)
                media_id, changed = self.db.upsert_media(
                    root_ids[normalize_path(root)], item, existing_media_id)
                if link_project_id is not None:
                    was_project_member = self.db.project_has_media(link_project_id, media_id)
                    self.db.link_project_media(link_project_id, media_id, job_id, path)
                    if add_project_id is not None and not was_project_member and item.readable \
                            and item.media_type is not MediaType.UNSUPPORTED:
                        # A globally known file can already have a valid feature while not yet
                        # belonging to this project. It still needs one project-scoped matching
                        # pass so the result receives the correct project association.
                        changed = True
                if target_project_id is not None and add_project_id is None and item.readable and item.media_type is not MediaType.UNSUPPORTED:
                    changed = True  # A scoped comparison must run even if this external file was seen globally before.
                items.append((media_id, item, changed))
                if not item.readable:
                    self.db.record_error(job_id, media_id, path, "inventory",
                                         ValueError(item.error or "无法读取"), link_project_id)
                    if item.media_type is not MediaType.UNSUPPORTED:
                        self.db.save_media_quality(media_id, is_corrupt=1)
            except (OverflowError, OSError, ValueError) as exc:
                # A malformed file or unusual NAS metadata is a per-file error.
                # Preserve the durable task and continue inventorying siblings.
                self.db.record_error(job_id, media_id, path, "inventory", exc,
                                     project_id or add_project_id)
            self._inventory_done = index
            if progress:
                progress(index, len(files), f"盘点 {path.name}")
            if project_id is not None and (index == 1 or index % self.config.scan.batch_size == 0 or index == len(files)):
                runtime_state = "paused" if self.controller.state is ScanControl.PAUSED else "scanning"
                self.db.set_project_scan_state(project_id, runtime_state, job_id=job_id, done=index,
                                               total=len(files), current_path=path)
        if project_id is not None:
            self.db.finalize_project_inventory(project_id, job_id)
        return job_id, items

    def _extract(self, media_id: int, item: InventoryItem, changed: bool) -> tuple[int, InventoryItem, object | None, bytes | None, bytes | None, bool]:
        self.controller.checkpoint()
        if not changed or not item.readable or item.media_type is MediaType.UNSUPPORTED:
            return media_id, item, None, None, None, True
        before = item.path.stat()
        quick = quick_signature(item.path)
        feature: object | None
        if item.media_type in {MediaType.IMAGE, MediaType.ANIMATED}:
            feature = extract_image_features(item.path)
        elif item.media_type is MediaType.VIDEO:
            metadata, feature = extract_video_features(item.path, self.config.matching.video_max_frames,
                                                       self.config.matching.scene_threshold,
                                                       self.config.matching.scene_max_candidates,
                                                       self.config.matching.scene_change_enabled,
                                                       self.controller.checkpoint)
            for key in ("width", "height", "duration_ms", "fps", "bitrate", "codec"):
                setattr(item, key, metadata[key])
        else:
            feature = None
        after = item.path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise RuntimeError("文件在扫描期间发生变化或被替换")
        # Small files are cheap to confirm; collision groups are confirmed in persistence.
        complete = full_hash(item.path) if item.file_size <= self.config.matching.full_hash_small_mb * 1024 * 1024 else None
        return media_id, item, feature, quick, complete, False

    def _persist_result(self, result: tuple[int, InventoryItem, object | None, bytes | None, bytes | None, bool],
                        target_project_id: int | None = None, *, job_id: int | None = None,
                        project_scope_id: int | None = None,
                        source_kind: str | None = None,
                        batch_id: int | None = None) -> list[tuple[int, int]]:
        media_id, item, feature, quick, complete, skipped = result
        if skipped:
            return []
        if isinstance(feature, ImageFeatures):
            self.db.save_media_quality(media_id, **image_quality(item.path, feature))
        elif isinstance(feature, VideoFeatures):
            metadata = {"width": item.width or 0, "height": item.height or 0, "fps": item.fps or 0,
                        "bitrate": item.bitrate or 0}
            self.db.save_media_quality(media_id, **video_quality(metadata, feature))
        with self.db.transaction() as con:
            if complete is None and quick is not None:
                collision = con.execute("SELECT path FROM media_item WHERE quick_signature=? AND id<>? LIMIT 1", (quick, media_id)).fetchone()
                if collision:
                    complete = full_hash(item.path)
                    other_hash = full_hash(Path(collision["path"]))
                    con.execute("UPDATE media_item SET full_hash=? WHERE path=?", (other_hash, collision["path"]))
            con.execute("""UPDATE media_item SET quick_signature=?,full_hash=COALESCE(?,full_hash),width=?,height=?,duration_ms=?,
                        fps=?,bitrate=?,codec=?,scan_status='featured',feature_version=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                        (quick, complete, item.width, item.height, item.duration_ms, item.fps, item.bitrate, item.codec,
                         int(getattr(feature, "feature_version", 1)), media_id))
            if item.media_type in {MediaType.IMAGE, MediaType.ANIMATED}:
                self.image_matcher.save_feature(con, media_id, feature)  # type: ignore[arg-type]
                matches = self.image_matcher.find_matches(con, media_id, feature, quick, complete, item.path,
                                                          target_project_id)  # type: ignore[arg-type]
            else:
                self.video_matcher.save_feature(con, media_id, feature)  # type: ignore[arg-type]
                matches = self.video_matcher.find_matches(con, media_id, feature, item.duration_ms or 0, quick, complete,
                                                          target_project_id, item.path)  # type: ignore[arg-type]
        saved: list[tuple[int, int]] = []
        for match in matches:
            if match.level != "exact" and match.score < self.config.matching.display_similarity_threshold:
                continue
            other_id = match.right_id if match.left_id == media_id else match.left_id
            match_id = self.db.save_match(
                match, project_id=project_scope_id, source_job_id=job_id,
                source_kind=source_kind, batch_id=batch_id,
                source_media_id=media_id if batch_id is not None else None,
                project_media_id=other_id if batch_id is not None else None)
            if match_id is not None:
                saved.append((match_id, other_id))
        return saved

    def _process_feature_items(self, job_id: int, pending: list[tuple[int, InventoryItem, bool]],
                               progress: Callable[[int, int, str], None] | None,
                               project_id: int | None, target_project_id: int | None,
                               add_project_id: int | None, batch_id: int | None,
                               source_kind: str | None = None) -> tuple[int, int]:
        counts = self.db.scan_job_item_counts(job_id)
        processed = counts["completed"] + counts["error"]
        failed = counts["error"]
        total = processed + len(pending)
        images = [entry for entry in pending if entry[1].media_type in {MediaType.IMAGE, MediaType.ANIMATED}]
        videos = [entry for entry in pending if entry[1].media_type is MediaType.VIDEO]
        for group, workers in ((images, self.config.scan.image_workers), (videos, self.config.scan.video_workers)):
            self.db.set_scan_job_items_state(job_id, (entry[0] for entry in group), "processing")
            with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                futures = {executor.submit(self._extract_with_storage_retry, *entry, job_id, project_id): entry
                           for entry in group}
                for future in as_completed(futures):
                    self.controller.checkpoint()
                    media_id, item, _ = futures[future]
                    self._inventory_path = item.path
                    try:
                        scope_project_id = project_id if project_id is not None else add_project_id
                        # Only an external comparison owns an incremental
                        # result scope. Add/unexclude batches are durable task
                        # journals and their matches belong to the project.
                        result_batch_id = (batch_id if project_id is None and add_project_id is None
                                           else None)
                        matches = self._persist_result(
                            future.result(), target_project_id, job_id=job_id,
                            project_scope_id=scope_project_id,
                            source_kind=source_kind, batch_id=result_batch_id)
                        self.db.set_scan_job_items_state(job_id, [media_id], "completed")
                        if batch_id is not None:
                            status = "added" if add_project_id is not None else ("duplicate" if matches else "unique")
                            batch_matches = (matches if project_id is None and add_project_id is None else [])
                            self.db.add_incremental_item(batch_id, media_id, item.path, status, batch_matches)
                    except Exception as exc:
                        failed += 1
                        self.db.set_scan_job_items_state(job_id, [media_id], "error", str(exc))
                        self.db.record_error(job_id, media_id, item.path, "feature", exc,
                                             project_id or add_project_id)
                        with self.db.transaction() as con:
                            con.execute("UPDATE media_item SET scan_status='error' WHERE id=?", (media_id,))
                        if batch_id is not None:
                            self.db.add_incremental_item(batch_id, media_id, item.path, "error", [])
                    processed += 1
                    if processed % self.config.scan.batch_size == 0:
                        runtime_status = ("paused" if self.controller.state is ScanControl.PAUSED
                                          else "running")
                        self.db.update_job(job_id, runtime_status, processed, failed, total)
                    if progress:
                        progress(processed, total, f"提取特征 {item.path.name}")
                    if project_id is not None and (processed == 1 or processed % self.config.scan.batch_size == 0
                                                   or processed == total):
                        runtime_state = ("paused" if self.controller.state is ScanControl.PAUSED
                                         else "scanning")
                        self.db.set_project_scan_state(project_id, runtime_state, job_id=job_id, done=processed,
                                                       total=total, current_path=item.path)
                    # Close the narrow race where pause is requested after the
                    # state checks above but before their database writes.
                    if self.controller.state is ScanControl.PAUSED:
                        self.db.update_job(job_id, "paused", processed, failed, total)
                        state_project = project_id or add_project_id
                        if state_project is not None:
                            self.db.set_project_scan_state(state_project, "paused", job_id=job_id,
                                                           done=processed, total=total,
                                                           current_path=item.path)
        return processed, failed

    @staticmethod
    def _item_from_media_row(row) -> InventoryItem:
        return InventoryItem(
            Path(row["path"]), row["normalized_path"], row["extension"], MediaType(row["media_type"]),
            int(row["file_size"] or 0), int(row["modified_time_ns"] or 0), int(row["created_time_ns"] or 0),
            row["device_or_volume_id"], row["file_identity"], row["width"], row["height"],
            row["duration_ms"], row["fps"], row["bitrate"], row["codec"], readable=bool(row["is_available"]),
        )

    def scan(self, roots: Iterable[Path], mode: str = "full",
             progress: Callable[[int, int, str], None] | None = None,
             project_id: int | None = None, target_project_id: int | None = None,
             add_project_id: int | None = None, batch_id: int | None = None,
             excluded_paths: Iterable[Path] = (), source_kind: str | None = None,
             existing_job_id: int | None = None) -> int:
        job_id = 0
        self._current_job_id = 0
        processed = failed = 0
        scan_stage = "inventory"
        try:
            job_id, items = self.inventory(roots, mode, progress, project_id, target_project_id,
                                           add_project_id, excluded_paths, existing_job_id)
            if batch_id is not None:
                self.db.set_incremental_batch_job(batch_id, job_id)
            pending = [entry for entry in items if entry[2] and entry[1].readable and entry[1].media_type is not MediaType.UNSUPPORTED]
            self.db.add_scan_job_items(job_id, ((media_id, item.path) for media_id, item, _changed in pending))
            self.db.set_job_phase(job_id, "features")
            self.db.update_job(job_id, "running", 0, 0, len(pending))
            scan_stage = "features"
            self._inventory_total = len(pending)
            if batch_id is not None:
                pending_ids = {entry[0] for entry in pending}
                for media_id, item, _changed in items:
                    if media_id not in pending_ids:
                        status = "added" if add_project_id is not None and item.readable else ("unique" if item.readable else "error")
                        self.db.add_incremental_item(batch_id, media_id, item.path, status, [])
            processed, failed = self._process_feature_items(job_id, pending, progress, project_id,
                                                            target_project_id, add_project_id, batch_id,
                                                            source_kind or ("project_full" if project_id is not None
                                                                            else "project_add" if add_project_id is not None
                                                                            else None))
            self.db.update_job(job_id, "completed", processed, failed)
            self.db.set_job_phase(job_id, "completed")
            if project_id is not None:
                self.db.finalize_project_inventory(project_id, job_id)
                self.db.set_project_scan_state(project_id, "completed", job_id=job_id, done=len(pending),
                                               total=len(pending))
            elif add_project_id is not None:
                self.db.refresh_project_stats(add_project_id, job_id)
                self.db.set_project_scan_state(add_project_id, "completed", job_id=job_id,
                                               done=len(pending), total=len(pending))
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "completed")
            return job_id
        except ScanSuspended:
            job_id = job_id or self._current_job_id
            if job_id:
                self.db.reset_processing_scan_items(job_id)
                counts = self.db.scan_job_item_counts(job_id)
                processed, failed = counts["completed"] + counts["error"], counts["error"]
                self.db.update_job(job_id, "paused", processed, failed,
                                   sum(counts.values()) or None)
            if project_id is not None:
                self.db.set_project_scan_state(project_id, "paused", job_id=job_id or None,
                                               done=processed)
            elif add_project_id is not None:
                self.db.set_project_scan_state(add_project_id, "paused", job_id=job_id or None,
                                               done=processed)
            return job_id
        except ScanCancelled:
            job_id = job_id or self._current_job_id
            if job_id:
                self.db.update_job(job_id, "cancelled", processed, failed)
            if project_id is not None:
                self.db.set_project_scan_state(project_id, "cancelled", job_id=job_id or None,
                                               done=processed)
            elif add_project_id is not None:
                self.db.set_project_scan_state(add_project_id, "cancelled", job_id=job_id or None, done=processed)
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "cancelled")
            return job_id
        except Exception as exc:
            job_id = job_id or self._current_job_id
            state_project_id = project_id or add_project_id
            if job_id and scan_stage == "features":
                counts = self.db.scan_job_item_counts(job_id)
                processed = counts["completed"] + counts["error"]
                failed = counts["error"]
            reported_done = processed if scan_stage == "features" else self._inventory_done
            if job_id:
                self.db.update_job(job_id, "failed", reported_done, failed,
                                   self._inventory_total or None)
            self.db.record_error_event(
                "task", "scan_task", exc, stage=scan_stage,
                project_id=state_project_id, job_id=job_id or None,
                path=self._inventory_path, details="".join(traceback.format_exception(exc)),
                retryable=bool(job_id))
            if project_id is not None:
                self.db.set_project_scan_state(project_id, "error", job_id=job_id or None,
                                               done=reported_done, total=self._inventory_total or None,
                                               current_path=self._inventory_path,
                                               error=f"{type(exc).__name__}: {exc}")
            elif add_project_id is not None:
                self.db.set_project_scan_state(add_project_id, "error", job_id=job_id or None,
                                               done=reported_done, total=self._inventory_total or None,
                                               current_path=self._inventory_path,
                                               error=f"{type(exc).__name__}: {exc}")
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "failed")
            raise

    def incremental_scan(self, paths: Iterable[Path], progress: Callable[[int, int, str], None] | None = None) -> int:
        return self.scan(paths, "incremental", progress)

    def project_incremental_scan(self, project_id: int, paths: Iterable[Path],
                                 progress: Callable[[int, int, str], None] | None = None) -> int:
        project = self._online_project(project_id)
        inputs = [Path(path) for path in paths]
        batch_id = self.db.create_incremental_batch(project_id, "compare", inputs)
        self.scan(inputs, "project_incremental", progress, target_project_id=int(project["id"]), batch_id=batch_id)
        return batch_id

    def add_paths_to_project(self, project_id: int, paths: Iterable[Path],
                             progress: Callable[[int, int, str], None] | None = None) -> int:
        project = self._online_project(project_id)
        inputs = self._validate_add_paths(project, paths)
        batch_id = self.db.create_incremental_batch(project_id, "add", inputs)
        self.db.set_project_scan_state(project_id, "scanning", done=0, total=0, current_path="追加项目文件")
        self.scan(inputs, "project_add", progress, target_project_id=project_id,
                  add_project_id=project_id, batch_id=batch_id,
                  excluded_paths=self.project_exclusion_paths(project_id), source_kind="project_add")
        return batch_id

    def add_project_exclusions(self, project_id: int, paths: Iterable[Path], path_type: str) -> int:
        """Validate and persist project-relative scan exclusions without touching media files."""
        project = self._online_project(project_id)
        project_root = Path(project["path"]).resolve(strict=True)
        selected = [Path(path).resolve(strict=True) for path in paths]
        if not selected:
            raise ValueError("没有选择要排除的文件或文件夹")
        for path in selected:
            if path == project_root or not path.is_relative_to(project_root):
                raise ValueError(f"排除项必须位于当前项目目录内，且不能是项目根目录：{path}")
            if path_type == "file" and not path.is_file():
                raise ValueError(f"所选路径不是文件：{path}")
            if path_type == "folder" and not path.is_dir():
                raise ValueError(f"所选路径不是文件夹：{path}")
        for path in selected:
            self.db.add_project_exclusion(project_id, path.relative_to(project_root), path_type)
        return len(selected)

    def project_exclusion_paths(self, project_id: int) -> list[Path]:
        project = self.db.get_project(project_id)
        if not project:
            raise ValueError("扫描项目不存在")
        root = Path(project["path"])
        return [root / row["relative_path"] for row in self.db.list_project_exclusions(project_id)]

    def validate_remove_exclusions(self, project_id: int,
                                   exclusion_ids: Iterable[int]) -> tuple[list[int], list[Path]]:
        """Return selected rule IDs and paths that become effectively scannable.

        This preflight is deliberately write-free so the API can reject an offline
        project or a stale selection without first dropping the user's exclusions.
        """
        project = self._online_project(project_id)
        root = Path(project["path"]).resolve(strict=True)
        requested = list(dict.fromkeys(int(value) for value in exclusion_ids))
        if not requested:
            raise ValueError("没有选择要取消的排除项")
        rows = list(self.db.list_project_exclusions(project_id))
        selected = [row for row in rows if int(row["id"]) in set(requested)]
        if len(selected) != len(requested):
            raise ValueError("部分排除项不存在或已被取消，请刷新后重试")
        remaining = [row for row in rows if int(row["id"]) not in set(requested)]

        def absolute(row) -> Path:
            candidate = (root / str(row["relative_path"])).resolve(strict=True)
            if candidate == root or not candidate.is_relative_to(root):
                raise ValueError(f"排除项已越过项目目录边界：{candidate}")
            return candidate

        remaining_paths = [(absolute(row), str(row["path_type"])) for row in remaining]
        newly_visible: list[Path] = []
        for row in selected:
            candidate = absolute(row)
            still_excluded = any(
                candidate == other or (kind == "folder" and candidate.is_relative_to(other))
                for other, kind in remaining_paths)
            if not still_excluded:
                newly_visible.append(candidate)
        # A selected parent directory already covers selected descendants.
        effective: list[Path] = []
        for candidate in sorted(newly_visible, key=lambda path: len(path.parts)):
            if not any(candidate == parent or candidate.is_relative_to(parent) for parent in effective):
                effective.append(candidate)
        return requested, effective

    def remove_exclusions_and_scan(self, project_id: int, exclusion_ids: Iterable[int],
                                   progress: Callable[[int, int, str], None] | None = None) -> int:
        ids, inputs = self.validate_remove_exclusions(project_id, exclusion_ids)
        if not inputs:
            removed = self.db.remove_project_exclusions(project_id, ids)
            if removed != len(ids):
                raise RuntimeError("排除项发生并发变化，未启动扫描")
            return 0
        batch_id, job_id = self.db.remove_exclusions_create_scan(project_id, ids, inputs)
        self.db.set_project_scan_state(project_id, "scanning", done=0, total=0,
                                       current_path="扫描取消排除后的内容", job_id=job_id)
        self.scan(inputs, "project_unexclude", progress, target_project_id=project_id,
                  add_project_id=project_id, batch_id=batch_id,
                  excluded_paths=self.project_exclusion_paths(project_id),
                  source_kind="project_unexclude", existing_job_id=job_id)
        return batch_id

    def validate_add_paths(self, project_id: int, paths: Iterable[Path]) -> list[Path]:
        """Public write-free preflight used by the UI before it asks for confirmation."""
        return self._validate_add_paths(self._online_project(project_id), paths)

    def _validate_add_paths(self, project, paths: Iterable[Path]) -> list[Path]:
        """Perform a write-free recursive containment preflight before creating a batch or job."""
        project_root = Path(project["path"]).resolve(strict=True)
        inputs = [Path(path).resolve(strict=True) for path in paths]
        if not inputs:
            raise ValueError("没有选择要加入项目的文件或文件夹")

        def ensure_inside(path: Path) -> None:
            if path != project_root and not path.is_relative_to(project_root):
                raise ValueError(f"所选内容不在当前项目目录中：{path}\n项目目录：{project_root}")

        for path in inputs:
            ensure_inside(path)
        files = list(enumerate_files(inputs, [self.config.thumbnail.cache_dir, self.config.quarantine.directory],
                                     self.config.scan.follow_symlinks))
        for file_path in files:
            ensure_inside(file_path.resolve(strict=True))
        return inputs

    def _online_project(self, project_id: int):
        project = self.db.get_project(project_id)
        if not project:
            raise ValueError("扫描项目不存在")
        if not Path(project["path"]).is_dir():
            self.db.set_project_online(project_id, False)
            raise FileNotFoundError(f"项目路径不存在：{project['path']}")
        return project

    def scan_project(self, project_id: int, progress: Callable[[int, int, str], None] | None = None) -> int:
        project = self.db.get_project(project_id)
        if not project:
            raise ValueError("扫描项目不存在")
        path = Path(project["path"])
        # The storage-aware inventory creates a durable job before deciding that a NAS root is offline.
        # Do not short-circuit here: transient unmounts must enter WAITING_FOR_STORAGE/RETRYING.
        if False and not path.is_dir():
            self.db.set_project_online(project_id, False)
            self.db.set_project_scan_state(project_id, "error", error=f"项目路径不存在：{path}")
            raise FileNotFoundError(f"项目路径不存在：{path}")
        return self.scan([path], "project_full", progress, project_id,
                         excluded_paths=self.project_exclusion_paths(project_id), source_kind="project_full")

    def retry_errors(self, job_id: int) -> int:
        events = self.db.list_error_events(2000, category="scan", resolved=False,
                                           job_id=job_id)
        retryable = [row for row in events if bool(row["retryable"])]
        paths = [path for row in retryable
                 if (path := self.db.resolve_error_event_path(row)) is not None]
        if not paths:
            raise ValueError("该任务没有可重试的扫描错误")
        retry_job_id = self.incremental_scan(paths)
        new_failures = self.db.list_error_events(2000, category="scan", resolved=False,
                                                 job_id=retry_job_id)
        failed_paths = {
            normalize_path(path)
            for row in new_failures
            if (path := self.db.resolve_error_event_path(row)) is not None
        }
        for row in retryable:
            error_id = int(row["id"])
            self.db.increment_error_retry(error_id)
            path = self.db.resolve_error_event_path(row)
            if path is not None and normalize_path(path) not in failed_paths:
                self.db.delete_error_event(error_id)
        return retry_job_id

    def _resume_feature_job(self, row, batch,
                            progress: Callable[[int, int, str], None] | None = None) -> int:
        job_id = int(row["id"])
        project_id = int(row["project_id"]) if row["project_id"] is not None else None
        target_project_id = int(row["target_project_id"]) if row["target_project_id"] is not None else None
        add_project_id = (target_project_id if batch is not None and batch["mode"] == "add" else None)
        batch_id = int(batch["id"]) if batch is not None else None
        self._current_job_id = job_id
        self.controller.resume()
        self.db.reset_processing_scan_items(job_id)
        pending_rows = self.db.list_pending_scan_items(job_id)
        self._active_storage_roots = [Path(value) for value in json.loads(row["roots_json"])]
        self._active_storage_root = self._active_storage_roots[0] if self._active_storage_roots else None
        pending = [(int(item["media_id"]), self._item_from_media_row(item), True) for item in pending_rows]
        counts = self.db.scan_job_item_counts(job_id)
        processed, failed = counts["completed"] + counts["error"], counts["error"]
        total = sum(counts.values())
        self.db.update_job(job_id, "running", processed, failed, total)
        if project_id is not None:
            self.db.set_project_scan_state(project_id, "scanning", job_id=job_id, done=processed, total=total,
                                           current_path="继续未完成的特征任务")
        elif add_project_id is not None:
            self.db.set_project_scan_state(add_project_id, "scanning", job_id=job_id, done=processed, total=total,
                                           current_path="继续追加项目文件")
        try:
            processed, failed = self._process_feature_items(job_id, pending, progress, project_id,
                                                            target_project_id, add_project_id, batch_id,
                                                            ("project_full" if project_id is not None else
                                                             "project_unexclude" if row["mode"] == "project_unexclude" else
                                                             "project_add" if add_project_id is not None else None))
            self.db.update_job(job_id, "completed", processed, failed, total)
            self.db.set_job_phase(job_id, "completed")
            if project_id is not None:
                self.db.finalize_project_inventory(project_id, job_id)
                self.db.set_project_scan_state(project_id, "completed", job_id=job_id, done=total, total=total)
            elif add_project_id is not None:
                self.db.refresh_project_stats(add_project_id, job_id)
                self.db.set_project_scan_state(add_project_id, "completed", job_id=job_id, done=total, total=total)
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "completed")
            return job_id
        except ScanSuspended:
            self.db.reset_processing_scan_items(job_id)
            counts = self.db.scan_job_item_counts(job_id)
            processed, failed = counts["completed"] + counts["error"], counts["error"]
            self.db.update_job(job_id, "paused", processed, failed, sum(counts.values()))
            state_project = project_id or add_project_id
            if state_project is not None:
                self.db.set_project_scan_state(state_project, "paused", job_id=job_id, done=processed,
                                               total=sum(counts.values()))
            return job_id
        except ScanCancelled:
            self.db.update_job(job_id, "cancelled", processed, failed, total)
            state_project = project_id or add_project_id
            if state_project is not None:
                self.db.set_project_scan_state(state_project, "cancelled", job_id=job_id, done=processed, total=total)
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "cancelled")
            return job_id
        except Exception as exc:
            self.db.reset_processing_scan_items(job_id)
            self.db.update_job(job_id, "failed", processed, failed, total)
            state_project = project_id or add_project_id
            if state_project is not None:
                self.db.set_project_scan_state(state_project, "error", job_id=job_id, done=processed, total=total,
                                               error=f"{type(exc).__name__}: {exc}")
            if batch_id is not None:
                self.db.finish_incremental_batch(batch_id, "failed")
            raise

    def resume_job(self, job_id: int, progress: Callable[[int, int, str], None] | None = None) -> int:
        with self.db.connect() as con:
            row = con.execute("SELECT * FROM scan_job WHERE id=?", (job_id,)).fetchone()
            batch = con.execute("SELECT id,mode FROM project_incremental_batch WHERE scan_job_id=?", (job_id,)).fetchone()
        if not row or row["status"] not in {"running", "paused"}:
            raise ValueError("任务不存在或不可恢复")
        roots = [Path(value) for value in json.loads(row["roots_json"])]
        if row["phase"] == "features" and sum(self.db.scan_job_item_counts(job_id).values()) > 0:
            return self._resume_feature_job(row, batch, progress)
        self.controller.resume()
        if batch:
            target = int(row["target_project_id"])
            add_project_id = target if batch["mode"] == "add" else None
            return self.scan(roots, str(row["mode"]), progress, target_project_id=target,
                             add_project_id=add_project_id, batch_id=int(batch["id"]),
                             excluded_paths=self.project_exclusion_paths(target) if add_project_id else (),
                             source_kind=("project_unexclude" if row["mode"] == "project_unexclude"
                                          else "project_add" if add_project_id else None),
                             existing_job_id=job_id)
        project_id = row["project_id"]
        return self.scan(roots, str(row["mode"]), progress, project_id,
                         excluded_paths=self.project_exclusion_paths(int(project_id)) if project_id else (),
                         source_kind="project_full" if project_id else None,
                         existing_job_id=job_id)
