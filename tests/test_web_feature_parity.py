from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from mediadedup.api.server import create_api_app
from mediadedup.models import InventoryItem, MatchResult, MediaType
from mediadedup.platform import normalize_path
from mediadedup.runtime import create_services


def _media(services, root: Path, name: str, color: tuple[int, int, int]) -> tuple[int, Path]:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (80, 60), color).save(path)
    stat = path.stat()
    root_id = services.database.upsert_root(root, normalize_path(root), "test")
    item = InventoryItem(path, normalize_path(path), path.suffix.lower(), MediaType.IMAGE,
                         stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, "test", name)
    return services.database.upsert_media(root_id, item)[0], path


def test_web_api_exposes_original_project_management_actions(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    project_root = tmp_path / "项目"
    excluded_file = project_root / "缓存" / "封面.jpg"
    excluded_file.parent.mkdir(parents=True)
    excluded_file.write_bytes(b"x")
    project_id = services.database.create_project("项目管理", project_root)
    client = TestClient(create_api_app(services))

    added = client.post(f"/api/v1/projects/{project_id}/exclusions",
                        json={"paths": [str(excluded_file)], "path_type": "file"})
    assert added.status_code == 200 and added.json()["added"] == 1
    rows = client.get(f"/api/v1/projects/{project_id}/exclusions").json()
    assert rows[0]["absolute_path"] == str(excluded_file)
    removed = client.request("DELETE", f"/api/v1/projects/{project_id}/exclusions",
                             json={"ids": [rows[0]["id"]]})
    assert removed.json()["removed"] == 1
    paths = {route.path for route in client.app.routes}
    assert {"/api/v1/projects/{project_id}/recycle-paths",
            "/api/v1/projects/{project_id}/add-paths",
            "/api/v1/tasks/jobs/{job_id}/pause",
            "/api/v1/tasks/jobs/{job_id}/resume",
            "/api/v1/tasks/jobs/{job_id}/cancel"} <= paths


def test_web_duplicate_preview_grouping_ignore_and_cleanup(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    left_id, left = _media(services, tmp_path / "media", "A/左.jpg", (220, 30, 20))
    right_id, right = _media(services, tmp_path / "media", "B/右.jpg", (210, 35, 25))
    match_id = services.database.save_match(MatchResult(
        left_id, right_id, "same_source", .94, "recompressed", "测试依据"))
    client = TestClient(create_api_app(services))

    raw = client.get("/api/v1/duplicates").json()
    grouped = client.get("/api/v1/duplicates?view=grouped").json()
    assert raw[0]["id"] == match_id and grouped[0]["count"] == 1
    detail = client.get(f"/api/v1/duplicates/{match_id}").json()
    assert detail["left_path"] == str(left) and detail["right_path"] == str(right)
    thumbnail = client.get(f"/api/v1/media/{left_id}/thumbnail?blurred=true")
    assert thumbnail.status_code == 200 and thumbnail.headers["content-type"] == "image/jpeg"

    ignored = client.post("/api/v1/duplicates/ignore", json={"ids": [match_id]})
    assert ignored.json()["ignored"] == 1 and client.get("/api/v1/duplicates").json() == []
    assert left.exists() and right.exists()


def test_recycle_preview_counts_unique_files_before_confirmation(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    left_id, _left = _media(services, tmp_path / "media", "A/left.jpg", (20, 30, 40))
    right_one_id, _right_one = _media(services, tmp_path / "media", "B/right one.jpg", (21, 31, 41))
    right_two_id, _right_two = _media(services, tmp_path / "media", "B/right two.jpg", (22, 32, 42))
    match_ids = [
        services.database.save_match(MatchResult(left_id, right_one_id, "same_source", .95, "resize", "one")),
        services.database.save_match(MatchResult(left_id, right_two_id, "same_source", .94, "resize", "two")),
    ]
    client = TestClient(create_api_app(services))

    left = client.post("/api/v1/duplicates/recycle-preview", json={"match_ids": match_ids, "side": "A"})
    right = client.post("/api/v1/duplicates/recycle-preview", json={"match_ids": match_ids, "side": "B"})
    assert left.status_code == 200 and left.json() == {"record_count": 2, "file_count": 1}
    assert right.status_code == 200 and right.json() == {"record_count": 2, "file_count": 2}

    services.recycle_bin.permanent_delete = True
    rejected = client.post("/api/v1/duplicates/recycle",
                           json={"match_ids": match_ids, "side": "A"})
    assert rejected.status_code == 409 and _left.exists()
    confirmed = client.post("/api/v1/duplicates/recycle", json={
        "match_ids": match_ids, "side": "A", "confirm_permanent": True,
    })
    assert confirmed.status_code == 200 and confirmed.json()["successful"] == [str(_left)]
    assert not _left.exists()


def test_web_quarantine_restore_errors_and_cache_actions(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    left_id, left = _media(services, tmp_path / "media", "left.jpg", (1, 2, 3))
    right_id, _right = _media(services, tmp_path / "media", "right.jpg", (1, 2, 4))
    match_id = services.database.save_match(MatchResult(
        left_id, right_id, "same_source", .93, "resize", "test"))
    client = TestClient(create_api_app(services))

    quarantined = client.post("/api/v1/duplicates/quarantine",
                              json={"match_id": match_id, "side": "A"})
    assert quarantined.status_code == 200 and not left.exists()
    item_id = quarantined.json()["quarantine_id"]
    assert client.get("/api/v1/quarantine").json()[0]["status"] == "quarantined"
    restored = client.post(f"/api/v1/quarantine/{item_id}/restore")
    assert restored.status_code == 200 and Path(restored.json()["restored_path"]).exists()
    assert client.get("/api/v1/audit").json()

    services.database.record_error(None, left_id, left, "feature", ValueError("broken"))
    error_id = client.get("/api/v1/errors").json()[0]["id"]
    assert client.delete(f"/api/v1/errors/{error_id}").json()["deleted"]
    assert client.post("/api/v1/cache/clear").json()["cleared"]


def test_web_live_updates_use_sse_without_periodic_full_page_repaint() -> None:
    script = (Path(__file__).resolve().parents[1] / "src" / "mediadedup" / "web" /
              "assets" / "app.js").read_text(encoding="utf-8")
    stylesheet = (Path(__file__).resolve().parents[1] / "src" / "mediadedup" / "web" /
                  "assets" / "app.css").read_text(encoding="utf-8")
    index = (Path(__file__).resolve().parents[1] / "src" / "mediadedup" / "web" /
             "index.html").read_text(encoding="utf-8")
    assert "new EventSource('/api/v1/events')" in script
    assert "['dashboard','projects','duplicates'].includes(state.page)" in script
    assert "if (liveRefreshTimer !== null) return" in script
    assert "!(state.health&&state.health.current_task)" not in script
    assert "function morphNode" in script
    assert "updateContentSmoothly" in script
    assert "}, 3000);" not in script
    assert "openProjectDialog('create')" in script
    assert "/storage/browse?path=" in script
    assert "/storage/incremental-roots" in script
    assert "scope=${scope}" in script
    assert "media_location_mode" not in script
    assert "后端可访问的媒体根目录" in script
    assert "增量查重根目录" in script
    assert "默认缩略图预览" in script
    assert "blur_previews:blurPreviews" in script
    assert "clear===undefined?!state.blurPreviews" in script
    assert "windows_path_mappings:windowsMappings" in script
    assert "revealOrCopyPath" in script
    assert "revealBothSides" in script
    assert "同时打开 A、B 所在文件夹" in script
    assert "previewing-row" in script
    assert ".duplicate-inspector .preview-media>img" in stylesheet
    assert "object-fit:contain" in stylesheet
    assert "function fitPreviewMedia" in script
    assert "Math.min(availableWidth/sourceWidth,availableHeight/sourceHeight)" in script
    assert "requestAnimationFrame(fitAllPreviewMedia)" in script
    assert "preservePreviewFit && attribute.name === 'style'" in script
    assert "window.addEventListener('resize'" in script
    assert "document.body.dataset.page = targetPage" in script
    assert 'body[data-page="duplicates"] main' in stylesheet
    assert "grid-template-rows:minmax(285px,52fr) minmax(225px,48fr)" in stylesheet
    assert "height:clamp(105px,14dvh,150px)" in stylesheet
    assert "function enhanceResponsiveTables" in script
    assert "cell.dataset.label = labels[index]" in script
    assert "function ensureHeaderTools" in script
    assert "mobile-server-state" in index and "mobile-server-state" in stylesheet
    assert "height:calc(76px + env(safe-area-inset-bottom))" in stylesheet
    assert ".table-wrap:not(.duplicate-scroll):not(.group-detail-scroll)" in stylesheet
    assert "function duplicateMobileCard" in script
    assert "function handleDuplicateMobileScroll" in script
    assert "duplicateRequestPromise" in script
    assert "await state.duplicateRequestPromise" in script
    assert "正在加载重复条目…" in script
    assert "state.duplicateDesktopScrollTop=element.scrollTop" in script
    assert "state.duplicateMobileScrollTop=element.scrollTop" in script
    assert "mobile.scrollTop=Math.min(state.duplicateMobileScrollTop" in script
    assert "height:52dvh;min-height:360px;overflow-y:auto" in stylesheet
    assert ".duplicate-table,.group-detail-scroll{display:none}" in stylesheet
    assert "touch-action:pan-y" in stylesheet
    assert 'body[data-page="duplicates"] .duplicate-mobile-list{display:block!important' in stylesheet
    assert 'body[data-page="duplicates"] .duplicate-table,' in stylesheet
    assert "height:clamp(390px,56dvh,620px)" in stylesheet
    assert "min-height:34px;padding:5px 8px" in stylesheet
    assert "@media(pointer:coarse)" in stylesheet


    assert "app.css?v=" in index and "app.js?v=" in index
    assert "window.pywebview.api.reveal_path" in script
    assert "文件已移动或不存在，已打开最近仍可访问的父文件夹" in script
    assert "/storage/windows-client-path" in script
    assert "const clientPath=await mappedWindowsPath(item.path)" in script
    assert "已复制文件 ${side} 的 Windows 访问路径" in script
    assert "writeClipboard(item.path)" not in script
    assert "打开${subject}所在文件夹" in script
    assert "function windowsFolderFileUrl" in script
    assert "file:///${drive}" in script
    assert "Windows 访问路径（盘符或 SMB）" in script
    assert "window.open(fileUrl,'_blank')" in script
    assert "若被浏览器拦截，文件夹路径已复制" in script
    assert "`/tasks/jobs/${job.id}/pause`" in script
    assert "`/tasks/jobs/${job.id}/resume`" in script
    assert "`/tasks/jobs/${job.id}/cancel`" in script
    assert "canPause" in script and "canResume" in script and "canCancel" in script
    assert "duplicates-workspace" in script
    assert "DUPLICATE_WINDOW_SIZE=180" in script
    assert "duplicateVirtualRowsHtml" in script
    assert "new AbortController()" in script
    assert "重试加载" in script
    assert "loaded_before=" in script
    assert "limit=100" in script
    assert "duplicateMediaType: 'all'" in script
    assert "media_type=${state.duplicateMediaType}" in script
    assert "id=\"server-address\"" in index
    assert "testClientServer(this.dataset.url)" in script
    assert "switchClientServer(this.dataset.url)" in script
    assert "/duplicate-scopes" in script
    assert "if str(row[\"mode\"]) == \"compare\"" not in script
    assert "这里只展示一次性外部增量查重任务" in script
    assert "project.active_job_id" in script
    assert "项目当前累计文件数" in script
    assert "/duplicate-folder-groups" in script
    assert "pageUnit=state.duplicateView==='grouped'?'个文件夹组':'条'" in script
    assert "function refreshDuplicateGroup(details,key)" in script
    assert "refreshDuplicateGroup(details,key);" in script
    assert "window.matchMedia('(max-width: 900px)').matches" in script
    assert "toggleGroupOpen" not in script
    assert "duplicate-inspector" in script
    assert "duplicate-actions" in script
    assert "function syncGroupCheckbox" in script
    assert "input.indeterminate=false" in script
    assert "group.querySelectorAll('.group-items .duplicate-check')" in script
    show_match_body = script.split("async function showMatch", 1)[1].split("function setPreviewClear", 1)[0]
    assert "selectedMatches" not in show_match_body
    assert "批量已选 ${state.selectedMatches.size} 条" in script
    assert "/duplicates/recycle-preview" in script
    assert "当前没有批量勾选，将只处理正在预览记录中的文件" in script
    assert "Linux 服务端将直接永久删除这些内容" in script
    assert "confirm_permanent:deletionIsPermanent()" in script
    assert "删除 A（${deletionModeLabel()}）" in script
    assert "openIncrementalPicker" in script
    assert "browseIncrementalPath" in script
    assert "openProjectActionPicker" in script
    assert "browseProjectActionPath" in script
    assert "commitProjectActionPicker" in script
    assert "sort_by:picker.sortBy" in script
    assert "order:picker.sortOrder" in script
    assert "创建时间" in script
    assert "修改时间" in script
    assert "projectActionEntryMeta" in script
    assert "promptPaths" not in script
    assert "选择当前整个文件夹" in script
    assert "data.files||[]" in script
    # Backticks inside the settings template literal are interpreted as
    # JavaScript delimiters and previously caused `media is not defined`.
    assert "容器路径 `/media`" not in script
    assert "<code>/media</code>" in script
    assert "<code>/incoming</code>" in script
    # Native modal dialogs use the browser top layer, so the toast must be
    # moved inside the active dialog rather than relying on z-index alone.
    assert "document.querySelectorAll('dialog[open]')" in script
    assert "host.appendChild(element)" in script
    assert "nameInput.focus()" in script


def test_web_shell_uses_content_fingerprint_and_disables_stale_cache(tmp_path: Path) -> None:
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    client = TestClient(create_api_app(services))

    page = client.get("/")
    assert page.status_code == 200
    assert "__ASSET_VERSION__" not in page.text
    assert "/assets/app.js?v=" in page.text and "/assets/app.css?v=" in page.text
    assert page.headers["cache-control"].startswith("no-store")

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert asset.headers["cache-control"].startswith("no-store")

    version = client.app.state.web_asset_version
    for name in ("uploads.js", "workspace.js"):
        assert f"/assets/{name}?v={version}" in page.text
        script = client.get(f"/assets/{name}")
        assert script.status_code == 200 and script.headers["cache-control"].startswith("no-store")
    assert client.get("/assets/media-scan.svg").headers["content-type"].startswith("image/svg+xml")
    assert 'id="local-files" type="file" multiple' in page.text
    assert 'id="local-folder" type="file" webkitdirectory' in page.text
