from __future__ import annotations

from app import providers, settings_store
from app.settings_store import decrypt_secret, encrypt_secret


def test_secret_roundtrip_is_not_plaintext() -> None:
    plain = "sk-test-boardblocks-123456"
    cipher, kind = encrypt_secret(plain)
    assert kind in {"windows-dpapi", "file-0600"}
    assert plain not in cipher
    recovered, kind2 = decrypt_secret(cipher)
    assert recovered == plain
    assert kind2 == kind


def test_reasoning_effort_normalizes_for_ui_and_provider() -> None:
    assert providers.normalize_effort("Max") == "max"
    assert providers.normalize_effort("medium") == "high"
    assert providers.normalize_effort("disabled") == "off"
    assert providers.normalize_effort("unknown") == "max"
    assert providers.effort_label("low") == "Low"


def test_reasoning_body_is_provider_safe() -> None:
    assert providers._reasoning_body(providers.ProviderConfig(reasoning_effort="max")) == {"reasoning_effort": "high"}
    assert providers._reasoning_body(providers.ProviderConfig(reasoning_effort="low")) == {"reasoning_effort": "low"}
    assert providers._reasoning_body(providers.ProviderConfig(reasoning_effort="off")) == {}
    payload = {"model": "x", "reasoning_effort": "high", "messages": []}
    assert "reasoning_effort" not in providers._without_reasoning(payload)


def test_settings_file_roundtrips_reasoning_effort(tmp_path, monkeypatch) -> None:
    target = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "SETTINGS_FILE", target)
    saved = settings_store.save_settings(
        {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "reasoning_effort": "high",
        }
    )
    assert saved["saved"] is True
    loaded = settings_store.load_settings()
    assert loaded["model"] == "deepseek-chat"
    assert loaded["reasoning_effort"] == "high"
    # The secret path must never appear in the plain settings file.
    assert "api_key" not in target.read_text(encoding="utf-8")


def test_known_model_fallback_works_offline() -> None:
    import asyncio

    result = asyncio.run(providers.list_models("demo"))
    assert result["ok"] is True
    assert result["source"] == "builtin"
    assert result["models"][0]["id"] == "demo"
    assert "api_key" not in result
