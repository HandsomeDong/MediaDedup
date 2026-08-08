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
