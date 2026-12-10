from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

EDA_EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
EDA_VERSION_FILE = Path(r"C:\Program Files\lceda-pro\resources\app\version.txt")

_LOCK = threading.RLock()
_CACHE: dict[str, Any] | None = None


def _read_version() -> str:
    try:
        text = EDA_VERSION_FILE.read_text(encoding="utf-8", errors="replace").strip()
        return text.split(",")[0].strip()
    except Exception:
        return "unknown"


def health(force: bool = False) -> dict[str, Any]:
    global _CACHE
    with _LOCK:
        if _CACHE is not None and not force:
            return _CACHE
        found = EDA_EXE.exists()
        _CACHE = {
            "found": found,
            "path": str(EDA_EXE) if found else "",
            "version": _read_version() if found else "",
            "status": "installed" if found else "missing",
            "note": "P0 只检测安装；真实会话/ERC/DRC 在 P1 接入。",
        }
        return _CACHE


def probe() -> dict[str, Any]:
    """Run the real CLI doctor and return a small, UI-safe result."""
    base = health(force=True)
    if not base["found"]:
        return {**base, "connected": False, "bridgeVersion": None, "probe": "missing"}
    try:
        p = subprocess.run(
            [str(EDA_EXE), "doctor"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        try:
            data = json.loads((p.stdout or "").strip())
        except json.JSONDecodeError:
            return {**base, "connected": False, "bridgeVersion": None, "probe": "bad-output"}
        value = data.get("value") or {}
        return {
            **base,
            "connected": bool(value.get("connected")),
            "bridgeVersion": value.get("bridgeVersion"),
            "probe": "ok" if data.get("ok") else "error",
            "mode": "bridge" if value.get("connected") else "offline",
        }
    except subprocess.TimeoutExpired:
        return {**base, "connected": False, "bridgeVersion": None, "probe": "timeout"}
    except Exception as exc:  # noqa: BLE001
        return {**base, "connected": False, "bridgeVersion": None, "probe": type(exc).__name__}
