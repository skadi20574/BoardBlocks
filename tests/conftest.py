from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import store
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Every project file, storage index, folder file and EDA workspace used by
    # a test lives in this tmp_path; nothing is written to the real data dir.
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(store, "FOLDERS_FILE", tmp_path / "folders.json")
    monkeypatch.setattr(store, "PROJECT_INDEX_FILE", tmp_path / "project_locations.json")
    monkeypatch.setattr(store, "EDA_DESIGN_ROOT", tmp_path / "eda_designs")
    store._CACHE.clear()
    with TestClient(app) as c:
        yield c
    store._CACHE.clear()
    store._DELETED.clear()
