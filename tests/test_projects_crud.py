from __future__ import annotations

import pytest

from app import store


@pytest.fixture
def api(client, tmp_path, monkeypatch):
    # Folders are stored outside data/projects; isolate them per test.
    monkeypatch.setattr(store, "FOLDERS_FILE", tmp_path / "folders.json")
    return client


def _create(api, name: str = "CRUD board", description: str = "ESP32-S3 最小系统板") -> dict:
    response = api.post(
        "/api/projects",
        json={"name": name, "mode": "beginner", "description": description},
    )
    assert response.status_code == 200
    return response.json()


def test_folders_create_list_and_duplicate(api) -> None:
    empty = api.get("/api/folders").json()
    assert empty["ok"] is True
    assert empty["folders"] == []

    created = api.post("/api/folders", json={"name": "比赛项目"}).json()
    assert created["ok"] is True
    assert created["created"] is True
    folder = created["folder"]
    assert folder["id"].startswith("fld_")
    assert folder["name"] == "比赛项目"

    listed = api.get("/api/folders").json()
    assert [row["id"] for row in listed["folders"]] == [folder["id"]]
    assert listed["folders"][0]["project_count"] == 0

    duplicate = api.post("/api/folders", json={"name": "  比赛项目  "}).json()
    assert duplicate["created"] is False
    assert duplicate["folder"]["id"] == folder["id"]


def test_folder_name_validation(api) -> None:
    response = api.post("/api/folders", json={"name": "   "})
    assert response.status_code == 422


def test_rename_project(api) -> None:
    project = _create(api)
    response = api.post(f"/api/projects/{project['id']}/rename", json={"name": "智能浇花系统"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["project"]["name"] == "智能浇花系统"
    assert api.get(f"/api/projects/{project['id']}").json()["name"] == "智能浇花系统"
    # Renaming never changes identity or stage data.
    assert body["project"]["id"] == project["id"]
    assert len(body["project"]["stages"]) == 9


def test_rename_rejects_blank_name(api) -> None:
    project = _create(api)
    response = api.post(f"/api/projects/{project['id']}/rename", json={"name": "   "})
    assert response.status_code == 422


def test_move_project_between_folder_and_root(api) -> None:
    project = _create(api)
    folder = api.post("/api/folders", json={"name": "工作"}).json()["folder"]

    moved = api.post(f"/api/projects/{project['id']}/move", json={"folder_id": folder["id"]})
    assert moved.status_code == 200
    assert moved.json()["project"]["folder_id"] == folder["id"]
    rows = api.get("/api/projects").json()
    row = next(item for item in rows if item["id"] == project["id"])
    assert row["folder_id"] == folder["id"]
    assert api.get("/api/folders").json()["folders"][0]["project_count"] == 1

    cleared = api.post(f"/api/projects/{project['id']}/move", json={"folder_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["project"]["folder_id"] is None
    assert api.get("/api/folders").json()["folders"][0]["project_count"] == 0


def test_move_to_unknown_folder_is_rejected(api) -> None:
    project = _create(api)
    response = api.post(f"/api/projects/{project['id']}/move", json={"folder_id": "fld_missing"})
    assert response.status_code == 422


def test_existing_projects_without_folder_are_root(api) -> None:
    project = _create(api)
    assert "folder_id" not in project or project.get("folder_id") is None
    rows = api.get("/api/projects").json()
    row = next(item for item in rows if item["id"] == project["id"])
    assert row["folder_id"] is None


def test_delete_project_does_not_touch_other_projects_or_folders(api) -> None:
    keep = _create(api, "保留项目")
    doomed = _create(api, "删除项目")
    folder = api.post("/api/folders", json={"name": "存档"}).json()["folder"]
    api.post(f"/api/projects/{keep['id']}/move", json={"folder_id": folder["id"]})

    response = api.delete(f"/api/projects/{doomed['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["deleted"] == doomed["id"]
    assert api.get(f"/api/projects/{doomed['id']}").status_code == 404
    assert api.get(f"/api/projects/{keep['id']}").status_code == 200
    folders = api.get("/api/folders").json()["folders"]
    assert [row["id"] for row in folders] == [folder["id"]]
    assert folders[0]["project_count"] == 1
    assert store.get_folder(folder["id"]) is not None


def test_delete_running_project_is_refused(api) -> None:
    project = _create(api)
    live = store.get_project(project["id"])
    live["running"] = True
    store.save_project(live)
    response = api.delete(f"/api/projects/{project['id']}")
    assert response.status_code == 409
    assert store.get_project(project["id"]) is not None


def test_deleted_project_is_not_resurrected_by_inflight_save(api) -> None:
    project = _create(api)
    live = store.get_project(project["id"])
    assert api.delete(f"/api/projects/{project['id']}").status_code == 200
    # An in-flight chat/run may still hold the old dict; saving it must not
    # recreate the deleted project file.
    store.save_project(live)
    assert store.get_project(project["id"]) is None
    assert api.get(f"/api/projects/{project['id']}").status_code == 404


def test_delete_missing_project_is_404(api) -> None:
    assert api.delete("/api/projects/prj_missing").status_code == 404
    assert api.post("/api/projects/prj_missing/rename", json={"name": "x"}).status_code == 404
    assert api.post("/api/projects/prj_missing/move", json={"folder_id": None}).status_code == 404


def test_malformed_project_id_is_404_not_500(api) -> None:
    assert api.get("/api/projects/bad%20id").status_code == 404
    assert api.delete("/api/projects/bad%20id").status_code == 404
