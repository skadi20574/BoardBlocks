from __future__ import annotations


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
    detail = client.get(f"/api/projects/{project['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == "API test board"
