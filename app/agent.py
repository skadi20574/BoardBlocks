from __future__ import annotations

import json
import re
from typing import Any, Callable

from . import providers, tools_web

# Autonomous-execution vocabulary.  These are not commands the UI must send:
# a normal engineering description is enough for the agent to start working.
AUTO_WORDS = (
    "你自己决定",
    "你决定",
    "你来决定",
    "由你决定",
    "别问",
    "不要问",
    "不用问",
    "不必问",
    "实现功能就好",
    "实现功能即可",
    "按你的",
    "你看着办",
    "随便你",
    "合理默认",
    "默认即可",
    "不用确认",
)
START_WORDS = (
    "开始生成",
    "开始方案",
    "开始设计",
    "开始",
    "生成方案",
    "出方案",
    "生成原理图",
    "跑一下",
    "继续生成",
    "继续执行",
    "run",
    "go ahead",
)
CHAT_PREFIXES = (
    "为什么",
    "为何",
    "怎么",
    "如何",
    "什么是",
    "是什么",
    "解释",
    "区别",
    "能不能",
    "能否",
    "可以吗",
    "是否",
    "你好",
    "您好",
    "hello",
    "hi",
)
CHANGE_WORDS = (
    "加一个",
    "加个",
    "增加",
    "再加",
    "补充",
    "改成",
    "换成",
    "替换",
    "去掉",
    "删掉",
    "修改",
    "调整",
)
DESIGN_PATTERNS = {
    "mcu": (
        r"stc\d{2}",
        r"at89",
        r"stm32",
        r"esp32",
        r"esp8266",
        r"rp2040",
        r"nrf\d",
        r"gd32",
        r"ch32",
        r"8051",
        r"avr",
        r"atmega",
        r"cortex[- ]?m",
        r"单片机",
        r"主控",
    ),
    "function": (
        r"传感",
        r"湿度",
        r"土壤",
        r"温度",
        r"水泵",
        r"电机",
        r"继电器",
        r"舵机",
        r"风扇",
        r"加热",
        r"显示",
        r"屏幕",
        r"采集",
        r"检测",
        r"控制",
        r"报警",
        r"zigbee",
        r"wifi",
        r"蓝牙",
        r"lora",
    ),
    "power": (
        r"type[- ]?c",
        r"usb",
        r"\b5\s*v\b",
        r"\b3\.3\s*v\b",
        r"\b12\s*v\b",
        r"\b9\s*v\b",
        r"锂电池",
        r"电源",
        r"ldo",
        r"dc[- ]?dc",
        r"电池",
        r"供电",
    ),
    "board": (
        r"lqfp",
        r"qfn",
        r"dip",
        r"sop",
        r"tssop",
        r"封装",
        r"pcb",
        r"原理图",
        r"板",
        r"开发板",
        r"系统",
        r"模块",
        r"电路",
    ),
}

DEFAULT_PART_HINTS = {
    "USB-UART": "CH340C",
    "I2C ADC/DAC": "PCF8591",
    "N-MOS low-side switch": "AO3400",
    "LDO 3.3V": "AMS1117-3.3",
}


