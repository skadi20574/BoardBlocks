from __future__ import annotations

import json
from typing import Any

from . import providers


def _system_plan() -> str:
    return (
        "你是 BoardBlocks 的硬件设计规划 Agent。只输出一个 JSON 对象，不要 Markdown，不要解释。"
        "不设主控白名单：任何主控都可以，但必须给出型号、厂商、封装、引脚数、供电和 datasheet 依据；"
        "没有依据的字段写 null 或 needs_evidence，不要编造 LCSC/封装/引脚。"
        "必须尊重用户明确指定的主控。用户说 AT89C51 就必须围绕 AT89C51 规划；"
        "8051 需要 5V、晶振、复位、EA、编程/下载接口。"
        "**外设必须来自用户需求或 datasheet 证据：没有需求证据就空列表/待确认，不默认 RTC、屏幕/显示、按键、蜂鸣器、LED。**"
        "只有用户明确提到某外设，或需求功能必须依赖它时，才加入 io/components；"
        "不要因为示例、模板或“常用开发板”就补屏幕/蜂鸣器/按键。"
        "如果信息不足生成完整 netlist，输出 needs_model_plan:true，并把 components/nets 设为空数组；"
        "不要编造外设或引脚来凑一个计划。"
        "器件和网络要形成完整设计：每个 pin 最多属于一个 net；每个 net 至少连接两个 pin；"
        "每个 component 至少出现在一个 net 中；必须包含至少 3 个测试点（TP 开头），覆盖电源、GND、复位/使能。"
        "datasheet_url 优先给可直接下载的 PDF；不确定就给 null 并写 needs_evidence。"
        "JSON schema: {"
        "needs_model_plan:boolean,"
        "mcu:{part,manufacturer,package,pin_count,supply,datasheet_url,reason},"
        "io:[{device,interface,voltage,pins:[string],notes}],"
        "power:{input,rails:[{name,source,load,budget}]},"
        "board:{width,height,layers},"
        "components:[{ref,mpn,category,package,qty,lcsc,datasheet_url,reason}],"
        "nets:[{name,pins:[string]}],"
        "notes:[string]"
        "}. pins 使用 `REF.PIN` 格式；component 的 ref 必须唯一。"
    )


def _system_review(stage: str) -> str:
    return (
        f"你是 BoardBlocks 的 {stage} 审查 Agent。只输出 JSON 对象，不要 Markdown。"
        "基于给定设计、netlist 和 datasheet 证据指出真实风险；没有证据就写 needs_evidence。"
        "不要引入未给出的器件或引脚。JSON schema: "
        "{summary:string, issues:[string], recommendations:[string], confidence:number}."
    )


