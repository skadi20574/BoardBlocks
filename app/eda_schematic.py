from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "eda_scratch"
DESIGN_ROOT = ROOT / "data" / "eda_designs"
TEMPLATE = Path(__file__).resolve().parent / "eda_schematic.js"

PRODUCT = "JLCEDA Pro"
INVOKE_TIMEOUT_MS = 900_000


def _run(args: list[str], timeout: int | None = None) -> dict[str, Any]:
    try:
        p = subprocess.run(
            [str(EXE), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT"}}
    except OSError as exc:
        return {"ok": False, "error": {"code": "EXE_FAILED", "message": str(exc)}}
    try:
        return json.loads((p.stdout or "").strip())
    except Exception:
        return {
            "ok": False,
            "error": {
                "code": "BAD_OUTPUT",
                "raw": (p.stdout or "")[:800],
                "stderr": (p.stderr or "")[:800],
            },
        }


def _invoke(sid: str, code: str, timeout: int = INVOKE_TIMEOUT_MS) -> dict[str, Any]:
    fd, path = tempfile.mkstemp(prefix="eda_sch_", suffix=".js", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(code)
        return _run(
            ["invoke", "--session", sid, "--code-file", path, "--ext-uuid", "eda", "--timeout", str(timeout)],
            timeout=timeout / 1000 + 120,
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name or "page")


def verify_professional() -> dict[str, Any]:
    """Confirm the configured executable really is JLCEDA Pro, never the standard edition."""
    info: dict[str, Any] = {
        "exe": str(EXE),
        "exists": EXE.exists(),
        "product": "",
        "version": "",
        "endpoint": "",
        "connected": False,
        "professional": False,
        "doctor": None,
    }
    if not EXE.exists():
        info["error"] = "EDA_NOT_INSTALLED"
        return info
    doctor = _run(["doctor"], timeout=20)
    info["doctor"] = doctor
    value = (doctor.get("value") or {}) if doctor.get("ok") else {}
    info["endpoint"] = str(value.get("endpoint") or "")
    info["connected"] = bool(value.get("connected"))
    info["bridge_version"] = value.get("bridgeVersion")
    try:
        p = subprocess.run(
            [str(EXE), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        first = next((ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()), "")
        info["product"] = first
    except Exception as exc:  # noqa: BLE001
        info["product_error"] = type(exc).__name__
    version_file = EXE.parent / "resources" / "app" / "version.txt"
    try:
        info["version"] = version_file.read_text(encoding="utf-8", errors="replace").split(",")[0].strip()
    except Exception:  # noqa: BLE001
        info["version"] = ""
    info["professional"] = bool(PRODUCT.lower() in info["product"].lower() or "jlcedapro" in info["endpoint"].lower())
    if not info["professional"]:
        info["error"] = "EDA_NOT_PROFESSIONAL"
    return info


def _decode_svgs(svg: dict[str, Any], pages: list[dict[str, Any]]) -> dict[int, str]:
    """Return {page_index: svg_text}. Multi-page export is a zip whose names embed the page name."""
    b64 = (svg or {}).get("b64")
    if not b64:
        return {}
    try:
        raw = base64.b64decode(b64)
    except Exception:  # noqa: BLE001
        return {}
    entries: list[tuple[str, str]] = []
    if (svg or {}).get("isZip") or raw[:2] == b"PK":
        try:
            with zipfile.ZipFile(BytesIO(raw)) as zf:
                for name in zf.namelist():
                    if name.lower().endswith(".svg"):
                        entries.append((name, zf.read(name).decode("utf-8", errors="replace")))
        except Exception:  # noqa: BLE001
            return {}
    else:
        entries.append((str((svg or {}).get("name") or "page.svg"), raw.decode("utf-8", errors="replace")))

    result: dict[int, str] = {}
    used: set[int] = set()
    for idx, page in enumerate(pages):
        name = str(page.get("name") or "")
        for i, (fname, text) in enumerate(entries):
            if i in used:
                continue
            # exported name looks like SCH_<schematic>_<n>-<pageName>_<date>.svg
            if name and (f"-{name}_" in fname or fname.endswith(f"-{name}.svg")):
                result[idx] = text
                used.add(i)
                break
    # fall back to export order (same page order as the schematic pages)
    if len(result) < len(pages):
        ordered = sorted(entries, key=lambda e: int((re.search(r"_(\d+)-", e[0]) or re.search(r"(\d+)", e[0]) or [0, 0])[1]))
        for idx, page in enumerate(pages):
            if idx in result or idx >= len(ordered):
                continue
            if ordered[idx][0] in {entries[i][0] for i in used}:
                continue
            result[idx] = ordered[idx][1]
            used.add(idx)
    return result


def _build_manifest(
    pro: dict[str, Any],
    project: Path,
    value: dict[str, Any],
    pages: list[dict[str, Any]],
    erc: list[dict[str, Any]],
) -> dict[str, Any]:
    by_rule: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for item in erc:
        rule = str(item.get("rule") or "UNKNOWN")
        typ = str(item.get("type") or "unknown")
        by_rule[rule] = by_rule.get(rule, 0) + 1
        by_type[typ] = by_type.get(typ, 0) + 1
    validation = value.get("validation") or {}
    return {
        "schema": "boardblocks/eda-schematic/v2",
        "generator": value.get("generator", "boardblocks/eda_schematic.js"),
        "eda": {
            "product": pro.get("product"),
            "version": pro.get("version"),
            "endpoint": pro.get("endpoint"),
            "professional": pro.get("professional"),
            "exe": pro.get("exe"),
            "connected": pro.get("connected"),
            "bridge_version": pro.get("bridge_version"),
            "environment": value.get("environment"),
        },
        "project_path": str(project),
        "schematic_uuid": value.get("schematicUuid"),
        "board_uuid": value.get("projectUuid"),
        "stats": {
            "total_components": value.get("totalComponents"),
            "placed_count": value.get("totalPlaced"),
            "missing_count": len(value.get("missing") or []),
            "bom_qty_total": value.get("bomQtyTotal"),
            "pages": len(pages),
            "blocks": sum(len(p.get("blocks") or []) for p in pages),
            "ports": value.get("ports"),
            "labels": value.get("labels", value.get("ports")),
            "power_flags": value.get("powerFlags"),
            "wires": value.get("wires"),
            "wires_readback": validation.get("wiresReadback"),
            "segments_readback": validation.get("segmentsReadback"),
            "duplicate_segments": len(validation.get("duplicateSegments") or []),
        },
        "pages": [
            {
                "name": p.get("name"),
                "page_uuid": p.get("pageUuid"),
                "count": p.get("count"),
                "ports": p.get("ports"),
                "labels": p.get("labels", p.get("ports")),
                "power_flags": p.get("powerFlags"),
                "wires": p.get("wires"),
                "blocks": p.get("blocks"),
                "refs": [c.get("ref") for c in (p.get("components") or [])],
                "erc_count": len(p.get("erc") or []),
            }
            for p in pages
        ],
        "components": value.get("placement") or [],
        "missing": value.get("missing") or [],
        "unresolved_pins": value.get("unresolved") or [],
        "net_conflicts": value.get("netConflicts") or [],
        "failed_routes": value.get("failedRoutes") or [],
        "validation": {
            "block_overlaps": validation.get("blockOverlaps"),
            "component_overlaps": validation.get("componentOverlaps"),
            "clipped_components": validation.get("clippedComponents"),
            "duplicate_segments": validation.get("duplicateSegments"),
        },
        "erc": {"total": len(erc), "by_type": by_type, "by_rule": by_rule},
        "note": (
            "Placement, block assignment and connectivity are derived only from "
            "spec.design.components / spec.design.nets plus the JLCEDA Pro system library. "
            "No fixed ref / MPN / coordinate table is used; unmatched parts are reported as missing."
        ),
    }


def build(project_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return {"ok": False, "error": "invalid project id"}

    pro = verify_professional()
    if not pro.get("professional"):
        return {
            "ok": False,
            "error": pro.get("error") or "EDA_NOT_PROFESSIONAL",
            "detail": {
                "product": pro.get("product"),
                "version": pro.get("version"),
                "endpoint": pro.get("endpoint"),
                "exe": pro.get("exe"),
                "note": "Only JLCEDA Pro (lceda-pro) is supported; the standard edition is refused.",
            },
        }

    dst = DESIGN_ROOT / project_id
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURE, dst)
    project = dst / "blink.eprj3"
    # The fixture carries the old demo name in its title block. Rename the
    # copied project metadata before opening it; this is not a device/ref rule.
    try:
        meta_doc = json.loads(project.read_text(encoding="utf-8"))
        meta_doc["name"] = str(spec.get("mcu", {}).get("part") or project_id)
        for sch in (meta_doc.get("profile", {}).get("schematics", {}) or {}).values():
            sch["name"] = "BoardBlocks"
        for sheet in (meta_doc.get("profile", {}).get("sheets", {}) or {}).values():
            sheet["title"] = "P1"
        project.write_text(json.dumps(meta_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    opened = _run(["open", "--path", str(project).replace("\\", "/"), "--headless", "true"], timeout=90)
    if not opened.get("ok"):
        return {"ok": False, "error": "EDA_OPEN_FAILED", "detail": opened.get("error"), "eda": pro}
    sid = opened["value"]["sessionId"]
    try:
        js = TEMPLATE.read_text(encoding="utf-8")
        js = js.replace("__PROJECT__", json.dumps(str(project).replace("\\", "/")))
        js = js.replace("__DESIGN__", json.dumps(spec.get("design", {}), ensure_ascii=False))
        meta = {
            "project_id": project_id,
            "name": str(spec.get("mcu", {}).get("part") or project_id),
            "description": str(spec.get("description") or ""),
            "power": spec.get("power") or {},
            "testpoints": spec.get("testpoints") or [],
            "board": spec.get("board") or {},
            "dry": bool(os.environ.get("BB_EDA_DRY")),
        }
        js = js.replace("__META__", json.dumps(meta, ensure_ascii=False))
        data = _invoke(sid, js)
    finally:
        _run(["session", "close", "--session", sid, "--destroy"], timeout=30)

    if not data.get("ok"):
        return {
            "ok": False,
            "error": "EDA_SCHEMATIC_FAILED",
            "detail": data.get("error"),
            "eda": pro,
        }
    value = data.get("value") or {}
    if value.get("dry"):
        return {"ok": True, "dry": True, "eda": pro, **value}

    pages = value.get("pages") or []
    if not pages:
        return {"ok": False, "error": "EDA_NO_PAGES", "value": value, "eda": pro}

    svgs = _decode_svgs(value.get("svg") or {}, pages)
    cleaned: list[dict[str, Any]] = []
    for idx, page in enumerate(pages):
        name = page.get("name") or f"P{idx + 1}"
        svg_text = svgs.get(idx)
        svg_path = dst / f"eda_{_safe(name)}.svg"
        if svg_text:
            svg_path.write_text(svg_text, encoding="utf-8")
        (dst / f"eda_{_safe(name)}_erc.json").write_text(
            json.dumps(page.get("erc") or [], ensure_ascii=False, indent=2), encoding="utf-8"
        )
        cleaned.append(
            {
                "name": name,
                "index": idx,
                "svg": svg_text or "",
                "svg_path": str(svg_path) if svg_text else "",
                "components": page.get("components") or [],
                "count": page.get("count", len(page.get("components") or [])),
                "ports": page.get("ports", 0),
                "labels": page.get("labels", page.get("ports", 0)),
                "power_flags": page.get("powerFlags", 0),
                "wires": page.get("wires", 0),
                "blocks": page.get("blocks") or [],
                "erc": page.get("erc") or [],
            }
        )
    if not any(p["svg"] for p in cleaned):
        return {"ok": False, "error": "EDA_SVG_EXPORT_FAILED", "value": value, "eda": pro}

    erc_all = [item for page in pages for item in (page.get("erc") or [])]
    manifest = _build_manifest(pro, project, value, cleaned, erc_all)
    (dst / "eda_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    placed = [c for p in cleaned for c in p.get("components", [])]
    return {
        "ok": True,
        "pages": cleaned,
        "svg": cleaned[0]["svg"],
        "svg2": cleaned[1]["svg"] if len(cleaned) > 1 else None,
        "svg3": cleaned[2]["svg"] if len(cleaned) > 2 else None,
        "project_path": str(project),
        "components": placed,
        "placed_count": value.get("totalPlaced", len(placed)),
        "total_components": value.get("totalComponents", 0),
        "bom_qty_total": value.get("bomQtyTotal", 0),
        "missing": value.get("missing") or [],
        "unresolved": value.get("unresolved") or [],
        "net_conflicts": value.get("netConflicts") or [],
        "failed_routes": value.get("failedRoutes") or [],
        "ports": value.get("ports", 0),
        "labels": value.get("labels", value.get("ports", 0)),
        "power_flags": value.get("powerFlags", 0),
        "wires": value.get("wires", 0),
        "erc": erc_all,
        "erc2": cleaned[1].get("erc") if len(cleaned) > 1 else None,
        "erc3": cleaned[2].get("erc") if len(cleaned) > 2 else None,
        "validation": value.get("validation") or {},
        "manifest": manifest,
        "environment": value.get("environment"),
        "eda": pro,
        "log": value.get("log") or [],
    }
