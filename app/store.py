from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from .demo import DEFAULT_DESCRIPTION, STAGES, make_project_payload, now_iso

# --- data roots -------------------------------------------------------------
# ``BOARDBLOCKS_DATA_DIR`` lets tests and the Playwright harness run against a
# temporary data root without touching the user's real projects.  Production
# keeps the historical <repo>/data location.
DATA_DIR = Path(
    os.environ.get("BOARDBLOCKS_DATA_DIR") or (Path(__file__).resolve().parent.parent / "data")
).expanduser()
PROJECTS_DIR = DATA_DIR / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
FOLDERS_FILE = DATA_DIR / "folders.json"
# Only projects with a user-chosen storage directory are listed here.  Existing
# projects stay in ``data/projects/<id>.json`` and need no index entry.
PROJECT_INDEX_FILE = DATA_DIR / "project_locations.json"
EDA_DESIGN_ROOT = DATA_DIR / "eda_designs"

BASE_DIR = Path(__file__).resolve().parent.parent

STORAGE_SCHEMA = "boardblocks/project-storage/v1"
STORAGE_FILE_NAME = "project.json"
MAX_STORAGE_PATH = 240

_LOCK = threading.RLock()
_CACHE: dict[str, dict[str, Any]] = {}
# A deleted project id must never be resurrected by an in-flight run/chat that
# still holds the old dict and calls save_project() after the delete.
_DELETED: set[str] = set()


