from __future__ import annotations

from app.main import _pending_mcu_view


def test_explicit_pending_mcu_null_hides_stale_artifact() -> None:
    pending = {"requested": {"mpn": "X"}, "candidates": []}
    project = {
        "pending_mcu": None,
        "artifacts": {"schematic": [{"content": {"pending_mcu": pending}}]},
    }
    assert _pending_mcu_view(project) is None
    project.pop("pending_mcu")
    assert _pending_mcu_view(project) == pending


def test_health_and_root(client) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["app"] == "BoardBlocks"
    assert "eda" in body
    assert client.get("/").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_settings_are_public_safe(client) -> None:
    settings = client.get("/api/settings").json()
    assert "api_key" not in settings
    assert "has_key" in settings
    assert settings["reasoning_effort"] in {"max", "high", "low", "off"}
    assert settings["effort_label"] in {"Max", "High", "Low", "Off"}


def test_model_list_is_public_safe(client) -> None:
    result = client.get("/api/models?provider=demo").json()
    assert result["ok"] is True
    assert result["provider"] == "demo"
    assert result["models"]
    assert "api_key" not in result
    assert ".json" not in str(result)


def test_create_project(client) -> None:
    response = client.post(
        "/api/projects",
        json={
            "name": "API test board",
            "mode": "beginner",
            "description": "ESP32-S3 I2C OLED 50x50",
        },
    )
    assert response.status_code == 200
    project = response.json()
    assert project["status"] == "draft"
    assert project["stages"][0]["status"] == "pending"
    assert project["runtime"]["model"]["target"] == "DeepSeek-V4.1-Flash"
    assert project["runtime"]["model"]["effort"] in {"Max", "High", "Low", "Off"}
    assert project["runtime"]["model"]["reasoning_effort"] in {"max", "high", "low", "off"}
    detail = client.get(f"/api/projects/{project['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == "API test board"
