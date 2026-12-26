from __future__ import annotations

import threading
import traceback
import uuid
import os
import re
import subprocess
import sys
import base64
import json
import sqlite3
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

from mediadedup.application.dto import to_dict
from mediadedup.config import AppConfig
from mediadedup.db import Database
from mediadedup.infrastructure.data_location import BootstrapConfig, DataLayout, DataMigrationService, validate_data_root
from mediadedup.infrastructure.storage_health import StorageHealthService
from mediadedup.services.scanner import ScanService
from mediadedup.services.inventory import classify
from mediadedup.services.recycle_bin import RecycleBinService, deletion_version
from mediadedup.services.quarantine import QuarantineService
from mediadedup.services.thumbnails import ThumbnailCache
from mediadedup.services.upload_checks import UploadChecks
from mediadedup.services.app_data_reset import AppDataResetService
from mediadedup.models import MediaType
from mediadedup.domain.storage import StorageProbe, StorageState


class ProjectApplicationService:
    def __init__(self, database: Database, config: AppConfig, storage: StorageHealthService,
                 recycle_bin: RecycleBinService) -> None:
        self.db = database
        self.config = config
        self.storage = storage
        self.recycle_bin = recycle_bin

    def list(self, *, probe: bool = False) -> list[dict[str, Any]]:
        projects = [to_dict(row) for row in self.db.list_projects()]
        by_id = {int(project["id"]): project for project in projects}
        with closing(self.db.connect()) as con:
            active_jobs = con.execute("""SELECT id,status,phase,processed_count,total_count,
                project_id,target_project_id FROM scan_job
                WHERE status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY id DESC""").fetchall()
        claimed: set[int] = set()
        for job in active_jobs:
            for value in (job["project_id"], job["target_project_id"]):
                if value is None or int(value) in claimed or int(value) not in by_id:
                    continue
                project_id = int(value)
                project = by_id[project_id]
                project["active_job_id"] = int(job["id"])
                project["active_job_status"] = str(job["status"])
                project["scan_state"] = "scanning" if job["status"] == "running" else str(job["status"])
                project["scan_progress_done"] = int(job["processed_count"] or 0)
                project["scan_progress_total"] = int(job["total_count"] or 0)
                if not project.get("current_scan_path"):
                    project["current_scan_path"] = str(job["phase"] or "")
                claimed.add(project_id)
        if probe:
            for project in projects:
                result = self.storage.probe_cached(Path(project["path"]))
                project["storage_state"] = result.state.value
                project["storage_error"] = result.error
        return projects

    def create(self, name: str, path: str) -> dict[str, Any]:
        try:
            project_id = self.db.create_project(name.strip(), Path(path))
            return to_dict(self.db.get_project(project_id))
        except (OSError, sqlite3.Error) as exc:
            self.db.record_error_event("project", "create_project", exc, path=path)
            raise

    def rename(self, project_id: int, name: str) -> dict[str, Any]:
        self.db.rename_project(project_id, name)
        row = self.db.get_project(project_id)
        if row is None:
            raise KeyError(project_id)
        return to_dict(row)

    def relocate(self, project_id: int, path: str) -> dict[str, Any]:
        try:
            self.db.update_project_path(project_id, Path(path))
            return to_dict(self.db.get_project(project_id))
        except (OSError, sqlite3.Error) as exc:
            self.db.record_error_event("project", "relocate_project", exc,
                                       project_id=project_id, path=path)
            raise

    def delete(self, project_id: int) -> None:
        self.db.delete_project(project_id)

    def exclusions(self, project_id: int) -> list[dict[str, Any]]:
        project = self.db.get_project(project_id)
        root = Path(project["path"]) if project else Path()
        rows = []
        for row in self.db.list_project_exclusions(project_id):
            item = to_dict(row)
            item["absolute_path"] = str(root / row["relative_path"])
            rows.append(item)
        return rows

    def add_exclusions(self, project_id: int, paths: list[str], path_type: str) -> int:
        scanner = ScanService(self.db, self.config, self.storage)
        return scanner.add_project_exclusions(project_id, [Path(path) for path in paths], path_type)

    def remove_exclusions(self, project_id: int, ids: list[int]) -> int:
        return self.db.remove_project_exclusions(project_id, ids)

    def recycle_paths(self, project_id: int, paths: list[str], expected_versions: list[str]) -> dict[str, int]:
        result = self.recycle_bin.recycle_project_paths(
            project_id, [Path(path) for path in paths], expected_versions=expected_versions)
        return {"moved_targets": result.moved_targets,
                "deleted_media_records": result.deleted_media_records}


