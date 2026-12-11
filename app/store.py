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

_LOCK = threading.RLock()
_CACHE: dict[str, dict[str, Any]] = {}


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
                    "demo": p.get("demo", True),
                    "stage_count": len(p.get("stages", [])),
                    "artifact_count": sum(len(v) for v in (p.get("artifacts") or {}).values()),
                }
            )
        return projects


def get_project(project_id: str) -> dict[str, Any] | None:
    with _LOCK:
        if project_id in _CACHE:
            return _CACHE[project_id]
        path = _path(project_id)
        if not path.exists():
            return None
        project = _read(path)
        _CACHE[project_id] = project
        return project


def save_project(project: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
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
