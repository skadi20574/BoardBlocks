from __future__ import annotations

import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from .demo import DEFAULT_DESCRIPTION, STAGES, make_project_payload, now_iso

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PROJECTS_DIR = DATA_DIR / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
FOLDERS_FILE = DATA_DIR / "folders.json"

_LOCK = threading.RLock()
_CACHE: dict[str, dict[str, Any]] = {}
# A deleted project id must never be resurrected by an in-flight run/chat that
# still holds the old dict and calls save_project() after the delete.
_DELETED: set[str] = set()


def _safe_id(project_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", project_id or ""):
        raise ValueError("invalid project id")
    return project_id


def _path(project_id: str) -> Path:
    return PROJECTS_DIR / f"{_safe_id(project_id)}.json"


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(project: dict[str, Any]) -> None:
    path = _path(project["id"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    _CACHE[project["id"]] = project


def list_projects() -> list[dict[str, Any]]:
    with _LOCK:
        projects: list[dict[str, Any]] = []
        for path in sorted(PROJECTS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                p = _read(path)
            except Exception:
                continue
            projects.append(
                {
                    "id": p["id"],
                    "name": p.get("name", "未命名"),
                    "mode": p.get("mode", "beginner"),
                    "status": p.get("status", "draft"),
                    "current_stage": p.get("current_stage", "intake"),
                    "updated_at": p.get("updated_at", ""),
                    "created_at": p.get("created_at", ""),
                    "demo": p.get("demo", True),
                    "folder_id": p.get("folder_id") or None,
                    "stage_count": len(p.get("stages", [])),
                    "artifact_count": sum(len(v) for v in (p.get("artifacts") or {}).values()),
                }
            )
        return projects


def get_project(project_id: str) -> dict[str, Any] | None:
    with _LOCK:
        if project_id in _DELETED:
            return None
        if project_id in _CACHE:
            return _CACHE[project_id]
        try:
            path = _path(project_id)
        except ValueError:
            return None
        if not path.exists():
            return None
        project = _read(path)
        _CACHE[project_id] = project
        return project


def save_project(project: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        if str(project.get("id") or "") in _DELETED:
            return project
        project["updated_at"] = now_iso()
        _write(project)
        return project


def new_project(name: str, mode: str, description: str) -> dict[str, Any]:
    project_id = "prj_" + uuid.uuid4().hex[:12]
    description = (description or DEFAULT_DESCRIPTION).strip() or DEFAULT_DESCRIPTION
    payload = make_project_payload(project_id, name, mode, description, fill_artifacts=False)
    # New projects start at the first stage; the demo payload is a completed
    # reference used for seeding and tests only.
    for stage in payload["stages"]:
        stage["status"] = "pending"
        stage["artifacts"] = []
    payload["artifacts"] = {}
    payload["status"] = "draft"
    payload["current_stage"] = "intake"
    payload["running"] = False
    payload["messages"] = [
        {
            "role": "assistant",
            "content": (
                f"收到。你要做的是：{description[:160]}\n\n"
                "我会先把它拆成需求、主控、IO、电源、选型、原理图、PCB、制造包和上电测试。"
                "当前先跑到原理图：选型查 datasheet，原理图生成逻辑 netlist 和检查结果。"
            ),
            "at": now_iso(),
        }
    ]
    return save_project(payload)


def reset_for_run(project: dict[str, Any]) -> None:
    project["artifacts"] = {}
    project["status"] = "running"
    project["running"] = True
    project.pop("active_agent", None)
    project.pop("mcu_choice_result", None)
    project.pop("pending_mcu", None)
    stats = project.setdefault("stats", {})
    stats["steps"] = 0
    stats["tok_per_s"] = None
    stats["cache_hit"] = None
    stats.setdefault("started_at", now_iso())
    for stage in project["stages"]:
        stage["status"] = "pending"
        stage["artifacts"] = []


def seed_demo() -> dict[str, Any]:
    with _LOCK:
        existing = list_projects()
        if existing:
            return get_project(existing[0]["id"]) or {}
        project_id = "prj_demo_esp32s3"
        payload = make_project_payload(
            project_id,
            "ESP32-S3 环境监测板",
            "beginner",
            DEFAULT_DESCRIPTION,
        )
        keep = {"intake", "mcu", "io", "power", "sourcing", "schematic"}
        payload["status"] = "done"
        payload["current_stage"] = "schematic"
        payload["demo"] = True
        payload["stats"] = {
            "rounds": 1,
            "steps": len(keep),
            "tokens": None,
            "tok_per_s": None,
            "cache_hit": None,
            "started_at": now_iso(),
        }
        payload["stages"] = [
            {
                **stage,
                "status": "done" if stage["id"] in keep else "pending",
                "artifacts": [a["id"] for a in payload["artifacts"].get(stage["id"], [])] if stage["id"] in keep else [],
            }
            for stage in STAGES
        ]
        payload["artifacts"] = {k: v for k, v in payload["artifacts"].items() if k in keep}
        return save_project(payload)


# --- project folders / CRUD -------------------------------------------------
# Folders live in one JSON file.  A project without a folder_id is in the root,
# so every pre-existing project keeps working unchanged.


FOLDER_NAME_MAX = 60


def _clean_folder_name(name: str) -> str:
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    if not text:
        raise ValueError("folder name is required")
    if len(text) > FOLDER_NAME_MAX:
        text = text[:FOLDER_NAME_MAX].rstrip()
    if not text:
        raise ValueError("folder name is required")
    return text


def _read_folders_locked() -> list[dict[str, Any]]:
    try:
        raw = json.loads(FOLDERS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception:
        return []
    rows = raw.get("folders") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    folders: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in rows:
        if not isinstance(item, dict):
            continue
        folder_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", folder_id or "") or not name or folder_id in seen:
            continue
        seen.add(folder_id)
        parent = item.get("parent_id")
        folders.append(
            {
                "id": folder_id,
                "name": name[:FOLDER_NAME_MAX],
                "parent_id": str(parent) if parent else None,
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or ""),
            }
        )
    return folders


def _write_folders_locked(folders: list[dict[str, Any]]) -> None:
    FOLDERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FOLDERS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"folders": folders}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(FOLDERS_FILE)


def _project_rows_locked() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in PROJECTS_DIR.glob("*.json"):
        try:
            data = _read(path)
        except Exception:
            continue
        rows.append(data)
    return rows


def list_folders() -> list[dict[str, Any]]:
    with _LOCK:
        folders = _read_folders_locked()
        counts: dict[str, int] = {}
        for project in _project_rows_locked():
            folder_id = str(project.get("folder_id") or "")
            if folder_id:
                counts[folder_id] = counts.get(folder_id, 0) + 1
        return [{**folder, "project_count": counts.get(folder["id"], 0)} for folder in folders]


def get_folder(folder_id: str) -> dict[str, Any] | None:
    target = str(folder_id or "").strip()
    if not target:
        return None
    with _LOCK:
        return next((folder for folder in _read_folders_locked() if folder["id"] == target), None)


def create_folder(name: str, parent_id: str | None = None) -> tuple[dict[str, Any], bool]:
    """Create a folder. Returns ``(folder, created)``.

    A duplicate name under the same parent returns the existing folder instead
    of silently creating a second one with the same label.
    """
    clean = _clean_folder_name(name)
    parent = str(parent_id or "").strip() or None
    with _LOCK:
        folders = _read_folders_locked()
        if parent and not any(folder["id"] == parent for folder in folders):
            raise ValueError("parent folder not found")
        for folder in folders:
            if folder["name"].casefold() == clean.casefold() and folder["parent_id"] == parent:
                return folder, False
        folder_id = "fld_" + uuid.uuid4().hex[:8]
        while any(folder["id"] == folder_id for folder in folders):
            folder_id = "fld_" + uuid.uuid4().hex[:8]
        now = now_iso()
        folder = {
            "id": folder_id,
            "name": clean,
            "parent_id": parent,
            "created_at": now,
            "updated_at": now,
        }
        folders.append(folder)
        _write_folders_locked(folders)
        return folder, True


def rename_project(project_id: str, name: str) -> dict[str, Any] | None:
    clean = re.sub(r"\s+", " ", str(name or "")).strip()
    if not clean:
        raise ValueError("project name is required")
    clean = clean[:80].strip()
    if not clean:
        raise ValueError("project name is required")
    with _LOCK:
        project = get_project(project_id)
        if not project:
            return None
        project["name"] = clean
        save_project(project)
        return project


def delete_project(project_id: str) -> bool:
    """Delete one project JSON (and its cache entry) only.

    Folder metadata, settings, datasheets and other projects are untouched;
    the caller may separately remove that project's own EDA workspace.
    """
    with _LOCK:
        try:
            path = _path(project_id)
        except ValueError:
            return False
        existed = path.exists() or project_id in _CACHE
        _CACHE.pop(project_id, None)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return False
        _DELETED.add(project_id)
        return existed


def move_project(project_id: str, folder_id: str | None) -> dict[str, Any] | None:
    target = str(folder_id or "").strip() or None
    with _LOCK:
        if target and not any(folder["id"] == target for folder in _read_folders_locked()):
            raise ValueError("folder not found")
        project = get_project(project_id)
        if not project:
            return None
        if target:
            project["folder_id"] = target
        else:
            project.pop("folder_id", None)
        save_project(project)
        return project
