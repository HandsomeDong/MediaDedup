"""Regression coverage for project picker deletion, isolated from the host's media."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from threading import Event

from fastapi.testclient import TestClient
import pytest

from mediadedup.api.server import create_api_app
from mediadedup.platform import normalize_path
from mediadedup.services.recycle_bin import RecycleBinService, deletion_version


def register(db, project_id, root, path, *, legacy=False, available=True):
    relative = None if legacy else str(path.relative_to(root))
    key = None if legacy else os.path.normcase(relative)
    with db.transaction() as con:
        mid = con.execute("""INSERT INTO media_item(path, normalized_path, media_type, extension)
                             VALUES(?,?, 'image', '.jpg')""", (str(path), normalize_path(path))).lastrowid
        con.execute("""INSERT INTO scan_project_media
                     (project_id, media_id, relative_path, normalized_relative_path, is_available)
                     VALUES (?,?,?,?,?)""", (project_id, mid, relative, key, available))
    return mid


def test_indexed_folder_respects_boundaries_and_legacy_records(database, tmp_path):
    root = tmp_path / "project"
    folder = root / "相册_100%[1]"
    folder.mkdir(parents=True)
    pid = database.create_project("folder", root)
    current = folder / "a.jpg"
    current.touch()
    register(database, pid, root, current)
    register(database, pid, root, folder / "nested" / "missing.jpg", available=False)
    register(database, pid, root, folder / "old.jpg", legacy=True)
    keep = [register(database, pid, root, root / (folder.name + "-backup") / "a.jpg"),
            register(database, pid, root, root / (folder.name + "2") / "b.jpg", legacy=True),
            register(database, pid, root, root / "相册A100x[1]" / "other.jpg")]
    moved = []
    rb = RecycleBinService(database, lambda path: moved.append(Path(path)))
    result = rb.recycle_project_paths(pid, [current, folder, folder])
    assert moved == [folder]
    assert (result.moved_targets, result.deleted_media_records) == (1, 3)
    with closing(database.connect()) as con:
        assert [row[0] for row in con.execute("SELECT id FROM media_item ORDER BY id")] == keep


def test_project_delete_uses_current_relative_path_after_relocation(database, tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    pid = database.create_project("relocated", old)
    original = register(database, pid, old, old / "a.jpg")
    unrelated = register(database, pid, old, old / "b.jpg")
    # A stored absolute path may be stale. Only a missing relative path
    # permits fallback to an absolute path.
    with database.transaction() as con:
        con.execute("UPDATE media_item SET normalized_path=? WHERE id=?",
                    (normalize_path(new / "a.jpg"), unrelated))
    database.update_project_path(pid, new)
    fresh = new / "a.jpg"
    fresh.touch()
    rb = RecycleBinService(database, lambda _: None)
    assert rb.recycle_project_paths(pid, [fresh]).deleted_media_records == 1
    assert database.project_has_media(pid, unrelated)
    assert not database.project_has_media(pid, original)


def test_folder_database_cleanup_rolls_back_all_chunks_on_error(database, tmp_path):
    pid = database.create_project("chunked", tmp_path)
    folder = tmp_path / "album"
    folder.mkdir()
    with database.transaction() as con:
        con.execute("""WITH RECURSIVE numbers(i) AS
                     (SELECT 1 UNION ALL SELECT i+1 FROM numbers WHERE i < 501)
                     INSERT INTO media_item (id,path,normalized_path,media_type,extension)
                     SELECT i,'p'||i,'p'||i,'image','.jpg' FROM numbers""")
        prefix = folder.name + os.sep
        con.execute("""INSERT INTO scan_project_media(project_id,media_id,relative_path,normalized_relative_path)
                     SELECT ?,id,?||path,?||normalized_path FROM media_item""", (pid, prefix, prefix))
        con.execute("""CREATE TRIGGER stop_last BEFORE DELETE ON media_item
                     WHEN (SELECT count(*) FROM media_item)=1
                     BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
    rb = RecycleBinService(database, lambda _: None)
    with pytest.raises(RuntimeError, match="媒体库清理失败"):
        rb.recycle_project_paths(pid, [folder])
    assert database.get_project(pid)["total_count"] == 501
    with database.transaction() as con:
        con.execute("DROP TRIGGER stop_last")
    assert rb.recycle_project_paths(pid, [folder]).deleted_media_records == 501


