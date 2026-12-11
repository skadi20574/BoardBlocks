from __future__ import annotations

import asyncio
import json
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


@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_demo()
    yield


app = FastAPI(title="BoardBlocks", version="0.1.0-alpha.1", lifespan=lifespan)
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


class ApproveIn(BaseModel):
    stage: str


class SettingsIn(BaseModel):
    provider: str = "demo"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    api_key: str = ""
    clear_key: bool = False


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


def _with_runtime(project: dict[str, Any]) -> dict[str, Any]:
    return {**project, "runtime": runtime.build(project)}


def _artifact(aid: str, name: str, kind: str, content: Any, note: str = "") -> dict[str, Any]:
    return {"id": aid, "name": name, "kind": kind, "content": content, "demo": False, "note": note}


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
            "tokens": meta.get("tokens"),
            "tok_per_s": meta.get("tok_per_s"),
            "cache_hit": meta.get("cache_hit"),
            "error": meta.get("error", ""),
            "accepted": accepted or [],
            "at": now_iso(),
            "result": data,
        }
    )


@app.get("/api/health")
async def health() -> dict[str, Any]:
    cfg = providers.public_config()
    return {
        "ok": True,
        "app": "BoardBlocks",
        "version": "0.1.0-alpha.1",
        "eda": eda.health(),
        "provider": cfg,
        "demo_mode": cfg["provider"] == "demo" or not cfg["has_key"],
        "stages": STAGES,
    }


@app.get("/api/eda/probe")
async def eda_probe() -> dict[str, Any]:
    return eda.probe()


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return providers.public_config()


@app.post("/api/settings")
async def set_settings(data: SettingsIn) -> dict[str, Any]:
    return providers.update_config(data.model_dump())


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
async def approve(project_id: str, data: ApproveIn) -> dict[str, Any]:
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    stage = next((s for s in project.get("stages", []) if s["id"] == data.stage), None)
    if not stage:
        raise HTTPException(status_code=404, detail="stage not found")
    if stage.get("status") != "done":
        raise HTTPException(status_code=409, detail="stage is not done")
    stage["status"] = "approved"
    project["updated_at"] = now_iso()
    save_project(project)
    return _with_runtime(project)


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
        plan_data, plan_meta = await agent.plan(live)
        live = get_project(project_id) or live
        accepted: list[str] = []
        if plan_data:
            live["spec"], accepted = agent.apply_plan(live["spec"], plan_data)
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
            eda_result = await asyncio.to_thread(eda_schematic.build, project_id, live["spec"])
            if eda_result.get("ok"):
                pages = eda_result.get("pages") or []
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
                        )
                    )
                new_artifacts.append(
                    _artifact(
                        "eda_erc",
                        "eda_erc.json",
                        "json",
                        eda_result.get("erc") or [],
                        "嘉立创 EDA sch_Drc.check 真实返回值。",
                    )
                )
                new_artifacts.append(
                    _artifact(
                        "eda_manifest",
                        "eda_manifest.json",
                        "json",
                        eda_result.get("manifest") or {},
                        "真实 EDA 工程、分页、器件与缺失清单。",
                    )
                )
                artifacts["schematic"][0:0] = new_artifacts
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
                    }
                )
                save_project(live)
            else:
                artifacts.setdefault("schematic", []).append(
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
                    }
                )
                save_project(live)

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
            lib = await asyncio.to_thread(eda_library.check_parts, critical)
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
                review_data, review_meta = await agent.review(stage["id"], live, payload)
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
            live["current_stage"] = until_stage or "bringup"
            save_project(live)
    except Exception:
        live = get_project(project_id)
        if live:
            live["status"] = "failed"
            live["running"] = False
            save_project(live)
        raise


@app.exception_handler(Exception)
async def _unhandled(_request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__, "message": str(exc)})


def main() -> None:
    uvicorn.run("app.main:app", host="127.0.0.1", port=8765, reload=False)


if __name__ == "__main__":
    main()
