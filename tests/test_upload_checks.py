from __future__ import annotations

import asyncio
import io
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.requests import ClientDisconnect, Request

from conftest import make_video
from mediadedup.api.server import create_api_app
from mediadedup.api.upload_checks import _receive
from mediadedup.runtime import create_services
from mediadedup.services.scanner import ScanService
from mediadedup.services.upload_checks import IDLE_SECONDS, UploadBatch, UploadError

BASE = "/api/v1/upload-checks"
BINARY = {"Content-Type": "application/octet-stream"}


@pytest.fixture
def services(tmp_path):
    return create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")


@pytest.fixture
def client(services):
    with TestClient(create_api_app(services)) as client:
        yield client


def start(client, count=2, project_id=None, within=True):
    response = client.post(BASE, json={"file_count": count, "project_id": project_id, "compare_within": within})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def send(client, token, index, content, extension=".png"):
    return client.post(f"{BASE}/{token}/files/{index}", params={"extension": extension},
                       headers=BINARY, content=content)


def project(services, root, media):
    root.mkdir()
    shutil.copyfile(media, root / media.name)
    project_id = services.database.create_project(root.name, root)
    ScanService(services.database, services.config).scan_project(project_id)
    return project_id


def snapshot(services):
    with services.database.connect() as con:
        return list(con.iterdump())


def test_upload_only_queries_chosen_project_after_relocation(client, services, source_image, tmp_path):
    original = source_image.read_bytes()
    first = project(services, tmp_path / "项目一", source_image)
    second = project(services, tmp_path / "项目二", source_image)
    moved = tmp_path / "移位"
    (tmp_path / "项目一").rename(moved)
    services.database.update_project_path(first, moved)
    # Simulate the index of a file above full_hash_small_mb.
    with services.database.transaction() as con:
        con.execute("UPDATE media_item SET full_hash=NULL")
    before = snapshot(services)
    token = start(client, 1, first)
    response = send(client, token, 0, original, ".PNG")
    assert response.status_code == 200, response.text
    assert response.json()["cleaned"] and response.headers["cache-control"].startswith("no-store")
    match, = response.json()["matches"]
    assert match["level"] == "exact" and Path(match["path"]) == moved / source_image.name
    assert match["project_id"] == first
    preview = f"/api/v1/media/{match['media_id']}/content"
    assert client.get(preview, params={"project_id": first}).content == original
    assert client.get(preview, params={"project_id": second}).status_code == 404
    assert not list(services.layout.temp.iterdir())
    assert not list(services.layout.thumbnails.iterdir())
    assert (moved / source_image.name).read_bytes() == source_image.read_bytes() == original
    assert snapshot(services) == before
    assert services.uploads.active_count() == 0


def test_folder_compares_across_files_after_each_copy_disappears(client, services, source_image):
    before = snapshot(services)
    token = start(client, 4)
    raw = source_image.read_bytes()
    assert send(client, token, 1, raw).status_code == 409  # Enforce one ordered stream.
    assert send(client, token, 0, raw).json()["matches"] == []
    assert not list(services.layout.temp.iterdir())
    broken = send(client, token, 1, b"invalid png")
    assert broken.status_code == 422 and "mediadedup-" not in broken.text
    assert not list(services.layout.temp.iterdir())
    copy, = send(client, token, 2, raw).json()["matches"]
    assert copy["level"] == "exact" and copy["file_index"] == 0 and "path" not in copy
    altered = io.BytesIO()
    with Image.open(source_image) as image:
        image.resize((320, 210)).save(altered, "JPEG", quality=85)
    similar = send(client, token, 3, altered.getvalue(), ".jpg").json()["matches"]
    assert {m["file_index"] for m in similar} == {0, 2}
    assert all(m["level"] != "exact" and m["similarity"] >= .8 for m in similar)
    assert not list(services.layout.temp.iterdir())
    assert snapshot(services) == before and source_image.read_bytes() == raw
    assert send(client, token, 4, raw).status_code == 410


