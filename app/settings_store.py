from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any

APP_DIR_NAME = "BoardBlocks"
REASONING_EFFORTS = ("max", "high", "low", "off")


def _normalize_effort(value: Any) -> str:
    text = str(value or "").strip().lower()
    return {
        "maximum": "max",
        "max": "max",
        "high": "high",
        "medium": "high",
        "low": "low",
        "minimal": "low",
        "off": "off",
        "none": "off",
        "disabled": "off",
    }.get(text, "max")


def _config_dir() -> Path:
    override = os.environ.get("BOARDBLOCKS_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(root) / APP_DIR_NAME
    return Path.home() / ".config" / "boardblocks"


CONFIG_DIR = _config_dir()
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = CONFIG_DIR / "settings.json"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _dpapi_encrypt(plain: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    buf = (ctypes.c_byte * len(plain)).from_buffer_copy(plain)
    in_blob = _DataBlob(len(plain), buf)
    out_blob = _DataBlob()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), "BoardBlocks model credential", None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_decrypt(cipher: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    buf = (ctypes.c_byte * len(cipher)).from_buffer_copy(cipher)
    in_blob = _DataBlob(len(cipher), buf)
    out_blob = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def encrypt_secret(secret: str) -> tuple[str, str]:
    """Return (base64_ciphertext, storage_kind)."""
    raw = secret.encode("utf-8")
    if sys.platform == "win32":
        return base64.b64encode(_dpapi_encrypt(raw)).decode("ascii"), "windows-dpapi"
    # Explicit fallback for non-Windows development. It is not presented as
    # encryption in the UI; production should add Keychain/Secret Service.
    return base64.b64encode(raw).decode("ascii"), "file-0600"


def decrypt_secret(cipher_b64: str) -> tuple[str, str]:
    raw = base64.b64decode(cipher_b64.encode("ascii"))
    if sys.platform == "win32":
        return _dpapi_decrypt(raw).decode("utf-8"), "windows-dpapi"
    return raw.decode("utf-8"), "file-0600"


def load_settings() -> dict[str, Any]:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    result = {
        "provider": str(data.get("provider") or "demo"),
        "base_url": str(data.get("base_url") or "https://api.deepseek.com"),
        "model": str(data.get("model") or "deepseek-chat"),
        "reasoning_effort": _normalize_effort(data.get("reasoning_effort")),
        "api_key": "",
        "storage": data.get("storage") or "windows-dpapi",
        "persisted": True,
        "credential_error": "",
    }
    enc = data.get("api_key_enc")
    if enc:
        try:
            key, kind = decrypt_secret(enc)
            result["api_key"] = key
            result["storage"] = kind
        except Exception as exc:  # noqa: BLE001
            result["credential_error"] = type(exc).__name__
    return result


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "provider": data.get("provider") or "demo",
        "base_url": data.get("base_url") or "https://api.deepseek.com",
        "model": data.get("model") or "deepseek-chat",
        "reasoning_effort": _normalize_effort(data.get("reasoning_effort")),
        "storage": data.get("storage") or ("windows-dpapi" if sys.platform == "win32" else "file-0600"),
    }
    key = str(data.get("api_key") or "")
    if key:
        enc, kind = encrypt_secret(key)
        payload["api_key_enc"] = enc
        payload["storage"] = kind
    try:
        tmp = SETTINGS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(SETTINGS_FILE)
        os.chmod(SETTINGS_FILE, 0o600)
        return {"saved": True, "storage": payload["storage"], "path": str(SETTINGS_FILE)}
    except Exception as exc:  # noqa: BLE001
        return {"saved": False, "storage": payload["storage"], "error": type(exc).__name__}


def storage_info() -> dict[str, Any]:
    return {
        "path": str(SETTINGS_FILE),
        "exists": SETTINGS_FILE.exists(),
        "storage": "windows-dpapi" if sys.platform == "win32" else "file-0600",
    }