def test_single_legacy_and_unindexed_file_are_valid_targets(database, tmp_path):
    pid = database.create_project("legacy", tmp_path)
    old, new = tmp_path / "旧图.jpg", tmp_path / "unscanned.jpg"
    old.touch()
    new.touch()
    register(database, pid, tmp_path, old, legacy=True)
    moved = []
    rb = RecycleBinService(database, lambda path: moved.append(Path(path)))
    result = rb.recycle_project_paths(pid, [old, new])
    assert result.deleted_media_records == 1
    assert moved == [old, new]


def test_project_deletion_has_constant_connection_count(database, tmp_path, monkeypatch):
    pid = database.create_project("scale", tmp_path)
    target = tmp_path / "photo.jpg"
    target.touch()
    register(database, pid, tmp_path, target)
    with database.transaction() as con:
        con.execute("""WITH RECURSIVE numbers(i) AS
                     (SELECT 1 UNION ALL SELECT i+1 FROM numbers WHERE i < 100000)
                     INSERT INTO media_item (id,path,normalized_path,media_type,extension)
                     SELECT i+1,'photo'||i,'photo'||i,'image','.jpg' FROM numbers""")
        con.execute("""INSERT INTO scan_project_media(project_id,media_id,relative_path,normalized_relative_path)
                     SELECT ?,id,path,normalized_path FROM media_item WHERE id>1""", (pid,))
    raw = database.connect
    connections = []
    statements = []

    def connect():
        con = raw()
        con.set_trace_callback(statements.append)
        connections.append(con)
        return con

    monkeypatch.setattr(database, "connect", connect)
    monkeypatch.setattr(database, "resolve_media_path", lambda *_: pytest.fail("per-member lookup"))
    rb = RecycleBinService(database, lambda _: None)
    assert rb.recycle_project_paths(pid, [target]).deleted_media_records == 1
    assert len(connections) <= 6
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    with closing(raw()) as con:
        plans = [row[3] for sql in statements if "normalized_relative_path" in sql
                 for row in con.execute("EXPLAIN QUERY PLAN " + sql)]
    assert any("idx_project_media_relative_path" in row for row in plans)
    assert not any(row.startswith("SCAN ") for row in plans)
    assert database.get_project(pid)["total_count"] == 100000


@pytest.mark.parametrize("replacement", ["file", "directory"])
def test_same_name_replacement_during_lookup_is_not_removed(database, tmp_path, monkeypatch, replacement):
    pid = database.create_project("swap", tmp_path)
    source = tmp_path / "target.jpg"
    source.write_bytes(b"original")
    mid = register(database, pid, tmp_path, source)
    lookup = database.project_deletion_ids

    def replace_after_lookup(*args, **kwargs):
        ids = lookup(*args, **kwargs)
        source.rename(tmp_path / "original.jpg")
        if replacement == "file":
            source.write_bytes(b"different")
        else:
            source.mkdir()
            (source / "untouched").touch()
        return ids

    monkeypatch.setattr(database, "project_deletion_ids", replace_after_lookup)
    rb = RecycleBinService(database, lambda _: pytest.fail("stale request touched a replacement"))
    with pytest.raises(RuntimeError, match="已变化"):
        rb.recycle_project_paths(pid, [source])
    assert source.exists() and database.project_has_media(pid, mid)


