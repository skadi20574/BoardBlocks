from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

import httpx

from . import settings_store


# Thinking depth is a user preference, not a secret. It is persisted with the
# provider settings and translated per provider at request time.
REASONING_EFFORTS = ("max", "high", "low", "off")
REASONING_LABELS = {"max": "Max", "high": "High", "low": "Low", "off": "Off"}

# Provider request values. OpenAI-compatible APIs accept low/medium/high; "max"
# is our UI label for the highest supported depth. "off" omits the parameter
# instead of sending a value some servers reject.
_EFFORT_BODY = {"max": "high", "high": "high", "low": "low", "off": None}

# Known fallback lists are only ids the provider itself documents. They are
# shown when /models cannot be reached, so the model field never becomes a
# dead end; the user can always type an id manually.
KNOWN_MODELS: dict[str, list[dict[str, str]]] = {
    "deepseek": [
        {"id": "deepseek-chat", "label": "DeepSeek Chat"},
        {"id": "deepseek-reasoner", "label": "DeepSeek Reasoner"},
    ],
    "openai-compatible": [],
    "demo": [{"id": "demo", "label": "Demo Agent（本地）"}],
}

_REASONING_KEYS = ("reasoning_effort", "thinking", "reasoning")


def normalize_effort(value: Any, default: str = "max") -> str:
    text = str(value or "").strip().lower()
    aliases = {
        "maximum": "max",
        "max": "max",
        "high": "high",
        "medium": "high",
        "med": "high",
        "low": "low",
        "minimal": "low",
        "off": "off",
        "none": "off",
        "disabled": "off",
        "0": "off",
    }
    return aliases.get(text, default if default in REASONING_EFFORTS else "max")


def effort_label(value: Any) -> str:
    return REASONING_LABELS.get(normalize_effort(value), "Max")


@dataclass
class ProviderConfig:
    provider: str = "demo"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    api_key: str = field(default="", repr=False)
    reasoning_effort: str = "max"

    def public(self) -> dict[str, Any]:
        effort = normalize_effort(self.reasoning_effort)
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "has_key": bool(self.api_key),
            "reasoning_effort": effort,
            "thinking": effort != "off",
            "effort_label": REASONING_LABELS[effort],
        }


