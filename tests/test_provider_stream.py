from __future__ import annotations

import asyncio

import pytest

from app import providers


def _collect(agen):
    async def run():
        return [event async for event in agen]

    return asyncio.run(run())


def test_stream_chat_falls_back_and_labels_it(monkeypatch) -> None:
    async def failing_attempt(client, url, headers, payload):
        raise RuntimeError("stream endpoint unavailable")
        yield {}  # pragma: no cover

    async def fake_chat(messages, project, system_prompt=None):
        return "非流式回退内容", "deepseek:deepseek-chat", {
            "tokens": 5,
            "tok_per_s": 1.0,
            "cache_hit": None,
            "model": "deepseek-chat",
            "streaming": False,
        }

    monkeypatch.setattr(providers, "_stream_attempt", failing_attempt)
    monkeypatch.setattr(providers, "chat", fake_chat)
    cfg = providers.ProviderConfig(provider="deepseek", model="deepseek-chat", api_key="sk-test")
    events = _collect(providers.stream_chat([{"role": "user", "content": "hi"}], {}, cfg=cfg))
    tokens = "".join(event["text"] for event in events if event["type"] == "token")
    meta = next(event for event in events if event["type"] == "meta")
    assert tokens == "非流式回退内容"
    assert meta["meta"]["streaming"] is False
    assert meta["meta"]["fallback"] is True
    assert "stream endpoint unavailable" in meta["meta"]["fallback_reason"]
    assert meta["label"] == "deepseek:deepseek-chat"


def test_empty_stream_falls_back_to_non_stream(monkeypatch) -> None:
    async def empty_attempt(client, url, headers, payload):
        if False:  # pragma: no cover - keep this an async generator
            yield {}

    async def fake_chat(messages, project, system_prompt=None):
        return "回退答案", "deepseek:deepseek-chat", {"tokens": 3, "model": "deepseek-chat"}

    monkeypatch.setattr(providers, "_stream_attempt", empty_attempt)
    monkeypatch.setattr(providers, "chat", fake_chat)
    cfg = providers.ProviderConfig(provider="deepseek", model="deepseek-chat", api_key="sk-test")
    events = _collect(providers.stream_chat([{"role": "user", "content": "hi"}], {}, cfg=cfg))
    tokens = "".join(event["text"] for event in events if event["type"] == "token")
    meta = next(event for event in events if event["type"] == "meta")
    assert tokens == "回退答案"
    assert meta["meta"]["streaming"] is False
    assert meta["meta"]["fallback_reason"] == "EMPTY_STREAM"


def test_demo_stream_is_chunked_and_labeled(monkeypatch) -> None:
    monkeypatch.setattr(providers, "_CONFIG", providers.ProviderConfig(provider="demo"))
    events = _collect(providers.stream_chat([{"role": "user", "content": "你好"}], {}))
    tokens = [event["text"] for event in events if event["type"] == "token"]
    assert len(tokens) > 1
    meta = next(event for event in events if event["type"] == "meta")
    assert meta["label"] == "demo"
    assert meta["meta"]["demo"] is True


def test_provider_label_never_says_local_when_key_configured(monkeypatch) -> None:
    monkeypatch.setattr(
        providers,
        "_CONFIG",
        providers.ProviderConfig(provider="deepseek", model="deepseek-chat", api_key="sk-test"),
    )
    assert providers.current_label() == "deepseek:deepseek-chat"
    assert providers.is_demo() is False
    monkeypatch.setattr(
        providers,
        "_CONFIG",
        providers.ProviderConfig(provider="deepseek", model="deepseek-chat", api_key=""),
    )
    assert providers.current_label() == "demo"
    assert providers.is_demo() is True
