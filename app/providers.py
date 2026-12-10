from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import settings_store


@dataclass
class ProviderConfig:
    provider: str = "demo"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    api_key: str = field(default="", repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "has_key": bool(self.api_key),
        }


_LOCK = threading.RLock()
_LOADED = settings_store.load_settings()
_CONFIG = ProviderConfig(
    provider=str(_LOADED.get("provider") or "demo"),
    base_url=str(_LOADED.get("base_url") or "https://api.deepseek.com"),
    model=str(_LOADED.get("model") or "deepseek-chat"),
    api_key=str(_LOADED.get("api_key") or ""),
)
_STORAGE: dict[str, Any] = {
    "storage": _LOADED.get("storage") or settings_store.storage_info()["storage"],
    "persisted": bool(_LOADED.get("persisted")),
    "credential_error": _LOADED.get("credential_error") or "",
}


def get_config() -> ProviderConfig:
    with _LOCK:
        return _CONFIG


def public_config() -> dict[str, Any]:
    with _LOCK:
        data = get_config().public()
        data.update(_STORAGE)
        return data


def update_config(data: dict[str, Any]) -> dict[str, Any]:
    global _CONFIG, _STORAGE
    with _LOCK:
        provider = str(data.get("provider") or _CONFIG.provider).strip()
        if provider not in {"demo", "deepseek", "openai-compatible"}:
            provider = "demo"
        base_url = str(data.get("base_url") or _CONFIG.base_url).strip().rstrip("/")
        model = str(data.get("model") or _CONFIG.model).strip()
        api_key = _CONFIG.api_key
        if data.get("api_key"):
            api_key = str(data["api_key"]).strip()
        if data.get("clear_key"):
            api_key = ""
        _CONFIG = ProviderConfig(
            provider=provider,
            base_url=base_url,
            model=model,
            api_key=api_key,
        )
        saved = settings_store.save_settings(
            {
                "provider": provider,
                "base_url": base_url,
                "model": model,
                "api_key": api_key,
            }
        )
        _STORAGE = {
            "storage": saved.get("storage") or settings_store.storage_info()["storage"],
            "persisted": bool(saved.get("saved")),
            "credential_error": saved.get("error") or "",
        }
        return public_config()


def demo_reply(text: str, project: dict[str, Any]) -> str:
    t = (text or "").strip().lower()
    if any(k in t for k in ("开始", "生成", "run", "跑一下", "出方案")):
        return "开始生成。你会看到 9 个阶段依次点亮；流程会在原理图阶段停下，选型会先查 datasheet。"
    if any(k in t for k in ("stm32", "换主控", "换一个mcu")):
        return "P0 先固定一个示例主控来打通链路；MCU Adapter 会在 P1 支持按需解析和切换。你可以在设计文档第 5 节看到扩展方式。"
    if any(k in t for k in ("i2c", "oled", "屏幕")):
        return "I2C 已经规划在 IO4/IO5，默认 4.7k 上拉，并预留 0Ω 跳线。你可以在右侧 IO 规划里看到地址和备注。"
    if any(k in t for k in ("电源", "3.3", "ldo")):
        return "电源按 USB-C 5V → AMS1117-3.3 规划，3V3 预算 300mA；正式生成前会做压差/热耗和保险丝余量计算。"
    if any(k in t for k in ("pcb", "板框", "开槽", "孔")):
        return "板框是 50×50mm 圆角矩形、4 个 M3 孔、一个 20×5mm 开槽；右侧 PCB 预览可以看到块级布局。真实 DRC 在 P1 接入。"
    if any(k in t for k in ("测试", "故障", "tp")):
        return "测试点覆盖 5V、3.3V、GND、SDA、SCL、EN；故障树按“现象 → 测点 → 预期 → 下一步”组织。"
    if any(k in t for k in ("模型", "key", "api")):
        return "右上角“模型”可以切换到 DeepSeek 或 OpenAI-compatible 服务，Key 只保存在当前进程内存，不写入项目文件。"
    return (
        "我可以继续细化需求、换功能块、解释某个阶段，或者直接“开始生成”。"
        "当前是 P0 演示模式，重点看流程、阶段门和产物结构。"
    )


async def complete_json(
    system_prompt: str,
    user_prompt: str,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Call the configured provider and require a JSON object result.

    Returns (data, label, usage). On demo/no-key/invalid JSON, data contains
    {"error": "..."} so the caller can fall back deterministically.
    """
    cfg = get_config()
    if cfg.provider == "demo" or not cfg.api_key:
        return {"error": "demo"}, "demo", {"tokens": None, "tok_per_s": None, "cache_hit": None, "model": "demo"}
    url = cfg.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    try:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
            elapsed = max(0.001, time.perf_counter() - started)
            text = body["choices"][0]["message"]["content"].strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:].lstrip()
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("expected JSON object")
            usage = body.get("usage") or {}
            completion = int(usage.get("completion_tokens") or 0)
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            cached = usage.get("prompt_cache_hit_tokens")
            cache_hit = round(float(cached) / prompt_tokens * 100, 1) if cached is not None and prompt_tokens else None
            meta = {
                "tokens": usage.get("total_tokens"),
                "tok_per_s": round(completion / elapsed, 1) if completion else None,
                "cache_hit": cache_hit,
                "model": cfg.model,
                "elapsed": round(elapsed, 3),
            }
            return data, f"{cfg.provider}:{cfg.model}", meta
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}, "error", {
            "tokens": None,
            "tok_per_s": None,
            "cache_hit": None,
            "model": cfg.model,
        }


async def chat(
    messages: list[dict[str, str]],
    project: dict[str, Any],
    system_prompt: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Return (content, provider_label, usage_meta).

    usage_meta is always local to this call. Demo mode deliberately reports
    no token usage instead of inventing numbers.
    """
    cfg = get_config()
    last = messages[-1]["content"] if messages else ""
    if cfg.provider == "demo" or not cfg.api_key:
        return demo_reply(last, project), "demo", {"tokens": None, "tok_per_s": None, "cache_hit": None, "model": "demo"}

    system = system_prompt or (
        "你是 BoardBlocks 的开发板设计 Intake Agent。"
        "用中文回答，简洁、具体，优先问一个最关键的问题。"
        "不要声称已经生成真实原理图/PCB；当前是 P1 设计流程。"
    )

    base = cfg.base_url.rstrip("/")
    url = base + "/chat/completions"
    payload = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system},
            *messages[-12:],
        ],
        "temperature": 0.3,
    }
    try:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=45) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            elapsed = max(0.001, time.perf_counter() - started)
            content = data["choices"][0]["message"]["content"].strip()
            usage = data.get("usage") or {}
            completion = int(usage.get("completion_tokens") or 0)
            total = usage.get("total_tokens")
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            cached = usage.get("prompt_cache_hit_tokens")
            cache_hit = None
            if cached is not None and prompt_tokens:
                cache_hit = round(float(cached) / prompt_tokens * 100, 1)
            tps = round(completion / elapsed, 1) if completion else None
            return content, f"{cfg.provider}:{cfg.model}", {
                "tokens": total,
                "tok_per_s": tps,
                "cache_hit": cache_hit,
                "model": cfg.model,
                "elapsed": round(elapsed, 3),
            }
    except Exception as exc:  # noqa: BLE001 - surface a readable UI error
        return (
            f"模型调用失败：{type(exc).__name__}。已保留当前项目，不会写坏产物。可以检查 Base URL / Model / Key，或切回 Demo。",
            "error",
            {"tokens": None, "tok_per_s": None, "cache_hit": None, "model": cfg.model},
        )
