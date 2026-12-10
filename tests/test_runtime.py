from __future__ import annotations

from app.demo import make_project_payload
from app.runtime import build


def test_runtime_exposes_model_session_and_permissions() -> None:
    project = make_project_payload("prj_runtime", "test", "beginner", "ESP32-S3 I2C OLED")
    project["stats"] = {"rounds": 2, "steps": 8, "tokens": 1200, "tok_per_s": 18.5, "cache_hit": 42.0}
    data = build(project)
    assert data["model"]["target"] == "DeepSeek-V4.1-Flash"
    assert data["model"]["effort"] == "Max"
    assert data["session"]["rounds"] == 2
    assert data["session"]["steps"] == 8
    assert data["session"]["tok_per_s"] == 18.5
    assert 0 <= data["session"]["context_percent"] <= 100
    assert any(p["id"] == "eda.write" and p["status"] == "planned" for p in data["permissions"])
    assert "api_key" not in str(data)
