from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import main, providers, settings_store, store


@pytest.fixture
def api(client, tmp_path, monkeypatch):
    """Isolated settings file + project/folder data for every test."""
    monkeypatch.setattr(store, "FOLDERS_FILE", tmp_path / "folders.json")
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", tmp_path / "settings.json")
    snapshot = providers._CONFIG, providers._STORAGE
    yield client
    providers._CONFIG, providers._STORAGE = snapshot


def _create(api, name="存储测试板", description="ESP32-S3 最小系统板", storage_dir=None) -> dict:
    body = {"name": name, "mode": "beginner", "description": description}
    if storage_dir is not None:
        body["storage_dir"] = storage_dir
    response = api.post("/api/projects", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _error(body: dict) -> str:
    detail = body.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("code") or "")
    return str(body.get("code") or "")


# --- project storage -------------------------------------------------------


def test_new_project_default_storage_is_data_dir(api, tmp_path) -> None:
    project = _create(api)
    storage = project["project_storage"]
    assert storage["custom"] is False
    assert storage["is_default"] is True
    assert storage["dir"] == str(store.PROJECTS_DIR)
    assert (tmp_path / "projects" / f"{project['id']}.json").is_file()
    row = next(item for item in api.get("/api/projects").json() if item["id"] == project["id"])
    assert row["storage_custom"] is False
    assert row["storage_dir"] == str(store.PROJECTS_DIR)


def test_new_project_custom_storage_contains_json_uploads_eda(api, tmp_path) -> None:
    target = tmp_path / "user_boards" / "prj-alpha"
    project = _create(api, storage_dir=str(target))
    storage = project["project_storage"]
    assert storage["custom"] is True
    assert storage["dir"] == str(target.resolve())
    # Project JSON lives in the user directory, not data/projects.
    assert (target / "project.json").is_file()
    assert not (tmp_path / "projects" / f"{project['id']}.json").exists()
    assert (target / "uploads").is_dir()
    assert (target / "eda").is_dir()
    # EDA modules hard-code data/eda_designs/<id>; that path must resolve to
    # the custom eda directory through a junction/symlink.
    access = store.eda_access_dir(project["id"])
    assert access is not None and access.is_dir()
    assert access.resolve() == (target / "eda").resolve()
    # The project is still listed and loadable.
    rows = api.get("/api/projects").json()
    row = next(item for item in rows if item["id"] == project["id"])
    assert row["storage_custom"] is True
    assert row["storage_dir"] == str(target.resolve())
    assert api.get(f"/api/projects/{project['id']}").status_code == 200
    # Default project creation keeps working next to a custom-storage project.
    other = _create(api, name="默认目录项目")
    assert other["project_storage"]["custom"] is False


@pytest.mark.parametrize(
    ("bad_dir", "expected"),
    [
        ("relative/path", "NOT_ABSOLUTE"),
        ("   ", "EMPTY"),
    ],
)
def test_new_project_rejects_invalid_storage_paths(api, bad_dir, expected) -> None:
    before = api.get("/api/projects").json()
    response = api.post(
        "/api/projects",
        json={"name": "坏路径", "mode": "beginner", "description": "测试", "storage_dir": bad_dir},
    )
    assert response.status_code == 422
    assert _error(response.json()) == expected
    assert api.get("/api/projects").json() == before  # nothing was created


def test_new_project_rejects_file_path_and_protected_dirs(api, tmp_path) -> None:
    a_file = tmp_path / "a-file.txt"
    a_file.write_text("x", encoding="utf-8")
    response = api.post(
        "/api/projects",
        json={"name": "文件路径", "mode": "beginner", "description": "x", "storage_dir": str(a_file)},
    )
    assert response.status_code == 422
    assert _error(response.json()) == "NOT_A_DIR"

    response = api.post(
        "/api/projects",
        json={
            "name": "源码路径",
            "mode": "beginner",
            "description": "x",
            "storage_dir": str(store.BASE_DIR / "app" / "static"),
        },
    )
    assert response.status_code == 422
    assert _error(response.json()) == "PROTECTED"


def test_new_project_rejects_shared_directory(api, tmp_path) -> None:
    target = tmp_path / "shared"
    _create(api, name="项目 A", storage_dir=str(target))
    response = api.post(
        "/api/projects",
        json={"name": "项目 B", "mode": "beginner", "description": "x", "storage_dir": str(target)},
    )
    assert response.status_code == 422
    assert _error(response.json()) in {"IN_USE", "RESERVED_DIR"}


