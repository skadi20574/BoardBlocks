from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import store
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    store._CACHE.clear()
    with TestClient(app) as c:
        yield c
    store._CACHE.clear()