def test_many_copies_respect_the_upload_candidate_budget(client, services, source_image):
    services.config.matching.image_candidate_limit = 2
    token = start(client, 6)
    for i in range(6):
        response = send(client, token, i, source_image.read_bytes())
        assert response.status_code == 200
        result = response.json()
        assert result.get("candidate_limit_reached", False) == (i >= 2)
        assert len(result["matches"]) == min(i, 2)
        assert all(match["level"] == "exact" and match["file_index"] < i for match in result["matches"])
        assert result["cleaned"] and not list(services.layout.temp.iterdir())
    assert services.uploads.active_count() == 0


def test_scope_and_file_safety(client, services, source_image, tmp_path, monkeypatch):
    assert client.post(BASE, json={"file_count": 1}).status_code == 400
    assert client.post(BASE, json={"project_id": 999, "file_count": 1}).status_code == 404
    empty = services.database.create_project("empty", tmp_path)
    assert client.post(BASE, json={"project_id": empty, "file_count": 1}).status_code == 409
    assert client.post(BASE, json={"file_count": 10001}).status_code == 422
    assert client.post(BASE, json={"file_count": 2, "compare_within": False}).status_code == 400
    raw = source_image.read_bytes()
    token = start(client, 5)
    assert send(client, token, 0, raw, "../a.jpg").status_code == 415
    assert send(client, token, 1, raw, ".txt").status_code == 415
    assert send(client, token, 2, b"").status_code == 422
    monkeypatch.setattr("mediadedup.api.upload_checks.MAX_IMAGE_BYTES", 10)
    assert send(client, token, 3, raw).status_code == 413
    assert send(client, token, 4, iter([b"12345", b"678901"])).status_code == 413
    assert not list(services.layout.temp.iterdir())
    assert source_image.read_bytes() == raw


def test_mixed_scope_and_isolated_sessions(client, services, source_image, tmp_path):
    project_id = project(services, tmp_path / "图库", source_image)
    raw = source_image.read_bytes()
    combined = start(client, 2, project_id)
    isolated = start(client, 2, project_id, within=False)
    for token in (combined, isolated):
        assert len(send(client, token, 0, raw).json()["matches"]) == 1
    assert len(send(client, combined, 1, raw).json()["matches"]) == 2
    assert len(send(client, isolated, 1, raw).json()["matches"]) == 1
    assert services.uploads.active_count() == 0


