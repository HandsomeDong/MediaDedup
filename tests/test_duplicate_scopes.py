from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mediadedup.api.server import create_api_app
from mediadedup.platform import normalize_path
from mediadedup.runtime import create_services


def _seed_scoped_matches(tmp_path: Path, count: int = 2505):
    services = create_services(data_root=tmp_path / "data", bootstrap_path=tmp_path / "bootstrap.toml")
    root = tmp_path / "媒体"; root.mkdir()
    project_id = services.database.create_project("分页项目", root)
    root_id = services.database.upsert_root(root, normalize_path(root), "scope-test")
    job_id = services.database.create_job("project_full", [root], project_id=project_id)
    with services.database.transaction() as con:
        con.execute("""INSERT INTO media_item(root_id,path,normalized_path,media_type,extension,scan_status)
            VALUES (?,?,?,?,?,'featured')""", (root_id, str(root / "A" / "left.jpg"),
                                                 normalize_path(root / "A" / "left.jpg"),
                                                 "image", ".jpg"))
        left_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
        for index in range(count):
            path = root / f"B{index % 5}" / f"right-{index:05d}.jpg"
            con.execute("""INSERT INTO media_item(root_id,path,normalized_path,media_type,extension,scan_status)
                VALUES (?,?,?,?,?,'featured')""", (root_id, str(path), normalize_path(path), "image", ".jpg"))
            right_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
            con.execute("""INSERT INTO duplicate_match
                (left_media_id,right_media_id,similarity,similarity_level,duplicate_type,evidence)
                VALUES (?,?,?,?,?,?)""", (left_id, right_id, .95, "same_source", "resize", f"row {index}"))
            match_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
            con.execute("""INSERT INTO project_duplicate_match
                (project_id,duplicate_match_id,source_job_id,source_kind) VALUES (?,?,?,'project_full')""",
                (project_id, match_id, job_id))
    return services, project_id


def _add_scoped_video_match(services, project_id: int, root: Path) -> None:
    with services.database.transaction() as con:
        root_id = int(con.execute("SELECT root_id FROM scan_project WHERE id=?", (project_id,)).fetchone()[0])
        job_id = int(con.execute("SELECT id FROM scan_job WHERE project_id=?", (project_id,)).fetchone()[0])
        ids = []
        for name in ("left.mp4", "right.mp4"):
            path = root / "Videos" / name
            con.execute("""INSERT INTO media_item(root_id,path,normalized_path,media_type,extension,scan_status)
                VALUES (?,?,?,?,?,'featured')""", (root_id, str(path), normalize_path(path), "video", ".mp4"))
            ids.append(int(con.execute("SELECT last_insert_rowid()").fetchone()[0]))
        con.execute("""INSERT INTO duplicate_match
            (left_media_id,right_media_id,similarity,similarity_level,duplicate_type,evidence)
            VALUES (?,?,?,?,?,?)""", (*ids, .96, "same_source", "transcode", "video row"))
        match_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
        con.execute("""INSERT INTO project_duplicate_match
            (project_id,duplicate_match_id,source_job_id,source_kind) VALUES (?,?,?,'project_full')""",
            (project_id, match_id, job_id))


def test_scoped_duplicate_keyset_pages_are_complete_and_stable(tmp_path: Path) -> None:
    services, project_id = _seed_scoped_matches(tmp_path)
    client = TestClient(create_api_app(services))
    query = f"scope_type=project&scope_id={project_id}&limit=1000"

    first = client.get(f"/api/v1/duplicate-results?{query}").json()
    second = client.get(f"/api/v1/duplicate-results?{query}&snapshot={first['snapshot']}&"
                        f"cursor={first['next_cursor']}&loaded_before=1000").json()
    third = client.get(f"/api/v1/duplicate-results?{query}&snapshot={first['snapshot']}&"
                       f"cursor={second['next_cursor']}&loaded_before=2000").json()

    ids = [item["id"] for page in (first, second, third) for item in page["items"]]
    assert first["total_count"] == 2505 and first["loaded_count"] == 1000
    assert second["loaded_count"] == 2000 and third["loaded_count"] == 2505
    assert third["has_more"] is False
    assert len(ids) == len(set(ids)) == 2505
    assert ids == sorted(ids, reverse=True)