class ResultApplicationService:
    def __init__(self, database: Database, config: AppConfig, recycle_bin: RecycleBinService,
                 quarantine: QuarantineService, thumbnails: ThumbnailCache) -> None:
        self.db = database
        self.config = config
        self.recycle_bin = recycle_bin
        self.quarantine = quarantine
        self.thumbnails = thumbnails

    def _resolve_match_paths(self, item: dict[str, Any], project_id: int | None = None) -> dict[str, Any]:
        for prefix in ("left", "right"):
            media_id = item.get(f"{prefix}_media_id")
            if media_id is not None:
                item[f"{prefix}_path"] = str(self.db.resolve_media_path(int(media_id), project_id))
        types = {str(item.get("left_type") or ""), str(item.get("right_type") or "")}
        item["media_type"] = "video" if "video" in types else "image"
        return item

    def _scope_project_id(self, scope_type: str, scope_id: int) -> int | None:
        if scope_type == "project":
            return scope_id
        with self.db.connect() as con:
            row = con.execute("SELECT project_id FROM project_incremental_batch WHERE id=?",
                              (scope_id,)).fetchone()
        return int(row[0]) if row is not None else None

    def duplicates(self, limit: int = 100, minimum_similarity: float | None = None,
                   media_type: str = "all") -> list[dict[str, Any]]:
        threshold = self.config.matching.display_similarity_threshold if minimum_similarity is None else minimum_similarity
        return [self._resolve_match_paths(to_dict(row))
                for row in self.db.list_matches(min(limit, 1000), threshold, media_type)]

    def errors(self, limit: int = 500, *, category: str | None = None,
               resolved: bool | None = False, project_id: int | None = None,
               job_id: int | None = None) -> list[dict[str, Any]]:
        result = []
        for row in self.db.list_error_events(limit, category=category, resolved=resolved,
                                             project_id=project_id, job_id=job_id):
            item = to_dict(row)
            item["scan_job_id"] = item.get("scan_job_id")
            item["media_id"] = item.get("media_id")
            resolved_path = self.db.resolve_error_event_path(row)
            item["stored_path"] = item.get("path")
            item["path"] = str(resolved_path) if resolved_path is not None else None
            result.append(item)
        return result

    def duplicate_detail(self, match_id: int) -> dict[str, Any]:
        row = self.db.get_match(match_id)
        if row is None:
            raise KeyError(match_id)
        return self._resolve_match_paths(to_dict(row))

    def grouped_duplicates(self, limit: int = 100, minimum_similarity: float | None = None,
                           media_type: str = "all") -> list[dict[str, Any]]:
        rows = self.duplicates(limit, minimum_similarity, media_type)
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            left = os.path.normpath(str(Path(row["left_path"]).parent))
            right = os.path.normpath(str(Path(row["right_path"]).parent))
            key = tuple(sorted((left, right)))  # direction-independent, deliberately case-sensitive
            groups.setdefault(key, []).append(row)
        return [{"key": list(key), "left_folder": key[0], "right_folder": key[1],
                 "count": len(items), "highest_similarity": max(float(item["similarity"]) for item in items),
                 "newest_at": items[0]["updated_at"],
                 "levels": sorted({str(item["similarity_level"]) for item in items}), "items": items}
                for key, items in groups.items()]

    @staticmethod
    def _encode_cursor(values: list[Any]) -> str:
        raw = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_cursor(value: str | None, expected: int) -> list[Any] | None:
        if not value:
            return None
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("无效的重复结果分页游标") from exc
        if not isinstance(decoded, list) or len(decoded) != expected:
            raise ValueError("无效的重复结果分页游标")
        return decoded

    @staticmethod
    def _group_key(left_folder: str, right_folder: str) -> str:
        return ResultApplicationService._encode_cursor([left_folder, right_folder])

    def duplicate_scopes(self, minimum_similarity: float | None = None) -> dict[str, Any]:
        threshold = (self.config.matching.display_similarity_threshold
                     if minimum_similarity is None else minimum_similarity)
        scopes = self.db.list_duplicate_scopes(threshold)
        return {"projects": [to_dict(row) for row in scopes["projects"]],
                "batches": [to_dict(row) for row in scopes["batches"]],
                "minimum_similarity": threshold}

    def duplicate_page(self, scope_type: str, scope_id: int, *, limit: int = 100,
                       minimum_similarity: float | None = None, snapshot: str | None = None,
                       cursor: str | None = None, loaded_before: int = 0,
                       media_type: str = "all") -> dict[str, Any]:
        threshold = (self.config.matching.display_similarity_threshold
                     if minimum_similarity is None else minimum_similarity)
        decoded = self._decode_cursor(cursor, 2)
        page_cursor = (str(decoded[0]), int(decoded[1])) if decoded else None
        rows, total, snapshot = self.db.scoped_match_page(
            scope_type, scope_id, threshold, limit, snapshot, page_cursor, media_type)
        project_id = self._scope_project_id(scope_type, scope_id)
        items = [self._resolve_match_paths(to_dict(row), project_id) for row in rows]
        cumulative = max(0, loaded_before) + len(items)
        next_cursor = None
        if cumulative < total and items:
            last = items[-1]
            next_cursor = self._encode_cursor([last["updated_at"], int(last["id"])])
        return {"items": items, "total_count": total, "loaded_count": cumulative,
                "next_cursor": next_cursor, "has_more": bool(next_cursor),
                "snapshot": snapshot, "minimum_similarity": threshold}

    def duplicate_folder_groups(self, scope_type: str, scope_id: int, *, limit: int = 100,
                                minimum_similarity: float | None = None,
                                snapshot: str | None = None,
                                cursor: str | None = None,
                                loaded_before: int = 0,
                                media_type: str = "all") -> dict[str, Any]:
        threshold = (self.config.matching.display_similarity_threshold
                     if minimum_similarity is None else minimum_similarity)
        decoded = self._decode_cursor(cursor, 3)
        page_cursor = tuple(str(value) for value in decoded) if decoded else None
        rows, total, snapshot = self.db.scoped_folder_group_page(
            scope_type, scope_id, threshold, limit, snapshot, page_cursor,
            media_type)  # type: ignore[arg-type]
        items = []
        for row in rows:
            item = to_dict(row)
            item["count"] = int(item.pop("item_count"))
            item["key"] = self._group_key(str(item["left_folder"]), str(item["right_folder"]))
            item["levels"] = str(item.get("levels") or "").split(",")
            media_types = {value for value in str(item.pop("media_types", "") or "").split(",") if value}
            item["media_type"] = (next(iter(media_types)) if len(media_types) == 1 else "mixed")
            items.append(item)
        cumulative = max(0, loaded_before) + len(items)
        next_cursor = None
        if cumulative < total and items:
            last = items[-1]
            next_cursor = self._encode_cursor(
                [last["newest_at"], last["left_folder"], last["right_folder"]])
        return {"items": items, "total_count": total, "loaded_count": cumulative,
                "next_cursor": next_cursor, "has_more": bool(next_cursor),
                "snapshot": snapshot, "minimum_similarity": threshold}

    def duplicate_folder_ids(self, scope_type: str, scope_id: int, group_key: str,
                             minimum_similarity: float | None = None,
                             media_type: str = "all") -> list[int]:
        folders = self._decode_cursor(group_key, 2)
        assert folders is not None
        threshold = (self.config.matching.display_similarity_threshold
                     if minimum_similarity is None else minimum_similarity)
        return self.db.scoped_folder_match_ids(scope_type, scope_id, threshold,
                                               str(folders[0]), str(folders[1]), media_type)

    def duplicate_folder_items(self, scope_type: str, scope_id: int, group_key: str, *,
                               limit: int = 100, minimum_similarity: float | None = None,
                               snapshot: str | None = None, cursor: str | None = None,
                               loaded_before: int = 0,
                               media_type: str = "all") -> dict[str, Any]:
        folders = self._decode_cursor(group_key, 2)
        assert folders is not None
        threshold = (self.config.matching.display_similarity_threshold
                     if minimum_similarity is None else minimum_similarity)
        decoded = self._decode_cursor(cursor, 2)
        page_cursor = (str(decoded[0]), int(decoded[1])) if decoded else None
        rows, total, snapshot = self.db.scoped_folder_match_page(
            scope_type, scope_id, threshold, str(folders[0]), str(folders[1]),
            limit, snapshot, page_cursor, media_type)
        project_id = self._scope_project_id(scope_type, scope_id)
        items = [self._resolve_match_paths(to_dict(row), project_id) for row in rows]
        cumulative = max(0, loaded_before) + len(items)
        next_cursor = None
        if cumulative < total and items:
            last = items[-1]
            next_cursor = self._encode_cursor([last["updated_at"], int(last["id"])])
        return {"items": items, "total_count": total, "loaded_count": cumulative,
                "next_cursor": next_cursor, "has_more": bool(next_cursor),
                "snapshot": snapshot, "minimum_similarity": threshold,
                "group_key": group_key}

    def clear_scope(self, scope_type: str, scope_id: int) -> dict[str, int]:
        unlinked, deleted = self.db.clear_duplicate_scope(scope_type, scope_id)
        return {"unlinked": unlinked, "deleted": deleted}

    def ignore(self, match_ids: list[int]) -> int:
        changed = 0
        for match_id in dict.fromkeys(match_ids):
            detail = self.db.get_match(match_id)
            if not detail:
                continue
            ids = sorted((int(detail["left_media_id"]), int(detail["right_media_id"])))
            with self.db.transaction() as con:
                con.execute("""INSERT OR IGNORE INTO ignore_pair(left_media_id,right_media_id,reason)
                    VALUES (?,?,'user_not_duplicate')""", ids)
                changed += con.execute("DELETE FROM duplicate_match WHERE id=?", (match_id,)).rowcount
        return changed

    def delete_matches(self, match_ids: list[int]) -> int:
        return sum(int(self.db.delete_match(match_id)) for match_id in dict.fromkeys(match_ids))

    def recycle_side(self, match_ids: list[int], side: str) -> dict[str, Any]:
        prefix = "left" if side.upper() == "A" else "right"
        entries: dict[int, Path] = {}
        for match_id in dict.fromkeys(match_ids):
            detail = self.db.get_match(match_id)
            if detail:
                media_id = int(detail[f"{prefix}_media_id"])
                entries.setdefault(media_id, self.db.resolve_media_path(media_id))
        result = self.recycle_bin.recycle_many([(path, media_id) for media_id, path in entries.items()])
        return {"successful": [str(path) for path in result.successful],
                "failures": [{"path": str(path), "error": error} for path, error in result.failures]}

    def recycle_preview(self, match_ids: list[int], side: str) -> dict[str, int]:
        record_count, media_ids = self.db.get_match_media_targets(match_ids, side)
        return {"record_count": record_count, "file_count": len(media_ids)}

    def quarantine_side(self, match_id: int, side: str) -> int:
        detail = self.db.get_match(match_id)
        if not detail:
            raise KeyError(match_id)
        prefix = "left" if side.upper() == "A" else "right"
        media_id = int(detail[f"{prefix}_media_id"])
        return self.quarantine.quarantine(self.db.resolve_media_path(media_id), media_id)

    def thumbnail(self, media_id: int, blurred: bool, width: int = 480, height: int = 360) -> Path:
        with self.db.connect() as con:
            row = con.execute("SELECT media_type,duration_ms FROM media_item WHERE id=?", (media_id,)).fetchone()
        if not row:
            raise KeyError(media_id)
        timestamp = int(row["duration_ms"] or 0) // 3 if row["media_type"] == "video" else None
        return self.thumbnails.get(self.db.resolve_media_path(media_id),
                                   (min(width, 1280), min(height, 960)), blurred, timestamp)

    def media_content(self, media_id: int, project_id: int | None = None) -> Path:
        with self.db.connect() as con:
            row = con.execute("SELECT id FROM media_item WHERE id=? AND is_available=1", (media_id,)).fetchone()
            if not row:
                raise KeyError(media_id)
            path = (self.db.available_project_path(con, project_id, media_id)
                    if project_id is not None else self.db.resolve_media_path(media_id))
        if not path.is_file():
            raise FileNotFoundError(path)
        return path

    def reveal_media(self, media_id: int, open_file: bool = False) -> None:
        path = self.media_content(media_id)
        if sys.platform == "win32":
            if open_file:
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["explorer", "/select,", os.path.normpath(str(path))])
        elif open_file:
            subprocess.Popen(["xdg-open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])

    def reveal_error(self, error_id: int) -> None:
        with self.db.connect() as con:
            row = con.execute("SELECT * FROM error_event WHERE id=?", (error_id,)).fetchone()
        if not row:
            raise KeyError(error_id)
        path = self.db.resolve_error_event_path(row)
        if path is None:
            raise ValueError("该错误记录没有关联路径")
        if sys.platform == "win32":
            if path.exists():
                subprocess.Popen(["explorer", "/select,", os.path.normpath(str(path))])
            else:
                parent = path.parent
                while parent != parent.parent and not parent.exists():
                    parent = parent.parent
                if not parent.exists():
                    raise FileNotFoundError(path)
                subprocess.Popen(["explorer", os.path.normpath(str(parent))])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])