def test_cancel_failure_expiry_and_retry_only_touch_owned_copies(client, services, source_image, monkeypatch):
    raw = source_image.read_bytes()
    unrelated = services.layout.temp / "keep.jpg"
    unrelated.write_bytes(raw)
    token = start(client)
    assert send(client, token, 0, raw).status_code == 200
    assert client.delete(f"{BASE}/{token}").status_code == 204
    assert send(client, token, 1, raw).status_code == 410
    token = start(client)
    services.uploads._batches[token].last_used -= IDLE_SECONDS + 1
    services.uploads.maintain()
    assert not services.uploads.active_count()

    def fail(*_args):
        raise RuntimeError("analysis interrupted")

    with monkeypatch.context() as scoped:
        scoped.setattr(UploadBatch, "compare", fail)
        token = start(client)
        assert send(client, token, 0, raw).status_code == 500
        assert list(services.layout.temp.iterdir()) == [unrelated]
        client.delete(f"{BASE}/{token}")
    original_unlink = Path.unlink

    def locked(path, **kwargs):
        if path.suffix == ".upload":
            raise PermissionError()
        return original_unlink(path, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", locked)
        token = start(client)
        failed = send(client, token, 0, raw)
        assert failed.status_code == 500 and "重试" in failed.text and "cleaned" not in failed.json()
        client.delete(f"{BASE}/{token}")
    services.uploads.maintain()
    assert list(services.layout.temp.iterdir()) == [unrelated]
    assert source_image.read_bytes() == unrelated.read_bytes() == raw
    with pytest.raises(UploadError):
        services.uploads._remove_copy(source_image)


def test_startup_cleans_only_abandoned_server_copies(services):
    root = services.layout.temp
    abandoned = root / ("mediadedup-" + "a" * 32 + ".upload")
    keep = [root / "family.mov", root / "other.upload", root / "mediadedup-hello.upload"]
    for path in [abandoned, *keep]:
        path.write_bytes(b"sentinel")
    with TestClient(create_api_app(services)):
        assert not abandoned.exists()
        assert all(path.read_bytes() == b"sentinel" for path in keep)


def test_disconnect_mid_stream_closes_handle_and_removes_partial_file(services):
    calls = 0

    async def receive():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": b"partial" * 4096, "more_body": True}
        copy, = services.layout.temp.iterdir()
        assert copy.suffix == ".upload" and copy.stat().st_size > 0
        return {"type": "http.disconnect"}

    request = Request({"type": "http", "headers": [(b"content-type", b"application/octet-stream")]}, receive)
    batch_id = services.uploads.start(None, True, 2)
    with services.uploads.claim(batch_id, 0) as batch, pytest.raises(ClientDisconnect):
        asyncio.run(_receive(request, services.uploads, batch, ".mp4"))
    assert calls == 2 and not list(services.layout.temp.iterdir())
    services.uploads.cancel(batch_id)


def test_cancel_during_analysis_releases_only_this_session(client, services, source_image, monkeypatch):
    started = threading.Event()
    token = start(client)
    other = start(client)
    raw = source_image.read_bytes()
    assert send(client, other, 0, raw).json()["matches"] == []

    def wait_for_cancel(batch, path, extension):
        assert path.parent == services.layout.temp and path.read_bytes() == raw
        started.set()
        assert batch.cancelled.wait(timeout=5)
        batch.checkpoint()

    with monkeypatch.context() as scoped, ThreadPoolExecutor(max_workers=1) as pool:
        scoped.setattr(UploadBatch, "_features", wait_for_cancel)
        running = pool.submit(send, client, token, 0, raw)
        assert started.wait(timeout=5)
        assert send(client, token, 0, raw).status_code == 409
        assert client.delete(f"{BASE}/{token}").status_code == 204
        assert running.result(timeout=5).status_code == 409
    assert not list(services.layout.temp.iterdir())
    assert send(client, other, 1, raw).json()["matches"][0]["level"] == "exact"
    assert source_image.read_bytes() == raw and services.uploads.active_count() == 0


def test_unmatched_is_not_an_error(client, services, tmp_path, source_image):
    project_id = project(services, tmp_path / "项目", source_image)
    token = start(client, 1, project_id)
    data = io.BytesIO()
    Image.new("RGB", (60, 400), "black").save(data, "PNG")
    result = send(client, token, 0, data.getvalue())
    assert result.status_code == 200 and result.json() == {"file_index": 0, "matches": [], "cleaned": True}
    assert not list(services.layout.temp.iterdir())


def test_low_disk_space_and_unreadable_video_do_not_leave_copies(
        client, services, monkeypatch, source_image):
    token = start(client)
    with monkeypatch.context() as scoped:
        disk = shutil.disk_usage(services.layout.temp)
        scoped.setattr("mediadedup.api.upload_checks.shutil.disk_usage", lambda path: disk._replace(free=1))
        response = send(client, token, 0, iter([source_image.read_bytes()]))
        assert response.status_code == 507 and services.uploads.active_count() == 0
    assert not list(services.layout.temp.iterdir())
    token = start(client)
    assert send(client, token, 0, b"corrupt video", ".mp4").status_code == 422
    assert not list(services.layout.temp.iterdir())
    assert send(client, token, 1, source_image.read_bytes()).status_code == 200
    assert services.uploads.active_count() == 0


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg unavailable")
def test_video_upload_matches_without_persisting_media(client, services, tmp_path):
    video = tmp_path / "外部 视频.mp4"
    make_video(video, duration=1)
    raw = video.read_bytes()
    project_id = project(services, tmp_path / "视频", video)
    before = snapshot(services)
    token = start(client, 2, project_id)
    for i in range(2):
        response = send(client, token, i, raw, ".mp4")
        assert response.status_code == 200, response.text
        matches = response.json()["matches"]
        assert len(matches) == i + 1 and all(match["level"] == "exact" for match in matches)
        assert not list(services.layout.temp.iterdir())
    assert video.read_bytes() == raw and snapshot(services) == before