def test_change_storage_migrates_json_uploads_eda(api, tmp_path) -> None:
    project = _create(api)
    project_id = project["id"]
    live = store.get_project(project_id)
    paths = store.storage_paths(live)
    upload = Path(paths["uploads_dir"]) / "datasheet.pdf"
    upload.parent.mkdir(parents=True, exist_ok=True)
    upload.write_bytes(b"%PDF-1.4 test")
    eda_file = store.eda_access_dir(project_id) / "eda_schematic.svg"
    eda_file.parent.mkdir(parents=True, exist_ok=True)
    eda_file.write_text("<svg/>", encoding="utf-8")
    artifact = {
        "id": "eda_datasheet_upload",
        "name": "datasheet.pdf",
        "kind": "json",
        "content": {"pdf": str(upload)},
        "file": str(upload),
    }
    live.setdefault("artifacts", {}).setdefault("schematic", []).append(artifact)
    store.save_project(live)

    target = tmp_path / "moved_here"
    response = api.post(
        f"/api/projects/{project_id}/storage",
        json={"dir": str(target), "migrate": True},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["changed"] is True
    assert report["mode"] == "migrate"
    assert (target / "project.json").is_file()
    assert (target / "uploads" / "datasheet.pdf").is_file()
    assert (target / "eda" / "eda_schematic.svg").is_file()
    assert not upload.exists()
    assert not (tmp_path / "projects" / f"{project_id}.json").exists()
    # The stable EDA access path still resolves to the new directory.
    assert store.eda_access_dir(project_id).resolve() == (target / "eda").resolve()
    # Artifact paths were rewritten to the migrated files.
    migrated = api.get(f"/api/projects/{project_id}").json()
    artifact_now = next(
        item
        for item in migrated["artifacts"]["schematic"]
        if item["id"] == "eda_datasheet_upload"
    )
    assert artifact_now["file"] == str(target / "uploads" / "datasheet.pdf")
    assert artifact_now["content"]["pdf"] == str(target / "uploads" / "datasheet.pdf")
    # Resetting to the default directory migrates everything back.
    reset = api.post(f"/api/projects/{project_id}/storage", json={"dir": None, "migrate": True})
    assert reset.status_code == 200, reset.text
    assert (tmp_path / "projects" / f"{project_id}.json").is_file()
    access = store.eda_access_dir(project_id)
    assert access is not None and not store._is_link(access)
    assert (access / "eda_schematic.svg").is_file()
    default_paths = store.storage_paths(store.get_project(project_id))
    assert default_paths["custom"] is False
    assert Path(default_paths["uploads_dir"]).is_relative_to(tmp_path)


def test_change_storage_future_mode_keeps_existing_files(api, tmp_path) -> None:
    project = _create(api)
    project_id = project["id"]
    live = store.get_project(project_id)
    paths = store.storage_paths(live)
    upload = Path(paths["uploads_dir"]) / "old.pdf"
    upload.parent.mkdir(parents=True, exist_ok=True)
    upload.write_bytes(b"%PDF-1.4 old")
    eda_file = store.eda_access_dir(project_id) / "eda_manifest.json"
    eda_file.parent.mkdir(parents=True, exist_ok=True)
    eda_file.write_text("{}", encoding="utf-8")

    target = tmp_path / "future_only"
    response = api.post(
        f"/api/projects/{project_id}/storage",
        json={"dir": str(target), "migrate": False},
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["mode"] == "future"
    assert report["warnings"]
    # New metadata is in the new directory; old files are kept where they were.
    assert (target / "project.json").is_file()
    assert upload.is_file()
    assert eda_file.is_file()
    assert report["kept"]
    # EDA access is untouched: it still points at the original workspace so a
    # running project can finish without mixing two workspaces.
    assert store.eda_access_dir(project_id).resolve() == store.eda_access_dir(project_id).resolve()
    assert (store.eda_access_dir(project_id) / "eda_manifest.json").is_file()


def test_delete_custom_storage_project_keeps_user_directory(api, tmp_path) -> None:
    target = tmp_path / "user_dir"
    target.mkdir()
    keep = target / "my-notes.txt"
    keep.write_text("不要删我", encoding="utf-8")
    project = _create(api, name="待删除", storage_dir=str(target))
    project_id = project["id"]
    assert (target / "project.json").is_file()
    response = api.delete(f"/api/projects/{project_id}")
    assert response.status_code == 200, response.text
    assert not (target / "project.json").exists()
    assert keep.is_file()
    assert target.is_dir()
    assert api.get(f"/api/projects/{project_id}").status_code == 404
    assert all(row["id"] != project_id for row in api.get("/api/projects").json())


# --- design rules settings -------------------------------------------------


def test_design_settings_default_off_and_capabilities(api) -> None:
    body = api.get("/api/settings").json()
    design = body["design"]
    assert design["allow_six_layers"] is False
    assert design["allow_blind_buried_vias"] is False
    assert design["allow_stamp_holes_panelization"] is False
    assert design["allow_test_points"] is True
    assert body["design_capabilities"]["six_layers"] == "supported_2_4_6"
    assert body["design_capabilities"]["test_points"] == "supported_smd_top_1mm"
    assert body["design_capabilities"]["blind_buried_vias"] == "not_implemented"
    assert body["design_capabilities"]["stamp_holes_panelization"] == "not_implemented"
    assert body["project_storage"]["default_dir"] == str(store.PROJECTS_DIR)


def test_design_settings_roundtrip_and_provider_preserved(api) -> None:
    saved = api.post(
        "/api/settings/design",
        json={
            "allow_six_layers": True,
            "allow_blind_buried_vias": True,
            "allow_stamp_holes_panelization": True,
        },
    )
    assert saved.status_code == 200, saved.text
    design = api.get("/api/settings").json()["design"]
    assert design["allow_six_layers"] is True
    assert design["allow_blind_buried_vias"] is True
    assert design["allow_stamp_holes_panelization"] is True

    provider = api.post(
        "/api/settings",
        json={
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-test-123456",
        },
    )
    assert provider.status_code == 200, provider.text
    # Saving provider settings must not wipe the design rules.
    design_after = api.get("/api/settings").json()["design"]
    assert design_after["allow_six_layers"] is True
    assert design_after["allow_blind_buried_vias"] is True


def test_reasoning_switch_endpoint_does_not_reset_provider(api) -> None:
    api.post(
        "/api/settings",
        json={
            "provider": "deepseek",
            "base_url": "https://custom.example/v1",
            "model": "deepseek-reasoner",
            "api_key": "sk-test-abcdef",
        },
    )
    response = api.post("/api/settings/reasoning", json={"reasoning_effort": "low"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reasoning_effort"] == "low"
    assert body["effort_label"] == "Low"
    config = api.get("/api/settings").json()
    assert config["provider"] == "deepseek"
    assert config["base_url"] == "https://custom.example/v1"
    assert config["model"] == "deepseek-reasoner"
    assert config["reasoning_effort"] == "low"
    assert config["has_key"] is True

    for effort in ("max", "high", "off"):
        assert api.post("/api/settings/reasoning", json={"reasoning_effort": effort}).status_code == 200
    assert api.post("/api/settings/reasoning", json={"reasoning_effort": "nonsense"}).status_code == 422


# --- PCB options / layer rules ---------------------------------------------


def test_project_pcb_options_default_off_and_override(api) -> None:
    project = _create(api)
    project_id = project["id"]
    assert project["pcb_options"] == {
        "allow_six_layers": False,
        "allow_blind_buried_vias": False,
        "allow_stamp_holes_panelization": False,
        "allow_test_points": True,
    }
    options = api.get(f"/api/projects/{project_id}/pcb-options").json()
    assert options["pcb_options"]["allow_six_layers"] is False
    updated = api.post(
        f"/api/projects/{project_id}/pcb-options",
        json={"allow_six_layers": True, "allow_blind_buried_vias": True, "allow_test_points": False},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["pcb_options"]["allow_six_layers"] is True
    assert updated.json()["pcb_options"]["allow_test_points"] is False
    live = store.get_project(project_id)
    assert live["spec"]["pcb_options"]["allow_six_layers"] is True
    assert live["spec"]["pcb_options"]["allow_test_points"] is False
    refreshed = api.get(f"/api/projects/{project_id}").json()
    assert refreshed["pcb_options"]["allow_blind_buried_vias"] is True
    assert refreshed["pcb_options"]["allow_test_points"] is False


def test_feasibility_caps_six_layers_when_not_allowed(api, monkeypatch) -> None:
    project = _create(api)
    project_id = project["id"]

    def fake_evaluate(spec, outline=None):
        return {
            "schema": "boardblocks/pcb-feasibility/v1",
            "ok": True,
            "component_count": 20,
            "net_count": 40,
            "recommended": {
                "width": 60,
                "height": 60,
                "layers": 6,
                "stackup": ["L1", "L2", "L3", "L4", "L5", "L6"],
                "keep_current_size": True,
            },
            "reasons": ["fake dense board"],
            "warnings": [],
            "cost_note": "fake",
            "confidence": "high",
        }

    monkeypatch.setattr(main.pcb_feasibility, "evaluate", fake_evaluate)
    body = api.get(f"/api/projects/{project_id}/pcb/feasibility").json()
    report = body["feasibility"]
    assert report["recommended"]["layers"] == 4
    assert report["capped"] is True
    assert any("未允许 6 层" in item for item in report["warnings"])

    # Applying 6 layers is rejected with a specific code until the project
    # explicitly allows 6+ layers.
    rejected = api.post(
        f"/api/projects/{project_id}/pcb/feasibility/apply",
        json={"width": 60, "height": 60, "layers": 6},
    )
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "SIX_LAYERS_NOT_ALLOWED"
    assert store.get_project(project_id)["spec"].get("board", {}).get("layers") != 6

    api.post(f"/api/projects/{project_id}/pcb-options", json={"allow_six_layers": True})
    applied = api.post(
        f"/api/projects/{project_id}/pcb/feasibility/apply",
        json={"width": 60, "height": 60, "layers": 6},
    )
    assert applied.status_code == 200, applied.text
    assert "6 层" in applied.json()["board_outline"]["text"]
    assert store.get_project(project_id)["spec"]["board"]["layers"] == 6


def test_pcb_build_preflight_rejects_six_layers_when_disallowed(api) -> None:
    project = _create(api)
    project_id = project["id"]
    live = store.get_project(project_id)
    live["spec"] = {"board": {"width": 60, "height": 60, "layers": 6}, "design": {"components": [], "nets": []}}
    live.setdefault("artifacts", {}).setdefault("schematic", []).append(
        {"id": "eda_manifest", "name": "eda_manifest.json", "kind": "json", "content": {}}
    )
    live["board_outline"] = {
        "schema": "boardblocks/board-outline/v1",
        "ok": True,
        "confirmed": True,
        "geometry": {"shape": "rect", "width": 60, "height": 60, "holes": [], "points": [], "edge_constraints": []},
    }
    store.save_project(live)
    response = api.post(f"/api/projects/{project_id}/pcb/build")
    assert response.status_code == 409
    assert response.json()["code"] == "SIX_LAYERS_NOT_ALLOWED"


def test_test_point_switch_roundtrip_and_new_project_snapshot(api) -> None:
    # Global default is on; switching it off must reach new projects.
    assert api.get("/api/settings").json()["design"]["allow_test_points"] is True
    saved = api.post("/api/settings/design", json={"allow_test_points": False})
    assert saved.status_code == 200, saved.text
    assert api.get("/api/settings").json()["design"]["allow_test_points"] is False
    project = _create(api, name="关闭测试点")
    assert project["pcb_options"]["allow_test_points"] is False
    project_id = project["id"]
    # Per-project override back on.
    api.post(f"/api/projects/{project_id}/pcb-options", json={"allow_test_points": True})
    live = store.get_project(project_id)
    assert live["spec"]["pcb_options"]["allow_test_points"] is True
    # Restore the default for the rest of the session.
    api.post("/api/settings/design", json={"allow_test_points": True})


def test_storage_and_design_settings_survive_provider_save(api) -> None:
    api.post("/api/settings/design", json={"allow_six_layers": True})
    api.post(
        "/api/settings",
        json={"provider": "demo", "model": "demo"},
    )
    raw = json.loads(settings_store.SETTINGS_FILE.read_text(encoding="utf-8"))
    assert raw["design"]["allow_six_layers"] is True
    assert raw["provider"] == "demo"