def test_default_page_size_is_100_and_media_type_filter_is_server_side(tmp_path: Path) -> None:
    services, project_id = _seed_scoped_matches(tmp_path, 150)
    root = Path(services.database.get_project(project_id)["path"])
    _add_scoped_video_match(services, project_id, root)
    client = TestClient(create_api_app(services))
    base = {"scope_type": "project", "scope_id": project_id}

    first = client.get("/api/v1/duplicate-results", params=base).json()
    images = client.get("/api/v1/duplicate-results", params={**base, "media_type": "image"}).json()
    videos = client.get("/api/v1/duplicate-results", params={**base, "media_type": "video"}).json()

    assert len(first["items"]) == first["loaded_count"] == 100
    assert first["total_count"] == 151 and first["has_more"] is True
    assert images["total_count"] == 150 and {item["media_type"] for item in images["items"]} == {"image"}
    assert videos["total_count"] == 1 and videos["items"][0]["media_type"] == "video"

    video_groups = client.get(
        "/api/v1/duplicate-folder-groups", params={**base, "media_type": "video"}
    ).json()
    assert video_groups["total_count"] == 1
    assert video_groups["items"][0]["media_type"] == "video"


def test_folder_groups_are_server_aggregated_and_scope_clear_isolated(tmp_path: Path) -> None:
    services, project_id = _seed_scoped_matches(tmp_path, 25)
    client = TestClient(create_api_app(services))
    groups = client.get(
        f"/api/v1/duplicate-folder-groups?scope_type=project&scope_id={project_id}&limit=2"
    ).json()
    assert groups["total_count"] == 5 and len(groups["items"]) == 2
    group = groups["items"][0]
    details = client.get(
        f"/api/v1/duplicate-folder-groups/{group['key']}/items?"
        f"scope_type=project&scope_id={project_id}&limit=1000"
    ).json()
    assert details["total_count"] == 5
    resolved = client.post("/api/v1/duplicate-folder-groups/resolve", json={
        "scope_type": "project", "scope_id": project_id, "group_keys": [group["key"]],
    }).json()
    assert resolved["count"] == 5

    cleared = client.request("DELETE", "/api/v1/duplicate-results", json={
        "scope_type": "project", "scope_id": project_id,
    }).json()
    assert cleared == {"unlinked": 25, "deleted": 25}
    scopes = client.get("/api/v1/duplicate-scopes").json()
    assert scopes["projects"][0]["total_count"] == 0


def test_folder_group_default_page_contains_100_groups_not_100_matches(tmp_path: Path) -> None:
    services, project_id = _seed_scoped_matches(tmp_path, 150)
    root = Path(services.database.get_project(project_id)["path"])
    with services.database.transaction() as con:
        rows = con.execute("""SELECT r.id FROM duplicate_match d
            JOIN media_item r ON r.id=d.right_media_id ORDER BY d.id""").fetchall()
        for index, row in enumerate(rows):
            path = root / f"unique-folder-{index:03d}" / f"right-{index:03d}.jpg"
            con.execute("UPDATE media_item SET path=?,normalized_path=? WHERE id=?",
                        (str(path), normalize_path(path), int(row["id"])))

    client = TestClient(create_api_app(services))
    groups = client.get("/api/v1/duplicate-folder-groups", params={
        "scope_type": "project", "scope_id": project_id,
    }).json()

    assert groups["total_count"] == 150
    assert groups["loaded_count"] == len(groups["items"]) == 100
    assert groups["has_more"] is True
    assert sum(group["count"] for group in groups["items"]) == 100


def test_scoped_results_and_folder_groups_follow_relocated_project(tmp_path: Path) -> None:
    services, project_id = _seed_scoped_matches(tmp_path, 5)
    with services.database.connect() as con:
        job_id = int(con.execute(
            "SELECT id FROM scan_job WHERE project_id=?", (project_id,)).fetchone()[0])
        media = con.execute("SELECT id,path FROM media_item ORDER BY id").fetchall()
    for row in media:
        services.database.link_project_media(project_id, int(row["id"]), job_id,
                                             Path(row["path"]))
    services.database.update_job(job_id, "completed")
    new_root = tmp_path / "relocated"; new_root.mkdir()
    services.database.update_project_path(project_id, new_root)
    client = TestClient(create_api_app(services))

    results = client.get(
        "/api/v1/duplicate-results",
        params={"scope_type": "project", "scope_id": project_id, "limit": 10},
    ).json()
    assert all(Path(item["left_path"]).is_relative_to(new_root)
               and Path(item["right_path"]).is_relative_to(new_root)
               for item in results["items"])
    groups = client.get(
        "/api/v1/duplicate-folder-groups",
        params={"scope_type": "project", "scope_id": project_id, "limit": 10},
    ).json()
    assert all(Path(item["left_folder"]).is_relative_to(new_root)
               and Path(item["right_folder"]).is_relative_to(new_root)
               for item in groups["items"])
