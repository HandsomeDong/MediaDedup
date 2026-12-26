from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import shutil
from contextlib import closing
from pathlib import Path, PureWindowsPath
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from mediadedup.api.schemas import (ConfirmationRequest, DataRootRequest, ExclusionsRequest,
                                    DuplicateScopeRequest, FolderGroupSelectionRequest,
                                    IdsRequest, MatchActionRequest, PathsRequest, ProjectCreate,
                                    PermanentDeleteConfirmation,
                                    ProjectRecycleRequest, ProjectRelocate, ProjectRename, SettingsUpdate,
                                    SingleMatchSideRequest)
from mediadedup.api.upload_checks import register_upload_routes, upload_lifespan
from mediadedup.application import ApplicationServices
from mediadedup.domain.storage import StorageState
from mediadedup.runtime import create_services
from mediadedup.version import SCHEMA_VERSION, SERVER_VERSION, feature_version_text
from mediadedup.windows_release import windows_download_info


def _translate_error(exc: BaseException) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(404, "记录不存在")
    if isinstance(exc, (ValueError, RuntimeError)):
        return HTTPException(409, str(exc))
    return HTTPException(500, f"{type(exc).__name__}: {exc}")


def create_api_app(services: ApplicationServices | None = None, *, data_root: Path | None = None,
                   bootstrap_path: Path | None = None) -> FastAPI:
    services = services or create_services(bootstrap_path=bootstrap_path, data_root=data_root)
    app = FastAPI(title="MediaDedup Server", version=SERVER_VERSION, lifespan=upload_lifespan,
                  description="项目扫描和临时上传均在当前服务器分析，不向第三方发送媒体。")
    app.state.services = services
    register_upload_routes(app, services.uploads)
    web_root = Path(__file__).resolve().parents[1] / "web"
    asset_hasher = hashlib.sha256()
    for asset_name in ("app.css", "app.js", "workspace.js", "uploads.js", "media-scan.svg", "app-icon.png"):
        asset_hasher.update((web_root / "assets" / asset_name).read_bytes())
    web_asset_version = asset_hasher.hexdigest()[:16]
    index_html = (web_root / "index.html").read_text(encoding="utf-8").replace(
        "__ASSET_VERSION__", web_asset_version
    )
    app.state.web_asset_version = web_asset_version

    @app.middleware("http")
    async def prevent_stale_web_client_assets(request: Request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/api/") or request.url.path.startswith("/api/v1/upload-checks"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/api/v1/client/windows")
    def windows_client_download() -> dict[str, str]:
        """Return static links without contacting GitHub or reading client preferences."""
        return windows_download_info()

    @app.get("/api/v1/health/live")
    def liveness() -> dict[str, Any]:
        """Cheap container liveness check that never probes NAS/media roots."""
        with closing(services.database.connect()) as con:
            con.execute("SELECT 1").fetchone()
        return {"status": "ok", "server_version": SERVER_VERSION}

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        projects = services.projects.list(probe=True)
        configured = bool(projects)
        states = [project.get("storage_state") for project in projects]
        database_writable = False
        try:
            with closing(services.database.connect()) as con:
                con.execute("BEGIN IMMEDIATE")
                con.execute("SELECT 1")
                con.rollback()
            database_writable = True
        except Exception:
            pass
        with closing(services.database.connect()) as con:
            schema_row = con.execute("SELECT MAX(version) FROM schema_migration").fetchone()
        return {
            "media_root_configured": configured,
            "media_root_exists": configured and all(state not in {
                StorageState.ROOT_MISSING.value, StorageState.STORAGE_OFFLINE.value} for state in states),
            "media_root_readable": configured and all(state == StorageState.AVAILABLE.value for state in states),
            "database_writable": database_writable,
            "free_disk_space": shutil.disk_usage(services.layout.root).free,
            "current_task": services.tasks.current(),
            "server_version": SERVER_VERSION,
            "schema_version": int(schema_row[0] or SCHEMA_VERSION),
            "feature_version": feature_version_text(),
            "file_deletion_mode": services.recycle_bin.deletion_mode,
            "storage_roots": projects,
        }

    @app.get("/api/v1/dashboard")
    def dashboard() -> dict[str, Any]:
        return services.dashboard()

    @app.get("/api/v1/projects")
    def projects(probe: bool = False) -> list[dict[str, Any]]:
        return services.projects.list(probe=probe)

    @app.post("/api/v1/projects", status_code=201)
    def create_project(body: ProjectCreate) -> dict[str, Any]:
        try:
            return services.projects.create(body.name, body.path)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.patch("/api/v1/projects/{project_id}/name")
    def rename_project(project_id: int, body: ProjectRename) -> dict[str, Any]:
        try:
            return services.projects.rename(project_id, body.name)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.patch("/api/v1/projects/{project_id}/path")
    def relocate_project(project_id: int, body: ProjectRelocate) -> dict[str, Any]:
        try:
            return services.projects.relocate(project_id, body.path)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.delete("/api/v1/projects/{project_id}", status_code=204)
    def delete_project(project_id: int) -> None:
        try:
            services.projects.delete(project_id)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/projects/{project_id}/exclusions")
    def project_exclusions(project_id: int) -> list[dict[str, Any]]:
        return services.projects.exclusions(project_id)

    @app.get("/api/v1/projects/{project_id}/browse")
    def browse_project(project_id: int, path: str = Query(min_length=1),
                       sort_by: str = Query("name", pattern="^(name|created|modified)$"),
                       order: str = Query("asc", pattern="^(asc|desc)$")) -> dict[str, Any]:
        try:
            return services.browse_project_directory(project_id, path, sort_by, order)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/projects/{project_id}/exclusions")
    def add_project_exclusions(project_id: int, body: ExclusionsRequest) -> dict[str, int]:
        try:
            return {"added": services.projects.add_exclusions(project_id, body.paths, body.path_type)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.delete("/api/v1/projects/{project_id}/exclusions")
    def remove_project_exclusions(project_id: int, body: IdsRequest) -> dict[str, int]:
        return {"removed": services.projects.remove_exclusions(project_id, body.ids)}

    @app.post("/api/v1/projects/{project_id}/exclusions/remove-and-scan", status_code=202)
    def remove_project_exclusions_and_scan(project_id: int, body: IdsRequest) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.remove_exclusions_and_scan(project_id, body.ids)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/projects/{project_id}/recycle-paths")
    def recycle_project_paths(project_id: int, body: ProjectRecycleRequest) -> dict[str, int]:
        if services.recycle_bin.permanent_delete and not body.confirm_permanent:
            raise HTTPException(409, "Linux 服务端将永久删除文件；必须明确确认永久删除")
        if not body.expected_versions:
            raise HTTPException(409, "缺少目标版本信息，请刷新页面并重新选择要删除的内容")
        try:
            return services.projects.recycle_paths(project_id, body.paths, body.expected_versions)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/tasks")
    def tasks(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return services.tasks.list(limit)

    @app.post("/api/v1/projects/{project_id}/scan", status_code=202)
    def start_project_scan(project_id: int) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.start_project_scan(project_id)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/projects/{project_id}/incremental", status_code=202)
    def project_incremental(project_id: int, body: PathsRequest) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.start_project_incremental(project_id, body.paths)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/projects/{project_id}/add-paths", status_code=202)
    def add_project_paths(project_id: int, body: PathsRequest) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.start_project_incremental(project_id, body.paths, add=True)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/jobs/{job_id}/resume", status_code=202)
    def resume_job(job_id: int) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.resume_job(job_id)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/jobs/{job_id}/pause", status_code=202)
    def pause_job(job_id: int) -> dict[str, bool]:
        try:
            services.tasks.pause_job(job_id)
            return {"accepted": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/jobs/{job_id}/cancel", status_code=202)
    def cancel_job(job_id: int) -> dict[str, bool]:
        try:
            services.tasks.cancel_job(job_id)
            return {"accepted": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/jobs/{job_id}/retry-errors", status_code=202)
    def retry_job_errors(job_id: int) -> dict[str, Any]:
        try:
            return {"operation_id": services.tasks.retry_errors(job_id)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/current/pause", status_code=202)
    def pause_current() -> dict[str, bool]:
        try:
            services.tasks.pause()
            return {"accepted": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/current/resume", status_code=202)
    def resume_current() -> dict[str, bool]:
        try:
            services.tasks.resume_current()
            return {"accepted": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/tasks/current/cancel", status_code=202)
    def cancel_current() -> dict[str, bool]:
        try:
            services.tasks.cancel()
            return {"accepted": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/events")
    async def events(request: Request, after: int = 0) -> StreamingResponse:
        async def stream():
            cursor = after
            while not await request.is_disconnected():
                updates = services.tasks.events_after(cursor)
                if updates:
                    for event in updates:
                        cursor = max(cursor, int(event["sequence"]))
                        yield f"id: {cursor}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/v1/duplicates")
    def duplicates(limit: int = Query(100, ge=1, le=1000), minimum_similarity: float | None = None,
                   view: str = "raw",
                   media_type: str = Query("all", pattern="^(all|image|video)$")):
        if view == "grouped":
            return services.results.grouped_duplicates(limit, minimum_similarity, media_type)
        return services.results.duplicates(limit, minimum_similarity, media_type)

    @app.get("/api/v1/duplicate-scopes")
    def duplicate_scopes(minimum_similarity: float | None = Query(default=None, ge=0, le=1)):
        return services.results.duplicate_scopes(minimum_similarity)

    @app.get("/api/v1/duplicate-results")
    def duplicate_results(scope_type: str = Query(pattern="^(project|batch)$"),
                          scope_id: int = Query(gt=0),
                          limit: int = Query(100, ge=1, le=1000),
                          minimum_similarity: float | None = Query(default=None, ge=0, le=1),
                          media_type: str = Query("all", pattern="^(all|image|video)$"),
                          snapshot: str | None = None, cursor: str | None = None,
                          loaded_before: int = Query(0, ge=0)):
        try:
            return services.results.duplicate_page(
                scope_type, scope_id, limit=limit, minimum_similarity=minimum_similarity,
                snapshot=snapshot, cursor=cursor, loaded_before=loaded_before,
                media_type=media_type)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.delete("/api/v1/duplicate-results")
    def clear_duplicate_results(body: DuplicateScopeRequest) -> dict[str, int]:
        try:
            return services.results.clear_scope(body.scope_type, body.scope_id)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/duplicate-folder-groups")
    def duplicate_folder_groups(scope_type: str = Query(pattern="^(project|batch)$"),
                                scope_id: int = Query(gt=0),
                                limit: int = Query(100, ge=1, le=1000),
                                minimum_similarity: float | None = Query(default=None, ge=0, le=1),
                                media_type: str = Query("all", pattern="^(all|image|video)$"),
                                snapshot: str | None = None, cursor: str | None = None,
                                loaded_before: int = Query(0, ge=0)):
        try:
            return services.results.duplicate_folder_groups(
                scope_type, scope_id, limit=limit, minimum_similarity=minimum_similarity,
                snapshot=snapshot, cursor=cursor, loaded_before=loaded_before,
                media_type=media_type)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/duplicate-folder-groups/{group_key}/items")
    def duplicate_folder_group_items(group_key: str,
                                     scope_type: str = Query(pattern="^(project|batch)$"),
                                     scope_id: int = Query(gt=0),
                                     limit: int = Query(100, ge=1, le=1000),
                                     minimum_similarity: float | None = Query(default=None, ge=0, le=1),
                                     media_type: str = Query("all", pattern="^(all|image|video)$"),
                                     snapshot: str | None = None, cursor: str | None = None,
                                     loaded_before: int = Query(0, ge=0)):
        try:
            return services.results.duplicate_folder_items(
                scope_type, scope_id, group_key, limit=limit,
                minimum_similarity=minimum_similarity, snapshot=snapshot,
                cursor=cursor, loaded_before=loaded_before, media_type=media_type)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/duplicate-folder-groups/resolve")
    def resolve_duplicate_folder_groups(body: FolderGroupSelectionRequest,
                                        minimum_similarity: float | None = Query(default=None, ge=0, le=1)):
        try:
            ids: set[int] = set()
            for key in body.group_keys:
                ids.update(services.results.duplicate_folder_ids(
                    body.scope_type, body.scope_id, key, minimum_similarity, body.media_type))
            return {"ids": sorted(ids), "count": len(ids)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/duplicates/{match_id}")
    def duplicate_detail(match_id: int):
        try:
            return services.results.duplicate_detail(match_id)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.delete("/api/v1/duplicates")
    def delete_duplicates(body: IdsRequest) -> dict[str, int]:
        return {"deleted": services.results.delete_matches(body.ids)}

    @app.delete("/api/v1/duplicates/all")
    def clear_duplicates() -> dict[str, int]:
        return {"deleted": services.database.clear_matches()}

    @app.post("/api/v1/duplicates/ignore")
    def ignore_duplicates(body: IdsRequest) -> dict[str, int]:
        return {"ignored": services.results.ignore(body.ids)}

    @app.post("/api/v1/duplicates/recycle")
    def recycle_duplicate_side(body: MatchActionRequest) -> dict[str, Any]:
        if body.side is None:
            raise HTTPException(422, "必须指定文件侧 A 或 B")
        if services.recycle_bin.permanent_delete and not body.confirm_permanent:
            raise HTTPException(409, "Linux 服务端将永久删除文件；必须明确确认永久删除")
        return services.results.recycle_side(body.match_ids, body.side)

    @app.post("/api/v1/duplicates/recycle-preview")
    def preview_recycle_duplicate_side(body: MatchActionRequest) -> dict[str, int]:
        if body.side is None:
            raise HTTPException(422, "必须指定文件侧 A 或 B")
        return services.results.recycle_preview(body.match_ids, body.side)

    @app.post("/api/v1/duplicates/quarantine")
    def quarantine_duplicate(body: SingleMatchSideRequest) -> dict[str, int]:
        try:
            return {"quarantine_id": services.results.quarantine_side(body.match_id, body.side)}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/media/{media_id}/thumbnail")
    def thumbnail(media_id: int, blurred: bool = True, width: int = 480, height: int = 360):
        try:
            return FileResponse(services.results.thumbnail(media_id, blurred, width, height), media_type="image/jpeg")
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/media/{media_id}/content")
    def media_content(media_id: int, project_id: int | None = None):
        try:
            return FileResponse(services.results.media_content(media_id, project_id))
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/media/{media_id}/open")
    def open_media(media_id: int) -> dict[str, bool]:
        try:
            services.results.reveal_media(media_id, True)
            return {"opened": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/media/{media_id}/reveal")
    def reveal_media(media_id: int) -> dict[str, bool]:
        try:
            services.results.reveal_media(media_id, False)
            return {"opened": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/incremental/batches")
    def incremental_batches(project_id: int | None = None):
        return services.incremental_batches(project_id)

    @app.get("/api/v1/incremental/batches/{batch_id}/matches")
    def incremental_matches(batch_id: int):
        return services.incremental_matches(batch_id)

    @app.post("/api/v1/incremental/batches/{batch_id}/matches/{match_id}/recycle-source")
    def recycle_incremental_source(batch_id: int, match_id: int,
                                   body: PermanentDeleteConfirmation) -> dict[str, bool]:
        if services.recycle_bin.permanent_delete and not body.confirm_permanent:
            raise HTTPException(409, "Linux 服务端将永久删除文件；必须明确确认永久删除")
        try:
            services.recycle_incremental_source(batch_id, match_id)
            return {"recycled": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/errors")
    def errors(limit: int = Query(500, ge=1, le=2000), category: str | None = None,
               resolved: str = "false", project_id: int | None = None,
               job_id: int | None = None):
        normalized_resolved = resolved.strip().lower()
        if normalized_resolved not in {"true", "false", "all"}:
            raise HTTPException(422, "resolved must be true, false, or all")
        resolved_filter = None if normalized_resolved == "all" else normalized_resolved == "true"
        return services.results.errors(limit, category=category, resolved=resolved_filter,
                                       project_id=project_id, job_id=job_id)

    @app.delete("/api/v1/errors/{error_id}")
    def delete_error(error_id: int) -> dict[str, bool]:
        return {"deleted": services.database.delete_error_event(error_id)}

    @app.patch("/api/v1/errors/{error_id}/resolved")
    def resolve_error(error_id: int, resolved: bool = True) -> dict[str, bool]:
        return {"updated": services.database.set_error_resolved(error_id, resolved)}

    @app.post("/api/v1/errors/{error_id}/reveal")
    def reveal_error(error_id: int) -> dict[str, bool]:
        try:
            services.results.reveal_error(error_id)
            return {"opened": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.delete("/api/v1/errors", status_code=200)
    def clear_errors() -> dict[str, int]:
        return {"deleted": services.database.clear_resolved_error_events()}

    @app.get("/api/v1/quarantine")
    def quarantine_items():
        return services.quarantine_items()

    @app.post("/api/v1/quarantine/{item_id}/restore")
    def restore_quarantine(item_id: int) -> dict[str, str]:
        try:
            return {"restored_path": str(services.quarantine.restore(item_id))}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.get("/api/v1/audit")
    def audit(limit: int = Query(1000, ge=1, le=2000)):
        return services.audit_log(limit)

    @app.get("/api/v1/settings")
    def settings() -> dict[str, Any]:
        return {
            "data_root": str(services.layout.root),
            "display_similarity_threshold": services.config.matching.display_similarity_threshold,
            "compare_same_directory_files": services.config.matching.compare_same_directory_files,
            "blur_previews": services.config.privacy.blur_previews,
            "image_workers": services.config.scan.image_workers,
            "video_workers": services.config.scan.video_workers,
            "thumbnail_max_size_mb": services.config.thumbnail.max_size_mb,
            "storage_max_wait_seconds": services.config.storage.max_wait_seconds,
            "media_browse_roots": services.config.storage.media_browse_roots,
            "incremental_browse_roots": services.config.storage.incremental_browse_roots,
            "windows_path_mappings": services.config.storage.windows_path_mappings,
        }

    @app.put("/api/v1/settings")
    def update_settings(body: SettingsUpdate) -> dict[str, Any]:
        values = body.model_dump(exclude_none=True)
        mapping = {
            "display_similarity_threshold": (services.config.matching, "display_similarity_threshold"),
            "compare_same_directory_files": (services.config.matching, "compare_same_directory_files"),
            "blur_previews": (services.config.privacy, "blur_previews"),
            "image_workers": (services.config.scan, "image_workers"),
            "video_workers": (services.config.scan, "video_workers"),
            "thumbnail_max_size_mb": (services.config.thumbnail, "max_size_mb"),
            "storage_max_wait_seconds": (services.config.storage, "max_wait_seconds"),
            "media_browse_roots": (services.config.storage, "media_browse_roots"),
            "incremental_browse_roots": (services.config.storage, "incremental_browse_roots"),
            "windows_path_mappings": (services.config.storage, "windows_path_mappings"),
        }
        for roots_key, label in (("media_browse_roots", "媒体根目录"),
                                 ("incremental_browse_roots", "增量查重根目录")):
            roots = values.get(roots_key)
            if roots is None:
                continue
            normalized: list[str] = []
            for raw in roots:
                value = str(raw).strip()
                if not value:
                    continue
                candidate = Path(value).expanduser()
                if not candidate.is_absolute():
                    raise HTTPException(409, f"{label}必须是后端绝对路径：{value}")
                text = str(candidate)
                if text not in normalized:
                    normalized.append(text)
            values[roots_key] = normalized
        mappings = values.get("windows_path_mappings")
        if mappings is not None:
            configured_roots = list(values.get(
                "media_browse_roots", services.config.storage.media_browse_roots))
            configured_roots.extend(values.get(
                "incremental_browse_roots", services.config.storage.incremental_browse_roots))
            allowed = {str(Path(value).expanduser()) for value in configured_roots}
            normalized_mappings: dict[str, str] = {}
            for raw_server, raw_client in mappings.items():
                server_root = str(Path(str(raw_server).strip()).expanduser())
                client_root = str(raw_client).strip().replace("/", "\\")
                if server_root not in allowed:
                    raise HTTPException(409, f"路径映射对应的后端根目录未配置：{raw_server}")
                windows_path = PureWindowsPath(client_root)
                if not windows_path.is_absolute():
                    raise HTTPException(
                        409, f"Windows 访问路径必须是绝对盘符或完整 UNC 路径：{raw_client}")
                normalized_mappings[server_root] = str(windows_path)
            values["windows_path_mappings"] = normalized_mappings
        previous = {key: copy.deepcopy(getattr(target, attribute))
                    for key, (target, attribute) in mapping.items() if key in values}
        for key, value in values.items():
            target, attribute = mapping[key]
            setattr(target, attribute, value)
        try:
            services.config.save(services.layout.config)
        except OSError as exc:
            for key, value in previous.items():
                target, attribute = mapping[key]
                setattr(target, attribute, value)
            services.database.record_error_event(
                "storage", "save_storage_settings", exc,
                details=f"settings path: {services.layout.config}")
            raise _translate_error(exc) from exc
        return settings()

    @app.get("/api/v1/storage/media-roots")
    def media_roots() -> list[dict[str, Any]]:
        return services.media_roots()

    @app.get("/api/v1/storage/incremental-roots")
    def incremental_roots() -> list[dict[str, Any]]:
        return services.incremental_roots()

    @app.delete("/api/v1/storage/roots")
    def remove_storage_root(scope: str = Query(pattern="^(media|incremental)$"),
                            path: str = Query(min_length=1)) -> dict[str, Any]:
        try:
            return services.remove_storage_root(scope, path)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/storage/windows-client-path")
    def windows_client_path(body: DataRootRequest) -> dict[str, Any]:
        return services.windows_client_path(body.path)

    @app.get("/api/v1/storage/browse")
    def browse_storage(path: str = Query(min_length=1),
                       scope: str = Query("media", pattern="^(media|incremental)$"),
                       sort_by: str = Query("name", pattern="^(name|created|modified)$"),
                       order: str = Query("asc", pattern="^(asc|desc)$")) -> dict[str, Any]:
        try:
            return services.browse_storage_directory(path, scope, sort_by, order)
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/data-root/validate")
    def validate_root(body: DataRootRequest) -> dict[str, Any]:
        return services.validate_data_root(body.path)

    @app.post("/api/v1/data-root/migrate")
    def migrate_root(body: DataRootRequest) -> dict[str, Any]:
        try:
            return services.data_migration.migrate(
                Path(body.path), active_tasks=services.tasks.active_count() + services.uploads.active_count())
        except BaseException as exc:
            raise _translate_error(exc) from exc

    @app.post("/api/v1/cache/clear")
    def clear_thumbnail_cache() -> dict[str, bool]:
        services.thumbnails.clear()
        return {"cleared": True}

    @app.post("/api/v1/app-data/clear")
    def clear_app_data(body: ConfirmationRequest) -> dict[str, Any]:
        if body.confirmation != "CLEAR ALL DATA":
            raise HTTPException(409, "确认文本不匹配")
        if services.tasks.active_count() or services.uploads.active_count():
            raise HTTPException(409, "扫描任务运行中，不能清除数据")
        services.database.close()
        try:
            result = services.data_reset.clear_all()
            return {"removed_files": result.removed_files,
                    "removed_directories": result.removed_directories, "requires_restart": True}
        except BaseException as exc:
            raise _translate_error(exc) from exc

    app.mount("/assets", StaticFiles(directory=web_root / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def web_app(path: str):
        candidate = (web_root / path).resolve()
        if path and candidate.is_relative_to(web_root) and candidate.is_file() and candidate.suffix != ".html":
            return FileResponse(candidate)
        return HTMLResponse(index_html)

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="MediaDedup 后端服务")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--media-root", action="append", default=[],
                        help="backend-visible media root; repeat for multiple roots")
    parser.add_argument("--incremental-root", action="append", default=[],
                        help="backend-visible incremental input root; repeat for multiple roots")
    parser.add_argument("--bootstrap", type=Path)
    args = parser.parse_args()
    services = create_services(bootstrap_path=args.bootstrap, data_root=args.data_root)
    if args.media_root:
        services.config.storage.media_browse_roots = [
            str(Path(value).expanduser().resolve()) for value in args.media_root
        ]
    if args.incremental_root:
        services.config.storage.incremental_browse_roots = [
            str(Path(value).expanduser().resolve()) for value in args.incremental_root
        ]
    if args.media_root or args.incremental_root:
        services.config.save(services.layout.config)
    import uvicorn
    uvicorn.run(create_api_app(services), host=args.host or services.bootstrap.bind_host,
                port=args.port or services.bootstrap.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