class StoragePathError(ValueError):
    """A user-supplied project storage directory was rejected.

    ``code`` is stable so the API/UI can show a specific reason instead of a
    generic 422, and ``path`` echoes what the user typed.
    """

    def __init__(self, code: str, message: str, path: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def _safe_id(project_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", project_id or ""):
        raise ValueError("invalid project id")
    return project_id


# --- storage index ----------------------------------------------------------


def _read_index_locked() -> dict[str, str]:
    try:
        raw = json.loads(PROJECT_INDEX_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception:  # noqa: BLE001 - a corrupt index must not break project use
        return {}
    rows = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(rows, dict):
        return {}
    clean: dict[str, str] = {}
    for project_id, path in rows.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", str(project_id or "")):
            continue
        text = str(path or "").strip()
        if not text:
            continue
        clean[str(project_id)] = text
    return clean


def _write_index_locked(index: dict[str, str]) -> None:
    PROJECT_INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROJECT_INDEX_FILE.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"version": 1, "projects": index}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(PROJECT_INDEX_FILE)


def _set_index_entry_locked(project_id: str, directory: Path | None) -> None:
    index = _read_index_locked()
    if directory is None:
        if project_id not in index:
            return
        index.pop(project_id, None)
    else:
        index[project_id] = str(directory)
    _write_index_locked(index)


def _custom_dir_for(project_id: str) -> Path | None:
    text = _read_index_locked().get(project_id)
    if not text:
        return None
    return Path(text)


def _project_path(project_id: str) -> Path:
    """Location of the project JSON: custom dir or legacy projects dir."""
    custom = _custom_dir_for(project_id)
    if custom is not None:
        return custom / STORAGE_FILE_NAME
    return PROJECTS_DIR / f"{_safe_id(project_id)}.json"


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(project: dict[str, Any]) -> None:
    project_id = str(project["id"])
    path = _project_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    if _custom_dir_for(project_id) is not None:
        _set_index_entry_locked(project_id, path.parent)
    _CACHE[project_id] = project


# --- storage layout helpers -------------------------------------------------


def is_custom_storage(project: dict[str, Any] | None) -> bool:
    if not project:
        return False
    storage = project.get("storage")
    return bool(isinstance(storage, dict) and storage.get("custom"))


def storage_dir(project: dict[str, Any] | None) -> Path:
    """Canonical project directory for a project dict (index is authoritative)."""
    if not project:
        return PROJECTS_DIR
    project_id = str(project.get("id") or "")
    custom = _custom_dir_for(project_id) if project_id else None
    if custom is not None:
        return custom
    storage = project.get("storage")
    if isinstance(storage, dict) and storage.get("custom") and storage.get("dir"):
        return Path(str(storage["dir"]))
    return PROJECTS_DIR


def eda_access_dir(project_id: str) -> Path | None:
    """Path the EDA modules hard-code as their workspace.

    ``app/eda_pcb.py``, ``app/eda_schematic.py`` and ``app/custom_part.py`` all
    use ``<repo>/data/eda_designs/<project_id>``.  For a project with a custom
    storage directory that path is a directory junction/symlink to
    ``<custom>/eda`` so every generator file (project, SVG, ERC, Gerber, PDF)
    lands in the user directory without editing the EDA modules.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return None
    return EDA_DESIGN_ROOT / project_id


def _is_link(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
    except OSError:
        pass
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    return False


def _link_target(path: Path) -> Path | None:
    try:
        return path.resolve()
    except OSError:
        return None


def _remove_link(path: Path) -> bool:
    """Remove a directory junction/symlink without touching its target."""
    if not _is_link(path):
        return False
    try:
        os.rmdir(path)
        return True
    except OSError:
        pass
    try:
        path.unlink()
        return True
    except OSError:
        return False


def _remove_tree(path: Path) -> bool:
    if not path.exists() and not _is_link(path):
        return False
    if _is_link(path):
        return _remove_link(path)
    try:
        shutil.rmtree(path)
        return True
    except OSError:
        return False


def _ensure_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path.is_dir()
    except OSError:
        return False


def eda_link_info(project_id: str) -> dict[str, Any]:
    access = eda_access_dir(project_id)
    if access is None:
        return {"ok": False, "access": "", "target": "", "kind": "invalid", "error": "invalid project id"}
    info: dict[str, Any] = {
        "ok": access.is_dir(),
        "access": str(access),
        "target": str(_link_target(access) or access),
        "kind": "junction" if _is_link(access) else ("directory" if access.is_dir() else "missing"),
        "error": "",
    }
    return info


def ensure_eda_access(project_id: str, target_dir: Path | None) -> dict[str, Any]:
    """Point ``data/eda_designs/<id>`` at ``target_dir`` or keep it a real dir.

    ``target_dir=None`` means "default layout": the workspace stays the real
    directory ``data/eda_designs/<id>``.  Returns a report; on failure the
    project keeps working in the default directory and the caller must show the
    reason instead of pretending the custom path is active.
    """
    access = eda_access_dir(project_id)
    if access is None:
        return {"ok": False, "kind": "invalid", "access": "", "target": "", "error": "invalid project id"}
    if target_dir is None:
        # Custom -> default: replace the junction with a real directory.
        if _is_link(access):
            resolved = _link_target(access)
            if not _remove_link(access):
                return {"ok": False, "kind": "junction", "access": str(access), "target": str(resolved or ""), "error": "LINK_BUSY"}
        if not _ensure_dir(access):
            return {"ok": False, "kind": "directory", "access": str(access), "target": str(access), "error": "MKDIR_FAILED"}
        return {"ok": True, "kind": "directory", "access": str(access), "target": str(access), "error": ""}
    _ensure_dir(EDA_DESIGN_ROOT.parent)
    if not _ensure_dir(target_dir):
        return {"ok": False, "kind": "directory", "access": str(access), "target": str(target_dir), "error": "MKDIR_FAILED"}
    if _is_link(access):
        resolved = _link_target(access)
        if resolved is not None and resolved == target_dir.resolve():
            return {"ok": True, "kind": "junction", "access": str(access), "target": str(target_dir), "error": ""}
        if not _remove_link(access):
            return {"ok": False, "kind": "junction", "access": str(access), "target": str(target_dir), "error": "LINK_BUSY"}
    elif access.exists():
        # A real directory already exists (legacy project); migration rejects
        # this earlier, so do not delete it silently.
        return {"ok": False, "kind": "directory", "access": str(access), "target": str(target_dir), "error": "EDA_DIR_NOT_EMPTY"}
    _ensure_dir(EDA_DESIGN_ROOT)
    try:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(access), str(target_dir)],
                capture_output=True,
                text=True,
                encoding="gbk",
                errors="replace",
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "kind": "junction",
                    "access": str(access),
                    "target": str(target_dir),
                    "error": (proc.stderr or proc.stdout or "mklink failed").strip()[:200],
                }
        else:
            os.symlink(target_dir, access, target_is_directory=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "kind": "junction", "access": str(access), "target": str(target_dir), "error": type(exc).__name__}
    return {"ok": True, "kind": "junction", "access": str(access), "target": str(target_dir), "error": ""}


def storage_paths(project: dict[str, Any] | None) -> dict[str, Any]:
    """Return every physical directory the project owns.

    The API and UI use this instead of guessing paths so the reported layout is
    exactly what the generators write.
    """
    if not project:
        raise ValueError("project is required")
    project_id = _safe_id(str(project.get("id") or ""))
    custom = is_custom_storage(project)
    root = storage_dir(project) if custom else PROJECTS_DIR
    access = eda_access_dir(project_id)
    assert access is not None
    eda_link = _is_link(access)
    eda_target = (root / "eda") if custom else None
    if custom:
        # Prefer the link target (physically active directory).  Before the
        # link exists use the intended <dir>/eda so callers can create it; if a
        # stale real directory occupies the access path, that is the fallback
        # the generators actually write to.
        if eda_link:
            eda_physical = _link_target(access)
        elif access.exists():
            eda_physical = access
        else:
            eda_physical = eda_target
        uploads = root / "uploads"
        project_file = root / STORAGE_FILE_NAME
        exports = (eda_physical or access) / "pcb_export"
        data_root = root
    else:
        eda_physical = _link_target(access) if eda_link else access
        uploads = DATA_DIR / "projects" / project_id / "uploads"
        project_file = PROJECTS_DIR / f"{project_id}.json"
        exports = access / "pcb_export"
        data_root = DATA_DIR
    return {
        "schema": STORAGE_SCHEMA,
        "custom": custom,
        "dir": str(root),
        "default_dir": str(PROJECTS_DIR),
        "project_file": str(project_file),
        "uploads_dir": str(uploads),
        "eda_access": str(access),
        "eda_dir": str(eda_physical or access),
        "eda_target": str(eda_target) if eda_target else "",
        "exports_dir": str(exports),
        "data_root": str(data_root),
        "eda_linked": eda_link,
        "exists": project_file.exists(),
    }


def storage_view(project: dict[str, Any] | None) -> dict[str, Any]:
    """Public storage metadata embedded in project payloads."""
    if not project:
        return {}
    paths = storage_paths(project)
    link = eda_link_info(str(project.get("id") or ""))
    return {
        "schema": STORAGE_SCHEMA,
        "custom": paths["custom"],
        "dir": paths["dir"],
        "default_dir": paths["default_dir"],
        "is_default": not paths["custom"],
        "project_file": paths["project_file"],
        "uploads_dir": paths["uploads_dir"],
        "eda_dir": paths["eda_dir"],
        "exports_dir": paths["exports_dir"],
        "eda_link": link,
        "eda_error": str(project.get("storage_eda_error") or ""),
        "exists": paths["exists"],
    }


# --- storage path validation ------------------------------------------------


_INVALID_WIN_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _path_object(raw: str) -> tuple[str, str]:
    text = str(raw or "").strip()
    if not text:
        raise StoragePathError("EMPTY", "请填写项目存储目录。", text)
    if len(text) > MAX_STORAGE_PATH:
        raise StoragePathError("TOO_LONG", f"路径过长（最多 {MAX_STORAGE_PATH} 个字符）。", text)
    expanded = os.path.expanduser(text)
    if not os.path.isabs(expanded):
        raise StoragePathError(
            "NOT_ABSOLUTE",
            "存储目录必须是绝对路径，例如 D:\\BoardBlocks\\我的项目。",
            text,
        )
    return text, expanded


def validate_storage_dir(raw: str, *, exclude_project_id: str | None = None) -> Path:
    """Validate and create a user-chosen project directory.

    Raises :class:`StoragePathError` with a stable ``code`` for every rejection:
    not absolute, illegal Windows characters, reserved device names, filesystem
    root or source tree, existing file, unwritable directory, path overlap with
    another project.  No directory is created before the checks pass.
    """
    text, expanded = _path_object(raw)
    if sys.platform == "win32":
        check = re.sub(r"^[A-Za-z]:", "", expanded)
        bad = _INVALID_WIN_CHARS.search(check)
        if bad:
            raise StoragePathError("INVALID_CHARS", f"路径包含非法字符：{bad.group(0)!r}。", text)
        for part in Path(expanded).parts[1:]:
            if part.rstrip(" .").casefold() in _RESERVED_NAMES:
                raise StoragePathError("RESERVED_NAME", f"「{part}」是 Windows 保留名称，不能作为目录。", text)
    try:
        target = Path(expanded).resolve()
    except OSError as exc:
        raise StoragePathError("UNRESOLVABLE", f"无法解析该路径：{type(exc).__name__}。", text) from exc
    if target == target.parent:
        raise StoragePathError("ROOT_DIR", "不能把磁盘根目录当作项目存储目录。", text)
    resolved_text = str(target)
    if len(resolved_text) > MAX_STORAGE_PATH:
        raise StoragePathError("TOO_LONG", f"解析后的路径过长（最多 {MAX_STORAGE_PATH} 个字符）。", text)
    # Never mix project payloads into app source / VCS internals.
    protected = [BASE_DIR / "app", BASE_DIR / ".git"]
    for item in protected:
        try:
            resolved_item = item.resolve()
        except OSError:
            continue
        if target == resolved_item or target.is_relative_to(resolved_item):
            raise StoragePathError("PROTECTED", "不能使用应用源码或版本库目录作为项目存储目录。", text)
    if target in {Path(PROJECTS_DIR).resolve(), Path(DATA_DIR).resolve(), Path(EDA_DESIGN_ROOT).resolve()}:
        raise StoragePathError("RESERVED_DIR", "该目录用于 BoardBlocks 内部数据，请另选一个目录。", text)
    if target.exists() and not target.is_dir():
        raise StoragePathError("NOT_A_DIR", "该路径已存在但不是目录。", text)
    other = _project_using_related(target, exclude_project_id)
    if other:
        raise StoragePathError("IN_USE", f"该目录已被项目「{other}」使用或与其嵌套，请另选目录。", text)
    existing_json = target / STORAGE_FILE_NAME
    if existing_json.is_file():
        raise StoragePathError(
            "IN_USE",
            "该目录已有 project.json（可能属于另一个 BoardBlocks 项目），请另选一个独立目录。",
            text,
        )
    if not _ensure_dir(target):
        raise StoragePathError("MKDIR_FAILED", "无法创建目录，请检查路径和权限。", text)
    probe = target / ".boardblocks-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise StoragePathError("NOT_WRITABLE", f"目录不可写：{type(exc).__name__}。", text) from exc
    return target


def _project_using_related(target: Path, exclude_project_id: str | None) -> str:
    """Return a project name when ``target`` overlaps another project's dir."""
    index = _read_index_locked()
    for project_id, dir_text in index.items():
        if project_id == exclude_project_id:
            continue
        try:
            other = Path(dir_text).resolve()
        except OSError:
            continue
        if target == other or target.is_relative_to(other) or other.is_relative_to(target):
            project = _CACHE.get(project_id) or {}
            return str(project.get("name") or project_id)
    return ""


# --- project CRUD -----------------------------------------------------------


def _project_row(project: dict[str, Any]) -> dict[str, Any]:
    try:
        view = storage_view(project)
    except Exception:  # noqa: BLE001 - storage metadata must never hide a project
        view = {}
    return {
        "id": project["id"],
        "name": project.get("name", "未命名"),
        "mode": project.get("mode", "beginner"),
        "status": project.get("status", "draft"),
        "current_stage": project.get("current_stage", "intake"),
        "updated_at": project.get("updated_at", ""),
        "created_at": project.get("created_at", ""),
        "demo": project.get("demo", True),
        "folder_id": project.get("folder_id") or None,
        "stage_count": len(project.get("stages", [])),
        "artifact_count": sum(len(v) for v in (project.get("artifacts") or {}).values()),
        "storage_dir": view.get("dir", ""),
        "storage_custom": bool(view.get("custom")),
        "storage_default": str(PROJECTS_DIR),
        "pcb_options": project.get("pcb_options") or {},
    }


def list_projects() -> list[dict[str, Any]]:
    with _LOCK:
        files: list[Path] = []
        if PROJECTS_DIR.is_dir():
            files.extend(PROJECTS_DIR.glob("*.json"))
        for dir_text in _read_index_locked().values():
            candidate = Path(dir_text) / STORAGE_FILE_NAME
            if candidate not in files:
                files.append(candidate)
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for path in sorted(
            [item for item in files if item.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            try:
                project = _read(path)
                project_id = str(project.get("id") or "")
                if not project_id or project_id in seen:
                    continue
                seen.add(project_id)
                rows.append(_project_row(project))
            except Exception:
                continue
        return rows


def get_project(project_id: str) -> dict[str, Any] | None:
    with _LOCK:
        if project_id in _DELETED:
            return None
        if project_id in _CACHE:
            return _CACHE[project_id]
        try:
            path = _project_path(project_id)
        except ValueError:
            return None
        if not path.exists() and _custom_dir_for(project_id) is not None:
            # The custom directory was removed behind our back; fall back to the
            # legacy location so the user can still see/repair the project.
            path = PROJECTS_DIR / f"{project_id}.json"
        if not path.exists():
            return None
        try:
            project = _read(path)
        except Exception:
            return None
        _CACHE[project_id] = project
        return project


def save_project(project: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        if str(project.get("id") or "") in _DELETED:
            return project
        project["updated_at"] = now_iso()
        _write(project)
        return project


def _apply_storage(project: dict[str, Any], target: Path | None) -> dict[str, Any]:
    """Set/clear the custom storage marker before the first save."""
    if target is None:
        project.pop("storage", None)
        return {}
    project["storage"] = {
        "schema": STORAGE_SCHEMA,
        "custom": True,
        "dir": str(target),
        "created_at": now_iso(),
    }
    return project["storage"]


def new_project(
    name: str,
    mode: str,
    description: str,
    storage_dir_path: str | None = None,
) -> dict[str, Any]:
    project, _link = new_project_with_link(name, mode, description, storage_dir_path)
    return project


def new_project_with_link(
    name: str,
    mode: str,
    description: str,
    storage_dir_path: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create a project; returns ``(project, eda_link_report)``.

    A custom ``storage_dir_path`` is validated before any file is written; on
    rejection the caller receives ``StoragePathError`` and no project exists.
    """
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
    target: Path | None = None
    link: dict[str, Any] = {}
    if storage_dir_path:
        target = validate_storage_dir(storage_dir_path)
        _apply_storage(payload, target)
        # Register before the first save so _project_path() writes into the
        # user directory instead of creating a stray data/projects file.
        _set_index_entry_locked(project_id, target)
    save_project(payload)
    if target is not None:
        paths = storage_paths(payload)
        _ensure_dir(Path(paths["uploads_dir"]))
        if paths["eda_target"]:
            _ensure_dir(Path(paths["eda_target"]))
            _ensure_dir(Path(paths["exports_dir"]))
        link = ensure_eda_access(project_id, Path(paths["eda_target"]))
        if not link.get("ok"):
            payload["storage_eda_error"] = str(link.get("error") or "EDA_LINK_FAILED")
            save_project(payload)
    return payload, link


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


# --- project storage migration ---------------------------------------------


def _rewrite_paths(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        for old, new in mapping.items():
            if old and value.startswith(old):
                return new + value[len(old):]
        return value
    if isinstance(value, list):
        return [_rewrite_paths(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite_paths(item, mapping) for key, item in value.items()}
    return value


def _move_dir_contents(source: Path, target: Path) -> list[str]:
    moved: list[str] = []
    if not source.is_dir():
        return moved
    _ensure_dir(target)
    for item in list(source.iterdir()):
        destination = target / item.name
        if destination.exists():
            if item.is_dir() and destination.is_dir():
                moved.extend(_move_dir_contents(item, destination))
                _remove_tree(item)
                continue
            # Never overwrite a user file at the destination: keep the source.
            continue
        try:
            shutil.move(str(item), str(destination))
            moved.append(str(destination))
        except OSError:
            continue
    return moved


def _write_project_at(project: dict[str, Any], target_file: Path) -> None:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target_file)


def set_project_storage(
    project_id: str,
    dir_text: str | None,
    *,
    migrate: bool = True,
) -> dict[str, Any]:
    """Change a project's physical storage directory.

    ``migrate=True`` (default) moves the project JSON, uploaded files and the
    EDA workspace (project + exported Gerber/PDF) into the new directory.
    ``migrate=False`` is the explicit "only new files" mode: the project JSON
    always moves so the setting is consistent, existing uploads/EDA files stay
    where they are and keep working, while new uploads and (if no EDA workspace
    exists yet) new EDA files go to the new directory.  The response always
    reports exactly what moved and what stayed.
    """
    with _LOCK:
        project = get_project(project_id)
        if not project:
            raise KeyError(project_id)
        old = storage_paths(project)
        old_root = Path(old["dir"])
        old_eda_access = Path(old["eda_access"])
        old_eda_physical = Path(old["eda_dir"])
        old_uploads = Path(old["uploads_dir"])
        old_project_file = Path(old["project_file"])
        if dir_text is None or not str(dir_text).strip():
            target_root = PROJECTS_DIR.resolve()
            target_custom = False
        else:
            target = validate_storage_dir(str(dir_text), exclude_project_id=project_id)
            target_root = target
            target_custom = True
        if target_root == old_root.resolve():
            return {
                "ok": True,
                "changed": False,
                "mode": "migrate" if migrate else "future",
                "storage": storage_view(project),
                "moved": [],
                "kept": [],
                "warnings": [],
            }

        warnings: list[str] = []
        moved: list[str] = []
        kept: list[str] = []
        mapping: dict[str, str] = {}

        new_project_file = (target_root / STORAGE_FILE_NAME) if target_custom else (PROJECTS_DIR / f"{project_id}.json")
        new_uploads = (target_root / "uploads") if target_custom else (DATA_DIR / "projects" / project_id / "uploads")
        new_eda_target = (target_root / "eda") if target_custom else None
        old_eda_is_link = _is_link(old_eda_access)
        old_eda_exists = old_eda_physical.is_dir()
        moved_eda = False

        if migrate:
            # 1) Move uploads (datasheet PDFs, parsed JSON).
            if old_uploads.is_dir() and old_uploads.resolve() != new_uploads.resolve():
                moved.extend(_move_dir_contents(old_uploads, new_uploads))
                mapping[str(old_uploads)] = str(new_uploads)
                if old_uploads.is_dir():
                    try:
                        old_uploads.rmdir()
                    except OSError:
                        kept.append(str(old_uploads))
            _ensure_dir(new_uploads)

            # 2) Move the EDA workspace.  The access path stays
            #    data/eda_designs/<id>; only what it points at changes.
            if old_eda_exists:
                if target_custom and old_eda_is_link:
                    # custom -> custom: move target contents, replace the link.
                    destination = new_eda_target
                    assert destination is not None
                    if old_eda_physical.resolve() != destination.resolve():
                        moved.extend(_move_dir_contents(old_eda_physical, destination))
                        mapping[str(old_eda_physical)] = str(destination)
                        _remove_link(old_eda_access)
                        _remove_tree(old_eda_physical)
                    moved_eda = True
                elif target_custom:
                    # real default dir -> custom target
                    destination = new_eda_target
                    assert destination is not None
                    moved.extend(_move_dir_contents(old_eda_access, destination))
                    mapping[str(old_eda_access)] = str(destination)
                    _remove_tree(old_eda_access)
                    moved_eda = True
                elif old_eda_is_link:
                    # custom -> default: free the access path first, then move
                    # the real files back under data/eda_designs/<id>.
                    _remove_link(old_eda_access)
                    _ensure_dir(old_eda_access)
                    moved.extend(_move_dir_contents(old_eda_physical, old_eda_access))
                    mapping[str(old_eda_physical)] = str(old_eda_access)
                    _remove_tree(old_eda_physical)
                    moved_eda = True
            # 3) Rewrite artifact file paths, then remove the old project JSON.
            for stage_artifacts in (project.get("artifacts") or {}).values():
                for artifact in stage_artifacts or []:
                    if not isinstance(artifact, dict):
                        continue
                    for key in ("file", "files"):
                        if key in artifact:
                            artifact[key] = _rewrite_paths(artifact[key], mapping)
                    if isinstance(artifact.get("content"), (dict, list)):
                        artifact["content"] = _rewrite_paths(artifact["content"], mapping)
            if old_project_file.exists() and old_project_file.resolve() != new_project_file.resolve():
                old_project_file.unlink(missing_ok=True)
        else:
            # "Only new files": keep existing uploads and EDA workspace untouched.
            if old_uploads.is_dir():
                kept.append(str(old_uploads))
            if old_eda_exists:
                kept.append(str(old_eda_physical))
            _ensure_dir(new_uploads)
            if old_project_file.exists() and old_project_file.resolve() != new_project_file.resolve():
                old_project_file.unlink(missing_ok=True)

        # 4) Update the marker, index and access link, then save at the new path.
        if target_custom:
            project["storage"] = {
                "schema": STORAGE_SCHEMA,
                "custom": True,
                "dir": str(target_root),
                "created_at": (project.get("storage") or {}).get("created_at") or now_iso(),
            }
            _set_index_entry_locked(project_id, target_root)
        else:
            project.pop("storage", None)
            _set_index_entry_locked(project_id, None)
        _CACHE[project_id] = project
        project["updated_at"] = now_iso()
        _write_project_at(project, new_project_file)

        if migrate:
            link = ensure_eda_access(project_id, new_eda_target if target_custom else None)
            if not link.get("ok"):
                warnings.append(
                    "EDA 工作区链接创建失败，EDA 文件仍写在默认目录："
                    + str(link.get("error") or "unknown")
                )
        elif old_eda_exists:
            # Keep the existing workspace exactly where it is; do not re-link.
            pass
        else:
            link = ensure_eda_access(project_id, new_eda_target if target_custom else None)
            if not link.get("ok"):
                warnings.append(
                    "EDA 工作区链接创建失败，EDA 文件仍写在默认目录："
                    + str(link.get("error") or "unknown")
                )
        if target_custom:
            _ensure_dir(Path(target_root / "eda"))
            _ensure_dir(Path(target_root / "uploads"))
        if not migrate:
            warnings.append(
                "仅新文件模式：已有上传与 EDA 工程保留在原目录且继续可用，之后的新上传/导出写入新目录。"
            )
        save_project(project)
        return {
            "ok": True,
            "changed": True,
            "mode": "migrate" if migrate else "future",
            "old_dir": str(old_root),
            "new_dir": str(target_root),
            "moved": moved,
            "kept": kept,
            "warnings": warnings,
            "eda_moved": moved_eda,
            "storage": storage_view(project),
        }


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
    for dir_text in _read_index_locked().values():
        try:
            data = _read(Path(dir_text) / STORAGE_FILE_NAME)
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


def remove_project_files(project_id: str) -> list[str]:
    """Remove the project's own files without touching unrelated user data."""
    with _LOCK:
        project = _CACHE.get(project_id)
        paths: dict[str, Any] = {}
        if project is not None:
            try:
                paths = storage_paths(project)
            except Exception:  # noqa: BLE001
                paths = {}
        else:
            custom = _custom_dir_for(project_id)
            if custom is not None:
                paths = {
                    "project_file": str(custom / STORAGE_FILE_NAME),
                    "uploads_dir": str(custom / "uploads"),
                    "eda_access": str(EDA_DESIGN_ROOT / project_id),
                    "eda_dir": str(custom / "eda"),
                    "exports_dir": str(custom / "eda" / "pcb_export"),
                    "custom": True,
                    "dir": str(custom),
                }
            else:
                paths = {
                    "project_file": str(PROJECTS_DIR / f"{project_id}.json"),
                    "uploads_dir": str(DATA_DIR / "projects" / project_id / "uploads"),
                    "eda_access": str(EDA_DESIGN_ROOT / project_id),
                    "eda_dir": str(EDA_DESIGN_ROOT / project_id),
                    "exports_dir": str(EDA_DESIGN_ROOT / project_id / "pcb_export"),
                    "custom": False,
                    "dir": str(PROJECTS_DIR),
                }
        removed: list[str] = []
        access = Path(str(paths.get("eda_access") or ""))
        if access and _is_link(access):
            target = _link_target(access)
            if _remove_link(access):
                removed.append(str(access))
            if target is not None and target != access:
                if _remove_tree(target):
                    removed.append(str(target))
        elif access and access.is_dir():
            if _remove_tree(access):
                removed.append(str(access))
        uploads = Path(str(paths.get("uploads_dir") or ""))
        if uploads and uploads.is_dir():
            if _remove_tree(uploads):
                removed.append(str(uploads))
        # Clean up the per-project default workspace folder and empty parents.
        legacy = DATA_DIR / "projects" / project_id
        if legacy.is_dir() and not any(legacy.iterdir()):
            try:
                legacy.rmdir()
            except OSError:
                pass
        if paths.get("custom"):
            root = Path(str(paths.get("dir") or ""))
            for name in ("uploads", "eda"):
                sub = root / name
                if sub.is_dir() and not any(sub.iterdir()):
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
        json_path = Path(str(paths.get("project_file") or ""))
        if json_path.is_file():
            try:
                json_path.unlink()
                removed.append(str(json_path))
            except OSError:
                pass
        return removed


def delete_project(project_id: str) -> bool:
    """Delete one project (JSON + its uploads/EDA files)."""
    with _LOCK:
        try:
            _safe_id(project_id)
        except ValueError:
            return False
        path = _project_path(project_id)
        existed = path.exists() or project_id in _CACHE or _custom_dir_for(project_id) is not None
        _CACHE.pop(project_id, None)
        try:
            remove_project_files(project_id)
        except Exception:  # noqa: BLE001 - must still drop the JSON entry
            path.unlink(missing_ok=True)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return False
        _set_index_entry_locked(project_id, None)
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