_LOCK = threading.RLock()
_LOADED = settings_store.load_settings()
_CONFIG = ProviderConfig(
    provider=str(_LOADED.get("provider") or "demo"),
    base_url=str(_LOADED.get("base_url") or "https://api.deepseek.com"),
    model=str(_LOADED.get("model") or "deepseek-chat"),
    api_key=str(_LOADED.get("api_key") or ""),
    reasoning_effort=normalize_effort(_LOADED.get("reasoning_effort")),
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


def is_demo(cfg: ProviderConfig | None = None) -> bool:
    """True only when a real provider cannot be called.

    This is the single source of truth for the UI's demo badge: being in
    "DeepSeek" provider with a key is never reported as local control.
    """
    current = cfg or get_config()
    return current.provider == "demo" or not current.api_key


def current_label(cfg: ProviderConfig | None = None) -> str:
    current = cfg or get_config()
    if is_demo(current):
        return "demo"
    return f"{current.provider}:{current.model}"


def _demo_meta() -> dict[str, Any]:
    return {
        "tokens": None,
        "tok_per_s": None,
        "cache_hit": None,
        "model": "demo",
        "reasoning_effort": "off",
        "demo": True,
        "streaming": False,
    }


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
        effort = normalize_effort(
            data.get("reasoning_effort") if data.get("reasoning_effort") is not None else _CONFIG.reasoning_effort,
            _CONFIG.reasoning_effort,
        )
        # A provider that explicitly reports thinking=false is the same state as
        # effort=off; never let the two settings disagree.
        if data.get("thinking") is False:
            effort = "off"
        _CONFIG = ProviderConfig(
            provider=provider,
            base_url=base_url,
            model=model,
            api_key=api_key,
            reasoning_effort=effort,
        )
        saved = settings_store.save_settings(
            {
                "provider": provider,
                "base_url": base_url,
                "model": model,
                "api_key": api_key,
                "reasoning_effort": effort,
            }
        )
        _STORAGE = {
            "storage": saved.get("storage") or settings_store.storage_info()["storage"],
            "persisted": bool(saved.get("saved")),
            "credential_error": saved.get("error") or "",
        }
        return public_config()


def _reasoning_body(cfg: ProviderConfig) -> dict[str, Any]:
    value = _EFFORT_BODY.get(normalize_effort(cfg.reasoning_effort))
    return {"reasoning_effort": value} if value else {}


def _without_reasoning(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key not in _REASONING_KEYS}


async def _post_chat(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> httpx.Response:
    """POST one chat request; retry without thinking params if rejected.

    Some OpenAI-compatible servers reject unknown fields with 400/422. Trying
    once without ``reasoning_effort`` keeps model switching usable instead of
    breaking every request on providers that do not implement it.
    """
    response = await client.post(url, headers=headers, json=payload)
    if response.status_code in {400, 422} and any(key in payload for key in _REASONING_KEYS):
        fallback = await client.post(url, headers=headers, json=_without_reasoning(payload))
        if fallback.status_code < 400:
            return fallback
    return response


def _error_meta(cfg: ProviderConfig, error: str = "") -> dict[str, Any]:
    return {
        "tokens": None,
        "tok_per_s": None,
        "cache_hit": None,
        "model": cfg.model,
        "reasoning_effort": normalize_effort(cfg.reasoning_effort),
        "error": error,
    }


def known_models(provider: str) -> list[dict[str, str]]:
    return [dict(item) for item in KNOWN_MODELS.get(provider, [])]


async def list_models(provider: str | None = None, base_url: str | None = None) -> dict[str, Any]:
    """Return selectable model ids without ever exposing the API key.

    DeepSeek's documented ids are returned even when /models is unreachable or
    no key is configured, so the settings UI always has a usable starting list.
    The user can still type any model id manually.
    """
    cfg = get_config()
    selected = str(provider or cfg.provider or "demo").strip()
    if selected not in {"demo", "deepseek", "openai-compatible"}:
        selected = "openai-compatible"
    base = str(base_url or cfg.base_url or "").strip().rstrip("/")
    fallback = known_models(selected)
    result: dict[str, Any] = {
        "ok": False,
        "provider": selected,
        "base_url": base,
        "models": fallback,
        "source": "builtin" if fallback else "",
        "error": "",
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if selected == "demo":
        return {**result, "ok": True, "source": "builtin"}
    if not cfg.api_key:
        return {**result, "error": "NO_KEY" if not fallback else "", "ok": bool(fallback)}
    if not base:
        return {**result, "error": "NO_BASE_URL"}
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(
                base + "/models",
                headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
            )
            response.raise_for_status()
            body = response.json()
    except Exception as exc:  # noqa: BLE001 - surfaced as a non-blocking UI warning
        return {**result, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    items = body.get("data") if isinstance(body, dict) else body
    models: list[dict[str, str]] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, str):
                mid = item.strip()
                label = mid
            elif isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
                label = str(item.get("name") or item.get("id") or mid)
            else:
                continue
            if mid and not any(existing["id"] == mid for existing in models):
                models.append({"id": mid, "label": label})
    if not models:
        return {**result, "error": "EMPTY_MODEL_LIST"}
    return {**result, "ok": True, "models": models, "source": "provider"}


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
    on_token: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Call the configured provider and require a JSON object result.

    Returns (data, label, usage). On demo/no-key/invalid JSON, data contains
    {"error": "..."} so the caller can fall back deterministically.

    When ``on_token`` is supplied the request is streamed and each content
    delta is handed to the callback (used for SSE).  If streaming fails, the
    request is retried without streaming and the returned meta is marked with
    ``stream_fallback=True`` and a readable reason; the caller never reports a
    token stream that did not happen.
    """
    cfg = get_config()
    if is_demo(cfg):
        return {"error": "demo"}, "demo", _demo_meta()
    if on_token is not None:
        try:
            return await _complete_json_via_stream(system_prompt, user_prompt, on_token, cfg)
        except Exception as exc:  # noqa: BLE001 - fall back, but label it
            data, label, meta = await _complete_json_http(system_prompt, user_prompt, cfg)
            return data, label, {
                **meta,
                "streaming": False,
                "stream_fallback": True,
                "stream_fallback_reason": f"{type(exc).__name__}: {str(exc)[:160]}",
            }
    return await _complete_json_http(system_prompt, user_prompt, cfg)


async def _complete_json_http(
    system_prompt: str,
    user_prompt: str,
    cfg: ProviderConfig | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    current = cfg or get_config()
    url = current.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": current.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        **_reasoning_body(current),
    }
    try:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=90) as client:
            resp = await _post_chat(
                client,
                url,
                {"Authorization": f"Bearer {current.api_key}", "Content-Type": "application/json"},
                payload,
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
                "model": current.model,
                "reasoning_effort": normalize_effort(current.reasoning_effort),
                "elapsed": round(elapsed, 3),
                "streaming": False,
            }
            return data, current_label(current), meta
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}, "error", _error_meta(
            current, f"{type(exc).__name__}: {str(exc)[:160]}"
        )


def _parse_json_content(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].lstrip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    return data


async def _complete_json_via_stream(
    system_prompt: str,
    user_prompt: str,
    on_token: Callable[[str], None],
    cfg: ProviderConfig,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    started = time.perf_counter()
    parts: list[str] = []
    meta: dict[str, Any] = {}
    label = current_label(cfg)
    async for event in stream_chat(
        [{"role": "user", "content": user_prompt}],
        {},
        system_prompt,
        temperature=0.1,
        response_format={"type": "json_object"},
        cfg=cfg,
    ):
        if event.get("type") == "token":
            text = str(event.get("text") or "")
            if text:
                parts.append(text)
                try:
                    on_token(text)
                except Exception:  # noqa: BLE001 - a UI callback must never kill the run
                    pass
        elif event.get("type") == "meta":
            meta = event.get("meta") or {}
            label = str(event.get("label") or label)
        elif event.get("type") == "error":
            raise RuntimeError(event.get("error") or "stream error")
    content = "".join(parts).strip()
    if not content:
        raise RuntimeError("EMPTY_STREAM")
    data = _parse_json_content(content)
    elapsed = max(0.001, time.perf_counter() - started)
    return data, label, {
        **meta,
        "streaming": True,
        "stream_fallback": False,
        "elapsed": round(elapsed, 3),
    }


async def _stream_attempt(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> AsyncIterator[dict[str, Any]]:
    """One streaming HTTP attempt.  Yields token/usage/http markers."""
    async with client.stream("POST", url, headers=headers, json=payload) as resp:
        if resp.status_code in {400, 422}:
            body = (await resp.aread()).decode("utf-8", "replace")[:400]
            yield {"type": "retryable_error", "status": resp.status_code, "body": body}
            return
        if resp.status_code >= 400:
            body = (await resp.aread()).decode("utf-8", "replace")[:400]
            yield {"type": "http_error", "status": resp.status_code, "body": body}
            return
        async for line in resp.aiter_lines():
            if not line:
                continue
            if line.startswith(":"):  # SSE comment / keepalive
                continue
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                if raw == "[DONE]":
                    yield {"type": "end"}
                    return
                continue
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(chunk.get("error"), dict):
                yield {"type": "http_error", "status": 200, "body": str(chunk["error"])[:400]}
                return
            usage = chunk.get("usage")
            if isinstance(usage, dict):
                yield {"type": "usage", "usage": usage}
            choices = chunk.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            choice = choices[0] if isinstance(choices[0], dict) else {}
            delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
            text = delta.get("content")
            if text:
                yield {"type": "token", "text": str(text)}
        yield {"type": "end"}


async def stream_chat(
    messages: list[dict[str, str]],
    project: dict[str, Any],
    system_prompt: str | None = None,
    temperature: float = 0.3,
    response_format: dict[str, Any] | None = None,
    cfg: ProviderConfig | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield ``token`` events and a final ``meta`` event.

    A streaming failure before any token is emitted falls back to the
    non-streaming endpoint; the meta event then carries
    ``streaming=False, fallback=True, fallback_reason`` so the client can say
    exactly what happened instead of pretending a stream existed.
    """
    current = cfg or get_config()
    last = messages[-1]["content"] if messages else ""
    if is_demo(current):
        text = demo_reply(last, project)
        for index in range(0, len(text), 8):
            yield {"type": "token", "text": text[index : index + 8]}
        yield {"type": "meta", "meta": _demo_meta(), "label": "demo"}
        return

    system = system_prompt or (
        "你是 BoardBlocks 的开发板设计 Agent。"
        "用中文回答，简洁、具体。可以自主做合理默认，并把默认记录为 assumption；"
        "只有硬阻塞或安全风险才问用户。不要声称已经凭空生成真实原理图/PCB。"
    )
    url = current.base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {current.api_key}", "Content-Type": "application/json"}
    payload: dict[str, Any] = {
        "model": current.model,
        "messages": [{"role": "system", "content": system}, *messages[-12:]],
        "temperature": temperature,
        "stream": True,
        **_reasoning_body(current),
    }
    if response_format:
        payload["response_format"] = response_format
    if current.provider == "deepseek":
        payload.setdefault("stream_options", {"include_usage": True})

    started = time.perf_counter()
    emitted = False
    usage: dict[str, Any] = {}
    retry_payload = _without_reasoning({key: value for key, value in payload.items() if key != "stream_options"})
    attempts = [payload]
    if retry_payload != payload:
        attempts.append(retry_payload)

    failure = ""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0)) as client:
            for index, body in enumerate(attempts):
                retryable = False
                async for event in _stream_attempt(client, url, headers, body):
                    kind = event.get("type")
                    if kind == "token":
                        emitted = True
                        yield {"type": "token", "text": event["text"]}
                    elif kind == "usage":
                        usage = event.get("usage") or usage
                    elif kind == "retryable_error":
                        retryable = True
                        failure = f"HTTP {event.get('status')}: {event.get('body')}"
                        break
                    elif kind == "http_error":
                        failure = f"HTTP {event.get('status')}: {event.get('body')}"
                        raise RuntimeError(failure)
                if retryable and index + 1 < len(attempts):
                    continue
                if retryable:
                    raise RuntimeError(failure or "streaming request rejected")
                break
    except Exception as exc:  # noqa: BLE001
        reason = failure or f"{type(exc).__name__}: {str(exc)[:160]}"
        if not emitted:
            # Real fallback, clearly flagged.  Never fabricate streamed tokens.
            content, label, fallback_meta = await chat(messages, project, system_prompt)
            if content:
                yield {"type": "token", "text": content}
            yield {
                "type": "meta",
                "meta": {
                    **fallback_meta,
                    "streaming": False,
                    "fallback": True,
                    "fallback_reason": reason,
                },
                "label": label,
            }
            return
        yield {
            "type": "meta",
            "meta": {
                "tokens": usage.get("total_tokens"),
                "tok_per_s": None,
                "cache_hit": None,
                "model": current.model,
                "reasoning_effort": normalize_effort(current.reasoning_effort),
                "streaming": True,
                "fallback": False,
                "error": reason,
            },
            "label": current_label(current),
        }
        return

    elapsed = max(0.001, time.perf_counter() - started)
    if not emitted:
        # A syntactically successful stream that produced no content is not a
        # usable answer. Use the non-streaming endpoint and label the fallback.
        content, label, fallback_meta = await chat(messages, project, system_prompt)
        if content:
            yield {"type": "token", "text": content}
        yield {
            "type": "meta",
            "meta": {
                **fallback_meta,
                "streaming": False,
                "fallback": True,
                "fallback_reason": "EMPTY_STREAM",
            },
            "label": label,
        }
        return
    completion = int(usage.get("completion_tokens") or 0)
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    cached = usage.get("prompt_cache_hit_tokens")
    cache_hit = round(float(cached) / prompt_tokens * 100, 1) if cached is not None and prompt_tokens else None
    yield {
        "type": "meta",
        "meta": {
            "tokens": usage.get("total_tokens"),
            "tok_per_s": round(completion / elapsed, 1) if completion else None,
            "cache_hit": cache_hit,
            "model": current.model,
            "reasoning_effort": normalize_effort(current.reasoning_effort),
            "elapsed": round(elapsed, 3),
            "streaming": True,
            "fallback": False,
        },
        "label": current_label(current),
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
    if is_demo(cfg):
        return demo_reply(last, project), "demo", _demo_meta()

    system = system_prompt or (
        "你是 BoardBlocks 的开发板设计 Agent。"
        "用中文回答，简洁、具体。能合理默认的直接决定并记录 assumption；"
        "只有硬阻塞或安全风险才问用户，不要用 A/B 问卷反复追问。"
        "不要声称已经凭空生成真实原理图/PCB。"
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
        **_reasoning_body(cfg),
    }
    try:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=45) as client:
            resp = await _post_chat(
                client,
                url,
                {"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
                payload,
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
                "reasoning_effort": normalize_effort(cfg.reasoning_effort),
                "elapsed": round(elapsed, 3),
            }
    except Exception as exc:  # noqa: BLE001 - surface a readable UI error
        return (
            f"模型调用失败：{type(exc).__name__}。已保留当前项目，不会写坏产物。可以检查 Base URL / Model / Key，或切回 Demo。",
            "error",
            _error_meta(cfg, f"{type(exc).__name__}: {str(exc)[:160]}"),
        )
