from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, board_outline, custom_part, eda, eda_library, eda_pcb, eda_schematic, pcb_feasibility, pcb_quality, prompts, providers, runtime, streaming, tools_web
from . import settings_store, store
from .demo import STAGES, build_artifacts, now_iso
from .store import (
    StoragePathError,
    create_folder,
    delete_project,
    get_project,
    list_folders,
    list_projects,
    move_project,
    new_project_with_link,
    rename_project,
    reset_for_run,
    save_project,
    seed_demo,
    set_project_storage,
    storage_view,
)

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"


# --- project design rules ----------------------------------------------------
# Global defaults live in user settings; every project gets a snapshot at
# creation so changing the global default never silently rewrites an existing
# board.  The UI lets the user override the snapshot per project.
DEFAULT_PCB_OPTIONS: dict[str, bool] = {
    "allow_six_layers": False,
    "allow_blind_buried_vias": False,
    "allow_stamp_holes_panelization": False,
    "allow_test_points": True,
}


def _global_design() -> dict[str, Any]:
    return settings_store.load_design_settings()


def _default_pcb_options() -> dict[str, bool]:
    design = _global_design()
    return {key: bool(design.get(key, DEFAULT_PCB_OPTIONS[key])) for key in DEFAULT_PCB_OPTIONS}


def _pcb_options(project: dict[str, Any]) -> dict[str, bool]:
    options = dict(DEFAULT_PCB_OPTIONS)
    stored = project.get("pcb_options") if isinstance(project.get("pcb_options"), dict) else {}
    for key in DEFAULT_PCB_OPTIONS:
        if key in stored:
            options[key] = bool(stored[key])
    spec = project.get("spec") if isinstance(project.get("spec"), dict) else {}
    spec_options = spec.get("pcb_options") if isinstance(spec.get("pcb_options"), dict) else {}
    for key in DEFAULT_PCB_OPTIONS:
        if key in spec_options and key not in stored:
            options[key] = bool(spec_options[key])
    return options


def _design_capabilities() -> dict[str, str]:
    return dict(settings_store.DESIGN_CAPABILITIES)


def _storage_error_response(exc: StoragePathError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "ok": False,
            "error": "INVALID_STORAGE_DIR",
            "code": exc.code,
            "message": exc.message,
            "path": exc.path,
        },
    )


# Stage gates: an artifact id missing from this list blocks "approve / 进入下一步"
# and blocks a run that would advance past the stage. The ids match what
# demo.build_artifacts and the real EDA generator actually write today.
REQUIRED_ARTIFACTS: dict[str, list[str]] = {
    "intake": ["requirements", "board_spec"],
    "mcu": ["mcu_choice"],
    "io": ["io_map"],
    "power": ["power_tree"],
    "sourcing": ["sourcing_bom", "selection_json", "library_check", "datasheet_facts"],
    "schematic": ["schematic_netlist", "schematic_checks", "eda_schematic_svg", "eda_erc"],
    "pcb": ["board_outline", "pcb_manifest", "pcb_drc"],
    "fab": ["fab_manifest", "gerber_manifest"],
    "bringup": ["test_plan", "fault_tree"],
}

ARTIFACT_LABELS: dict[str, str] = {
    "requirements": "需求规格 (requirements.json)",
    "board_spec": "板框规格 (board_spec.json)",
    "mcu_choice": "主控选择 (mcu_choice.json)",
    "io_map": "IO 映射 (io_map.json)",
    "power_tree": "电源树 (power_tree.json)",
    "sourcing_bom": "选型 BOM (bom.csv)",
    "selection_json": "选型清单 (selection.json)",
    "library_check": "嘉立创库核对 (library_check.json)",
    "datasheet_facts": "Datasheet 事实 (datasheet_facts.json)",
    "schematic_netlist": "网表 (schematic.netlist.json)",
    "schematic_checks": "原理图检查 (schematic_checks.json)",
    "eda_schematic_svg": "嘉立创 EDA 原理图 (eda_schematic.svg)",
    "eda_erc": "嘉立创 EDA ERC (eda_erc.json)",
    "pcb_plan": "PCB 方案 (pcb_plan.md)",
    "drc": "DRC 结果 (drc.json)",
    "fab_manifest": "制造包清单 (fab_manifest.md)",
    "gerber_manifest": "Gerber 清单 (gerber_manifest.json)",
    "test_plan": "上电测试计划 (test_plan.md)",
    "fault_tree": "故障树 (fault_tree.md)",
}

# --- live EDA mode -----------------------------------------------------------
# The UI must never infer the current mode from project JSON or old chat
# messages: `lceda-pro mode query` is the CLI's authoritative live switch (the
# same one sys_Environment.isOfflineMode()/isHalfOfflineMode() reflect).

EDA_MODE_TTL = 4.0
_EDA_MODE_LOCK = threading.Lock()
_EDA_MODE_CACHE: dict[str, Any] = {"at": 0.0, "value": None}

EDA_MODE_INFO: dict[str, dict[str, str]] = {
    "offline": {
        "label": "全离线",
        "detail": "在线器件库不可用，AT89C51RC-24PU / C613530 等在线器件搜不到。请切换到半离线/在线模式。",
        "level": "warning",
    },
    "half-offline": {
        "label": "半离线",
        "detail": "在线器件库可用，离线工程与本地库照常使用。",
        "level": "info",
    },
    "online": {
        "label": "在线",
        "detail": "在线模式，云端器件库可用。",
        "level": "ok",
    },
    "unknown": {
        "label": "未知",
        "detail": "无法读取嘉立创 EDA 当前模式（未安装或 CLI 不可用）。",
        "level": "muted",
    },
}


def _normalize_eda_mode(raw: str) -> str:
    value = str(raw or "").strip().upper().replace("-", "_")
    return {
        "OFFLINE": "offline",
        "HALF_OFFLINE": "half-offline",
        "HALFOFFLINE": "half-offline",
        "ONLINE": "online",
    }.get(value, "unknown")


