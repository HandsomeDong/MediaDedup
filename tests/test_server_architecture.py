from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

from fastapi.testclient import TestClient

from mediadedup.api.server import create_api_app
from mediadedup.application.services import ApplicationServices
from mediadedup.db import Database
from mediadedup.infrastructure.data_location import BootstrapConfig, DataLayout, DataMigrationService, validate_data_root
from mediadedup.infrastructure.storage_health import StorageHealthService
from mediadedup.models import InventoryItem, MediaType
from mediadedup.platform import normalize_path
from mediadedup.runtime import create_services
from mediadedup.domain.storage import StorageProbe, StorageState
from mediadedup.services.scanner import ScanService


def test_health_contract_and_project_api(tmp_path: Path) -> None:
    root = tmp_path / "数据 根目录"
    project = tmp_path / "NAS 项目"
    project.mkdir()
    services = create_services(data_root=root, bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    required = {"media_root_configured", "media_root_exists", "media_root_readable",
                "database_writable", "free_disk_space", "current_task", "server_version",
                "schema_version", "feature_version", "file_deletion_mode"}
    assert required <= health.json().keys()
    assert health.json()["file_deletion_mode"] in {"permanent", "recycle_bin"}
    live = client.get("/api/v1/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    created = client.post("/api/v1/projects", json={"name": "中文项目", "path": str(project)})
    assert created.status_code == 201
    projects = client.get("/api/v1/projects?probe=true").json()
    assert projects[0]["name"] == "中文项目"
    assert projects[0]["storage_state"] == "available"


def test_windows_download_links_are_static_and_public(tmp_path: Path, monkeypatch) -> None:
    def block_dns(*args, **kwargs):
        raise AssertionError("Download metadata must work offline")

    client = TestClient(create_api_app(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml"))
    monkeypatch.setattr("socket.getaddrinfo", block_dns)
    response = client.get("/api/v1/client/windows", headers={"host": "example.invalid:8765"})
    assert response.status_code == 200
    repo = "HandsomeDong/MediaDedup"
    asset = "MediaDedupClient-Windows-x64.zip"
    assert response.json() == {
        "version": "0.2.1",
        "architecture": "x64",
        "asset_name": asset,
        "download_url": f"https://github.com/{repo}/releases/latest/download/{asset}",
        "release_url": f"https://github.com/{repo}/releases",
        "check_url": f"https://api.github.com/repos/{repo}/releases/latest",
    }


def test_web_shell_and_settings_api(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    shell = client.get("/")
    assert "MediaDedup" in shell.text
    assert "no-store" in shell.headers["cache-control"]
    asset = client.get("/assets/app.js")
    assert asset.status_code == 200 and "no-store" in asset.headers["cache-control"]
    response = client.put("/api/v1/settings", json={"display_similarity_threshold": 0.91,
                                                     "compare_same_directory_files": True,
                                                     "blur_previews": False})
    assert response.status_code == 200
    assert response.json()["display_similarity_threshold"] == 0.91
    assert response.json()["blur_previews"] is False
    assert services.config.privacy.blur_previews is False
    assert services.layout.config.exists()


def test_media_root_settings_and_safe_server_directory_browser(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    allowed = tmp_path / "NAS 挂载"; child = allowed / "家庭照片"; child.mkdir(parents=True)
    incremental = tmp_path / "待查重"; incremental_child = incremental / "新文件"; incremental_child.mkdir(parents=True)
    media_file = allowed / "增量 图片.jpg"; media_file.write_bytes(b"jpeg-placeholder")
    (allowed / "说明.txt").write_text("unsupported", encoding="utf-8")
    outside = tmp_path / "系统目录"; outside.mkdir()

    saved = client.put("/api/v1/settings", json={
        "media_browse_roots": [str(allowed)],
        "incremental_browse_roots": [str(incremental)],
        "windows_path_mappings": {
            str(allowed): "Z:\\",
            str(incremental): r"\\192.168.1.20\Incoming",
        },
    })
    assert saved.status_code == 200
    assert "media_location_mode" not in saved.json()
    mapped = client.post("/api/v1/storage/windows-client-path", json={"path": str(media_file)})
    assert mapped.status_code == 200
    assert mapped.json()["path"] == str(PureWindowsPath("Z:\\") / media_file.name)
    unmapped = client.post("/api/v1/storage/windows-client-path", json={"path": str(outside)})
    if os.name == "nt":
        assert unmapped.json()["available"] is True
        assert unmapped.json()["path"] == str(PureWindowsPath(outside))
        assert unmapped.json()["used_original_path"] is True
    else:
        assert unmapped.json()["available"] is False
    roots = client.get("/api/v1/storage/media-roots").json()
    assert roots[0] | {"latency_ms": 0} == {
        "name": allowed.name, "path": str(allowed), "exists": True, "readable": True,
        "storage_state": "available", "error": None, "latency_ms": 0}
    incremental_roots = client.get("/api/v1/storage/incremental-roots").json()
    assert incremental_roots[0]["path"] == str(incremental)
    assert incremental_roots[0]["storage_state"] == "available"

    listing = client.get("/api/v1/storage/browse", params={"path": str(allowed)})
    assert listing.status_code == 200
    directory_row = listing.json()["directories"][0]
    assert {key: directory_row[key] for key in ("name", "path")} == {
        "name": child.name, "path": str(child)}
    assert directory_row["created_at"] and directory_row["modified_at"]
    file_row = listing.json()["files"][0]
    assert {key: file_row[key] for key in ("name", "path", "media_type", "size")} == {
        "name": media_file.name, "path": str(media_file),
        "media_type": "image", "size": media_file.stat().st_size}
    assert file_row["created_at"] and file_row["modified_at"]
    assert client.get("/api/v1/storage/browse", params={"path": str(outside)}).status_code == 409
    project = client.post("/api/v1/projects", json={"name": "浏览范围项目", "path": str(allowed)}).json()
    project_listing = client.get(f"/api/v1/projects/{project['id']}/browse",
                                 params={"path": str(child)})
    assert project_listing.status_code == 200
    assert project_listing.json()["root"] == str(allowed.resolve())
    assert client.get(f"/api/v1/projects/{project['id']}/browse",
                      params={"path": str(outside)}).status_code == 409
    incremental_listing = client.get("/api/v1/storage/browse", params={
        "scope": "incremental", "path": str(incremental)
    })
    assert incremental_listing.status_code == 200
    incremental_row = incremental_listing.json()["directories"][0]
    assert {key: incremental_row[key] for key in ("name", "path")} == {
        "name": incremental_child.name, "path": str(incremental_child)}
    assert client.get("/api/v1/storage/browse", params={
        "scope": "incremental", "path": str(allowed)
    }).status_code == 409
    assert services.tasks._incremental_input_paths([str(incremental_child)]) == [incremental_child.resolve()]
    try:
        services.tasks._incremental_input_paths([str(outside)])
    except ValueError as exc:
        assert "增量查重根目录" in str(exc)
    else:
        raise AssertionError("project-external paths must be limited to incremental roots")

    reloaded = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    assert reloaded.config.storage.media_browse_roots == [str(allowed)]
    assert reloaded.config.storage.incremental_browse_roots == [str(incremental)]
    assert reloaded.config.storage.windows_path_mappings[str(allowed)] == "Z:\\"


def test_directory_browser_preserves_configured_alias_after_security_resolution(
        tmp_path: Path, monkeypatch) -> None:
    real_root = tmp_path / "real-share"
    (real_root / "child").mkdir(parents=True)
    alias_root = tmp_path / "mapped-drive-alias"
    path_type = type(alias_root)
    original_resolve = path_type.resolve

    def mapped_resolve(path: Path, strict: bool = False) -> Path:
        try:
            relative = path.relative_to(alias_root)
        except ValueError:
            return original_resolve(path, strict=strict)
        return original_resolve(real_root.joinpath(*relative.parts), strict=strict)

    monkeypatch.setattr(path_type, "resolve", mapped_resolve)
    result = ApplicationServices._browse_directory(str(alias_root), [alias_root], "媒体根目录")
    assert result["path"] == str(alias_root)
    assert result["root"] == str(alias_root)
    assert [{key: row[key] for key in ("name", "path")} for row in result["directories"]] == [
        {"name": "child", "path": str(alias_root / "child")}]

    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    services.config.storage.windows_path_mappings = {str(alias_root): "Z:\\"}
    mapped = services.windows_client_path(str(real_root / "child" / "photo.jpg"))
    assert mapped["available"] is True
    assert mapped["path"] == r"Z:\child\photo.jpg"


def test_directory_browser_returns_timestamps_and_sorts_before_limiting(tmp_path: Path) -> None:
    root = tmp_path / "root"
    older = root / "alpha"
    newer = root / "beta"
    older.mkdir(parents=True)
    newer.mkdir()
    os.utime(older, (1_600_000_000, 1_600_000_000))
    os.utime(newer, (1_700_000_000, 1_700_000_000))

    by_modified = ApplicationServices._browse_directory(
        str(root), [root], "test root", "modified", "desc")
    assert [row["name"] for row in by_modified["directories"]] == ["beta", "alpha"]
    assert all(row["created_at"] and row["modified_at"]
               for row in by_modified["directories"])

    by_name = ApplicationServices._browse_directory(
        str(root), [root], "test root", "name", "desc")
    assert [row["name"] for row in by_name["directories"]] == ["beta", "alpha"]

    by_created = ApplicationServices._browse_directory(
        str(root), [root], "test root", "created", "asc")
    assert len(by_created["directories"]) == 2


def test_storage_root_removal_is_isolated_and_idempotent(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data",
                               bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    shared = tmp_path / "shared"; shared.mkdir()
    other = tmp_path / "other"; other.mkdir()
    client.put("/api/v1/settings", json={
        "media_browse_roots": [str(shared), str(other)],
        "incremental_browse_roots": [str(shared)],
        "windows_path_mappings": {str(shared): "Z:\\", str(other): "Y:\\"},
    })
    first = client.delete("/api/v1/storage/roots",
                          params={"scope": "media", "path": str(shared)})
    assert first.status_code == 200 and first.json()["removed"] is True
    settings = client.get("/api/v1/settings").json()
    assert settings["media_browse_roots"] == [str(other)]
    assert settings["incremental_browse_roots"] == [str(shared)]
    assert str(shared) in settings["windows_path_mappings"]
    second = client.delete("/api/v1/storage/roots",
                           params={"scope": "media", "path": str(shared)})
    assert second.json()["removed"] is False


def test_error_api_filters_resolves_and_clears_only_resolved(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data",
                               bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    scan_id = services.database.record_error_event(
        "scan", "inspect_file", ValueError("bad image"), stage="inventory",
        path=tmp_path / "bad.jpg", retryable=True)
    services.database.record_error_event(
        "system", "worker", RuntimeError("unexpected"), stage="background")
    rows = client.get("/api/v1/errors", params={"category": "scan"}).json()
    assert [row["id"] for row in rows] == [scan_id]
    assert rows[0]["details"] and "ValueError: bad image" in rows[0]["details"]
    assert client.patch(f"/api/v1/errors/{scan_id}/resolved").json()["updated"] is True
    assert client.delete("/api/v1/errors").json()["deleted"] == 1
    remaining = client.get("/api/v1/errors", params={"resolved": False}).json()
    assert len(remaining) == 1 and remaining[0]["category"] == "system"


def test_dashboard_counts_only_project_owned_media(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data",
                               bootstrap_path=tmp_path / "bootstrap.toml")
    orphan = tmp_path / "orphan.jpg"; orphan.write_bytes(b"orphan")
    root_id = services.database.upsert_root(tmp_path, normalize_path(tmp_path), "volume")
    stat = orphan.stat()
    services.database.upsert_media(root_id, InventoryItem(
        orphan, normalize_path(orphan), ".jpg", MediaType.IMAGE,
        stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    result = TestClient(create_api_app(services)).get("/api/v1/dashboard").json()
    assert result["media_count"] == 0 and result["pending_count"] == 0


def test_project_delete_rejects_active_job_then_removes_database_records(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))
    project_root = tmp_path / "项目"
    project_root.mkdir()
    project = client.post("/api/v1/projects", json={"name": "可删除项目", "path": str(project_root)}).json()
    job_id = services.database.create_job("project_full", [project_root], project_id=project["id"])

    blocked = client.delete(f"/api/v1/projects/{project['id']}")
    assert blocked.status_code == 409
    assert f"#{job_id}" in blocked.json()["detail"]
    assert client.get("/api/v1/projects").json()

    services.database.update_job(job_id, "cancelled")
    deleted = client.delete(f"/api/v1/projects/{project['id']}")
    assert deleted.status_code == 204
    assert client.get("/api/v1/projects").json() == []


def test_delete_foreign_key_indexes_are_migrated(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    with services.database.connect() as connection:
        indexes = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        )}
    assert {"idx_scan_job_project_id", "idx_project_media_media_id",
            "idx_duplicate_right_media_id", "idx_scan_error_media_id"} <= indexes


def test_data_root_validation_rejects_relative_and_accepts_local_absolute(tmp_path: Path) -> None:
    assert not validate_data_root(Path("relative/data")).valid
    result = validate_data_root(tmp_path / "本地数据")
    assert result.valid and result.writable and result.free_bytes > 0


def test_explicit_data_root_is_persisted_in_bootstrap(tmp_path: Path) -> None:
    bootstrap_path = tmp_path / "bootstrap.toml"
    data_root = tmp_path / "持久数据"
    create_services(data_root=data_root, bootstrap_path=bootstrap_path)
    assert BootstrapConfig.load(bootstrap_path).data_root == data_root.resolve()


def test_safe_data_migration_copies_database_and_preserves_source(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source_layout = DataLayout.at(source, accept_legacy=False)
    source_layout.ensure()
    database = Database(source_layout.database)
    database.migrate()
    with database.transaction() as con:
        con.execute("INSERT INTO app_setting(key,value) VALUES ('marker','保留')")
    bootstrap = BootstrapConfig(source, path=tmp_path / "bootstrap.toml")
    bootstrap.save()
    target = tmp_path / "target"
    result = DataMigrationService(bootstrap).migrate(target)
    assert result["requires_restart"] is True
    assert source_layout.database.exists()  # old data is retained
    migrated = DataLayout.at(target, accept_legacy=False).database
    with Database(migrated).connect() as con:
        assert con.execute("SELECT value FROM app_setting WHERE key='marker'").fetchone()[0] == "保留"
    assert BootstrapConfig.load(tmp_path / "bootstrap.toml").data_root == target.resolve()


def test_storage_health_distinguishes_available_and_missing(tmp_path: Path) -> None:
    service = StorageHealthService(timeout_seconds=2)
    assert service.probe(tmp_path).state.value == "available"
    assert service.probe(tmp_path / "不存在").state.value == "root_missing"


def test_scan_waits_and_retries_storage_without_creating_file_errors(database, config, tmp_path: Path) -> None:
    project_root = tmp_path / "临时离线项目"
    project_root.mkdir()
    project_id = database.create_project("断连恢复", project_root)
    probes = iter([
        StorageProbe(project_root, StorageState.STORAGE_OFFLINE, True, False, False, error="NAS 断开"),
        StorageProbe(project_root, StorageState.AVAILABLE, True, True, True),
    ])

    class FakeStorage:
        def probe(self, _path):
            return next(probes, StorageProbe(project_root, StorageState.AVAILABLE, True, True, True))

    config.storage.initial_retry_seconds = 0.01
    config.storage.max_retry_seconds = 0.01
    config.storage.max_wait_seconds = 1
    job_id = ScanService(database, config, FakeStorage()).scan_project(project_id)
    with database.connect() as con:
        job = con.execute("SELECT status,retry_count,storage_state FROM scan_job WHERE id=?", (job_id,)).fetchone()
        assert job["status"] == "completed" and job["retry_count"] == 1
        assert con.execute("SELECT COUNT(*) FROM scan_error WHERE scan_job_id=?", (job_id,)).fetchone()[0] == 0


def test_scan_pauses_after_storage_wait_limit_without_marking_files_failed(database, config, tmp_path: Path) -> None:
    missing_root = tmp_path / "未挂载共享"
    project_id = database.create_project("最长等待", tmp_path)
    database.update_project_path(project_id, tmp_path)
    with database.transaction() as con:
        con.execute("UPDATE scan_project SET path=?,normalized_path=? WHERE id=?",
                    (str(missing_root), str(missing_root), project_id))

    class OfflineStorage:
        def probe(self, path):
            return StorageProbe(Path(path), StorageState.STORAGE_OFFLINE, True, False, False,
                                error="共享尚未解锁")

    config.storage.initial_retry_seconds = 0.01
    config.storage.max_retry_seconds = 0.01
    config.storage.max_wait_seconds = 0.02
    job_id = ScanService(database, config, OfflineStorage()).scan_project(project_id)
    with database.connect() as con:
        job = con.execute("SELECT status,last_storage_error FROM scan_job WHERE id=?", (job_id,)).fetchone()
        assert job["status"] == "paused" and "未解锁" in job["last_storage_error"]
        assert con.execute("SELECT COUNT(*) FROM scan_error WHERE scan_job_id=?", (job_id,)).fetchone()[0] == 0