async def plan(project: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    user = json.dumps(
        {
            "description": project.get("description", ""),
            "mode": project.get("mode", "beginner"),
            "current_spec": project.get("spec", {}),
            "task": "为这块开发板生成可执行设计计划和完整逻辑 netlist。",
        },
        ensure_ascii=False,
    )
    data, label, meta = await providers.complete_json(_system_plan(), user)
    meta = {**meta, "label": label, "stage": "plan"}
    if data.get("error"):
        return None, {**meta, "error": data["error"]}
    return data, meta


def _clean_components(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in raw[:80]:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("ref") or "").strip()
        mpn = str(item.get("mpn") or "").strip()
        if not ref or not mpn or ref in seen:
            continue
        seen.add(ref)
        out.append(
            {
                "ref": ref,
                "mpn": mpn,
                "category": str(item.get("category") or "Other"),
                "package": str(item.get("package") or "needs_evidence"),
                "qty": int(item.get("qty") or 1),
                "lcsc": str(item.get("lcsc") or ""),
                "datasheet_url": str(item.get("datasheet_url") or ""),
                "reason": str(item.get("reason") or ""),
                "pins": [],
            }
        )
    return out


def _clean_nets(raw: Any, refs: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:120]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        pins = item.get("pins") or []
        if not name or not isinstance(pins, list):
            continue
        valid: list[str] = []
        for pin in pins:
            text = str(pin).strip()
            if "." not in text:
                continue
            ref, pin_name = text.split(".", 1)
            if ref in refs and pin_name:
                valid.append(f"{ref}.{pin_name}")
        if len(valid) >= 2:
            out.append({"name": name, "pins": valid})
    return out


def apply_plan(spec: dict[str, Any], data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    accepted: list[str] = []
    mcu = data.get("mcu") or {}
    part = str(mcu.get("part") or "").strip()
    if part:
        spec["mcu"] = {
            "part": part,
            "family": str(mcu.get("family") or ("8051" if "89C" in part.upper() else "unknown")),
            "vendor": str(mcu.get("manufacturer") or ""),
            "package": str(mcu.get("package") or "needs_evidence"),
            "pin_count": mcu.get("pin_count"),
            "supply": str(mcu.get("supply") or "needs_evidence"),
            "datasheet_url": str(mcu.get("datasheet_url") or ""),
            "reason": str(mcu.get("reason") or "模型规划"),
        }
        accepted.append(f"mcu={part}")

    components = _clean_components(data.get("components"))
    refs = {c["ref"] for c in components}
    nets = _clean_nets(data.get("nets"), refs)
    wants_plan = bool(data.get("needs_model_plan"))
    if components and nets and not wants_plan:
        spec["design"] = {"components": components, "nets": nets}
        spec["plan_status"] = "READY"
        spec["plan_source"] = "model"
        accepted.append(f"components={len(components)}")
        accepted.append(f"nets={len(nets)}")
    else:
        # No evidence-backed plan: keep an existing confirmed plan, but never
        # fill the gap with a default screen / RTC / keys / buzzer / LED.
        existing = spec.get("design") or {}
        if not (existing.get("components") and existing.get("nets")):
            spec["design"] = {"components": [], "nets": []}
        spec["plan_status"] = "NEEDS_MODEL_PLAN"
        accepted.append("needs_model_plan")
        if components and not nets:
            accepted.append("components_without_nets_rejected")

    io = data.get("io")
    if isinstance(io, list) and io:
        clean = []
        for item in io[:24]:
            if not isinstance(item, dict) or not item.get("device"):
                continue
            pins = item.get("pins") or []
            if isinstance(pins, str):
                pins = [pins]
            clean.append(
                {
                    "device": str(item["device"]),
                    "interface": str(item.get("interface") or ""),
                    "voltage": str(item.get("voltage") or spec["mcu"].get("supply") or ""),
                    "pins": [str(p) for p in pins][:12],
                    "notes": str(item.get("notes") or ""),
                }
            )
        if clean:
            spec["io"] = clean
            accepted.append(f"io={len(clean)}")

    power = data.get("power") or {}
    rails = power.get("rails")
    if isinstance(rails, list) and rails:
        clean_rails = []
        for rail in rails[:8]:
            if isinstance(rail, dict) and rail.get("name"):
                clean_rails.append(
                    {
                        "name": str(rail["name"]),
                        "source": str(rail.get("source") or ""),
                        "load": str(rail.get("load") or ""),
                        "budget": str(rail.get("budget") or ""),
                    }
                )
        if clean_rails:
            spec["power"]["input"] = str(power.get("input") or spec["power"].get("input") or "")
            spec["power"]["rails"] = clean_rails
            accepted.append(f"rails={len(clean_rails)}")

    board = data.get("board") or {}
    try:
        width = float(board.get("width") or spec["board"]["width"])
        height = float(board.get("height") or spec["board"]["height"])
        layers = int(board.get("layers") or spec["board"]["layers"])
        if 20 <= width <= 400 and 20 <= height <= 400 and layers in {1, 2, 4, 6}:
            spec["board"]["width"] = width
            spec["board"]["height"] = height
            spec["board"]["layers"] = layers
            accepted.append(f"board={width:g}x{height:g}/{layers}L")
    except Exception:
        pass
    return spec, accepted


async def review(stage: str, project: dict[str, Any], payload: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    user = json.dumps(
        {
            "description": project.get("description", ""),
            "spec": project.get("spec", {}),
            "stage": stage,
            "payload": payload,
        },
        ensure_ascii=False,
    )[:20000]
    data, label, meta = await providers.complete_json(_system_review(stage), user)
    meta = {**meta, "label": label, "stage": stage}
    if data.get("error"):
        return None, {**meta, "error": data["error"]}
    return data, meta