def _query_eda_mode() -> dict[str, Any]:
    """Read the live EDA run mode without opening a session or generating anything."""
    exe = getattr(eda, "EDA_EXE", None)
    checked_at = now_iso()
    base: dict[str, Any] = {
        "ok": False,
        "mode": "unknown",
        "mode_raw": "",
        "checked_at": checked_at,
        "source": "lceda-pro mode query",
        "error": "",
    }
    if exe is None or not Path(exe).exists():
        return {**base, "error": "EDA_NOT_INSTALLED", **_mode_payload("unknown")}
    try:
        proc = subprocess.run(
            [str(exe), "mode", "query"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
        )
    except subprocess.TimeoutExpired:
        return {**base, "error": "EDA_MODE_TIMEOUT", **_mode_payload("unknown")}
    except Exception as exc:  # noqa: BLE001
        return {**base, "error": type(exc).__name__, **_mode_payload("unknown")}
    try:
        payload = json.loads((proc.stdout or "").strip())
    except json.JSONDecodeError:
        return {**base, "error": "BAD_OUTPUT", **_mode_payload("unknown")}
    if not isinstance(payload, dict):
        return {**base, "error": "BAD_OUTPUT", **_mode_payload("unknown")}
    value = payload.get("value")
    raw = str((value or {}).get("mode") or "") if payload.get("ok") and isinstance(value, dict) else ""
    mode = _normalize_eda_mode(raw)
    error = ""
    if mode == "unknown":
        err = payload.get("error")
        error = str((err or {}).get("code") or "MODE_UNAVAILABLE") if isinstance(err, dict) else "MODE_UNAVAILABLE"
    return {
        **base,
        "ok": bool(payload.get("ok")) and mode != "unknown",
        "mode": mode,
        "mode_raw": raw,
        "error": error,
        **_mode_payload(mode),
    }


def _mode_payload(mode: str) -> dict[str, Any]:
    info = EDA_MODE_INFO.get(mode, EDA_MODE_INFO["unknown"])
    return {
        "label": info["label"],
        "detail": info["detail"],
        "level": info["level"],
        "offline": mode == "offline",
        "half_offline": mode == "half-offline",
        "online": mode == "online",
    }


def _eda_mode(force: bool = False) -> dict[str, Any]:
    with _EDA_MODE_LOCK:
        cached = _EDA_MODE_CACHE.get("value")
        age = time.monotonic() - float(_EDA_MODE_CACHE.get("at") or 0.0)
        if cached is not None and not force and age < EDA_MODE_TTL:
            return cached
        value = _query_eda_mode()
        _EDA_MODE_CACHE["at"] = time.monotonic()
        _EDA_MODE_CACHE["value"] = value
        return value


# --- artifact gates ----------------------------------------------------------


def _stage_gate(project: dict[str, Any], stage_id: str) -> dict[str, Any]:
    stage = next((s for s in project.get("stages", []) if s.get("id") == stage_id), None)
    required = list(REQUIRED_ARTIFACTS.get(stage_id, []))
    artifacts = (project.get("artifacts") or {}).get(stage_id) or []
    by_id = {a.get("id"): a for a in artifacts if isinstance(a, dict)}
    missing = [
        {
            "id": rid,
            "label": ARTIFACT_LABELS.get(rid, rid),
            "name": str((by_id.get(rid) or {}).get("name") or ""),
        }
        for rid in required
        if rid not in by_id
    ]
    return {
        "stage": stage_id,
        "stage_title": str((stage or {}).get("title") or stage_id),
        "status": str((stage or {}).get("status") or "pending"),
        "required": required,
        "present": [rid for rid in required if rid in by_id],
        "missing": missing,
        "ok": not missing,
    }


def _gates(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(stage.get("id")): _stage_gate(project, str(stage.get("id"))) for stage in project.get("stages", [])}


def _missing_names(gate: dict[str, Any]) -> str:
    return "、".join(str(item.get("label") or item.get("id")) for item in gate.get("missing") or [])


def _gate_response(project: dict[str, Any], stage_id: str, blocking_stage: str | None = None) -> JSONResponse:
    gate = _stage_gate(project, stage_id)
    blocking = next((s for s in STAGES if s["id"] == blocking_stage), None) if blocking_stage else None
    target = f"「{blocking['title']}」" if blocking else "下一步"
    message = (
        f"无法进入{target}：上一阶段「{gate['stage_title']}」缺少必需产物"
        f"（{_missing_names(gate)}）。请先补齐该阶段，已阻止继续。"
        if blocking
        else f"「{gate['stage_title']}」缺少必需产物（{_missing_names(gate)}）。请先重新生成本阶段补齐，已阻止继续。"
    )
    return JSONResponse(
        status_code=409,
        content={
            "ok": False,
            "error": "MISSING_ARTIFACTS",
            "message": message,
            "stage": stage_id,
            "stage_title": gate["stage_title"],
            "blocking_stage": blocking_stage or "",
            "blocking_stage_title": blocking["title"] if blocking else "",
            "required": gate["required"],
            "missing_artifacts": gate["missing"],
        },
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_demo()
    yield


app = FastAPI(title="BoardBlocks", version="0.1.0-alpha.2", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
_TASKS: set[asyncio.Task[Any]] = set()
_TASKS_BY_PROJECT: dict[str, asyncio.Task[Any]] = {}


def _start_task(coro: Any, project_id: str) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _TASKS.add(task)
    _TASKS_BY_PROJECT[project_id] = task

    def _cleanup(done: asyncio.Task[Any]) -> None:
        _TASKS.discard(done)
        if _TASKS_BY_PROJECT.get(project_id) is done:
            _TASKS_BY_PROJECT.pop(project_id, None)

    task.add_done_callback(_cleanup)
    return task


def _project_task_running(project_id: str) -> bool:
    task = _TASKS_BY_PROJECT.get(project_id)
    return bool(task and not task.done())


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class RenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class FolderIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    parent_id: str | None = Field(default=None, max_length=80)


class MoveIn(BaseModel):
    folder_id: str | None = Field(default=None, max_length=80)


class RunIn(BaseModel):
    rerun: bool = True
    until: str | None = "schematic"
    # force bypasses the previous-stage gate only after the user explicitly
    # confirms "regenerate to fill the missing artifacts" in the UI.
    force: bool = False


class ApproveIn(BaseModel):
    stage: str


class AdvanceIn(BaseModel):
    stage: str


class SettingsIn(BaseModel):
    provider: str = "demo"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    reasoning_effort: str | None = None
    thinking: bool | None = None
    api_key: str = ""
    clear_key: bool = False


class DesignSettingsIn(BaseModel):
    """Global default design rules; new projects snapshot these values."""

    allow_six_layers: bool | None = None
    allow_blind_buried_vias: bool | None = None
    allow_stamp_holes_panelization: bool | None = None
    allow_test_points: bool | None = None


class PcbOptionsIn(BaseModel):
    """Per-project overrides of the design rules."""

    allow_six_layers: bool | None = None
    allow_blind_buried_vias: bool | None = None
    allow_stamp_holes_panelization: bool | None = None
    allow_test_points: bool | None = None


class ReasoningIn(BaseModel):
    reasoning_effort: str = Field(min_length=1, max_length=20)


class StorageIn(BaseModel):
    """Change a project's physical storage directory.

    ``migrate=True`` moves existing JSON/uploads/EDA/exports; ``migrate=False``
    is the explicit "new files only" mode reported by the API/UI.
    """

    dir: str | None = Field(default=None, max_length=240)
    migrate: bool = True


class ProjectIn(BaseModel):
    name: str = Field(default="未命名开发板", max_length=80)
    mode: str = Field(default="beginner", pattern="^(beginner|pro)$")
    description: str = Field(default="", max_length=4000)
    storage_dir: str | None = Field(default=None, max_length=240)


class McuChoiceIn(BaseModel):
    """User-confirmed MCU choice. Never inferred, never auto-substituted."""

    mpn: str = Field(default="", max_length=120)
    lcsc: str = Field(default="", max_length=40)
    package: str = Field(default="", max_length=80)
    pins: int | None = Field(default=None, ge=0, le=2000)
    source: str = Field(default="user_selection", max_length=40)
    pin_map: dict[str, str] | None = None
    custom_part: dict[str, Any] | None = None
    regenerate: bool = True


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


def _runtime_view(project: dict[str, Any]) -> dict[str, Any]:
    """Provider settings are live, so overlay them on the runtime HUD.

    ``app/runtime.py`` is kept free of persistence concerns; the current model
    and thinking depth always come from the same provider config that is used
    for the next request.
    """
    view = runtime.build(project)
    cfg = providers.public_config()
    model = view.setdefault("model", {})
    demo = bool(cfg.get("provider") == "demo" or not cfg.get("has_key"))
    model.update(
        {
            "provider": cfg.get("provider") or "demo",
            "model": cfg.get("model") or "",
            "display": "Demo Agent" if demo else (cfg.get("model") or "Model"),
            "effort": cfg.get("effort_label") or "Max",
            "reasoning_effort": cfg.get("reasoning_effort") or "max",
            "thinking": bool(cfg.get("thinking")),
            "demo": demo,
        }
    )
    return view


def _with_runtime(project: dict[str, Any]) -> dict[str, Any]:
    messages = [
        {**message, "agent": _agent_for_message(message)}
        for message in (project.get("messages") or [])
        if isinstance(message, dict)
    ]
    spec = project.get("spec") if isinstance(project.get("spec"), dict) else {}
    live_cfg = providers.public_config()
    return {
        **project,
        "folder_id": project.get("folder_id") or None,
        "messages": messages,
        "runtime": _runtime_view(project),
        "gates": _gates(project),
        "required_artifacts": REQUIRED_ARTIFACTS,
        "subagents": _subagents_view(project, messages),
        "pending_mcu": _pending_mcu_view(project),
        # Autonomy is explicit, not inferred by the UI: these are the decisions
        # the agent made on its own and the only questions it considered hard.
        "autonomy": project.get("autonomy") or spec.get("autonomy") or "ask",
        "assumptions": spec.get("assumptions") or [],
        "blocking_questions": spec.get("blocking_questions") or [],
        "selection_review": spec.get("selection_review") or [],
        "demo_mode": bool(live_cfg.get("provider") == "demo" or not live_cfg.get("has_key")),
        "provider_label": providers.current_label(),
        # Per-project physical storage + design rules.  The UI shows these
        # instead of guessing where project/upload/EDA/export files live.
        "project_storage": storage_view(project),
        "pcb_options": _pcb_options(project),
        "design_capabilities": _design_capabilities(),
    }


def _artifact(
    aid: str,
    name: str,
    kind: str,
    content: Any,
    note: str = "",
    file: str = "",
    files: list[str] | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {"id": aid, "name": name, "kind": kind, "content": content, "demo": False, "note": note}
    if file:
        item["file"] = file
    if files:
        item["files"] = list(files)
    return item


def _apply_meta(project: dict[str, Any], meta: dict[str, Any]) -> None:
    stats = project.setdefault("stats", {})
    if meta.get("tokens") is not None:
        stats["tokens"] = int(stats.get("tokens") or 0) + int(meta["tokens"])
    if meta.get("tok_per_s") is not None:
        stats["tok_per_s"] = meta["tok_per_s"]
    if meta.get("cache_hit") is not None:
        stats["cache_hit"] = meta["cache_hit"]


def _record_agent_run(project: dict[str, Any], stage: str, data: Any, meta: dict[str, Any], accepted: list[str] | None = None) -> None:
    runs = project.setdefault("agent_runs", [])
    runs.append(
        {
            "stage": stage,
            "status": "error" if meta.get("error") else "ok",
            "provider": meta.get("label", ""),
            "model": meta.get("model", ""),
            "reasoning_effort": meta.get("reasoning_effort", ""),
            "tokens": meta.get("tokens"),
            "tok_per_s": meta.get("tok_per_s"),
            "cache_hit": meta.get("cache_hit"),
            "error": meta.get("error", ""),
            "accepted": accepted or [],
            "at": now_iso(),
            "result": data,
        }
    )


# --- agent / message grouping ------------------------------------------------
# The UI's first pane shows only the user + main agent. Messages written by
# tools/subagents carry an explicit ``agent`` object; legacy messages that only
# have a ``provider`` are grouped by that provider (or by their own existing
# "规划 Agent"/"审查 Agent" prefix). Nothing is synthesized here: every group
# only references messages/runs that already exist in the project.

AGENT_MAIN: dict[str, Any] = {"id": "main", "name": "BoardBlocks", "role": "main"}
AGENT_PLAN: dict[str, Any] = {"id": "plan", "name": "规划 Agent", "role": "subagent"}
AGENT_REVIEW: dict[str, Any] = {"id": "review", "name": "审查 Agent", "role": "subagent"}
TOOL_AGENTS: dict[str, dict[str, Any]] = {
    "lceda-pro": {"id": "eda", "name": "嘉立创 EDA", "role": "tool", "provider": "lceda-pro"},
    "eda-library": {"id": "eda-library", "name": "嘉立创库核对", "role": "tool", "provider": "eda-library"},
    "eda-mode": {"id": "eda-mode", "name": "EDA 环境快照", "role": "tool", "provider": "eda-mode"},
    "mcu-confirm": {"id": "mcu", "name": "主控确认", "role": "tool", "provider": "mcu-confirm"},
    "web_search": {"id": "web", "name": "联网检索", "role": "tool", "provider": "web_search"},
}


def _agent_for_message(message: dict[str, Any]) -> dict[str, Any]:
    explicit = message.get("agent")
    if isinstance(explicit, dict) and explicit.get("id"):
        meta = {
            "id": str(explicit["id"]),
            "name": str(explicit.get("name") or explicit["id"]),
            "role": str(explicit.get("role") or "tool"),
        }
        if explicit.get("provider"):
            meta["provider"] = str(explicit["provider"])
        return meta
    if str(message.get("role") or "") == "user":
        return {"id": "user", "name": "你", "role": "user"}
    provider = str(message.get("provider") or "")
    if provider in TOOL_AGENTS:
        return dict(TOOL_AGENTS[provider])
    content = str(message.get("content") or "")
    # Legacy messages predate the explicit agent field. Only group by a prefix
    # that the message itself already contains; never split/re-label user text.
    if content.startswith("规划 Agent"):
        return dict(AGENT_PLAN)
    if content.startswith("规划模型"):
        return dict(AGENT_PLAN)
    if "审查 Agent" in content[:160]:
        return dict(AGENT_REVIEW)
    return dict(AGENT_MAIN)


def _run_agent_id(run: dict[str, Any]) -> str:
    stage = str(run.get("stage") or "")
    if stage == "plan":
        return "plan"
    if stage.endswith(".review"):
        return "review"
    return ""


def _subagents_view(project: dict[str, Any], messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group existing messages/runs per subagent for the collapsed UI rows."""
    runs = project.get("agent_runs") or []
    active = project.get("active_agent") if isinstance(project.get("active_agent"), dict) else None
    groups: dict[str, dict[str, Any]] = {}

    def group(agent: dict[str, Any]) -> dict[str, Any]:
        gid = str(agent.get("id") or "")
        item = groups.setdefault(
            gid,
            {
                "id": gid,
                "name": str(agent.get("name") or gid),
                "role": str(agent.get("role") or "subagent"),
                "provider": str(agent.get("provider") or ""),
                "message_indexes": [],
                "run_indexes": [],
            },
        )
        return item

    for idx, message in enumerate(messages):
        agent = message.get("agent") or {}
        if agent.get("role") in {"subagent", "tool"}:
            group(agent)["message_indexes"].append(idx)
    for idx, run in enumerate(runs):
        if not isinstance(run, dict):
            continue
        agent_id = _run_agent_id(run)
        if not agent_id:
            continue
        group(AGENT_PLAN if agent_id == "plan" else AGENT_REVIEW)["run_indexes"].append(idx)
    if active and active.get("id"):
        group(
            {
                "id": active.get("id"),
                "name": active.get("name") or active.get("id"),
                "role": active.get("role") or "subagent",
                "provider": active.get("provider") or "",
            }
        )

    result: list[dict[str, Any]] = []
    for item in groups.values():
        indexes = item["message_indexes"]
        run_indexes = item["run_indexes"]
        last = messages[indexes[-1]] if indexes else None
        last_run = runs[run_indexes[-1]] if run_indexes and isinstance(runs[run_indexes[-1]], dict) else None
        running = bool(active and active.get("id") == item["id"])
        error = bool(
            (last_run and (last_run.get("status") == "error" or last_run.get("error")))
            or (last and (last.get("status") == "error" or "失败" in str(last.get("content") or "")))
        )
        status = "running" if running else "error" if error else "done"
        if running:
            preview = str(active.get("detail") or active.get("task") or "正在运行")
        elif last:
            preview = " ".join(str(last.get("content") or "").split())
        else:
            preview = "暂无输出"
        if len(preview) > 160:
            preview = preview[:160] + "…"
        item.update(
            {
                "status": status,
                "running": running,
                "current": preview,
                "last_stage": str((last_run or {}).get("stage") or ""),
                "updated_at": str((last or {}).get("at") or ""),
                "message_count": len(indexes),
                "run_count": len(run_indexes),
            }
        )
        result.append(item)
    order = {"running": 0, "error": 1, "done": 2}
    result.sort(key=lambda row: (order.get(str(row.get("status")), 3), str(row.get("name"))))
    return result


def _pending_mcu_view(project: dict[str, Any]) -> dict[str, Any] | None:
    """Read the real pending MCU payload; never invent candidates.

    An explicit ``pending_mcu`` key (object or null) is authoritative. This is
    how an in-flight MCU regeneration hides the stale pending artifact until the
    rebuild has produced a new manifest.
    """
    if "pending_mcu" in project:
        direct = project.get("pending_mcu")
        return direct if isinstance(direct, dict) and direct else None
    for artifacts in (project.get("artifacts") or {}).values():
        for artifact in artifacts or []:
            if not isinstance(artifact, dict):
                continue
            content = artifact.get("content")
            if not isinstance(content, dict):
                continue
            pending = content.get("pending_mcu")
            if isinstance(pending, dict) and pending:
                return pending
            if content.get("schema") == "boardblocks/eda-pending-mcu/v1":
                return content
    return None


def _set_active_agent(project_id: str, value: dict[str, Any] | None) -> None:
    """Expose genuine backend progress for the subagent rows (no fake state)."""
    live = get_project(project_id)
    if not live:
        return
    if value:
        live["active_agent"] = {**value, "at": value.get("at") or now_iso()}
    else:
        live.pop("active_agent", None)
    save_project(live)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    cfg = providers.public_config()
    status = await asyncio.to_thread(_eda_mode)
    return {
        "ok": True,
        "app": "BoardBlocks",
        "version": "0.1.0-alpha.2",
        "eda": eda.health(),
        "eda_mode": status.get("mode"),
        "eda_status": status,
        "provider": cfg,
        "provider_label": providers.current_label(),
        "demo_mode": providers.is_demo(),
        "web_search": {"enabled": tools_web.enabled(), "engine": tools_web._configured_engine()},
        "stages": STAGES,
    }


@app.get("/api/eda/status")
async def eda_status(refresh: bool = False) -> dict[str, Any]:
    """Live JLCEDA run mode. Never derived from project JSON or chat history."""
    return await asyncio.to_thread(_eda_mode, refresh)


@app.get("/api/eda/probe")
async def eda_probe() -> dict[str, Any]:
    return eda.probe()


def _settings_view() -> dict[str, Any]:
    """Provider config + design rules + project storage defaults.

    ``storage`` keeps its historical meaning (where the API key is stored);
    project directories are exposed as ``project_storage``.
    """
    config = providers.public_config()
    design = _global_design()
    return {
        **config,
        "design": design,
        "design_capabilities": _design_capabilities(),
        "project_storage": {
            "default_dir": str(store.PROJECTS_DIR),
            "data_dir": str(store.DATA_DIR),
            "env_override": bool(os.environ.get("BOARDBLOCKS_DATA_DIR")),
        },
    }


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return _settings_view()


@app.post("/api/settings")
async def set_settings(data: SettingsIn) -> dict[str, Any]:
    providers.update_config(data.model_dump())
    return _settings_view()


@app.post("/api/settings/design")
async def set_design_settings(data: DesignSettingsIn) -> dict[str, Any]:
    payload = data.model_dump(exclude_none=True)
    try:
        result = settings_store.save_design_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not result.get("saved"):
        raise HTTPException(status_code=500, detail=f"设计规则保存失败：{result.get('error') or 'unknown'}")
    return {"ok": True, **_settings_view()}


@app.post("/api/settings/reasoning")
async def set_reasoning(data: ReasoningIn) -> dict[str, Any]:
    """Thinking-depth switch used by the composer status bar.

    Only the effort is written; provider/base_url/model/key are untouched so a
    one-click Max/High/Low/Off switch can never reset the model configuration.
    """
    from .settings_store import REASONING_EFFORTS

    raw = data.reasoning_effort.strip().lower()
    aliases = {
        "maximum", "max", "high", "medium", "med",
        "low", "minimal", "off", "none", "disabled", "0",
    }
    if raw not in aliases:
        raise HTTPException(status_code=422, detail="reasoning_effort 不合法")
    effort = providers.normalize_effort(raw)
    if effort not in REASONING_EFFORTS:
        raise HTTPException(status_code=422, detail="reasoning_effort 不合法")
    config = providers.update_config({"reasoning_effort": effort})
    return {"ok": True, "reasoning_effort": effort, "effort_label": providers.effort_label(effort), **config}


@app.get("/api/models")
async def model_list(refresh: bool = False, provider: str | None = None, base_url: str | None = None) -> dict[str, Any]:
    """List selectable model ids for the settings dialog.

    The provider API key stays server-side; the response only contains model
    ids/labels, a source marker and a non-fatal error string. A failure never
    prevents the user from saving a manually typed model id.
    """
    _ = refresh  # cache-free by design: the dialog asks on demand
    return await providers.list_models(provider=provider, base_url=base_url)


@app.get("/api/projects")
async def projects() -> list[dict[str, Any]]:
    return list_projects()


@app.post("/api/projects")
async def create_project(data: ProjectIn) -> dict[str, Any]:
    try:
        project, link = new_project_with_link(
            data.name,
            data.mode,
            data.description,
            data.storage_dir,
        )
    except StoragePathError as exc:
        return _storage_error_response(exc)
    # A project created while a real provider is configured must not be
    # presented as demo/local before the first run.
    project["demo"] = providers.is_demo()
    project["pcb_options"] = _default_pcb_options()
    if isinstance(project.get("spec"), dict):
        project["spec"]["pcb_options"] = dict(project["pcb_options"])
    save_project(project)
    return {
        **_with_runtime(project),
        "storage_link": link,
    }


@app.get("/api/projects/{project_id}/storage")
async def get_project_storage(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return {
        "ok": True,
        "storage": storage_view(project),
        "project": _with_runtime(project),
    }


@app.post("/api/projects/{project_id}/storage")
async def change_project_storage(project_id: str, data: StorageIn) -> Any:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running") or _project_task_running(project_id):
        raise HTTPException(status_code=409, detail="项目正在生成中，请等本轮结束后再修改存储目录。")
    try:
        report = set_project_storage(project_id, data.dir, migrate=bool(data.migrate))
    except StoragePathError as exc:
        return _storage_error_response(exc)
    except KeyError:
        raise HTTPException(status_code=404, detail="project not found") from None
    live = get_project(project_id) or project
    return {
        "ok": bool(report.get("ok")),
        "changed": bool(report.get("changed")),
        "mode": report.get("mode", "migrate"),
        "old_dir": report.get("old_dir", ""),
        "new_dir": report.get("new_dir", ""),
        "moved": report.get("moved", []),
        "kept": report.get("kept", []),
        "warnings": report.get("warnings", []),
        "storage": storage_view(live),
        "project": _with_runtime(live),
    }


@app.get("/api/projects/{project_id}/pcb-options")
async def get_project_pcb_options(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return {
        "ok": True,
        "pcb_options": _pcb_options(project),
        "capabilities": _design_capabilities(),
        "defaults": _default_pcb_options(),
    }


@app.post("/api/projects/{project_id}/pcb-options")
async def set_project_pcb_options(project_id: str, data: PcbOptionsIn) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running") or _project_task_running(project_id):
        raise HTTPException(status_code=409, detail="项目正在生成中，请等本轮结束后再修改设计规则。")
    options = _pcb_options(project)
    for key in DEFAULT_PCB_OPTIONS:
        value = getattr(data, key)
        if value is not None:
            options[key] = bool(value)
    project["pcb_options"] = options
    if isinstance(project.get("spec"), dict):
        project["spec"]["pcb_options"] = dict(options)
    save_project(project)
    return {
        "ok": True,
        "pcb_options": options,
        "capabilities": _design_capabilities(),
        "project": _with_runtime(project),
    }


@app.get("/api/folders")
async def folders() -> dict[str, Any]:
    rows = list_folders()
    return {"ok": True, "folders": rows}


@app.post("/api/folders")
async def add_folder(data: FolderIn) -> dict[str, Any]:
    try:
        folder, created = create_folder(data.name, data.parent_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "created": created, "folder": folder, "folders": list_folders()}


@app.post("/api/projects/{project_id}/rename")
async def rename(project_id: str, data: RenameIn) -> dict[str, Any]:
    try:
        project = rename_project(project_id, data.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return {"ok": True, "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/move")
async def move(project_id: str, data: MoveIn) -> dict[str, Any]:
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="project not found")
    try:
        project = move_project(project_id, data.folder_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return {"ok": True, "project": _with_runtime(project)}


@app.delete("/api/projects/{project_id}")
async def remove_project(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running") or _project_task_running(project_id):
        raise HTTPException(status_code=409, detail="项目正在生成中，请结束或重置后再删除。")
    storage = storage_view(project)
    removed = await asyncio.to_thread(store.remove_project_files, project_id)
    if not delete_project(project_id):
        raise HTTPException(status_code=404, detail="project not found")
    streaming.broker.reset(project_id)
    return {
        "ok": True,
        "deleted": project_id,
        "files_removed": removed,
        "storage_dir_kept": storage.get("dir", ""),
        "note": "只删除本项目文件；用户目录本身及无关文件保留。",
    }


@app.get("/api/projects/{project_id}")
async def project_detail(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return _with_runtime(project)


@app.post("/api/projects/{project_id}/run")
async def run(project_id: str, data: RunIn | None = None) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running") or _project_task_running(project_id):
        return {"ok": False, "message": "项目正在生成", "project": _with_runtime(project)}
    until = (data.until if data else "schematic") or None
    if until and until not in {s["id"] for s in STAGES}:
        raise HTTPException(status_code=400, detail=f"unknown stage: {until}")
    force = bool(data.force) if data else False
    if until and not force:
        order = [s["id"] for s in STAGES]
        prev_id = order[order.index(until) - 1] if order.index(until) > 0 else None
        prev_stage = next((s for s in project.get("stages", []) if s.get("id") == prev_id), None)
        # Only gate when the previous stage was already produced: a fresh
        # project has nothing to lose and must be able to start.
        if prev_stage and prev_stage.get("status") in {"done", "approved"}:
            gate = _stage_gate(project, prev_id or "")
            if not gate["ok"]:
                return _gate_response(project, prev_id or "", blocking_stage=until)
    reset_for_run(project)
    stats = project.setdefault("stats", {})
    stats["rounds"] = int(stats.get("rounds") or 0) + 1
    save_project(project)
    streaming.publish_status(
        project_id,
        stage="intake",
        stage_title="需求",
        status="running",
        detail="已启动生成流程",
        agent=AGENT_MAIN,
        running=True,
    )
    _start_task(_run_project(project_id, until), project_id)
    return {"ok": True, "message": "已开始生成", "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/reset")
async def reset(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    reset_for_run(project)
    project["running"] = False
    project["status"] = "draft"
    project["current_stage"] = "intake"
    save_project(project)
    streaming.broker.reset(project_id)
    return _with_runtime(project)


@app.post("/api/projects/{project_id}/approve")
async def approve(project_id: str, data: ApproveIn) -> Any:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    stage = next((s for s in project.get("stages", []) if s["id"] == data.stage), None)
    if not stage:
        raise HTTPException(status_code=404, detail="stage not found")
    if stage.get("status") != "done":
        raise HTTPException(status_code=409, detail="stage is not done")
    gate = _stage_gate(project, data.stage)
    if not gate["ok"]:
        return _gate_response(project, data.stage)
    stage["status"] = "approved"
    project["updated_at"] = now_iso()
    save_project(project)
    return _with_runtime(project)


@app.post("/api/projects/{project_id}/advance")
async def advance(project_id: str, data: AdvanceIn) -> Any:
    """通过当前阶段并前进到下一阶段，产物不齐时拒绝并返回 missing_artifacts。"""
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    stages = project.get("stages", [])
    index = next((i for i, s in enumerate(stages) if s.get("id") == data.stage), None)
    if index is None:
        raise HTTPException(status_code=404, detail="stage not found")
    stage = stages[index]
    if stage.get("status") not in {"done", "approved"}:
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": "STAGE_NOT_DONE",
                "message": f"「{stage.get('title', data.stage)}」还没有生成完成，无法进入下一步。",
                "stage": data.stage,
                "missing_artifacts": [],
            },
        )
    gate = _stage_gate(project, data.stage)
    if not gate["ok"]:
        return _gate_response(project, data.stage)
    stage["status"] = "approved"
    next_stage = stages[index + 1] if index + 1 < len(stages) else None
    if next_stage:
        project["current_stage"] = next_stage["id"]
    project["updated_at"] = now_iso()
    save_project(project)
    return {
        "ok": True,
        "advanced_to": next_stage["id"] if next_stage else None,
        "advanced_to_title": next_stage["title"] if next_stage else "",
        "project": _with_runtime(project),
    }


def _append_message(
    project: dict[str, Any],
    message: dict[str, Any],
    *,
    stage: str = "",
    publish: bool = True,
) -> dict[str, Any]:
    message.setdefault("at", now_iso())
    project.setdefault("messages", []).append(message)
    if publish:
        streaming.publish_message(str(project.get("id") or ""), message, stage=stage)
    return message


def _merge_request(project: dict[str, Any], text: str) -> None:
    """Fold a new design description into the existing project (never rebuild it)."""
    text = (text or "").strip()
    if not text:
        return
    description = str(project.get("description") or "").strip()
    if text not in description:
        project["description"] = (description + "\n\n补充需求：" + text).strip() if description else text
    name = str(project.get("name") or "").strip()
    if name in {"", "未命名开发板", "未命名", "Untitled"} or not project.get("artifacts"):
        derived = agent.derive_project_name(text)
        if derived and (name in {"", "未命名开发板", "未命名", "Untitled"}):
            project["name"] = derived


def _demo_notice() -> str:
    return (
        "当前是 Demo 模式（provider=demo 或没有配置 Key）：本轮**不会调用真实模型**，"
        "只会给出结构化的演示产物。配置 DeepSeek / OpenAI-compatible Key 后会走真实模型与真实阶段。"
    )


def _autonomy_ack(project: dict[str, Any]) -> tuple[str, str]:
    label = providers.current_label()
    if providers.is_demo():
        return _demo_notice() + " 已从设计描述进入流程，但阶段产物会明确标注 demo。", label
    # Do not add a canned "收到，我会先..." acknowledgement.  In real-provider
    # mode the first visible content must be the model's own streaming answer.
    return "", label


async def _handle_message(project_id: str, text: str, *, stream_events: bool = False) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="message text is required")

    stats = project.setdefault("stats", {})
    stats["rounds"] = int(stats.get("rounds") or 0) + 1
    _append_message(project, {"role": "user", "content": text})

    intent = agent.classify_intent(text, project)
    if intent.get("auto_decided"):
        project["autonomy"] = "auto"
    elif intent.get("action") == "run" and not project.get("autonomy"):
        project["autonomy"] = "auto"
    if intent.get("action") == "run" and (
        int(intent.get("design_score") or 0) > 0 or intent.get("change_hint")
    ):
        # Only real design content is merged into requirements; pure commands
        # such as "开始生成方案" or "你自己决定" must not pollute the spec.
        _merge_request(project, text)

    result: dict[str, Any] = {"project": project, "intent": intent, "started": False, "reply": ""}

    if intent.get("action") == "run":
        already = bool(project.get("running")) or _project_task_running(project_id)
        if already:
            reply = "这一轮已经在运行了，阶段状态会通过 SSE 实时更新；等它结束后可以继续补充需求。"
            _append_message(project, {"role": "assistant", "content": reply, "provider": providers.current_label(), "agent": dict(AGENT_MAIN)})
            save_project(project)
            result.update({"reply": reply})
            if stream_events:
                streaming.publish_done(project_id, project)
            return result

        project["running"] = True
        project["status"] = "running"
        project["current_stage"] = "intake"
        project["demo"] = providers.is_demo()
        project.pop("active_agent", None)
        # Reuse the project's existing requirements/artifacts: a message-driven
        # run updates the plan and regenerates stages, it does not wipe messages,
        # folders, MCU confirmations or unrelated artifacts.
        reply, label = _autonomy_ack(project)
        if reply:
            _append_message(
                project,
                {"role": "assistant", "content": reply, "provider": label, "agent": dict(AGENT_MAIN), "kind": "ack", "streaming": True},
            )
            save_project(project)
        streaming.publish_status(
            project_id,
            stage="intake",
            stage_title="需求",
            status="running",
            detail=f"Agent 接受了设计请求（{label}），正在规划并启动阶段运行",
            agent=AGENT_MAIN,
            running=True,
        )
        _start_task(_run_project(project_id, "schematic"), project_id)
        result.update({"started": True, "reply": reply})
        return result

    # Conversational reply: always use the real configured provider.  Demo is
    # only used when no key/provider exists, and the label says so.
    history = [
        {"role": str(m.get("role")), "content": str(m.get("content") or "")}
        for m in (project.get("messages") or [])[-12:]
        if isinstance(m, dict) and m.get("role") in {"user", "assistant"}
    ]
    system_prompt = prompts.SYSTEM_CHAT
    meta: dict[str, Any] = {}
    label = providers.current_label()
    if stream_events:
        parts: list[str] = []
        model_name = "" if providers.is_demo() else providers.get_config().model
        async for event in providers.stream_chat(history, project, system_prompt):
            if event.get("type") == "token":
                chunk = str(event.get("text") or "")
                if chunk:
                    parts.append(chunk)
                    streaming.publish_token(project_id, chunk, agent=AGENT_MAIN, model=model_name, stage=str(project.get("current_stage") or ""))
            elif event.get("type") == "meta":
                meta = event.get("meta") or {}
                label = str(event.get("label") or label)
            elif event.get("type") == "error":
                meta = {**meta, "error": str(event.get("error") or "stream error")}
        reply = "".join(parts).strip()
        if not reply:
            reply = "模型没有返回内容。" + (f"错误：{meta.get('error')}" if meta.get("error") else "请检查 Base URL / Model / Key。")
    else:
        reply, label, meta = await providers.chat(history, project, system_prompt)

    _apply_meta(project, meta)
    _append_message(
        project,
        {
            "role": "assistant",
            "content": reply,
            "provider": label,
            "agent": dict(AGENT_MAIN),
            "streaming": bool(meta.get("streaming")),
            "stream_fallback": bool(meta.get("fallback")),
            "error": str(meta.get("error") or ""),
        },
    )
    save_project(project)
    result.update({"reply": reply})
    if stream_events:
        streaming.publish_done(project_id, project)
    return result


def _with_message_result(result: dict[str, Any]) -> dict[str, Any]:
    view = _with_runtime(result["project"])
    view["started"] = bool(result.get("started"))
    view["intent"] = result.get("intent") or {}
    return view


@app.post("/api/projects/{project_id}/message")
async def message(project_id: str, data: MessageIn) -> dict[str, Any]:
    result = await _handle_message(project_id, data.text, stream_events=False)
    return _with_message_result(result)


def _sse_headers() -> dict[str, str]:
    return {
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }


@app.post("/api/projects/{project_id}/message/stream")
async def message_stream(project_id: str, data: MessageIn) -> StreamingResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if not data.text.strip():
        raise HTTPException(status_code=422, detail="message text is required")
    # Subscribe before starting work so no event can be missed.
    queue = streaming.broker.subscribe(project_id, since=None)

    async def orchestrate() -> None:
        try:
            await _handle_message(project_id, data.text, stream_events=True)
        except HTTPException as exc:
            streaming.publish_error(project_id, str(exc.detail), error="HTTP_ERROR")
        except Exception as exc:  # noqa: BLE001 - the SSE client must see the failure
            streaming.publish_error(project_id, f"消息处理失败：{type(exc).__name__}: {exc}", error=type(exc).__name__)

    task = asyncio.create_task(orchestrate())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return StreamingResponse(
        streaming.broker.sse(project_id, queue),
        media_type="text/event-stream",
        headers=_sse_headers(),
    )


@app.get("/api/projects/{project_id}/events")
async def project_events(project_id: str, since: int = 0) -> StreamingResponse:
    """Live run events for runs started by /run or an earlier message."""
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    queue = streaming.broker.subscribe(project_id, since=max(0, int(since or 0)))
    return StreamingResponse(
        streaming.broker.sse(project_id, queue),
        media_type="text/event-stream",
        headers=_sse_headers(),
    )


def _mcu_choice_payload(data: McuChoiceIn) -> dict[str, Any]:
    choice: dict[str, Any] = {
        "mpn": data.mpn.strip(),
        "lcsc": data.lcsc.strip().upper(),
        "package": data.package.strip(),
        "source": data.source.strip() or "user_selection",
    }
    if data.pins is not None:
        choice["pins"] = data.pins
    if data.pin_map:
        choice["pin_map"] = {str(k): str(v) for k, v in data.pin_map.items()}
    if isinstance(data.custom_part, dict):
        choice["custom_part"] = data.custom_part
        choice["source"] = "user_upload"
    return choice


async def _regenerate_eda(project_id: str, choice: dict[str, Any], previous_status: str) -> None:
    """Re-run only the real EDA schematic for a user-confirmed MCU.

    This deliberately does not call the model planner or rewrite the BOM: the
    user chose an exact MPN/LCSC, so the generator is asked to place exactly it.
    """
    live = get_project(project_id)
    ok = False
    try:
        if not live:
            return
        spec = dict(live.get("spec") or {})
        spec["pcb_options"] = _pcb_options(live)
        result = await asyncio.to_thread(eda_schematic.build, project_id, spec, choice)
        live = get_project(project_id) or live
        artifacts = live.get("artifacts")
        if not isinstance(artifacts, dict):
            artifacts = {}
            live["artifacts"] = artifacts
        _apply_eda_result(project_id, live, artifacts, result)
        ok = bool(result.get("ok"))
        # The manifest is the source of truth after a rebuild; drop any stale
        # top-level snapshot from an older run before exposing the new state.
        live.pop("pending_mcu", None)
        pending_now = _pending_mcu_view(live)
        if pending_now:
            live["pending_mcu"] = pending_now
        live["mcu_choice_result"] = {
            "ok": ok,
            "choice": choice,
            "pending_mcu": pending_now,
            "error": "" if ok else str(result.get("error") or "EDA 重建未成功，请查看 eda_error.json"),
            "at": now_iso(),
        }
        save_project(live)
    except Exception as exc:  # noqa: BLE001
        live = get_project(project_id)
        if live:
            # The in-flight marker was an explicit null. Drop it before reading
            # the artifact fallback so a failed rebuild restores the pending
            # card and the user can choose another candidate.
            live.pop("pending_mcu", None)
            pending_now = _pending_mcu_view(live)
            if pending_now:
                live["pending_mcu"] = pending_now
            live.setdefault("messages", []).append(
                {
                    "role": "assistant",
                    "content": f"按你确认的主控重新生成 EDA 失败：{type(exc).__name__}: {exc}",
                    "at": now_iso(),
                    "provider": "mcu-confirm",
                    "agent": dict(TOOL_AGENTS["mcu-confirm"]),
                    "status": "error",
                }
            )
            live["mcu_choice_result"] = {
                "ok": False,
                "choice": choice,
                "pending_mcu": pending_now,
                "error": f"{type(exc).__name__}: {exc}",
                "at": now_iso(),
            }
            save_project(live)
    finally:
        live = get_project(project_id)
        if live:
            live["running"] = False
            live.pop("active_agent", None)
            live["status"] = "done" if previous_status == "running" else (previous_status or "draft")
            save_project(live)


async def _build_pcb_task(project_id: str) -> None:
    live = get_project(project_id)
    if not live:
        return
    live["running"] = True
    live["status"] = "running"
    live["current_stage"] = "pcb"
    save_project(live)
    streaming.publish_status(project_id, stage="pcb", stage_title="PCB", status="running", detail="正在创建 PCB、导入网表、自动布局/布线、铺铜和 DRC", running=True)
    try:
        spec = dict(live.get("spec") or {})
        # The router/layer generator consumes these explicit constraints; the
        # default-off rules are enforced before the build starts (preflight in
        # POST /pcb/build) so this is not a silent fallback.  ``allow_test_points``
        # tells the schematic/BOM/PCB generators whether to create Scheme-B test
        # points (TP symbol/refdes, BOM TP row, 1mm top SMD pad, no drill).
        spec["pcb_options"] = _pcb_options(live)
        outline = board_outline.normalize_outline(live.get("board_outline"))
        if outline and outline.get("confirmed") and outline.get("geometry"):
            board = dict(spec.get("board") or {})
            board["width"] = outline["geometry"]["width"]
            board["height"] = outline["geometry"]["height"]
            board["corner_radius"] = outline["geometry"].get("corner_radius") or 0
            board["holes"] = list(outline["geometry"].get("holes") or [])
            spec["board"] = board
        result = await asyncio.to_thread(eda_pcb.build, project_id, spec)
        try:
            outline_now = board_outline.normalize_outline((get_project(project_id) or live).get("board_outline"))
            quality = pcb_quality.evaluate(
                result.get("positions") or [],
                board=result.get("board") or {},
                outline=outline_now or {},
                tracks=int(result.get("tracks") or 0),
                vias=int(result.get("vias") or 0),
                teardrops=int(result.get("teardrops") or 0),
                pours=int(result.get("pours") or 0),
                drc_count=int(result.get("drc_count") or 0),
                routed_nets=len(result.get("routed_nets") or []),
                total_nets=len(result.get("routed_nets") or []) + len(result.get("failed_nets") or []),
            )
            result["quality"] = quality
        except Exception:
            quality = None
        live = get_project(project_id) or live
        artifacts = live.setdefault("artifacts", {})
        pcb_artifacts = artifacts.setdefault("pcb", [])
        pcb_artifacts[:] = []
        pcb_artifacts.append(_artifact("pcb_manifest", "pcb_manifest.json", "json", result, "真实嘉立创 EDA PCB：布局、布线、铺铜、过孔、DRC。"))
        pcb_artifacts.append(_artifact("pcb_drc", "pcb_drc.json", "json", result.get("drc") or {}, "真实 PCB DRC（checkDetailed）。"))
        if quality:
            pcb_artifacts.append(_artifact("pcb_quality", "pcb_quality.json", "json", quality,
                                           "PCB 设计质量评分：接口靠边、朝向、去耦、测试点、机械、布线/铺铜/泪滴/DRC。"))
        if result.get("preview"):
            pcb_artifacts.append(_artifact("pcb_preview", "pcb.png", "image", result["preview"], "真实嘉立创 EDA PCB 渲染预览。", file=result["preview"]))
        if result.get("pdf"):
            pcb_artifacts.append(_artifact("pcb_pdf", "pcb.pdf", "text", result["pdf"], "PCB 预览 PDF；可下载查看真实版图。", file=result["pdf"]))
        if result.get("gerber"):
            pcb_artifacts.append(_artifact("pcb_gerber", "gerber.zip", "text", result["gerber"], "PCB Gerber 制造包。", file=result["gerber"]))
        stage = next((s for s in live.get("stages", []) if s.get("id") == "pcb"), None)
        if stage is not None:
            stage["artifacts"] = [a["id"] for a in pcb_artifacts]
            stage["status"] = "done" if result.get("pdf") and result.get("gerber") else "failed"
        _append_message(live, {"role": "assistant", "content": (f"PCB 已生成：{result.get('components',0)} 器件、{result.get('tracks',0)} 段走线、{result.get('vias',0)} 个过孔、{result.get('pours',0)} 个铺铜；DRC {result.get('drc_count',0)} 条。" + (" 警告：" + result.get("warning","") if result.get("warning") else "")), "provider": "lceda-pro", "agent": dict(TOOL_AGENTS["lceda-pro"]), "status": "done" if result.get("ok") else "error"}, stage="pcb")
        live["running"] = False
        live["status"] = "done"
        save_project(live)
        streaming.publish_status(project_id, stage="pcb", stage_title="PCB", status="done" if result.get("ok") else "failed", detail=result.get("warning") or "PCB 已导出", running=False)
    except Exception as exc:  # noqa: BLE001
        live = get_project(project_id)
        if live:
            live["running"] = False
            live["status"] = "failed"
            _append_message(live, {"role": "assistant", "content": f"PCB 生成失败：{exc}", "provider": "lceda-pro", "agent": dict(TOOL_AGENTS["lceda-pro"]), "status": "error"}, stage="pcb")
            save_project(live)


def _cap_feasibility(report: dict[str, Any], options: dict[str, bool]) -> dict[str, Any]:
    """Clamp the recommendation to the project's allowed layer count.

    The engine may recommend 6 layers; when the project has not allowed
    6+ layers the report is explicitly capped (not silently ignored) so the UI
    can show the reason and the project-settings link.
    """
    if not report or options.get("allow_six_layers"):
        report["capped"] = False
        return report
    recommended = report.get("recommended")
    if not isinstance(recommended, dict):
        return report
    layers = int(recommended.get("layers") or 2)
    if layers > 4:
        recommended["layers"] = 4
        recommended["stackup"] = ["L1 信号/器件", "L2 完整 GND", "L3 电源", "L4 信号/器件"]
        report.setdefault("warnings", []).append(
            "当前项目未允许 6 层及以上 PCB，建议已限制为 4 层；如确需 6 层，请在项目设置中开启。"
        )
        report["capped"] = True
        report["capped_from_layers"] = layers
    else:
        report["capped"] = False
    return report


@app.get("/api/projects/{project_id}/pcb/feasibility")
async def get_pcb_feasibility(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    options = _pcb_options(project)
    report = _cap_feasibility(
        pcb_feasibility.evaluate(project.get("spec") or {}, project.get("board_outline")),
        options,
    )
    project["pcb_feasibility"] = report
    if project.get("board_outline"):
        _set_outline_artifacts(project, project["board_outline"])
    _set_feasibility_artifact(project, report)
    save_project(project)
    return {
        "ok": True,
        "feasibility": report,
        "pcb_options": options,
        "project": _with_runtime(project),
    }


@app.post("/api/projects/{project_id}/pcb/feasibility/apply")
async def apply_pcb_feasibility(project_id: str, data: dict[str, Any]) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    options = _pcb_options(project)
    rec = project.get("pcb_feasibility") or pcb_feasibility.evaluate(project.get("spec") or {}, project.get("board_outline"))
    rec = _cap_feasibility(rec, options)
    r = rec.get("recommended") or {}
    try:
        width = float((data or {}).get("width") or r.get("width"))
        height = float((data or {}).get("height") or r.get("height"))
        layers = int((data or {}).get("layers") or r.get("layers") or 2)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="width/height/layers 不合法") from exc
    if layers not in {2, 4, 6}:
        raise HTTPException(status_code=422, detail="仅支持 2/4/6 层")
    if layers > 4 and not options.get("allow_six_layers"):
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": "SIX_LAYERS_NOT_ALLOWED",
                "message": "当前项目未允许 6 层及以上 PCB。请先在项目设置中开启，再采用 6 层建议。",
                "code": "SIX_LAYERS_NOT_ALLOWED",
                "pcb_options": options,
            },
        )
    if not (20 <= width <= 500 and 20 <= height <= 500):
        raise HTTPException(status_code=422, detail="板框尺寸超出支持范围（20–500mm）")
    old = board_outline.normalize_outline(project.get("board_outline"))
    holes = (old or {}).get("geometry", {}).get("holes") or []
    geom = {"shape": "rect", "width": width, "height": height, "corner_radius": 0,
            "holes": holes, "points": [], "edge_constraints": []}
    outline = {"schema": board_outline.SCHEMA, "ok": True, "confirmed": False,
               "source": "feasibility", "text": f"PCB 规划建议 {width:g}×{height:g}mm / {layers} 层",
               "geometry": geom, "warnings": [], "preview_svg": board_outline.render_svg(geom, "规划建议")}
    project["board_outline"] = outline
    project["pcb_layers"] = layers
    if isinstance(project.get("spec"), dict):
        project["spec"].setdefault("board", {})["width"] = width
        project["spec"]["board"]["height"] = height
        project["spec"]["board"]["layers"] = layers
        project["spec"]["pcb_options"] = dict(options)
    _set_outline_artifacts(project, outline)
    _set_feasibility_artifact(project, rec)
    save_project(project)
    return {
        "ok": True,
        "board_outline": outline,
        "feasibility": rec,
        "pcb_options": options,
        "project": _with_runtime(project),
    }


def _set_feasibility_artifact(project: dict[str, Any], report: dict[str, Any]) -> None:
    artifacts = project.setdefault("artifacts", {})
    pcb_artifacts = artifacts.setdefault("pcb", [])
    pcb_artifacts[:] = [a for a in pcb_artifacts if a.get("id") != "pcb_feasibility"]
    pcb_artifacts.insert(0, _artifact("pcb_feasibility", "pcb_feasibility.json", "json", report,
                                     "PCB 初规划：板框尺寸、2/4/6 层建议、成本与密度依据。"))
    stage = next((s for s in project.get("stages", []) if s.get("id") == "pcb"), None)
    if stage is not None:
        stage["artifacts"] = [a.get("id") for a in pcb_artifacts]


@app.get("/api/projects/{project_id}/board-outline")
async def get_board_outline(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return {"ok": True, "board_outline": project.get("board_outline"), "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/board-outline/parse")
async def parse_board_outline(project_id: str, data: dict[str, Any]) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running"):
        raise HTTPException(status_code=409, detail="项目正在运行中，请稍后设计板框。")
    text = str((data or {}).get("text") or "").strip()
    if not text:
        parsed = {"ok": False, "error": "BOARD_TEXT_EMPTY", "warnings": ["BOARD_TEXT_EMPTY"]}
    else:
        parsed = board_outline.parse_natural(text)
    parsed["confirmed"] = False
    parsed["source"] = "natural"
    project["board_outline"] = parsed
    _set_outline_artifacts(project, parsed)
    save_project(project)
    return {"ok": bool(parsed.get("ok")), "board_outline": parsed, "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/board-outline/upload")
async def upload_board_outline(project_id: str, file: UploadFile = File(...)) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    name = str(file.filename or "outline.dxf")
    raw = await file.read()
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="板框文件为空或超过 10MB。")
    suffix = Path(name).suffix.lower()
    if suffix in {".dxf"}:
        try:
            text = raw.decode("utf-8", errors="replace")
        except Exception:
            text = raw.decode("latin-1", errors="replace")
        parsed = board_outline.parse_dxf(text)
    elif suffix in {".json"}:
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"JSON 解析失败：{exc}") from exc
        parsed = board_outline.normalize_outline(data) or {}
        parsed = {**parsed, "schema": board_outline.SCHEMA, "source": "upload",
                  "preview_svg": board_outline.render_svg(parsed.get("geometry"), name)}
    else:
        raise HTTPException(status_code=422, detail="目前支持 DXF 或 BoardBlocks 板框 JSON；EDA 工程请先导出 DXF。")
    parsed["confirmed"] = False
    parsed["source"] = "upload"
    parsed["upload_name"] = name
    project["board_outline"] = parsed
    _set_outline_artifacts(project, parsed)
    save_project(project)
    return {"ok": bool(parsed.get("ok")), "board_outline": parsed, "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/board-outline/custom")
async def custom_board_outline(project_id: str, data: dict[str, Any]) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    geometry = (data or {}).get("geometry") if isinstance(data, dict) else None
    points = geometry.get("points") if isinstance(geometry, dict) else None
    if not isinstance(points, list) or len(points) < 3:
        raise HTTPException(status_code=422, detail="手绘板框至少需要 3 个点。")
    xs = [float(p[0]) for p in points if isinstance(p, (list, tuple)) and len(p) >= 2]
    ys = [float(p[1]) for p in points if isinstance(p, (list, tuple)) and len(p) >= 2]
    if len(xs) < 3 or len(xs) != len(points):
        raise HTTPException(status_code=422, detail="手绘点格式不正确。")
    minx, miny = min(xs), min(ys)
    w, h = max(xs) - minx, max(ys) - miny
    if w < 5 or h < 5:
        raise HTTPException(status_code=422, detail="板框尺寸太小。")
    normalized = [[round(float(x) - minx, 3), round(float(y) - miny, 3)] for x, y in points]
    if normalized[0] != normalized[-1]:
        normalized.append(normalized[0])
    geom = {
        "shape": "polygon", "width": round(w, 3), "height": round(h, 3),
        "corner_radius": 0, "holes": [], "points": normalized,
        "edge_constraints": list(geometry.get("edge_constraints") or []),
    }
    outline = {
        "schema": board_outline.SCHEMA, "ok": True, "confirmed": False,
        "source": "canvas", "text": "手绘板框", "geometry": geom,
        "warnings": [], "preview_svg": board_outline.render_svg(geom, "手绘板框"),
    }
    project["board_outline"] = outline
    _set_outline_artifacts(project, outline)
    save_project(project)
    return {"ok": True, "board_outline": outline, "project": _with_runtime(project)}


@app.post("/api/projects/{project_id}/board-outline/confirm")
async def confirm_board_outline(project_id: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running"):
        raise HTTPException(status_code=409, detail="项目正在运行中，请稍后确认板框。")
    outline = project.get("board_outline")
    if isinstance(data, dict) and isinstance(data.get("board_outline"), dict):
        outline = data["board_outline"]
    normalized = board_outline.normalize_outline(outline)
    if not normalized or not normalized.get("ok") or not normalized.get("geometry"):
        raise HTTPException(status_code=422, detail="板框还没有成功解析，不能确认。")
    normalized["confirmed"] = True
    project["board_outline"] = normalized
    _set_outline_artifacts(project, normalized)
    save_project(project)
    return {"ok": True, "board_outline": normalized, "project": _with_runtime(project)}


def _set_outline_artifacts(project: dict[str, Any], outline: dict[str, Any]) -> None:
    artifacts = project.setdefault("artifacts", {})
    pcb_artifacts = artifacts.setdefault("pcb", [])
    pcb_artifacts[:] = [a for a in pcb_artifacts if a.get("id") not in {"board_outline", "board_outline_preview"}]
    geom = (outline or {}).get("geometry") or {}
    pcb_artifacts.insert(0, _artifact("board_outline", "board_outline.json", "json", outline,
                                     "板框确认数据；未确认前 PCB 生成会被阻止。"))
    if outline.get("preview_svg"):
        pcb_artifacts.insert(1, _artifact("board_outline_preview", "board_outline.svg", "svg",
                                          outline.get("preview_svg"), "板框预览；确认后才进入布局布线。"))
    stage = next((s for s in project.get("stages", []) if s.get("id") == "pcb"), None)
    if stage is not None:
        stage["artifacts"] = [a.get("id") for a in pcb_artifacts]


@app.post("/api/projects/{project_id}/pcb/build")
async def build_pcb(project_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running"):
        raise HTTPException(status_code=409, detail="项目正在运行中")
    if not any(a.get("id") == "eda_manifest" for a in (project.get("artifacts", {}).get("schematic", []))):
        raise HTTPException(status_code=409, detail="需要先有成功的 EDA 原理图（eda_manifest）。")
    outline = board_outline.normalize_outline(project.get("board_outline"))
    if not outline or not outline.get("confirmed"):
        raise HTTPException(status_code=409, detail="请先在“板框设计”中解析并确认板框，再生成 PCB。")
    options = _pcb_options(project)
    spec = project.get("spec") if isinstance(project.get("spec"), dict) else {}
    layers = int((spec.get("board") or {}).get("layers") or 2)
    if layers > 4 and not options.get("allow_six_layers"):
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error": "SIX_LAYERS_NOT_ALLOWED",
                "message": f"设计为 {layers} 层，但当前项目未允许 6 层及以上 PCB。请先在项目设置中开启（默认关闭），或把层数改为 2/4 层。",
                "code": "SIX_LAYERS_NOT_ALLOWED",
                "layers": layers,
                "pcb_options": options,
            },
        )
    task = asyncio.create_task(_build_pcb_task(project_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return {
        "ok": True,
        "started": True,
        "pcb_options": options,
        "capabilities": _design_capabilities(),
    }


@app.get("/api/projects/{project_id}/pcb/png")
async def pcb_png(project_id: str) -> FileResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    path = next((a.get("file") for a in project.get("artifacts", {}).get("pcb", []) if a.get("id") == "pcb_preview" and a.get("file")), None)
    if not path or not Path(path).is_file():
        raise HTTPException(status_code=404, detail="pcb preview not found")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/projects/{project_id}/pcb/pdf")
async def pcb_pdf(project_id: str) -> FileResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    path = next((a.get("file") for a in project.get("artifacts", {}).get("pcb", []) if a.get("id") == "pcb_pdf" and a.get("file")), None)
    if not path or not Path(path).is_file():
        raise HTTPException(status_code=404, detail="pcb pdf not found")
    return FileResponse(path, media_type="application/pdf", filename="pcb.pdf")


@app.get("/api/projects/{project_id}/pcb/gerber")
async def pcb_gerber(project_id: str) -> FileResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    path = next((a.get("file") for a in project.get("artifacts", {}).get("pcb", []) if a.get("id") == "pcb_gerber" and a.get("file")), None)
    if not path or not Path(path).is_file():
        raise HTTPException(status_code=404, detail="pcb gerber not found")
    return FileResponse(path, media_type="application/zip", filename="gerber.zip")


@app.post("/api/projects/{project_id}/eda/upload-datasheet")
async def upload_datasheet(
    project_id: str,
    file: UploadFile = File(...),
    mpn: str = Form(""),
) -> dict[str, Any]:
    """Upload an official datasheet PDF, parse pins/package and try to build a
    custom EDA part.  This is the explicit fallback when no exact system-library
    part exists; it never pretends a partial symbol is a usable device.
    """
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running"):
        raise HTTPException(status_code=409, detail="项目正在生成中，请等待本轮结束再上传 datasheet。")
    name = str(file.filename or "datasheet.pdf")
    if not name.lower().endswith(".pdf"):
        raise HTTPException(status_code=422, detail="只接受官方 datasheet PDF 文件。")
    raw = await file.read()
    if not raw or len(raw) > 30 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="PDF 为空或超过 30MB。")
    paths = store.storage_paths(project)
    upload_dir = Path(paths["uploads_dir"])
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120] or "datasheet.pdf"
    pdf_path = upload_dir / safe_name
    pdf_path.write_bytes(raw)

    parsed = await asyncio.to_thread(
        custom_part.parse_datasheet_pdf, pdf_path, mpn or "", str(upload_dir / "parsed.json")
    )
    created = await asyncio.to_thread(custom_part.create_custom_part, parsed, project_id)
    live = get_project(project_id) or project
    artifacts = live.setdefault("artifacts", {}).setdefault("schematic", [])
    artifacts[:] = [a for a in artifacts if str(a.get("id") or "") not in {"eda_datasheet_upload", "eda_custom_part"}]
    artifacts.insert(
        0,
        _artifact(
            "eda_datasheet_upload",
            safe_name,
            "json",
            {"parsed": parsed, "created": created, "pdf": str(pdf_path)},
            "用户上传的官方 datasheet 解析结果；低置信度不会创建器件。",
            file=str(pdf_path),
        ),
    )
    artifacts.insert(
        1,
        _artifact(
            "eda_custom_part",
            "eda_custom_part.json",
            "json",
            created,
            "嘉立创 EDA 自定义器件/封装创建结果；只有 ok=true 且 verified 才能继续 build。",
        ),
    )
    _append_message(
        live,
        {
            "role": "assistant",
            "content": (
                f"已解析 datasheet：{parsed.get('mpn') or name}，封装 {((parsed.get('package') or {}).get('name') or '未识别')}，"
                f"引脚 {len(parsed.get('pins') or [])} 个，置信度 {parsed.get('confidence')}。"
                + (" 自定义器件已创建，可用于 EDA。" if created.get("ok") else
                   f" 自定义器件未完成：{created.get('error')}；没有伪造可用器件。")
            ),
            "provider": "custom-part",
            "agent": dict(TOOL_AGENTS.get("lceda-pro", {"id": "custom-part", "name": "自定义器件", "role": "tool"})),
            "status": "done" if created.get("ok") else "error",
        },
        stage="schematic",
    )
    save_project(live)
    return {
        "ok": bool(created.get("ok")),
        "parsed": parsed,
        "created": created,
        "project": _with_runtime(live),
    }


@app.post("/api/projects/{project_id}/eda/select-mcu")
async def select_mcu(project_id: str, data: McuChoiceIn) -> dict[str, Any]:
    """Persist an exact user MCU choice and (optionally) regenerate the EDA schematic."""
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    if project.get("running"):
        raise HTTPException(status_code=409, detail="项目正在生成中，请等待本轮结束再确认主控。")
    spec = project.get("spec")
    if not isinstance(spec, dict) or not (spec.get("design") or {}).get("components"):
        raise HTTPException(
            status_code=409,
            detail="项目还没有可确认主控的设计；请先生成到原理图阶段。",
        )
    choice = _mcu_choice_payload(data)
    if not choice["mpn"] and not choice["lcsc"]:
        raise HTTPException(status_code=422, detail="需要 mpn 或 lcsc 才能确认主控，不能只提交封装。")
    try:
        updated = eda_schematic.apply_mcu_choice(spec, choice)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    project["spec"] = updated
    project["mcu_choice"] = choice
    previous_status = str(project.get("status") or "draft")
    project.setdefault("messages", []).append(
        {
            "role": "assistant",
            "content": (
                f"已记录主控确认：{choice['mpn'] or choice['lcsc']}"
                + (f" / {choice['lcsc']}" if choice["lcsc"] else "")
                + (f" / {choice['package']}" if choice["package"] else "")
                + f"（source={choice['source']}）。"
                + ("正在按该型号重新生成嘉立创 EDA 原理图。" if data.regenerate else "尚未重新生成 EDA。")
            ),
            "at": now_iso(),
            "provider": "mcu-confirm",
            "agent": dict(TOOL_AGENTS["mcu-confirm"]),
        }
    )
    if data.regenerate:
        # The in-flight rebuild invalidates the old pending snapshot. Keep the
        # explicit null authoritative so the UI removes the pending card as
        # soon as confirmation is accepted; _regenerate_eda will re-publish a
        # new pending payload only if the rebuilt manifest still requires it.
        project["pending_mcu"] = None
        project["mcu_choice_result"] = None
        project["status"] = "running"
        project["running"] = True
        project["active_agent"] = {
            "id": "mcu",
            "name": "主控确认",
            "role": "tool",
            "provider": "mcu-confirm",
            "detail": f"正在按 {choice['mpn'] or choice['lcsc']} 重新生成 EDA 原理图",
            "stage": "schematic",
            "at": now_iso(),
        }
        save_project(project)
        task = asyncio.create_task(_regenerate_eda(project_id, choice, previous_status))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
        return {
            "ok": True,
            "started": True,
            "choice": choice,
            "pending_mcu": _pending_mcu_view(project),
            "project": _with_runtime(project),
        }
    save_project(project)
    return {
        "ok": True,
        "started": False,
        "choice": choice,
        "pending_mcu": _pending_mcu_view(project),
        "project": _with_runtime(project),
    }


def _artifact_media(artifact: dict[str, Any]) -> tuple[str, str]:
    content = artifact.get("content")
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False, indent=2)
    media = {
        "json": "application/json",
        "csv": "text/csv",
        "svg": "image/svg+xml",
        "markdown": "text/markdown",
    }.get(artifact.get("kind", "text"), "text/plain")
    return content, media


@app.get("/api/projects/{project_id}/artifacts/{artifact_id}/download")
async def download_artifact(project_id: str, artifact_id: str) -> PlainTextResponse:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    artifact = _find_artifact(project, artifact_id)
    if not artifact:
        raise HTTPException(status_code=404, detail="artifact not found")
    content, media = _artifact_media(artifact)
    return PlainTextResponse(
        content,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{artifact.get("name", artifact_id)}"'},
    )


@app.get("/api/projects/{project_id}/artifacts/{artifact_id}/raw")
async def raw_artifact(project_id: str, artifact_id: str) -> Response:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    artifact = _find_artifact(project, artifact_id)
    if not artifact:
        raise HTTPException(status_code=404, detail="artifact not found")
    content, media = _artifact_media(artifact)
    return Response(content=content, media_type=media)


def _find_artifact(project: dict[str, Any], artifact_id: str) -> dict[str, Any] | None:
    for stage_artifacts in (project.get("artifacts") or {}).values():
        for artifact in stage_artifacts:
            if artifact.get("id") == artifact_id:
                return artifact
    return None


def _eda_safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name or "page")


def _design_dir(project_id: str) -> Path | None:
    return store.eda_access_dir(project_id)


def _eda_page_name(project: dict[str, Any], artifact_id: str) -> str:
    match = re.fullmatch(r"eda_schematic(?:_p(\d+))?_svg", artifact_id)
    if not match:
        return ""
    index = int(match.group(1) or 1) - 1
    manifest = _find_artifact(project, "eda_manifest") or {}
    content = manifest.get("content")
    pages = content.get("pages") if isinstance(content, dict) else None
    if not isinstance(pages, list) or index >= len(pages) or not isinstance(pages[index], dict):
        return ""
    return str(pages[index].get("name") or "")


def _artifact_file_candidates(
    project: dict[str, Any],
    stage_id: str,
    artifact: dict[str, Any],
    design_dir: Path,
) -> list[Path]:
    aid = str(artifact.get("id") or "")
    name = str(artifact.get("name") or "")
    candidates: list[Path] = []
    if artifact.get("file"):
        candidates.append(Path(str(artifact["file"])))
    for raw in artifact.get("files") or []:
        if raw:
            candidates.append(Path(str(raw)))
    if name:
        candidates.append(design_dir / name)
    if aid == "eda_manifest":
        candidates.append(design_dir / "eda_manifest.json")
    elif aid == "eda_erc":
        candidates.extend(sorted(design_dir.glob("eda_*_erc.json")))
    elif aid.endswith("_svg"):
        page = _eda_page_name(project, aid)
        if page:
            candidates.append(design_dir / f"eda_{_eda_safe(page)}.svg")
    return candidates


def _remove_artifact_files(
    project_id: str,
    stage_id: str,
    artifact: dict[str, Any],
    project: dict[str, Any],
) -> tuple[list[str], list[dict[str, str]]]:
    """Delete the artifact's own files under data/eda_designs/<project_id> only."""
    design_dir = _design_dir(project_id)
    if design_dir is None or not design_dir.is_dir():
        return [], []
    try:
        root = design_dir.resolve()
    except OSError:
        return [], []
    removed: list[str] = []
    failed: list[dict[str, str]] = []
    seen: set[Path] = set()
    for candidate in _artifact_file_candidates(project, stage_id, artifact, design_dir):
        try:
            path = candidate.resolve()
        except OSError:
            continue
        if path in seen:
            continue
        seen.add(path)
        if not path.is_relative_to(root):
            continue
        if path.suffix.lower() not in {".svg", ".json", ".md", ".csv", ".txt"}:
            continue
        if not path.is_file():
            continue
        try:
            path.unlink()
        except OSError as exc:
            failed.append({"path": str(path), "error": type(exc).__name__})
        else:
            removed.append(str(path))
    return removed, failed


async def _delete_artifact(project_id: str, stage_id: str, artifact_id: str) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    stage = next((s for s in project.get("stages", []) if s.get("id") == stage_id), None)
    if stage is None:
        raise HTTPException(status_code=404, detail="stage not found")
    artifacts = (project.get("artifacts") or {}).get(stage_id)
    if not isinstance(artifacts, list):
        raise HTTPException(status_code=404, detail="stage has no artifacts")
    artifact = next((a for a in artifacts if a.get("id") == artifact_id), None)
    if artifact is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    removed, failed = _remove_artifact_files(project_id, stage_id, artifact, project)
    artifacts.remove(artifact)
    stage["artifacts"] = [str(a.get("id")) for a in artifacts if isinstance(a, dict)]
    save_project(project)
    gate = _stage_gate(project, stage_id)
    return {
        "ok": True,
        "deleted": artifact_id,
        "stage": stage_id,
        "deleted_artifact": {"id": artifact.get("id"), "name": artifact.get("name"), "kind": artifact.get("kind")},
        "files_removed": removed,
        "files_failed": failed,
        "gate": gate,
        "project": _with_runtime(project),
    }


@app.delete("/api/projects/{project_id}/artifacts/{stage_id}/{artifact_id}")
async def delete_artifact(project_id: str, stage_id: str, artifact_id: str) -> dict[str, Any]:
    return await _delete_artifact(project_id, stage_id, artifact_id)


@app.post("/api/projects/{project_id}/artifacts/{stage_id}/{artifact_id}/delete")
async def delete_artifact_post(project_id: str, stage_id: str, artifact_id: str) -> dict[str, Any]:
    """POST alias for clients/proxies that cannot send DELETE."""
    return await _delete_artifact(project_id, stage_id, artifact_id)


def _apply_eda_result(
    project_id: str,
    live: dict[str, Any],
    artifacts: dict[str, list[dict[str, Any]]],
    eda_result: dict[str, Any],
) -> None:
    """Store one real EDA build result, replacing the previous EDA artifacts.

    Shared by the full run and the MCU-confirmation regeneration so both paths
    expose the same ``eda_manifest.pending_mcu`` contract to the UI.
    """
    schematic = artifacts.setdefault("schematic", [])
    schematic[:] = [a for a in schematic if not str(a.get("id") or "").startswith("eda_")]
    if eda_result.get("ok"):
        # A successful rebuild supersedes the previous EDA failure bubble.
        # Keep the history in eda_error artifacts if needed, but do not leave a
        # stale "generation failed" message next to working EDA artifacts.
        live["messages"] = [
            m for m in (live.get("messages") or [])
            if not (str(m.get("provider") or "") == "lceda-pro" and str(m.get("status") or "") == "error")
        ]
        pages = eda_result.get("pages") or []
        project_path = str(eda_result.get("project_path") or "")
        design_dir = Path(project_path).parent if project_path else None
        new_artifacts = []
        for idx, page in enumerate(pages):
            aid = "eda_schematic_svg" if idx == 0 else f"eda_schematic_p{idx + 1}_svg"
            fname = "eda_schematic.svg" if idx == 0 else f"eda_schematic_p{idx + 1}.svg"
            new_artifacts.append(
                _artifact(
                    aid,
                    fname,
                    "svg",
                    page.get("svg"),
                    f"嘉立创 EDA 真实导出：{page.get('name')} 页；分块框选 + 网络端口。",
                    file=str(page.get("svg_path") or ""),
                )
            )
        erc_files = (
            [
                str(design_dir / f"eda_{_eda_safe(str(page.get('name') or f'P{idx + 1}'))}_erc.json")
                for idx, page in enumerate(pages)
            ]
            if design_dir
            else []
        )
        new_artifacts.append(
            _artifact(
                "eda_erc",
                "eda_erc.json",
                "json",
                eda_result.get("erc") or [],
                "嘉立创 EDA sch_Drc.check 真实返回值。",
                files=erc_files,
            )
        )
        new_artifacts.append(
            _artifact(
                "eda_manifest",
                "eda_manifest.json",
                "json",
                eda_result.get("manifest") or {},
                "真实 EDA 工程、分页、器件与缺失清单。",
                file=str(design_dir / "eda_manifest.json") if design_dir else "",
            )
        )
        schematic[0:0] = new_artifacts
        env = eda_result.get("environment") or {}
        eda_mode = (
            "offline" if env.get("offline") else
            "half-offline" if env.get("halfOffline") else
            "online" if env.get("online") else "unknown"
        )
        live["eda_mode"] = eda_mode
        live["eda_environment"] = env
        if eda_mode == "offline":
            _append_message(
                live,
                {
                    "role": "assistant",
                    "content": (
                        "嘉立创 EDA 当前处于**全离线模式**：在线器件库不可用，"
                        "AT89C51RC-24PU / C613530 等在线器件搜不到。请切换到半离线或在线模式后重试。"
                    ),
                    "provider": "eda-mode",
                    "agent": dict(TOOL_AGENTS["eda-mode"]),
                },
                stage="schematic",
            )
        missing = eda_result.get("missing") or []
        _append_message(
            live,
            {
                "role": "assistant",
                "content": (
                    f"嘉立创 EDA 已生成真实原理图：{eda_result.get('placed_count', 0)}/"
                    f"{eda_result.get('total_components', 0)} 个 BOM 器件，"
                    f"{len(pages)} 页，{eda_result.get('labels', eda_result.get('ports', 0))} 个网络标签。"
                    + (f"库中未找到：{', '.join(str(m.get('ref')) for m in missing[:8])}。" if missing else "")
                    + f" EDA ERC 返回 {len(eda_result.get('erc') or [])} 条；见 eda_schematic*.svg / eda_manifest.json。"
                ),
                "provider": "lceda-pro",
                "agent": dict(TOOL_AGENTS["lceda-pro"]),
            },
            stage="schematic",
        )
    else:
        # EDA may have produced a real partial SVG before failing. Surface it
        # as a clearly-labelled partial EDA page, never as a final/pass image.
        partial_artifacts = []
        for idx, page in enumerate(eda_result.get("pages") or []):
            svg = page.get("svg")
            if not svg:
                continue
            aid = "eda_partial_svg" if idx == 0 else f"eda_partial_p{idx + 1}_svg"
            fname = "eda_partial.svg" if idx == 0 else f"eda_partial_p{idx + 1}.svg"
            partial_artifacts.append(
                _artifact(
                    aid,
                    fname,
                    "svg",
                    svg,
                    f"真实 EDA 失败前导出的部分页面：{page.get('name')}；不是最终图，不能视为 PASS。",
                    file=str(page.get("svg_path") or ""),
                )
            )
        if partial_artifacts:
            schematic[0:0] = partial_artifacts
        schematic.append(
            _artifact(
                "eda_error",
                "eda_error.json",
                "json",
                eda_result,
                "真实 EDA 原理图生成失败；保留错误现场。",
            )
        )
        _append_message(
            live,
            {
                "role": "assistant",
                "content": f"嘉立创 EDA 原理图生成失败：{eda_result.get('error')}。没有用 Python SVG 冒充成功。",
                "provider": "lceda-pro",
                "agent": dict(TOOL_AGENTS["lceda-pro"]),
                "status": "error",
            },
            stage="schematic",
        )
    stage = next((s for s in live.get("stages", []) if s.get("id") == "schematic"), None)
    if stage is not None:
        stage["artifacts"] = [str(a.get("id")) for a in schematic if isinstance(a, dict)]
    save_project(live)


async def _run_project(project_id: str, until_stage: str | None = None) -> None:
    project = get_project(project_id)
    if not project:
        return
    try:
        live = get_project(project_id)
        if not live:
            return
        live["status"] = "running"
        live["current_stage"] = "intake"
        live["demo"] = providers.is_demo()
        live.setdefault("agent_runs", [])
        live.setdefault("stats", {})
        save_project(live)
        active = {**AGENT_PLAN}
        streaming.publish_status(
            project_id,
            stage="intake",
            stage_title="需求",
            status="running",
            detail="规划 Agent 正在分析需求并决定默认项",
            agent=AGENT_MAIN,
            running=True,
        )

        # 1) Model plans the design from the user description. No whitelist:
        # model output is accepted as a design draft, then validated by tools
        # and datasheet evidence downstream.
        _set_active_agent(
            project_id,
            {
                "id": "plan",
                "name": AGENT_PLAN["name"],
                "role": "subagent",
                "detail": "正在把需求拆成主控 / IO / 电源 / netlist 计划",
                "stage": "plan",
            },
        )
        model_name = "demo" if providers.is_demo() else providers.get_config().model

        def on_plan_token(text: str) -> None:
            streaming.publish_token(project_id, text, agent=active, model=model_name, stage="plan")

        try:
            plan_data, plan_meta = await agent.plan(live, on_token=on_plan_token)
        finally:
            _set_active_agent(project_id, None)
        live = get_project(project_id) or live
        accepted: list[str] = []
        if plan_data:
            live["spec"], accepted = agent.apply_plan(live["spec"], plan_data)
            # Re-apply a user-confirmed MCU after plan regeneration so an explicit
            # confirmation is never silently overwritten by the model plan.
            pending_choice = live.get("mcu_choice")
            if isinstance(pending_choice, dict) and (pending_choice.get("mpn") or pending_choice.get("lcsc")):
                try:
                    live["spec"] = eda_schematic.apply_mcu_choice(live["spec"], pending_choice)
                except ValueError:
                    pass
            _apply_meta(live, plan_meta)
            _record_agent_run(live, "plan", plan_data, plan_meta, accepted)
            mcu = live["spec"].get("mcu", {})
            assumptions = live["spec"].get("assumptions") or []
            review = live["spec"].get("selection_review") or []
            _append_message(
                live,
                {
                    "role": "assistant",
                    "content": (
                        f"规划 Agent（{plan_meta.get('label', 'model')}）已完成："
                        f"主控 {mcu.get('part', 'unknown')}，"
                        f"器件 {len(live['spec'].get('design', {}).get('components', []))} 个，"
                        f"网络 {len(live['spec'].get('design', {}).get('nets', []))} 个；"
                        f"自主 assumptions {len(assumptions)} 条，NEEDS_REVIEW {len(review)} 条。"
                        "产物见 intake/agent_plan.json；datasheet 与工具校验随后进行。"
                    ),
                    "provider": plan_meta.get("label", ""),
                    "agent": dict(AGENT_PLAN),
                },
                stage="plan",
            )
            save_project(live)
            web = plan_meta.get("web_search")
            if isinstance(web, dict) and not web.get("ok"):
                errors = "；".join(str(item) for item in (web.get("errors") or [])[:3])
                _append_message(
                    live,
                    {
                        "role": "assistant",
                        "content": (
                            f"web_search 没有返回可用结果（{web.get('error') or 'SEARCH_UNAVAILABLE'}）"
                            + (f"：{errors}" if errors else "")
                            + "。本轮不使用任何伪造 URL，缺少证据的字段保持 NEEDS_REVIEW。"
                        ),
                        "provider": "web_search",
                        "agent": dict(TOOL_AGENTS["web_search"]),
                        "status": "warning",
                    },
                    stage="plan",
                )
            elif isinstance(web, dict) and web.get("ok"):
                urls = [str(row.get("url") or "") for row in (web.get("results") or [])[:4] if row.get("url")]
                _append_message(
                    live,
                    {
                        "role": "assistant",
                        "content": "web_search 已返回真实资料：" + "；".join(urls) + "。以上 URL 作为 datasheet/规则证据使用。",
                        "provider": "web_search",
                        "agent": dict(TOOL_AGENTS["web_search"]),
                    },
                    stage="plan",
                )
            save_project(live)
            hard = live["spec"].get("blocking_questions") or []
            if hard:
                # Only a genuine hard blocker stops the run.  Every soft
                # question was already converted into an assumption by apply_plan.
                lines = []
                for question in hard[:5]:
                    options = " / ".join(question.get("options") or [])
                    lines.append(
                        f"- {question.get('question')}"
                        + (f"（为什么是阻塞：{question.get('why_blocking')}）" if question.get("why_blocking") else "")
                        + (f" 可选：{options}" if options else "")
                    )
                content = "需要你确认（硬阻塞 / 安全风险，不属于可默认选型）：\n" + "\n".join(lines)
                _append_message(
                    live,
                    {"role": "assistant", "content": content, "provider": plan_meta.get("label", ""), "agent": dict(AGENT_PLAN)},
                    stage="plan",
                )
                live["status"] = "blocked"
                live["running"] = False
                live.pop("active_agent", None)
                stage_obj = next((s for s in live.get("stages", []) if s.get("id") == "intake"), None)
                if stage_obj is not None:
                    stage_obj["status"] = "blocked"
                save_project(live)
                streaming.publish_status(
                    project_id,
                    stage="intake",
                    stage_title="需求",
                    status="blocked",
                    detail="存在硬阻塞/安全风险，等待用户确认",
                    agent=AGENT_PLAN,
                    running=False,
                )
                streaming.publish_done(project_id, live)
                return
        else:
            _record_agent_run(live, "plan", None, plan_meta)
            error_text = str(plan_meta.get("error", "unknown"))
            message_text = (
                f"规划模型调用失败：{error_text}。{_demo_notice()}"
                if providers.is_demo()
                else f"规划模型调用失败：{error_text}。已保留现有设计/产物，不会伪造模型结果。"
            )
            _append_message(
                live,
                {
                    "role": "assistant",
                    "content": message_text,
                    "provider": "demo" if providers.is_demo() else "error",
                    "agent": dict(AGENT_PLAN),
                    "status": "error",
                },
                stage="plan",
            )
            save_project(live)

        # 2) Datasheet fetching is blocking I/O; keep the event loop responsive
        # so the UI can still render stage progress while PDFs download.
        streaming.publish_status(
            project_id,
            stage="sourcing",
            stage_title="选型",
            status="running",
            detail="正在生成产物、抓取 datasheet 并核对证据",
            agent=AGENT_MAIN,
            running=True,
        )
        try:
            artifacts = await asyncio.to_thread(build_artifacts, live["spec"], True)
        except ValueError as exc:
            message = (
                f"产物生成被拒绝：{exc}。"
                + (" 当前是 Demo 模式，没有真实模型规划，不会伪造完整设计。" if providers.is_demo() else " 请检查模型返回的 components/nets 是否完整。")
            )
            _append_message(
                live,
                {"role": "assistant", "content": message, "provider": "demo" if providers.is_demo() else "error", "agent": dict(AGENT_PLAN), "status": "error"},
                stage="intake",
            )
            live["status"] = "failed"
            live["running"] = False
            live.pop("active_agent", None)
            save_project(live)
            streaming.publish_status(
                project_id,
                stage="intake",
                stage_title="需求",
                status="failed",
                detail=message,
                agent=AGENT_PLAN,
                running=False,
            )
            streaming.publish_error(project_id, message, error=type(exc).__name__, stage="intake")
            streaming.publish_done(project_id, live)
            return

        spec_now = live.get("spec") or {}
        if spec_now.get("assumptions") or spec_now.get("selection_review"):
            artifacts.setdefault("intake", []).append(
                _artifact(
                    "assumptions",
                    "assumptions.json",
                    "json",
                    {
                        "autonomy": live.get("autonomy") or spec_now.get("autonomy") or "ask",
                        "assumptions": spec_now.get("assumptions") or [],
                        "blocking_questions": spec_now.get("blocking_questions") or [],
                        "selection_review": spec_now.get("selection_review") or [],
                    },
                    "Agent 自主决定记录（assumption）与 NEEDS_REVIEW 清单；不是免检结论。",
                )
            )
        web_research = plan_meta.get("web_search")
        if isinstance(web_research, dict):
            artifacts.setdefault("intake", []).append(
                _artifact(
                    "web_research",
                    "web_research.json",
                    "json",
                    web_research,
                    "真实 web_search 工具结果与失败尝试；只引用返回的 URL。",
                )
            )

        # Real lceda-pro schematic draft. This is deliberately separate from
        # the Python netlist view: it places library symbols, adds power/ground
        # flags, exports the EDA SVG and runs the real EDA ERC.
        if live["spec"].get("design") and until_stage in {None, "schematic", "pcb", "fab", "bringup"}:
            _set_active_agent(
                project_id,
                {
                    "id": "eda",
                    "name": "嘉立创 EDA",
                    "role": "tool",
                    "provider": "lceda-pro",
                    "detail": "正在放置符号 / 连线 / 导出 SVG / 运行 EDA ERC",
                    "stage": "schematic",
                },
            )
            streaming.publish_status(
                project_id,
                stage="schematic",
                stage_title="原理图",
                status="running",
                detail="嘉立创 EDA 正在放置符号、连线、导出 SVG 并运行 ERC",
                agent=TOOL_AGENTS["lceda-pro"],
                running=True,
            )
            try:
                # Pass the resolved design rules (incl. allow_test_points) so the
                # schematic/BOM generator never has to guess project settings.
                live["spec"]["pcb_options"] = _pcb_options(live)
                save_project(live)
                eda_result = await asyncio.to_thread(
                    eda_schematic.build,
                    project_id,
                    live["spec"],
                    live.get("mcu_choice") if isinstance(live.get("mcu_choice"), dict) else None,
                )
            finally:
                _set_active_agent(project_id, None)
            live = get_project(project_id) or live
            _apply_eda_result(project_id, live, artifacts, eda_result)

        # Real JLC library availability check for the critical parts. This is
        # a tool call, not a model guess: missing / alternative results are
        # written into the sourcing stage for the user to confirm.
        design_components = live["spec"].get("design", {}).get("components", [])
        # Pick the critical parts by category/family, never by a fixed ref list.
        critical = [
            c
            for c in design_components
            if any(
                key in str(c.get("category", "")).lower() + " " + str(c.get("mpn", "")).lower()
                for key in ("mcu", "主控", "单片机", "rtc", "实时时钟", "clock", "显示", "lcd", "oled", "display")
            )
        ][:4]
        if critical:
            _set_active_agent(
                project_id,
                {
                    "id": "eda-library",
                    "name": "嘉立创库核对",
                    "role": "tool",
                    "provider": "eda-library",
                    "detail": "正在核对关键器件的嘉立创 EDA 系统库型号 / 封装 / 替代料",
                    "stage": "sourcing",
                },
            )
            streaming.publish_status(
                project_id,
                stage="sourcing",
                stage_title="选型",
                status="running",
                detail="正在核对关键器件的嘉立创 EDA 系统库型号 / 封装 / 替代料",
                agent=TOOL_AGENTS["eda-library"],
                running=True,
            )
            try:
                lib = await asyncio.to_thread(eda_library.check_parts, critical)
            finally:
                _set_active_agent(project_id, None)
            live = get_project(project_id) or live
            artifacts.setdefault("sourcing", []).append(
                _artifact(
                    "library_check",
                    "library_check.json",
                    "json",
                    lib,
                    "嘉立创 EDA 系统库核对结果；替代料必须用户确认后才能改 BOM。",
                )
            )
            if lib.get("ok"):
                missing = [r for r in lib.get("results", []) if r["status"] in {"missing", "error"}]
                alternatives = [r for r in lib.get("results", []) if r["status"] == "alternative"]
                if missing:
                    _append_message(
                        live,
                        {
                            "role": "assistant",
                            "content": (
                                "嘉立创库核对："
                                + "；".join(f"{r['ref']} {r['mpn']} 未精确命中" for r in missing)
                                + "。已标记 NEEDS_REVIEW，本轮继续，不阻塞；"
                                "投板前可以指定替代料或上传封装/引脚定义。"
                            ),
                            "provider": "eda-library",
                            "agent": dict(TOOL_AGENTS["eda-library"]),
                        },
                        stage="sourcing",
                    )
                elif alternatives:
                    _append_message(
                        live,
                        {
                            "role": "assistant",
                            "content": (
                                "嘉立创库核对："
                                + "；".join(
                                    f"{r['ref']} {r['mpn']} 未精确命中，候选 "
                                    + ", ".join(a.get("name", "") for a in r.get("alternatives", [])[:3])
                                    for r in alternatives
                                )
                                + "。已标记 NEEDS_REVIEW，本轮继续；投板前再确认替代料。"
                            ),
                            "provider": "eda-library",
                            "agent": dict(TOOL_AGENTS["eda-library"]),
                        },
                        stage="sourcing",
                    )
            save_project(live)

        artifacts.setdefault("intake", []).append(
            _artifact(
                "agent_plan",
                "agent_plan.json",
                "json",
                {
                    "provider": plan_meta.get("label", ""),
                    "model": plan_meta.get("model", ""),
                    "accepted": accepted,
                    "error": plan_meta.get("error", ""),
                    "streaming": bool(plan_meta.get("streaming")),
                    "stream_fallback": bool(plan_meta.get("stream_fallback")),
                    "stream_fallback_reason": plan_meta.get("stream_fallback_reason", ""),
                    "web_search": plan_meta.get("web_search") or {},
                    "plan": plan_data,
                },
                "模型规划结果；后续由 datasheet/netlist 工具校验，不是免检结论。",
            )
        )

        for stage in STAGES:
            live = get_project(project_id)
            if not live:
                return
            stage_obj = next((s for s in live["stages"] if s["id"] == stage["id"]), None)
            if not stage_obj:
                continue
            stage_obj["status"] = "running"
            live["current_stage"] = stage["id"]
            live["status"] = "running"
            save_project(live)
            streaming.publish_status(
                project_id,
                stage=stage["id"],
                stage_title=stage["title"],
                status="running",
                detail=str(stage.get("description") or ""),
                agent=AGENT_MAIN,
                running=True,
            )
            await asyncio.sleep(0.45)
            stage_artifacts = artifacts.get(stage["id"], [])

            # 3) Model reviews the two stages where a second look matters most.
            if stage["id"] in {"sourcing", "schematic"} and plan_data:
                payload: dict[str, Any] = {"summary": live["spec"].get("mcu")}
                if stage["id"] == "sourcing":
                    payload["components"] = live["spec"].get("design", {}).get("components", [])[:40]
                    payload["datasheets"] = next(
                        (a["content"] for a in stage_artifacts if a["id"] == "datasheet_facts"), {}
                    )
                else:
                    payload["netlist"] = next(
                        (a["content"] for a in stage_artifacts if a["id"] == "schematic_netlist"), {}
                    )
                    payload["checks"] = next(
                        (a["content"] for a in stage_artifacts if a["id"] == "schematic_checks"), {}
                    )
                _set_active_agent(
                    project_id,
                    {
                        "id": "review",
                        "name": AGENT_REVIEW["name"],
                        "role": "subagent",
                        "detail": f"正在独立审查「{stage['title']}」的 netlist / 检查结果",
                        "stage": f"{stage['id']}.review",
                    },
                )
                streaming.publish_status(
                    project_id,
                    stage=f"{stage['id']}.review",
                    stage_title=f"{stage['title']}审查",
                    status="running",
                    detail=f"独立审查「{stage['title']}」的 netlist / 工具检查结果",
                    agent=AGENT_REVIEW,
                    running=True,
                )

                def on_review_token(text: str, _stage: str = str(stage["id"])) -> None:
                    streaming.publish_token(project_id, text, agent=AGENT_REVIEW, model=model_name, stage=_stage)

                try:
                    review_data, review_meta = await agent.review(stage["id"], live, payload, on_token=on_review_token)
                finally:
                    _set_active_agent(project_id, None)
                live = get_project(project_id) or live
                _apply_meta(live, review_meta)
                _record_agent_run(live, f"{stage['id']}.review", review_data, review_meta)
                review = review_data or {}
                review_web = review_meta.get("web_search")
                if isinstance(review_web, dict) and not review_web.get("ok"):
                    _append_message(
                        live,
                        {
                            "role": "assistant",
                            "content": (
                                f"「{stage['title']}」审查阶段的 web_search 失败（{review_web.get('error') or 'SEARCH_UNAVAILABLE'}）；"
                                "审查仅基于已有工具结果，不伪造外部 URL。"
                            ),
                            "provider": "web_search",
                            "agent": dict(TOOL_AGENTS["web_search"]),
                            "status": "warning",
                        },
                        stage=stage["id"],
                    )
                _append_message(
                    live,
                    {
                        "role": "assistant",
                        "content": (
                            f"{stage['title']}审查 Agent（{review_meta.get('label', 'model')}）完成："
                            f"{str(review.get('summary') or review_meta.get('error') or '无摘要')[:240]}"
                            f"；问题 {len(review.get('issues') or [])} 条。见 agent_review.json。"
                        ),
                        "provider": review_meta.get("label", ""),
                        "agent": dict(AGENT_REVIEW),
                    },
                    stage=stage["id"],
                )
                stage_artifacts.append(
                    _artifact(
                        "agent_review",
                        "agent_review.json",
                        "json",
                        {
                            "provider": review_meta.get("label", ""),
                            "model": review_meta.get("model", ""),
                            "error": review_meta.get("error", ""),
                            "streaming": bool(review_meta.get("streaming")),
                            "web_search": review_meta.get("web_search") or {},
                            "review": review_data,
                        },
                        "模型独立审查；只作证据，不替代工具检查。",
                    )
                )

            live["artifacts"][stage["id"]] = stage_artifacts
            stage_obj["artifacts"] = [a["id"] for a in stage_artifacts]
            stage_obj["status"] = "done"
            stats = live.setdefault("stats", {})
            stats["steps"] = int(stats.get("steps") or 0) + 1
            save_project(live)
            for artifact in stage_artifacts:
                streaming.publish_artifact(project_id, stage["id"], artifact)
            streaming.publish_status(
                project_id,
                stage=stage["id"],
                stage_title=stage["title"],
                status="done",
                detail=f"「{stage['title']}」完成，产物 {len(stage_artifacts)} 个",
                agent=AGENT_MAIN,
                running=True,
            )
            if until_stage and stage["id"] == until_stage:
                break
        live = get_project(project_id)
        if live:
            live["status"] = "done"
            live["running"] = False
            live.pop("active_agent", None)
            live["current_stage"] = until_stage or "bringup"
            save_project(live)
            streaming.publish_status(
                project_id,
                stage=live["current_stage"],
                stage_title=next((s["title"] for s in STAGES if s["id"] == live["current_stage"]), ""),
                status="done",
                detail="方案生成完成",
                agent=AGENT_MAIN,
                running=False,
            )
            streaming.publish_done(project_id, live)
    except Exception as exc:  # noqa: BLE001 - the run must always terminate visibly
        live = get_project(project_id)
        message = f"生成流程失败：{type(exc).__name__}: {exc}"
        if live:
            _append_message(
                live,
                {"role": "assistant", "content": message, "provider": "error", "agent": dict(AGENT_MAIN), "status": "error"},
            )
            live["status"] = "failed"
            live["running"] = False
            live.pop("active_agent", None)
            save_project(live)
            streaming.publish_status(
                project_id,
                stage=str(live.get("current_stage") or "intake"),
                status="failed",
                detail=message,
                agent=AGENT_MAIN,
                running=False,
            )
        streaming.publish_error(project_id, message, error=type(exc).__name__, stage=str((live or {}).get("current_stage") or ""))
        streaming.publish_done(project_id, live or {})


@app.exception_handler(Exception)
async def _unhandled(_request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__, "message": str(exc)})


def main() -> None:
    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    main()