def _system_plan() -> str:
    defaults = "、".join(f"{role}={part}" for role, part in DEFAULT_PART_HINTS.items())
    return (
        "你是 BoardBlocks 的自主硬件设计规划 Agent。你的输出是执行计划，不是聊天。"
        "只输出一个 JSON 对象，不要 Markdown，不要解释。"
        "【自主原则】"
        "1) 用户说“你自己决定 / 别问 / 实现功能就好 / 合理默认”时，绝不反问 A/B、阈值、封装或默认型号；"
        "做工程上合理的默认，并逐条写入 assumptions（decision/reason/risk/reversible）。"
        f"2) 允许的常见默认：{defaults}；USB-C 16P、0603 阻容、S8050/AO3400 低边开关、1N4148 续流。"
        "只有需求真的需要才使用；不要添加用户没要求的屏幕/RTC/按键/蜂鸣器/LED。"
        "3) 只有硬阻塞或安全风险才写 blocking_questions（severity=hard），例如用户给的电压与器件绝对最大额定冲突、"
        "执行器电流超过供电/连接器能力且不存在安全默认、用户参数自相矛盾。其余全部默认并记录 assumption；"
        "soft 问题不要问用户，自己决定并写 assumption。"
        "4) 没有 datasheet / LCSC / 封装证据的字段写 needs_evidence 或 null，绝不编造；选型状态是 NEEDS_REVIEW。"
        "5) 需要外部事实（datasheet、DDR 布线规则、器件额定电流）时，在 web_queries 给 1-3 个具体查询；"
        "工具会返回真实 URL 证据，随后你基于证据修正。不要自己编 URL。"
        "6) 必须给出可执行计划：mcu、电源树、IO、components、nets。pins 用 `REF.PIN`；每个 net 至少 2 个 pin；"
        "每个 component 至少出现在一个 net；至少 3 个 TP 测试点覆盖电源/GND/复位或使能。"
        "7) 尊重用户指定的主控/封装/电压，不替换；不设主控白名单，任何型号都可以，但必须给型号/厂商/封装/供电依据。"
        "8) 如果用户只给了很少信息，先按合理默认给出完整计划，不要用 needs_model_plan 逃避；"
        "只有确实无法形成 netlist 时才 needs_model_plan=true 且 components/nets 为空。"
        "JSON schema: {"
        "needs_model_plan:boolean, autonomy:'auto'|'ask',"
        "mcu:{part,manufacturer,package,pin_count,supply,datasheet_url,reason},"
        "io:[{device,interface,voltage,pins:[string],notes}],"
        "power:{input,rails:[{name,source,load,budget}]},"
        "board:{width,height,layers},"
        "components:[{ref,mpn,manufacturer,category,package,qty,lcsc,datasheet_url,reason}],"
        "nets:[{name,pins:[string]}],"
        "assumptions:[{decision,reason,risk,reversible}],"
        "blocking_questions:[{question,why_blocking,options:[string],severity:'hard'|'soft',default}],"
        "web_queries:[string],"
        "notes:[string]"
        "}. component 的 ref 必须唯一。"
    )


def _system_review(stage: str) -> str:
    return (
        f"你是 BoardBlocks 的 {stage} 独立审查 Agent。只输出 JSON 对象，不要 Markdown。"
        "基于给定设计、netlist、工具结果和 datasheet 证据指出真实风险；没有证据就写 needs_evidence。"
        "不要引入未给出的器件或引脚，不要编造 URL。需要外部事实时在 web_queries 给 1-3 个具体查询，"
        "工具会返回真实结果。JSON schema: "
        "{summary:string, issues:[string], recommendations:[string], confidence:number, web_queries:[string]}."
    )