def test_refuse_symlink_within_project(database, tmp_path):
    pid = database.create_project("links", tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    media = real / "a.jpg"
    media.touch()
    link = tmp_path / "link"
    if os.name == "nt":
        # A directory junction is a reparse point and does not require
        # Windows developer mode or the symlink creation privilege.
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    else:
        link.symlink_to(real, target_is_directory=True)
    rb = RecycleBinService(database, lambda _: pytest.fail("followed a link"))
    for target in (link, link / media.name):
        with pytest.raises(ValueError, match="链接"):
            rb.recycle_project_paths(pid, [target])


def test_concurrent_parent_and_child_conflict_but_unrelated_file_can_proceed(database, tmp_path):
    pid = database.create_project("parallel", tmp_path)
    folder = tmp_path / "parent"
    folder.mkdir()
    child = folder / "x.jpg"
    other = tmp_path / "other.jpg"
    child.touch()
    other.touch()
    started, release = Event(), Event()
    calls = []

    def hold(path):
        calls.append(Path(path))
        if Path(path) == child:
            started.set()
            assert release.wait(8)

    rb = RecycleBinService(database, hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(rb.recycle_project_paths, pid, [child])
        try:
            assert started.wait(5)
            for conflict in (child, folder):
                with pytest.raises(RuntimeError, match="重复提交"):
                    rb.recycle_project_paths(pid, [conflict])
            rb.recycle_project_paths(pid, [other])
        finally:
            release.set()
        assert job.result().moved_targets == 1
    assert calls == [child, other]


def test_partial_failure_refreshes_stats_and_releases_reservations(database, tmp_path):
    pid = database.create_project("partial", tmp_path)
    one, two = tmp_path / "a.jpg", tmp_path / "b.jpg"
    for path in (one, two):
        path.touch()
        register(database, pid, tmp_path, path)
    database.refresh_project_stats(pid)
    blocked = {str(two)}

    def trash(path):
        if path in blocked:
            raise PermissionError("denied")

    rb = RecycleBinService(database, trash)
    with pytest.raises(RuntimeError, match="denied"):
        rb.recycle_project_paths(pid, [one, two])
    assert database.get_project(pid)["total_count"] == 1
    blocked.clear()
    assert rb.recycle_project_paths(pid, [two]).deleted_media_records == 1
    assert database.get_project(pid)["total_count"] == 0


def test_http_confirmation_and_stale_browser_selection(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    target = root / "one.jpg"
    target.write_bytes(b"old")
    app = create_api_app(data_root=tmp_path / "data", bootstrap_path=tmp_path / "boot.toml")
    svc = app.state.services
    pid = svc.database.create_project("web", root)
    register(svc.database, pid, root, target)
    removed = []
    svc.recycle_bin.permanent_delete = True
    monkeypatch.setattr(svc.recycle_bin, "_remove", lambda p, **_: removed.append(p))
    base = f"/api/v1/projects/{pid}"
    with TestClient(app) as client:
        listing = client.get(base + "/browse", params={"path": str(root)}).json()
        version = listing["files"][0]["deletion_version"]
        def post(payload):
            return client.post(base + "/recycle-paths", json=payload)

        body = {"paths": [str(target)], "confirm_permanent": True}
        assert post(body).status_code == 409
        body["expected_versions"] = [version]
        assert post({**body, "confirm_permanent": False}).status_code == 409
        target.rename(root / "saved.jpg")
        assert post(body).status_code == 409
        target.write_bytes(b"replacement")
        assert post(body).status_code == 409
        assert not removed
        body["expected_versions"] = [deletion_version(target.stat())]
        assert post(body).json() == {"moved_targets": 1, "deleted_media_records": 1}
        assert removed == [target]


def test_directory_selection_binds_current_folder_and_rejects_changed_listing(tmp_path, monkeypatch):
    root = tmp_path / "root"
    folder = root / "album"
    folder.mkdir(parents=True)
    app = create_api_app(data_root=tmp_path / "data", bootstrap_path=tmp_path / "boot.toml")
    svc = app.state.services
    pid = svc.database.create_project("folder", root)
    base = f"/api/v1/projects/{pid}"
    svc.recycle_bin.permanent_delete = True
    removed = []
    monkeypatch.setattr(svc.recycle_bin, "_remove", lambda p, *, directory: removed.append((p, directory)))
    with TestClient(app) as client:
        listing = client.get(base + "/browse", params={"path": str(root)}).json()
        version = listing["directories"][0]["deletion_version"]
        assert client.get(base + "/browse", params={"path": str(folder)}).json()["deletion_version"] == version
        body = {"paths": [str(folder)], "confirm_permanent": True, "expected_versions": [version]}
        folder.rename(root / "kept")
        folder.mkdir()
        assert client.post(base + "/recycle-paths", json=body).status_code == 409
        assert not removed
        body["expected_versions"] = [deletion_version(folder.stat())]
        assert client.post(base + "/recycle-paths", json=body).status_code == 200
        assert removed == [(folder, True)]
