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
    data = _read_file()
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


def _read_file() -> dict[str, Any]:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_file(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        tmp = SETTINGS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(SETTINGS_FILE)
        os.chmod(SETTINGS_FILE, 0o600)
        return {"saved": True}
    except Exception as exc:  # noqa: BLE001
        return {"saved": False, "error": type(exc).__name__}


def save_settings(data: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "provider": data.get("provider") or "demo",
        "base_url": data.get("base_url") or "https://api.deepseek.com",
        "model": data.get("model") or "deepseek-chat",
        "reasoning_effort": _normalize_effort(data.get("reasoning_effort")),
        "storage": data.get("storage") or ("windows-dpapi" if sys.platform == "win32" else "file-0600"),
    }
    # Provider updates must not wipe unrelated settings (design rules, storage
    # defaults) stored in the same JSON file.
    existing = _read_file()
    for key in ("design",):
        if key in existing:
            payload[key] = existing[key]
    key = str(data.get("api_key") or "")
    if key:
        enc, kind = encrypt_secret(key)
        payload["api_key_enc"] = enc
        payload["storage"] = kind
    result = _write_file(payload)
    return {
        "saved": bool(result.get("saved")),
        "storage": payload["storage"],
        "path": str(SETTINGS_FILE),
        **(result if not result.get("saved") else {}),
    }


# --- design rules (PCB constraints / default storage root) ------------------
# These are preferences, not credentials: they are readable without DPAPI and
# are returned by GET /api/settings next to the provider config.

DEFAULT_ALLOW_SIX_LAYERS = False
DEFAULT_ALLOW_BLIND_BURIED_VIAS = False
DEFAULT_ALLOW_STAMP_HOLES = False
DEFAULT_ALLOW_TEST_POINTS = True

# What the generators can actually do today.  The UI must show this instead of
# implying that enabling an unsupported rule will change the produced board.
DESIGN_CAPABILITIES: dict[str, str] = {
    # app/eda_pcb.py: pcb_Layer.setTheNumberOfCopperLayers supports 2/4/6.
    "six_layers": "supported_2_4_6",
    # app/eda_pcb.py + app/pcb_router.py only produce through vias today.
    "blind_buried_vias": "not_implemented",
    # No panelization / stamp-hole generator exists yet.
    "stamp_holes_panelization": "not_implemented",
    # Scheme B: schematic TP symbol/refdes + BOM TP row + 1mm single-pad top
    # SMD test point (no drill, ranked, silkscreen).  Toggle with
    # ``allow_test_points`` (default true).
    "test_points": "supported_smd_top_1mm",
}


def _coerce_flag(value: Any, default: bool, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "allow", "allowed"}:
            return True
        if text in {"0", "false", "no", "off", "deny", "denied"}:
            return False
    raise ValueError(f"{label} 必须是布尔值")


def load_design_settings() -> dict[str, Any]:
    data = _read_file()
    design = data.get("design") if isinstance(data.get("design"), dict) else {}
    allow_six = design.get("allow_six_layers")
    allow_vias = design.get("allow_blind_buried_vias")
    allow_stamp = design.get("allow_stamp_holes_panelization")
    allow_test_points = design.get("allow_test_points")
    return {
        "allow_six_layers": DEFAULT_ALLOW_SIX_LAYERS if allow_six is None else bool(allow_six),
        "allow_blind_buried_vias": DEFAULT_ALLOW_BLIND_BURIED_VIAS if allow_vias is None else bool(allow_vias),
        "allow_stamp_holes_panelization": DEFAULT_ALLOW_STAMP_HOLES if allow_stamp is None else bool(allow_stamp),
        "allow_test_points": DEFAULT_ALLOW_TEST_POINTS if allow_test_points is None else bool(allow_test_points),
        "capabilities": dict(DESIGN_CAPABILITIES),
        "defaults": {
            "allow_six_layers": DEFAULT_ALLOW_SIX_LAYERS,
            "allow_blind_buried_vias": DEFAULT_ALLOW_BLIND_BURIED_VIAS,
            "allow_stamp_holes_panelization": DEFAULT_ALLOW_STAMP_HOLES,
            "allow_test_points": DEFAULT_ALLOW_TEST_POINTS,
        },
        "storage_path": str(SETTINGS_FILE),
        "updated_at": str(design.get("updated_at") or ""),
    }


def save_design_settings(data: dict[str, Any]) -> dict[str, Any]:
    """Validate + persist design rules, preserving provider settings."""
    current = _read_file()
    design = current.get("design") if isinstance(current.get("design"), dict) else {}
    updated = dict(design)
    if "allow_six_layers" in data:
        updated["allow_six_layers"] = _coerce_flag(
            data.get("allow_six_layers"), DEFAULT_ALLOW_SIX_LAYERS, "是否允许 6 层及以上 PCB"
        )
    if "allow_blind_buried_vias" in data:
        updated["allow_blind_buried_vias"] = _coerce_flag(
            data.get("allow_blind_buried_vias"), DEFAULT_ALLOW_BLIND_BURIED_VIAS, "是否允许盲埋孔"
        )
    if "allow_stamp_holes_panelization" in data:
        updated["allow_stamp_holes_panelization"] = _coerce_flag(
            data.get("allow_stamp_holes_panelization"), DEFAULT_ALLOW_STAMP_HOLES, "是否允许邮票孔/拼板"
        )
    if "allow_test_points" in data:
        updated["allow_test_points"] = _coerce_flag(
            data.get("allow_test_points"), DEFAULT_ALLOW_TEST_POINTS, "是否绘制测试点"
        )
    updated["updated_at"] = _now_iso()
    current["version"] = int(current.get("version") or 1)
    current["design"] = updated
    result = _write_file(current)
    loaded = load_design_settings()
    return {**loaded, "saved": bool(result.get("saved")), "error": result.get("error", "")}


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")



def storage_info() -> dict[str, Any]:
    return {
        "path": str(SETTINGS_FILE),
        "exists": SETTINGS_FILE.exists(),
        "storage": "windows-dpapi" if sys.platform == "win32" else "file-0600",
    }
