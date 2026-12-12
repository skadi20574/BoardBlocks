from __future__ import annotations

import asyncio
import json
import re
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, eda, eda_library, eda_schematic, prompts, providers, runtime
from .demo import STAGES, build_artifacts, now_iso
from .store import (
    get_project,
    list_projects,
    new_project,
    reset_for_run,
    save_project,
    seed_demo,
)

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DATA_ROOT = BASE.parent / "data"
EDA_DESIGN_ROOT = DATA_ROOT / "eda_designs"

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
    "pcb": ["pcb_plan", "drc"],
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


class ProjectIn(BaseModel):
    name: str = Field(default="未命名开发板", max_length=80)
    mode: str = Field(default="beginner", pattern="^(beginner|pro)$")
    description: str = Field(default="", max_length=4000)


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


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


class McuChoiceIn(BaseModel):
    """User-confirmed MCU choice. Never inferred, never auto-substituted."""

    mpn: str = Field(default="", max_length=120)
    lcsc: str = Field(default="", max_length=40)
    package: str = Field(default="", max_length=80)
    pins: int | None = Field(default=None, ge=0, le=2000)
    source: str = Field(default="user_selection", max_length=40)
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
    return {
        **project,
        "messages": messages,
        "runtime": _runtime_view(project),
        "gates": _gates(project),
        "required_artifacts": REQUIRED_ARTIFACTS,
        "subagents": _subagents_view(project, messages),
        "pending_mcu": _pending_mcu_view(project),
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
        "demo_mode": cfg["provider"] == "demo" or not cfg["has_key"],
        "stages": STAGES,
    }


@app.get("/api/eda/status")
async def eda_status(refresh: bool = False) -> dict[str, Any]:
    """Live JLCEDA run mode. Never derived from project JSON or chat history."""
    return await asyncio.to_thread(_eda_mode, refresh)


@app.get("/api/eda/probe")
async def eda_probe() -> dict[str, Any]:
    return eda.probe()


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return providers.public_config()


@app.post("/api/settings")
async def set_settings(data: SettingsIn) -> dict[str, Any]:
    return providers.update_config(data.model_dump())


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
    return _with_runtime(new_project(data.name, data.mode, data.description))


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
    if project.get("running"):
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
    save_project(project)
    task = asyncio.create_task(_run_project(project_id, until))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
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


@app.post("/api/projects/{project_id}/message")
async def message(project_id: str, data: MessageIn) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    text = data.text.strip()
    project.setdefault("messages", []).append({"role": "user", "content": text, "at": now_iso()})
    stats = project.setdefault("stats", {})
    stats["rounds"] = int(stats.get("rounds") or 0) + 1

    lowered = text.lower()
    start_words = ("开始", "生成", "run", "跑一下", "出方案")
    meta: dict[str, Any] | None = None
    if any(w in lowered for w in start_words):
        if not project.get("running"):
            reset_for_run(project)
            project["running"] = True
            project["status"] = "running"
            save_project(project)
            task = asyncio.create_task(_run_project(project_id, "schematic"))
            _TASKS.add(task)
            task.add_done_callback(_TASKS.discard)
            reply = "开始生成。这是本地控制指令，不消耗模型 token；设计问答仍会走 DeepSeek。流程会依次点亮需求、主控、IO、电源、选型、原理图，并在原理图阶段停下。"
        else:
            reply = "已经在生成了，右侧阶段轨会实时更新。"
        label = "local"
    else:
        history = [{"role": m["role"], "content": m["content"]} for m in project["messages"][-12:]]
        system_prompt = prompts.for_stage(project.get("current_stage"))
        reply, label, meta = await providers.chat(history, project, system_prompt)

    if meta:
        if meta.get("tokens") is not None:
            stats["tokens"] = int(stats.get("tokens") or 0) + int(meta["tokens"])
        if meta.get("tok_per_s") is not None:
            stats["tok_per_s"] = meta["tok_per_s"]
        if meta.get("cache_hit") is not None:
            stats["cache_hit"] = meta["cache_hit"]

    project["messages"].append({"role": "assistant", "content": reply, "at": now_iso(), "provider": label})
    save_project(project)
    return _with_runtime(project)