def _dedupe(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if text and text not in out:
            out.append(text)
    return out


def _clean_assumptions(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:24]:
        if isinstance(item, str):
            decision, reason, risk = item.strip(), "", ""
        elif isinstance(item, dict):
            decision = str(item.get("decision") or item.get("choice") or item.get("item") or "").strip()
            reason = str(item.get("reason") or "").strip()
            risk = str(item.get("risk") or "").strip()
        else:
            continue
        if not decision or any(existing["decision"] == decision for existing in out):
            continue
        out.append(
            {
                "decision": decision,
                "reason": reason or "模型自主决定（可默认项）",
                "risk": risk,
                "reversible": bool(item.get("reversible", True)) if isinstance(item, dict) else True,
                "source": "model",
            }
        )
    return out


def _clean_blocking(raw: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Only hard blockers may interrupt the run.  Soft questions become assumptions."""
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return [], []
    hard: list[dict[str, Any]] = []
    soft: list[dict[str, Any]] = []
    for item in raw[:12]:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        severity = str(item.get("severity") or "hard").strip().lower()
        options = item.get("options") if isinstance(item.get("options"), list) else []
        record = {
            "question": question,
            "why_blocking": str(item.get("why_blocking") or item.get("why") or ""),
            "options": [str(option)[:120] for option in options][:5],
            "default": str(item.get("default") or ""),
            "severity": "hard",
        }
        if severity == "hard":
            hard.append(record)
        else:
            soft.append(
                {
                    "decision": str(item.get("default") or record["why_blocking"] or question)[:200],
                    "reason": "模型判断不是硬阻塞，自主采用默认",
                    "risk": record["why_blocking"],
                    "reversible": True,
                    "source": "model_soft_question",
                }
            )
    return hard, soft


def _selection_review(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    review: list[dict[str, Any]] = []
    for component in components:
        missing: list[str] = []
        if not str(component.get("datasheet_url") or "").strip():
            missing.append("datasheet_url")
        if not str(component.get("lcsc") or "").strip():
            missing.append("lcsc")
        package = str(component.get("package") or "").strip()
        if not package or package == "needs_evidence":
            missing.append("package")
        if missing:
            review.append(
                {
                    "ref": component.get("ref"),
                    "mpn": component.get("mpn"),
                    "missing": missing,
                    "status": "NEEDS_REVIEW",
                }
            )
    return review


def _with_web_evidence(user_prompt: str, research: dict[str, Any]) -> str:
    evidence = tools_web.evidence_block(research.get("results") or [])
    if not evidence:
        return user_prompt
    return (
        user_prompt
        + "\n\n【真实网络搜索结果（tool: web_search）】\n"
        + evidence
        + "\n\n请只使用上面出现的 URL 作为外部证据；无法确认的字段仍写 needs_evidence，不要编造。"
    )


def _merge_refined_plan(original: dict[str, Any], refined: Any) -> dict[str, Any]:
    if not isinstance(refined, dict) or refined.get("error"):
        return original
    merged = dict(refined)
    for key in ("mcu", "components", "nets", "io", "power", "board", "assumptions", "blocking_questions"):
        if not merged.get(key) and original.get(key):
            merged[key] = original[key]
    merged["web_queries"] = original.get("web_queries") or refined.get("web_queries") or []
    return merged


async def _research(data: dict[str, Any], project: dict[str, Any], meta: dict[str, Any], stage: str) -> dict[str, Any]:
    """Run real web search for the model's evidence queries (one pass only)."""
    if providers.is_demo() or not tools_web.enabled():
        return {"data": data, "meta": meta}
    queries = [str(item) for item in (data.get("web_queries") or []) if str(item or "").strip()][:3]
    spec = project.get("spec") or {}
    mcu = data.get("mcu") if isinstance(data.get("mcu"), dict) else spec.get("mcu") or {}
    if not queries and not str(mcu.get("datasheet_url") or "").strip():
        part = str(mcu.get("part") or "").strip()
        if part:
            queries = [f"{part} datasheet pdf"]
    if not queries:
        return {"data": data, "meta": meta}
    research = await tools_web.search_many(queries, 5)
    meta = {**meta, "web_search": research, "web_queries": queries}
    if not research.get("ok"):
        return {"data": data, "meta": meta}
    if stage == "plan":
        system = _system_plan()
        user = _with_web_evidence(
            json.dumps(
                {
                    "description": project.get("description", ""),
                    "mode": project.get("mode", "beginner"),
                    "current_spec": spec,
                    "previous_plan": data,
                    "task": "基于真实搜索结果修正计划，输出完整 JSON。",
                },
                ensure_ascii=False,
            )[:24000],
            research,
        )
    else:
        system = _system_review(stage)
        user = _with_web_evidence(
            json.dumps(
                {
                    "description": project.get("description", ""),
                    "spec": spec,
                    "stage": stage,
                    "payload": data,
                },
                ensure_ascii=False,
            )[:24000],
            research,
        )
    refined, label, refined_meta = await providers.complete_json(system, user)
    if refined.get("error"):
        return {"data": data, "meta": {**meta, "web_refine_error": refined["error"]}}
    primary_streaming = bool(meta.get("streaming"))
    primary_fallback = bool(meta.get("stream_fallback"))
    meta = {
        **meta,
        **{
            key: value
            for key, value in refined_meta.items()
            if key not in {"web_search", "streaming", "stream_fallback", "stream_fallback_reason"}
        },
        "web_search": research,
        "label": label,
        "web_refined": True,
        # The primary plan call was the streamed one; the evidence-refinement
        # pass is a second, non-streamed request.  Record both truthfully.
        "streaming": primary_streaming,
        "stream_fallback": primary_fallback,
        "web_refined_streaming": bool(refined_meta.get("streaming")),
    }
    return {"data": _merge_refined_plan(data, refined), "meta": meta}


async def plan(
    project: dict[str, Any],
    on_token: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    spec = project.get("spec") or {}
    recent_users = [
        str(message.get("content") or "")
        for message in (project.get("messages") or [])
        if isinstance(message, dict) and message.get("role") == "user"
    ][-6:]
    user = json.dumps(
        {
            "description": project.get("description", ""),
            "recent_user_messages": recent_users,
            "mode": project.get("mode", "beginner"),
            "autonomy": project.get("autonomy") or "auto",
            "current_spec": spec,
            "existing_assumptions": spec.get("assumptions") or [],
            "task": "为这块开发板生成可执行设计计划和完整逻辑 netlist；能默认的自己决定并记录 assumption。",
        },
        ensure_ascii=False,
    )[:24000]
    data, label, meta = await providers.complete_json(_system_plan(), user, on_token=on_token)
    meta = {**meta, "label": label, "stage": "plan"}
    if data.get("error"):
        return None, {**meta, "error": data["error"]}

    research = await _research(data, project, meta, "plan")
    data, meta = research["data"], research["meta"]
    meta["label"] = str(meta.get("label") or label)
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
                "manufacturer": str(item.get("manufacturer") or ""),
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
    for item in raw[:160]:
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
            "vendor": str(mcu.get("manufacturer") or mcu.get("vendor") or ""),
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

    # Autonomy evidence is first-class project state: the UI can show exactly
    # what the agent decided on its own and what still needs a human review.
    hard_questions, soft_assumptions = _clean_blocking(data.get("blocking_questions"))
    assumptions = _clean_assumptions(data.get("assumptions")) + soft_assumptions
    existing_assumptions = spec.get("assumptions") if isinstance(spec.get("assumptions"), list) else []
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in [*existing_assumptions, *assumptions]:
        if not isinstance(item, dict):
            continue
        decision = str(item.get("decision") or "").strip()
        if not decision or decision in seen:
            continue
        seen.add(decision)
        merged.append(item)
    spec["assumptions"] = merged[-24:]
    spec["blocking_questions"] = hard_questions
    autonomy = str(data.get("autonomy") or "").strip().lower()
    if autonomy in {"auto", "ask"}:
        spec["autonomy"] = autonomy
    review = _selection_review(components)
    spec["selection_review"] = review
    spec["review_status"] = "NEEDS_REVIEW" if review or any(
        str(c.get("package") or "") == "needs_evidence" for c in components
    ) else "READY"
    if merged:
        accepted.append(f"assumptions={len(merged)}")
    if review:
        accepted.append(f"needs_review={len(review)}")
    if hard_questions:
        accepted.append(f"hard_blockers={len(hard_questions)}")
    return spec, accepted


async def review(
    stage: str,
    project: dict[str, Any],
    payload: dict[str, Any],
    on_token: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    user = json.dumps(
        {
            "description": project.get("description", ""),
            "spec": project.get("spec", {}),
            "stage": stage,
            "payload": payload,
        },
        ensure_ascii=False,
    )[:24000]
    data, label, meta = await providers.complete_json(_system_review(stage), user, on_token=on_token)
    meta = {**meta, "label": label, "stage": stage}
    if data.get("error"):
        return None, {**meta, "error": data["error"]}
    research = await _research(data, project, meta, stage)
    data, meta = research["data"], research["meta"]
    meta["label"] = str(meta.get("label") or label)
    return data, meta


def derive_project_name(text: str) -> str:
    """Derive a short project name from a user's first design sentence."""
    first = re.split(r"[，,。；;：:\n]", str(text or "").strip())[0].strip()
    first = re.sub(r"^(帮我|请|我想|我要|想要|要做|做一块|做一个|制作|设计|开发|搭建)\s*", "", first)
    first = first.strip(" ，,。.;；")
    return first[:24]


def classify_intent(text: str, project: dict[str, Any]) -> dict[str, Any]:
    """Decide whether a user message is work to execute or conversation.

    This is deliberately deterministic and local: the router must never depend
    on a model call to know that "智能浇花系统，STC89C52 ..." is a design request.
    """
    content = re.sub(r"\s+", " ", str(text or "")).strip()
    low = content.lower()
    if not content:
        return {"action": "chat", "reason": "empty", "autonomy": "ask", "auto_decided": False}

    auto_decided = any(word in low for word in AUTO_WORDS)
    explicit_start = any(word in low for word in START_WORDS)
    scores = {
        family: sum(1 for pattern in patterns if re.search(pattern, low, re.I))
        for family, patterns in DESIGN_PATTERNS.items()
    }
    design_score = sum(scores.values())
    change_hint = any(word in low for word in CHANGE_WORDS)
    has_artifacts = bool(project.get("artifacts"))
    is_question = low.endswith(("?", "？")) or any(low.startswith(prefix) for prefix in CHAT_PREFIXES)
    too_short = len(content) <= 3 and not explicit_start and not auto_decided

    if explicit_start:
        action, reason = "run", "explicit_start"
    elif auto_decided and not too_short:
        action, reason = "run", "user_granted_autonomy"
    elif is_question and design_score < 3 and not auto_decided:
        action, reason = "chat", "question"
    elif change_hint and not is_question:
        action, reason = "run", "design_change"
    elif design_score >= 2:
        action, reason = "run", "design_description"
    elif not has_artifacts and design_score >= 1 and len(content) >= 6:
        action, reason = "run", "draft_project_request"
    elif too_short:
        action, reason = "chat", "greeting"
    else:
        action, reason = "chat", "conversation"

    return {
        "action": action,
        "reason": reason,
        "autonomy": "auto" if auto_decided or action == "run" else "ask",
        "auto_decided": auto_decided,
        "design_score": design_score,
        "change_hint": change_hint,
        "signals": {key: value for key, value in scores.items() if value},
    }