class TaskApplicationService:
    """Owns background scan workers; frontends never instantiate scanners directly."""

    RUNNING_STATES = {"running", "waiting_for_storage", "retrying"}
    RESUMABLE_STATES = {"paused", "waiting_for_storage", "retrying"}
    CONTROLLABLE_STATES = RUNNING_STATES | {"paused", "cancelling"}
    TERMINAL_STATES = {"completed", "cancelled", "failed"}

    def __init__(self, database: Database, config: AppConfig, storage: StorageHealthService) -> None:
        self.db = database
        self.config = config
        self.storage = storage
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._scanner: ScanService | None = None
        self._operation_id: str | None = None
        self._events: deque[dict[str, Any]] = deque(maxlen=1000)
        self._sequence = 0

    def _emit(self, kind: str, **payload: Any) -> None:
        with self._lock:
            self._sequence += 1
            self._events.append({"sequence": self._sequence, "type": kind, **payload})

    def events_after(self, sequence: int) -> list[dict[str, Any]]:
        with self._lock:
            return [event.copy() for event in self._events if event["sequence"] > sequence]

    def active_count(self) -> int:
        with self._lock:
            return int(bool(self._thread and self._thread.is_alive()))

    def _begin(self, runner: Callable[[ScanService, Callable[[int, int, str], None]], int]) -> str:
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("已有扫描任务正在运行")
            operation_id = uuid.uuid4().hex
            scanner = ScanService(self.db, self.config, self.storage)
            self._scanner = scanner
            self._operation_id = operation_id

            def progress(done: int, total: int, message: str) -> None:
                self._emit("progress", operation_id=operation_id, done=done, total=total, message=message)

            def work() -> None:
                self._emit("started", operation_id=operation_id)
                try:
                    result_id = runner(scanner, progress)
                    job_id = int(scanner._current_job_id or result_id or 0)
                    status = None
                    if job_id:
                        with self.db.connect() as con:
                            row = con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()
                        status = str(row["status"]) if row is not None else None
                    event_type = {"paused": "paused", "cancelled": "cancelled",
                                  "failed": "stopped"}.get(status, "completed")
                    self._emit(event_type, operation_id=operation_id, job_id=job_id,
                               status=status, result_id=result_id)
                except BaseException as exc:
                    job_id = int(scanner._current_job_id or 0) or None
                    project_id = None
                    already_recorded = False
                    if job_id is not None:
                        with self.db.connect() as con:
                            job = con.execute("""SELECT project_id,target_project_id FROM scan_job
                                WHERE id=?""", (job_id,)).fetchone()
                            already_recorded = con.execute("""SELECT 1 FROM error_event
                                WHERE category='task' AND scan_job_id=? LIMIT 1""",
                                (job_id,)).fetchone() is not None
                        if job is not None:
                            value = job["project_id"] or job["target_project_id"]
                            project_id = int(value) if value is not None else None
                    if not already_recorded:
                        self.db.record_error_event(
                            "task", "background_worker", exc, stage="background",
                            project_id=project_id, job_id=job_id,
                            details="".join(traceback.format_exception(exc)),
                            retryable=job_id is not None)
                    self._emit("stopped", operation_id=operation_id,
                               error=f"{type(exc).__name__}: {exc}")
                finally:
                    # A finished scanner must never remain controllable. The
                    # old reference allowed Pause to turn a completed job back
                    # into a paused job and subsequently block project deletion.
                    with self._lock:
                        if self._scanner is scanner:
                            self._scanner = None
                            self._thread = None
                            self._operation_id = None

            self._thread = threading.Thread(target=work, name="mediadedup-scan", daemon=True)
            self._thread.start()
            return operation_id

    def _ensure_project_has_no_unfinished_job(self, project_id: int) -> None:
        """Reject a second workflow while durable work for the project can resume."""
        self.db.reconcile_task_states()
        with self.db.connect() as con:
            row = con.execute("""SELECT id,status FROM scan_job
                WHERE (project_id=? OR target_project_id=?)
                  AND status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY id DESC LIMIT 1""", (project_id, project_id)).fetchone()
        if row is not None:
            raise RuntimeError(
                f"项目仍有未结束任务 #{row['id']}（{row['status']}），请先恢复或取消该任务"
            )

    def start_project_scan(self, project_id: int) -> str:
        with self._lock:
            self._ensure_project_has_no_unfinished_job(project_id)
            return self._begin(lambda scanner, progress: scanner.scan_project(project_id, progress))

    def _incremental_input_paths(self, paths: list[str]) -> list[Path]:
        if not self.config.storage.incremental_browse_roots:
            raise ValueError("尚未配置增量查重根目录，请先到设置页面配置")
        roots: list[Path] = []
        for value in self.config.storage.incremental_browse_roots:
            try:
                roots.append(Path(value).expanduser().resolve(strict=True))
            except OSError:
                continue
        if not roots:
            raise ValueError("配置的增量查重根目录当前均不可访问")
        resolved: list[Path] = []
        for value in paths:
            try:
                candidate = Path(value).expanduser().resolve(strict=True)
            except OSError as exc:
                raise ValueError(f"增量文件或文件夹不存在：{value}") from exc
            if not any(candidate == root or candidate.is_relative_to(root) for root in roots):
                raise ValueError(f"所选路径不在设置允许的增量查重根目录中：{candidate}")
            resolved.append(candidate)
        return resolved

    def start_project_incremental(self, project_id: int, paths: list[str], *, add: bool = False) -> str:
        with self._lock:
            self._ensure_project_has_no_unfinished_job(project_id)
            if add:
                resolved = [Path(path) for path in paths]
                return self._begin(lambda scanner, progress: scanner.add_paths_to_project(project_id, resolved, progress))
            resolved = self._incremental_input_paths(paths)
            return self._begin(lambda scanner, progress: scanner.project_incremental_scan(project_id, resolved, progress))

    def remove_exclusions_and_scan(self, project_id: int, exclusion_ids: list[int]) -> str:
        with self._lock:
            self._ensure_project_has_no_unfinished_job(project_id)
            # Complete the write-free preflight while holding the task lock. If
            # validation fails, exclusions remain untouched and no task exists.
            ScanService(self.db, self.config, self.storage).validate_remove_exclusions(
                project_id, exclusion_ids)
            return self._begin(lambda scanner, progress: scanner.remove_exclusions_and_scan(
                project_id, exclusion_ids, progress))

    def _job_row(self, job_id: int):
        with self.db.connect() as con:
            row = con.execute("SELECT * FROM scan_job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"任务 #{job_id} 不存在")
        return row

    def _live_job_id(self) -> int | None:
        if not self._thread or not self._thread.is_alive() or not self._scanner:
            return None
        return int(self._scanner._current_job_id or 0) or None

    def resume_job(self, job_id: int) -> str:
        with self._lock:
            row = self._job_row(job_id)
            status = str(row["status"])
            live_job_id = self._live_job_id()
            if live_job_id is not None:
                if live_job_id != job_id:
                    raise RuntimeError(f"任务 #{live_job_id} 正在运行，不能同时恢复任务 #{job_id}")
                if status != "paused":
                    raise RuntimeError(f"任务 #{job_id} 当前状态为 {status}，不能恢复")
                self._scanner.controller.resume()  # type: ignore[union-attr]
                self.db.update_job(job_id, "running")
                self._set_related_project_state(job_id, "scanning")
                operation_id = self._operation_id or uuid.uuid4().hex
                self._emit("resumed", operation_id=operation_id, job_id=job_id)
                return operation_id
            if status not in self.RESUMABLE_STATES:
                raise RuntimeError(f"任务 #{job_id} 当前状态为 {status}，没有可恢复的进度")
            if status != "paused":
                self.db.update_job(job_id, "paused")
                self._set_related_project_state(job_id, "paused")
        # With no live worker, resume from the durable scan_job_item queue.
        return self._begin(lambda scanner, progress: scanner.resume_job(job_id, progress))

    def retry_errors(self, job_id: int) -> str:
        return self._begin(lambda scanner, _progress: scanner.retry_errors(job_id))

    def _set_related_project_state(self, job_id: int, state: str) -> None:
        """Keep the project row in sync with an immediately controlled job."""
        with self.db.connect() as con:
            row = con.execute(
                "SELECT project_id,target_project_id FROM scan_job WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            return
        project_ids = {int(value) for value in (row["project_id"], row["target_project_id"])
                       if value is not None}
        for project_id in project_ids:
            self.db.set_project_scan_state(project_id, state, job_id=job_id)

    def pause_job(self, job_id: int) -> None:
        with self._lock:
            row = self._job_row(job_id)
            status = str(row["status"])
            if status == "paused":
                self._set_related_project_state(job_id, "paused")
                return
            if status not in self.RUNNING_STATES:
                raise RuntimeError(f"任务 #{job_id} 当前状态为 {status}，不能暂停")
            live_job_id = self._live_job_id()
            if live_job_id is not None and live_job_id != job_id:
                raise RuntimeError(f"任务 #{live_job_id} 正在运行，不能暂停任务 #{job_id}")
            if live_job_id == job_id:
                self._scanner.controller.pause()  # type: ignore[union-attr]
            # A running DB row without a worker is treated as durably paused;
            # this can happen after an unclean frontend/backend disconnect.
            self.db.update_job(job_id, "paused")
            self._set_related_project_state(job_id, "paused")
            self._emit("paused", operation_id=self._operation_id, job_id=job_id)

    def pause(self) -> None:
        with self._lock:
            job_id = self._live_job_id()
            if job_id is None:
                raise RuntimeError("当前没有运行中的任务")
        self.pause_job(job_id)

    def resume_current(self) -> None:
        with self._lock:
            job_id = self._live_job_id()
            if job_id is None:
                raise RuntimeError("当前没有可恢复的进程内任务")
        self.resume_job(job_id)

    def cancel_job(self, job_id: int) -> None:
        with self._lock:
            row = self._job_row(job_id)
            status = str(row["status"])
            if status in self.TERMINAL_STATES:
                raise RuntimeError(f"任务 #{job_id} 已经结束（{status}），无需取消")
            if status not in self.CONTROLLABLE_STATES:
                raise RuntimeError(f"任务 #{job_id} 当前状态为 {status}，不能取消")
            live_job_id = self._live_job_id()
            if live_job_id is not None and live_job_id != job_id:
                raise RuntimeError(f"任务 #{live_job_id} 正在运行，不能取消任务 #{job_id}")
            if live_job_id == job_id:
                self._scanner.controller.cancel()  # type: ignore[union-attr]
                self.db.update_job(job_id, "cancelling")
                self._set_related_project_state(job_id, "cancelling")
                self._emit("cancelling", operation_id=self._operation_id, job_id=job_id)
                return
            # After a restart there is no worker to receive a cancel signal.
            # Finalize the durable paused job directly and release the project.
            self.db.reset_processing_scan_items(job_id)
            self.db.update_job(job_id, "cancelled")
            self._set_related_project_state(job_id, "cancelled")
            with self.db.transaction() as con:
                con.execute("""UPDATE project_incremental_batch SET status='cancelled',
                    completed_at=COALESCE(completed_at,CURRENT_TIMESTAMP)
                    WHERE scan_job_id=? AND status='running'""", (job_id,))
            self._emit("cancelled", operation_id=None, job_id=job_id)

    def cancel(self) -> None:
        with self._lock:
            job_id = self._live_job_id()
        if job_id is None:
            current = self.current()
            if current is None:
                raise RuntimeError("当前没有可以取消的任务")
            job_id = int(current["id"])
        self.cancel_job(job_id)

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.connect() as con:
            rows = con.execute("""SELECT j.*,COALESCE(p.name,tp.name) project_name FROM scan_job j
                LEFT JOIN scan_project p ON p.id=j.project_id
                LEFT JOIN scan_project tp ON tp.id=j.target_project_id
                ORDER BY j.id DESC LIMIT ?""",
                (min(limit, 500),)).fetchall()
        return [to_dict(row) for row in rows]

    def current(self) -> dict[str, Any] | None:
        with self.db.connect() as con:
            row = con.execute("""SELECT j.*,COALESCE(p.name,tp.name) project_name FROM scan_job j
                LEFT JOIN scan_project p ON p.id=j.project_id
                LEFT JOIN scan_project tp ON tp.id=j.target_project_id
                WHERE j.status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY j.id DESC LIMIT 1""").fetchone()
        return to_dict(row) if row is not None else None


class ApplicationServices:
    def __init__(self, database: Database, config: AppConfig, bootstrap: BootstrapConfig,
                 layout: DataLayout) -> None:
        self.database = database
        self.config = config
        self.bootstrap = bootstrap
        self.layout = layout
        self.storage = StorageHealthService(config.storage.probe_timeout_seconds)
        self.recycle_bin = RecycleBinService(database)
        self.quarantine = QuarantineService(database, config.quarantine.directory)
        self.thumbnails = ThumbnailCache(config.thumbnail.cache_dir, config.thumbnail.max_size_mb)
        self.projects = ProjectApplicationService(database, config, self.storage, self.recycle_bin)
        self.results = ResultApplicationService(database, config, self.recycle_bin,
                                                self.quarantine, self.thumbnails)
        self.tasks = TaskApplicationService(database, config, self.storage)
        self.uploads = UploadChecks(database, config, layout.temp)
        self.data_migration = DataMigrationService(bootstrap)
        self.data_reset = AppDataResetService(config, layout.root)

    def dashboard(self) -> dict[str, Any]:
        with self.database.connect() as con:
            media = con.execute("""SELECT COUNT(*) total,COALESCE(SUM(file_size),0) bytes,
                SUM(scan_status='pending' OR scan_status='inventoried') pending,
                SUM(scan_status='error') failed FROM media_item m
                WHERE m.is_available=1 AND EXISTS (
                    SELECT 1 FROM scan_project_media pm
                    WHERE pm.media_id=m.id AND pm.is_available=1)""").fetchone()
            matches = con.execute("""SELECT COUNT(*) FROM duplicate_match d
                WHERE EXISTS (SELECT 1 FROM project_duplicate_match p
                              WHERE p.duplicate_match_id=d.id)
                   OR EXISTS (SELECT 1 FROM project_incremental_match i
                              WHERE i.duplicate_match_id=d.id)""").fetchone()[0]
            projects = con.execute("SELECT COUNT(*) FROM scan_project").fetchone()[0]
        return {"media_count": int(media["total"] or 0), "media_bytes": int(media["bytes"] or 0),
                "pending_count": int(media["pending"] or 0), "failed_count": int(media["failed"] or 0),
                "duplicate_count": int(matches), "project_count": int(projects)}

    def validate_data_root(self, path: str) -> dict[str, Any]:
        result = validate_data_root(Path(path))
        return to_dict(result)

    def windows_client_path(self, path_text: str) -> dict[str, Any]:
        def path_variants(value: str | Path) -> list[Path]:
            path = Path(value).expanduser()
            variants: list[Path] = []

            def add(candidate_path: Path) -> None:
                if not any(str(existing).casefold() == str(candidate_path).casefold()
                           for existing in variants):
                    variants.append(candidate_path)

            add(Path(os.path.abspath(os.path.normpath(str(path)))))
            for strict in (True, False):
                try:
                    add(path.resolve(strict=strict))
                except OSError:
                    pass

            # Path.resolve() does not consistently expand a mapped Windows drive.
            # This also recognizes the UNC form stored by an older scan.
            if os.name == "nt":
                drive = PureWindowsPath(str(path)).drive
                if re.fullmatch(r"[A-Za-z]:", drive):
                    try:
                        import winreg
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                            rf"Network\{drive[0]}") as key:
                            remote = str(winreg.QueryValueEx(key, "RemotePath")[0])
                        relative = PureWindowsPath(str(path)).relative_to(
                            PureWindowsPath(drive + "\\"))
                        add(Path(PureWindowsPath(remote, *relative.parts)))
                    except (OSError, ValueError):
                        pass
            return variants

        candidate_variants = path_variants(path_text)
        selected: tuple[int, Path, Path, str] | None = None
        for configured_root, windows_root in self.config.storage.windows_path_mappings.items():
            for server_root in path_variants(configured_root):
                for candidate in candidate_variants:
                    try:
                        relative = candidate.relative_to(server_root)
                    except (OSError, ValueError):
                        continue
                    score = len(server_root.parts)
                    if selected is None or score > selected[0]:
                        selected = (score, server_root, relative, windows_root)
        if selected is None:
            original = PureWindowsPath(path_text)
            if original.is_absolute():
                return {"available": True, "path": str(original), "server_path": path_text,
                        "mapping_root": None, "used_original_path": True}
            return {"available": False, "path": None, "server_path": str(candidate_variants[0]),
                    "mapping_root": None}
        _, server_root, relative, windows_root = selected
        client_path = PureWindowsPath(windows_root, *relative.parts)
        return {"available": True, "path": str(client_path), "server_path": str(candidate_variants[0]),
                "mapping_root": str(server_root)}

    def storage_roots(self, scope: str = "media") -> list[dict[str, Any]]:
        if scope not in {"media", "incremental"}:
            raise ValueError("不支持的存储目录类型")
        configured_roots = (self.config.storage.media_browse_roots if scope == "media"
                            else self.config.storage.incremental_browse_roots)
        paths = [Path(configured).expanduser() for configured in configured_roots]
        probes: dict[int, StorageProbe] = {}
        if paths:
            # Each probe already has its own process timeout. Running them in
            # parallel prevents one dead NAS mount from delaying healthy roots.
            with ThreadPoolExecutor(max_workers=min(8, len(paths))) as pool:
                futures = {pool.submit(self.storage.probe_cached, path): index
                           for index, path in enumerate(paths)}
                for future in as_completed(futures):
                    index = futures[future]
                    try:
                        probes[index] = future.result()
                    except BaseException as exc:
                        probes[index] = StorageProbe(
                            paths[index], StorageState.STORAGE_OFFLINE, True, False, False,
                            error=f"{type(exc).__name__}: {exc}")
        return [{
            "name": path.name or str(path),
            "path": str(path),
            "exists": probes[index].exists,
            "readable": probes[index].readable,
            "storage_state": probes[index].state.value,
            "error": probes[index].error,
            "latency_ms": probes[index].latency_ms,
        } for index, path in enumerate(paths)]

    def remove_storage_root(self, scope: str, path_text: str) -> dict[str, Any]:
        if scope not in {"media", "incremental"}:
            raise ValueError("unsupported storage root scope")
        target = str(Path(path_text).expanduser())
        key = lambda value: os.path.normcase(os.path.normpath(str(Path(value).expanduser())))
        target_key = key(target)
        attribute = ("media_browse_roots" if scope == "media"
                     else "incremental_browse_roots")
        current = list(getattr(self.config.storage, attribute))
        retained = [value for value in current if key(value) != target_key]
        removed = len(retained) != len(current)
        if removed:
            old_mappings = dict(self.config.storage.windows_path_mappings)
            setattr(self.config.storage, attribute, retained)
            referenced = {
                key(value)
                for value in (*self.config.storage.media_browse_roots,
                              *self.config.storage.incremental_browse_roots)
            }
            if target_key not in referenced:
                for mapping_root in list(self.config.storage.windows_path_mappings):
                    if key(mapping_root) == target_key:
                        self.config.storage.windows_path_mappings.pop(mapping_root, None)
            try:
                self.config.save(self.layout.config)
            except OSError as exc:
                setattr(self.config.storage, attribute, current)
                self.config.storage.windows_path_mappings = old_mappings
                self.database.record_error_event(
                    "storage", "remove_storage_root", exc, path=target)
                raise
        return {"removed": removed, "scope": scope, "path": target}

    def media_roots(self) -> list[dict[str, Any]]:
        return self.storage_roots("media")

    def incremental_roots(self) -> list[dict[str, Any]]:
        return self.storage_roots("incremental")

    def browse_storage_directory(self, path_text: str, scope: str = "media",
                                 sort_by: str = "name", order: str = "asc") -> dict[str, Any]:
        if scope not in {"media", "incremental"}:
            raise ValueError("不支持的存储目录类型")
        configured_values = (self.config.storage.media_browse_roots if scope == "media"
                             else self.config.storage.incremental_browse_roots)
        configured = [Path(value).expanduser() for value in configured_values]
        label = "媒体根目录" if scope == "media" else "增量查重根目录"
        return self._browse_directory(path_text, configured, label, sort_by, order)

    def browse_project_directory(self, project_id: int, path_text: str,
                                 sort_by: str = "name", order: str = "asc") -> dict[str, Any]:
        project = self.database.get_project(project_id)
        if project is None:
            raise KeyError(project_id)
        return self._browse_directory(path_text, [Path(project["path"]).expanduser()],
                                      "项目目录", sort_by, order, include_versions=True)

    @staticmethod
    def _browse_directory(path_text: str, configured: list[Path], label: str,
                          sort_by: str = "name", order: str = "asc", *,
                          include_versions: bool = False) -> dict[str, Any]:
        if sort_by not in {"name", "created", "modified"}:
            raise ValueError("unsupported directory sort field")
        if order not in {"asc", "desc"}:
            raise ValueError("unsupported directory sort order")
        if not configured:
            raise RuntimeError(f"尚未配置可浏览的{label}，请先到设置页面配置")
        candidate = Path(path_text).expanduser()
        if not candidate.is_absolute():
            raise ValueError("目录必须是后端可见的绝对路径")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError(f"目录不存在或当前不可访问：{candidate}") from exc
        if not resolved.is_dir():
            raise ValueError("所选路径不是文件夹")
        allowed: Path | None = None
        display_root: Path | None = None
        for root in configured:
            try:
                resolved_root = root.resolve(strict=True)
            except OSError:
                continue
            if resolved == resolved_root or resolved.is_relative_to(resolved_root):
                if allowed is None or len(resolved_root.parts) > len(allowed.parts):
                    allowed = resolved_root
                    display_root = Path(os.path.abspath(os.path.normpath(str(root))))
        if allowed is None:
            raise ValueError(f"所选目录不在设置允许的{label}中")
        assert display_root is not None
        display_path = display_root.joinpath(*resolved.relative_to(allowed).parts)
        try:
            version = deletion_version(resolved.stat()) if include_versions else None
            entries = list(resolved.iterdir())
            children = [(entry, entry.stat()) for entry in entries if entry.is_dir()]
            media_files = [(entry, entry.stat()) for entry in entries
                           if entry.is_file() and classify(entry) is not MediaType.UNSUPPORTED]

            def created_time_ns(stat: os.stat_result) -> int:
                birth_ns = getattr(stat, "st_birthtime_ns", None)
                if birth_ns is not None:
                    return int(birth_ns)
                birth = getattr(stat, "st_birthtime", None)
                return int(birth * 1_000_000_000) if birth is not None else int(stat.st_ctime_ns)

            def sort_entries(rows: list[tuple[Path, os.stat_result]]) -> None:
                # Stable secondary name ordering keeps equal timestamps predictable.
                rows.sort(key=lambda row: row[0].name.casefold())
                if sort_by == "name":
                    if order == "desc":
                        rows.reverse()
                else:
                    key = (created_time_ns if sort_by == "created"
                           else lambda stat: int(stat.st_mtime_ns))
                    rows.sort(key=lambda row: key(row[1]), reverse=order == "desc")

            sort_entries(children)
            sort_entries(media_files)
            limited = children[:500]
            limited_files = media_files[:500]
            def timestamp(ns: int) -> str:
                return datetime.fromtimestamp(ns / 1_000_000_000, timezone.utc).isoformat()

            def common_row(entry: Path, stat: os.stat_result) -> dict[str, Any]:
                return {"name": entry.name, "path": str(display_path / entry.name),
                        **({"deletion_version": deletion_version(stat)} if include_versions else {}),
                        "created_at": timestamp(created_time_ns(stat)),
                        "modified_at": timestamp(int(stat.st_mtime_ns))}

            file_rows = [{**common_row(entry, stat),
                          "media_type": classify(entry).value,
                          "size": stat.st_size} for entry, stat in limited_files]
        except OSError as exc:
            raise RuntimeError(f"目录不可读或 NAS 暂时离线：{resolved}") from exc
        return {
            "path": str(display_path),
            **({"deletion_version": version} if include_versions else {}),
            "root": str(display_root),
            "parent": str(display_path.parent) if resolved != allowed else None,
            "directories": [common_row(entry, stat) for entry, stat in limited],
            "files": file_rows,
            "truncated": len(children) > len(limited) or len(media_files) > len(limited_files),
        }

    def browse_media_directory(self, path_text: str) -> dict[str, Any]:
        return self.browse_storage_directory(path_text, "media")

    def incremental_batches(self, project_id: int | None = None) -> list[dict[str, Any]]:
        # Add/unexclude batches remain durable task journals for resume and
        # auditing. They belong to the project, not the one-off compare UI.
        return [to_dict(row) for row in self.database.list_incremental_batches(project_id)
                if str(row["mode"]) == "compare"]

    def incremental_matches(self, batch_id: int) -> list[dict[str, Any]]:
        with self.database.connect() as con:
            batch = con.execute("SELECT project_id FROM project_incremental_batch WHERE id=?",
                                (batch_id,)).fetchone()
        project_id = int(batch["project_id"]) if batch is not None else None
        result = []
        for row in self.database.list_incremental_matches(
                batch_id, self.config.matching.display_similarity_threshold):
            item = to_dict(row)
            item["source_path"] = str(self.database.resolve_media_path(
                int(item["source_media_id"])))
            item["project_path"] = str(self.database.resolve_media_path(
                int(item["project_media_id"]), project_id))
            result.append(item)
        return result

    def quarantine_items(self) -> list[dict[str, Any]]:
        return [to_dict(row) for row in self.database.list_quarantine()]

    def audit_log(self, limit: int = 1000) -> list[dict[str, Any]]:
        with self.database.connect() as con:
            rows = con.execute("SELECT * FROM file_audit_log ORDER BY id DESC LIMIT ?",
                               (min(limit, 2000),)).fetchall()
        return [to_dict(row) for row in rows]

    def recycle_incremental_source(self, batch_id: int, match_id: int) -> None:
        rows = self.database.list_incremental_matches(batch_id, 0.0)
        row = next((item for item in rows if int(item["id"]) == match_id), None)
        if row is None:
            raise KeyError(match_id)
        self.recycle_bin.recycle(Path(row["source_path"]), int(row["source_media_id"]))