def _mcu_choice_payload(data: McuChoiceIn) -> dict[str, Any]:
    choice: dict[str, Any] = {
        "mpn": data.mpn.strip(),
        "lcsc": data.lcsc.strip().upper(),
        "package": data.package.strip(),
        "source": data.source.strip() or "user_selection",
    }
    if data.pins is not None:
        choice["pins"] = data.pins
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
        result = await asyncio.to_thread(eda_schematic.build, project_id, live["spec"], choice)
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
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return None
    return EDA_DESIGN_ROOT / project_id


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
            live.setdefault("messages", []).append(
                {
                    "role": "assistant",
                    "content": (
                        "嘉立创 EDA 当前处于**全离线模式**：在线器件库不可用，"
                        "AT89C51RC-24PU / C613530 等在线器件搜不到。请切换到半离线或在线模式后重试。"
                    ),
                    "at": now_iso(),
                    "provider": "eda-mode",
                    "agent": dict(TOOL_AGENTS["eda-mode"]),
                }
            )
        missing = eda_result.get("missing") or []
        live.setdefault("messages", []).append(
            {
                "role": "assistant",
                "content": (
                    f"嘉立创 EDA 已生成真实原理图：{eda_result.get('placed_count', 0)}/"
                    f"{eda_result.get('total_components', 0)} 个 BOM 器件，"
                    f"{len(pages)} 页，{eda_result.get('labels', eda_result.get('ports', 0))} 个网络标签。"
                    + (f"库中未找到：{', '.join(str(m.get('ref')) for m in missing[:8])}。" if missing else "")
                    + f" EDA ERC 返回 {len(eda_result.get('erc') or [])} 条；见 eda_schematic*.svg / eda_manifest.json。"
                ),
                "at": now_iso(),
                "provider": "lceda-pro",
                "agent": dict(TOOL_AGENTS["lceda-pro"]),
            }
        )
    else:
        schematic.append(
            _artifact(
                "eda_error",
                "eda_error.json",
                "json",
                eda_result,
                "真实 EDA 原理图生成失败；保留错误现场。",
            )
        )
        live.setdefault("messages", []).append(
            {
                "role": "assistant",
                "content": f"嘉立创 EDA 原理图生成失败：{eda_result.get('error')}。没有用 Python SVG 冒充成功。",
                "at": now_iso(),
                "provider": "lceda-pro",
                "agent": dict(TOOL_AGENTS["lceda-pro"]),
            }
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
        live.setdefault("agent_runs", [])
        stats = live.setdefault("stats", {})
        stats["rounds"] = int(stats.get("rounds") or 0) + 1
        save_project(live)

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
        try:
            plan_data, plan_meta = await agent.plan(live)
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
            live.setdefault("messages", []).append(
                {
                    "role": "assistant",
                    "content": (
                        f"规划 Agent（{plan_meta.get('label', 'model')}）已完成："
                        f"主控 {mcu.get('part', 'unknown')}，"
                        f"器件 {len(live['spec'].get('design', {}).get('components', []))} 个，"
                        f"网络 {len(live['spec'].get('design', {}).get('nets', []))} 个。"
                        "产物见 intake/agent_plan.json；下一步由 datasheet 和工具校验。"
                    ),
                    "at": now_iso(),
                    "provider": plan_meta.get("label", ""),
                    "agent": dict(AGENT_PLAN),
                }
            )
            save_project(live)
        else:
            _record_agent_run(live, "plan", None, plan_meta)
            live.setdefault("messages", []).append(
                {
                    "role": "assistant",
                    "content": f"规划模型调用失败：{plan_meta.get('error', 'unknown')}。已保留确定性兜底，不会伪造模型结果。",
                    "at": now_iso(),
                    "provider": "error",
                    "agent": dict(AGENT_PLAN),
                }
            )
            save_project(live)

        # 2) Datasheet fetching is blocking I/O; keep the event loop responsive
        # so the UI can still render stage progress while PDFs download.
        artifacts = await asyncio.to_thread(build_artifacts, live["spec"], True)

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
            try:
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
                    live.setdefault("messages", []).append(
                        {
                            "role": "assistant",
                            "content": (
                                "嘉立创库核对需要你确认："
                                + "；".join(f"{r['ref']} {r['mpn']} 缺失" for r in missing)
                                + "。可以改选同定义器件，或上传封装/引脚定义。"
                            ),
                            "at": now_iso(),
                            "provider": "eda-library",
                            "agent": dict(TOOL_AGENTS["eda-library"]),
                        }
                    )
                elif alternatives:
                    live.setdefault("messages", []).append(
                        {
                            "role": "assistant",
                            "content": (
                                "嘉立创库核对："
                                + "；".join(
                                    f"{r['ref']} {r['mpn']} 未精确命中，候选 "
                                    + ", ".join(a.get("name", "") for a in r.get("alternatives", [])[:3])
                                    for r in alternatives
                                )
                                + "。请确认替代料后再继续。"
                            ),
                            "at": now_iso(),
                            "provider": "eda-library",
                            "agent": dict(TOOL_AGENTS["eda-library"]),
                        }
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
                try:
                    review_data, review_meta = await agent.review(stage["id"], live, payload)
                finally:
                    _set_active_agent(project_id, None)
                live = get_project(project_id) or live
                _apply_meta(live, review_meta)
                _record_agent_run(live, f"{stage['id']}.review", review_data, review_meta)
                review = review_data or {}
                live.setdefault("messages", []).append(
                    {
                        "role": "assistant",
                        "content": (
                            f"{stage['title']}审查 Agent（{review_meta.get('label', 'model')}）完成："
                            f"{str(review.get('summary') or review_meta.get('error') or '无摘要')[:240]}"
                            f"；问题 {len(review.get('issues') or [])} 条。见 agent_review.json。"
                        ),
                        "at": now_iso(),
                        "provider": review_meta.get("label", ""),
                        "agent": dict(AGENT_REVIEW),
                    }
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
            if until_stage and stage["id"] == until_stage:
                break
        live = get_project(project_id)
        if live:
            live["status"] = "done"
            live["running"] = False
            live.pop("active_agent", None)
            live["current_stage"] = until_stage or "bringup"
            save_project(live)
    except Exception:
        live = get_project(project_id)
        if live:
            live["status"] = "failed"
            live["running"] = False
            live.pop("active_agent", None)
            save_project(live)
        raise


@app.exception_handler(Exception)
async def _unhandled(_request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__, "message": str(exc)})


def main() -> None:
    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    main()
