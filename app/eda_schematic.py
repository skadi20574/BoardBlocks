from __future__ import annotations

import base64
import copy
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
PROJECTS_ROOT = ROOT / "data" / "projects"
VERSION_FILE = ROOT / "VERSION"
TEMPLATE = Path(__file__).resolve().parent / "eda_schematic.js"

PRODUCT = "JLCEDA Pro"
INVOKE_TIMEOUT_MS = 900_000

# Categories that identify the main controller. Matching is by category / MPN
# text only; there is no fixed ref or fixed part number anywhere in this file.
MCU_HINTS = ("mcu", "主控", "单片机", "微控制器", "微处理器", "microcontroller", "processor", "soc")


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


def _version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8", errors="replace").strip() or "V1.0"
    except Exception:  # noqa: BLE001
        return "V1.0"


def _project_record(project_id: str) -> dict[str, Any]:
    """Read the saved project so the title block is generated from real data."""
    try:
        return json.loads((PROJECTS_ROOT / f"{project_id}.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _looks_mcu(comp: dict[str, Any]) -> bool:
    text = " ".join(
        str(comp.get(k) or "") for k in ("category", "mpn", "value", "package", "reason")
    ).lower()
    return any(h in text for h in MCU_HINTS)


def find_mcu_component(spec: dict[str, Any]) -> dict[str, Any] | None:
    """Locate the main controller from design.components only (no fixed ref)."""
    comps = ((spec.get("design") or {}).get("components") or [])
    mcu = spec.get("mcu") or {}
    wanted_ref = str(mcu.get("ref") or "").strip()
    if wanted_ref:
        for c in comps:
            if str(c.get("ref") or "").strip() == wanted_ref:
                return c
    for c in comps:
        if _looks_mcu(c):
            return c
    return None


def _choice_from_spec(spec: dict[str, Any]) -> dict[str, Any] | None:
    mcu = spec.get("mcu") or {}
    for key in ("choice", "selection", "confirmed", "selected"):
        val = mcu.get(key)
        if isinstance(val, dict) and (val.get("mpn") or val.get("lcsc")):
            return val
        if isinstance(val, str) and val.strip():
            return {"mpn": val.strip()}
    design = spec.get("design") or {}
    for key in ("mcu_choice", "mcu_selection"):
        val = design.get(key)
        if isinstance(val, dict) and (val.get("mpn") or val.get("lcsc")):
            return val
    comp = find_mcu_component(spec)
    if comp and (comp.get("confirmed") or comp.get("confirmed_mpn")):
        return {
            "mpn": comp.get("confirmed_mpn") or comp.get("mpn"),
            "lcsc": comp.get("lcsc"),
            "package": comp.get("package"),
            "source": comp.get("confirmed_source") or "user",
        }
    return None


def apply_mcu_choice(spec: dict[str, Any], choice: dict[str, Any] | str | None) -> dict[str, Any]:
    """Return a spec copy whose MCU component is replaced by the user's exact choice.

    This is the backend half of the MCU confirmation loop: the UI sends one of the
    candidates (or an uploaded part) and re-runs ``build``.  The generator never
    calls this on its own, so an MCU is never auto-substituted.
    """
    out = copy.deepcopy(spec)
    if not choice:
        return out
    if isinstance(choice, str):
        choice = {"mpn": choice.strip()}
    if not isinstance(choice, dict):
        raise ValueError("choice must be an object or an MPN string")
    mpn = str(choice.get("mpn") or choice.get("name") or "").strip()
    lcsc = str(choice.get("lcsc") or choice.get("supplierId") or "").strip().upper()
    if not mpn and not lcsc:
        raise ValueError("choice requires mpn and/or lcsc")
    comp = find_mcu_component(out)
    if comp is None:
        raise ValueError("spec.design.components has no MCU component to confirm")
    if mpn:
        comp["mpn"] = mpn
    if lcsc:
        comp["lcsc"] = lcsc
    if choice.get("package"):
        comp["package"] = str(choice["package"])
    comp["confirmed"] = True
    comp["confirmed_mpn"] = mpn or str(comp.get("mpn") or "")
    comp["confirmed_source"] = str(choice.get("source") or "user_selection")
    if choice.get("pins") or choice.get("pin_count"):
        comp["pin_count"] = int(choice.get("pins") or choice.get("pin_count"))
    out.setdefault("mcu", {})
    out["mcu"]["selection"] = {
        "mpn": mpn or str(comp.get("mpn") or ""),
        "lcsc": lcsc,
        "package": comp.get("package") or "",
        "source": comp["confirmed_source"],
    }
    return out


def mcu_choice_contract() -> dict[str, Any]:
    """Data contract the UI can render/validate for the MCU confirmation loop."""
    return {
        "schema": "boardblocks/eda-mcu-choice/v1",
        "select": {
            "action": "select",
            "mpn": "<exact MPN from candidates, e.g. AT89C51RC-24PU>",
            "lcsc": "<optional LCSC id, e.g. C613530>",
            "package": "<optional package, e.g. PDIP-40>",
            "source": "system",
        },
        "upload": {
            "action": "upload",
            "mpn": "<manufacturer part number of the uploaded symbol>",
            "lcsc": "<LCSC id if the part was added to the user library>",
            "package": "<package name>",
            "pins": "<pin count>",
            "source": "user_upload",
        },
        "regenerate": {
            "python": "app.eda_schematic.build(project_id, spec, choice)",
            "also_accepts": "spec.mcu.selection = choice, then build(project_id, spec)",
            "http_suggestion": "POST /api/projects/{project_id}/eda/regenerate with JSON {choice}",
            "result": "same payload as build(); pending_mcu disappears only when the exact part is placed",
        },
        "rule": "MCU never auto-substitutes. Exact MPN/LCSC only, or an explicit user choice/upload.",
    }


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


def _pending_mcu(
    spec: dict[str, Any],
    missing_mcu: dict[str, Any] | None,
    project_id: str,
) -> dict[str, Any] | None:
    if not missing_mcu:
        return None
    mcu = spec.get("mcu") or {}
    comp = find_mcu_component(spec) or {}
    candidates = []
    for cand in missing_mcu.get("candidates") or []:
        candidates.append(
            {
                "mpn": str(cand.get("mpn") or cand.get("name") or ""),
                "lcsc": str(cand.get("lcsc") or cand.get("sid") or ""),
                "package": str(cand.get("package") or cand.get("fp") or ""),
                "pin_count": cand.get("pin_count") or cand.get("pins") or comp.get("pin_count") or mcu.get("pin_count") or 0,
                "manufacturer": str(cand.get("manufacturer") or ""),
                "description": str(cand.get("description") or ""),
                "datasheet": str(cand.get("datasheet") or ""),
                "match": str(cand.get("match") or ""),
                "source": str(cand.get("source") or "lceda-pro system library"),
            }
        )
    return {
        "schema": "boardblocks/eda-pending-mcu/v1",
        "status": "pending",
        "ref": str(missing_mcu.get("ref") or comp.get("ref") or ""),
        "requested": {
            "mpn": str(missing_mcu.get("mpn") or comp.get("mpn") or mcu.get("part") or ""),
            "lcsc": str(comp.get("lcsc") or ""),
            "package": str(comp.get("package") or mcu.get("package") or ""),
            "pin_count": int(comp.get("pin_count") or mcu.get("pin_count") or 0),
        },
        "reason": str(missing_mcu.get("reason") or "exact MPN not found in the JLCEDA Pro system library"),
        "source": "lceda-pro system library / half-offline",
        "candidates": candidates,
        "actions": ["select_candidate", "upload_symbol", "change_mcu"],
        "can_auto_place": False,
        "rule": "MCU 不允许自动替换；必须精确 MPN/LCSC，或由用户确认候选/上传后重新生成。",
        "choice": mcu_choice_contract(),
        "regenerate": {
            "python": "build(project_id, spec, choice=choice)",
            "project_id": project_id,
            "expected": "choice.mpn/lcsc must match a library part exactly; otherwise pending_mcu stays",
        },
    }


def _build_manifest(
    pro: dict[str, Any],
    project: Path,
    value: dict[str, Any],
    pages: list[dict[str, Any]],
    erc: list[dict[str, Any]],
    meta: dict[str, Any],
) -> dict[str, Any]:
    by_rule: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for item in erc:
        rule = str(item.get("rule") or "UNKNOWN")
        typ = str(item.get("type") or "unknown")
        by_rule[rule] = by_rule.get(rule, 0) + 1
        by_type[typ] = by_type.get(typ, 0) + 1
    validation = value.get("validation") or {}
    connectivity = value.get("connectivity") or {}
    net_check = value.get("netCheck") or {}
    erc_summary = value.get("ercSummary") or {}
    frames = value.get("frameRects") or []
    blocks = [b for page in pages for b in (page.get("blocks") or [])]
    stats = {
        "total_components": value.get("totalComponents"),
        "placed_count": value.get("totalPlaced"),
        "instances_placed": value.get("instancesPlaced"),
        "missing_count": len(value.get("missing") or []),
        "bom_qty_total": value.get("bomQtyTotal"),
        "pages": len(pages),
        "blocks": len(blocks),
        "ports": value.get("ports"),
        "labels": value.get("labels", value.get("ports")),
        "power_flags": value.get("powerFlags"),
        "wires": value.get("wires"),
        "direct_nets": connectivity.get("directNetCount", 0),
        "direct_branches": connectivity.get("localBranches"),
        "label_only_nets": len(connectivity.get("labelLegs") or []),
        "single_pin_nets": len(connectivity.get("singlePinNets") or []),
        "label_conflicts": len(connectivity.get("labelConflicts") or []),
        "no_connect_flags": len(value.get("noConnect") or []),
        "grid_off_objects": (validation.get("gridAudit") or {}).get("count", 0),
        "planned_crossings": validation.get("plannedCrossings", 0),
        "duplicate_segments": len(validation.get("duplicateSegments") or []),
        "unresolved_pins": len(value.get("unresolved") or []),
        "net_conflicts": len(value.get("netConflicts") or []),
    }
    return {
        "schema": "boardblocks/eda-schematic/v3",
        "generator": value.get("generator", "boardblocks/eda_schematic.js"),
        "title": meta.get("title"),
        "board_name": meta.get("board_name"),
        "version": meta.get("version"),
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
        "stats": stats,
        "units": value.get("units") or [],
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
                "title_block": p.get("title_block"),
                "refs": [c.get("ref") for c in (p.get("components") or [])],
                "frames": [
                    f for f in frames if f.get("page") == p.get("name")
                ],
                "erc_count": len(p.get("erc") or []),
            }
            for p in pages
        ],
        "frames": frames,
        "components": value.get("placement") or [],
        "missing": value.get("missing") or [],
        "pending_mcu": value.get("pendingMcu") or None,
        "unresolved_pins": value.get("unresolved") or [],
        "net_conflicts": value.get("netConflicts") or [],
        "no_connect": value.get("noConnect") or [],
        "failed_routes": value.get("failedRoutes") or [],
        "validation": {
            "frames": validation.get("frames") or [],
            "block_overlaps": validation.get("blockOverlaps"),
            "component_overlaps": validation.get("componentOverlaps"),
            "clipped_components": validation.get("clippedComponents"),
            "duplicate_segments": validation.get("duplicateSegments"),
            "planned_crossings": validation.get("plannedCrossings"),
            "grid_audit": validation.get("gridAudit"),
            "label_conflicts": connectivity.get("labelConflicts") or [],
            "pin_mismatch": validation.get("pinMismatch") or [],
            "net_check": net_check,
        },
        "connectivity": {
            "direct_nets": connectivity.get("directNets") or [],
            "direct_net_count": connectivity.get("directNetCount", 0),
            "local_branches": connectivity.get("localBranches"),
            "single_pin_nets": connectivity.get("singlePinNets") or [],
            "labels_by_block": connectivity.get("labelsByBlock") or [],
            "label_conflicts": connectivity.get("labelConflicts") or [],
            "failed_routes": connectivity.get("failedRoutes") or [],
        },
        "erc": {
            "total": len(erc),
            "by_type": by_type,
            "by_rule": by_rule,
            "summary": erc_summary,
            "notes": erc_summary.get("notes") or {},
            "pass": bool(erc_summary.get("pass")),
            "severe": erc_summary.get("severe") or [],
        },
        "note": (
            "Placement, block assignment, frames and connectivity are derived only from "
            "spec.design.components / spec.design.nets plus the JLCEDA Pro system library. "
            "No fixed ref / MPN / coordinate table is used; unmatched parts are reported as missing, "
            "a BOM line referenced beyond its symbol pin count is expanded into units, and an MCU is "
            "never auto-substituted."
        ),
    }


def build(project_id: str, spec: dict[str, Any], choice: dict[str, Any] | str | None = None) -> dict[str, Any]:
    """Generate the real JLCEDA Pro schematic for ``spec``.

    ``choice`` is the MCU confirmation payload from the UI (see
    :func:`mcu_choice_contract`).  A selection already stored in
    ``spec.mcu.selection`` / ``spec.mcu.confirmed`` is honoured as well, so a UI
    can either PATCH the project spec or pass ``choice`` explicitly.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return {"ok": False, "error": "invalid project id"}

    spec = copy.deepcopy(spec)
    applied_choice: dict[str, Any] | None = None
    explicit = choice or _choice_from_spec(spec)
    if explicit:
        try:
            spec = apply_mcu_choice(spec, explicit)
            applied_choice = (spec.get("mcu") or {}).get("selection")
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_MCU_CHOICE", "detail": str(exc)}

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
    src_project = dst / "blink.eprj3"

    record = _project_record(project_id)
    mcu = spec.get("mcu") or {}
    mcu_comp = find_mcu_component(spec) or {}
    if mcu_comp and not mcu_comp.get("pin_count") and mcu.get("pin_count"):
        mcu_comp["pin_count"] = int(mcu.get("pin_count"))
    board = spec.get("board") or {}
    board_name = str((record.get("board") or {}).get("name") or "").strip()
    if not board_name:
        if board.get("width") and board.get("height"):
            board_name = f"MAIN {int(float(board.get('width')))}x{int(float(board.get('height')))}mm"
        else:
            board_name = "MAIN BOARD"
    title = str(record.get("name") or "").strip() or f"{mcu_comp.get('mpn') or mcu.get('part') or 'BoardBlocks'} Board"
    description = str(record.get("description") or spec.get("description") or "").strip()
    version = _version()
    meta = {
        "project_id": project_id,
        "name": title,
        "title": title,
        "board_name": board_name,
        "description": description,
        "version": version,
        "mcu": {
            "ref": mcu_comp.get("ref") or "",
            "part": mcu_comp.get("mpn") or mcu.get("part") or "",
            "pin_count": mcu_comp.get("pin_count") or mcu.get("pin_count") or 0,
        },
        "power": spec.get("power") or {},
        "testpoints": spec.get("testpoints") or [],
        "board": board,
        "dry": bool(os.environ.get("BB_EDA_DRY")),
        "layout_only": bool(os.environ.get("BB_EDA_LAYOUT")),
    }

    # The fixture carries the old demo name/schematic in its project metadata.
    # Rewrite the copied project metadata before opening it (not a device rule).
    # The fixture file is named blink.eprj3; the project title block takes the
    # project name from the file stem, so give the copy a real project name.
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or project_id
    project = dst / f"{stem}.eprj3"
    try:
        if project != src_project:
            src_project.rename(project)
        meta_doc = json.loads(project.read_text(encoding="utf-8"))
        meta_doc["name"] = title
        for sch in (meta_doc.get("profile", {}).get("schematics", {}) or {}).values():
            sch["name"] = title
        for sheet in (meta_doc.get("profile", {}).get("sheets", {}) or {}).values():
            sheet["title"] = "P1"
        project.write_text(json.dumps(meta_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        project = src_project
    opened = _run(["open", "--path", str(project).replace("\\", "/"), "--headless", "true"], timeout=90)
    if not opened.get("ok"):
        return {"ok": False, "error": "EDA_OPEN_FAILED", "detail": opened.get("error"), "eda": pro}
    sid = opened["value"]["sessionId"]
    try:
        js = TEMPLATE.read_text(encoding="utf-8")
        js = js.replace("__PROJECT__", json.dumps(str(project).replace("\\", "/")))
        js = js.replace("__DESIGN__", json.dumps(spec.get("design", {}), ensure_ascii=False))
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
    if value.get("layoutOnly"):
        return {"ok": True, "layoutOnly": True, "eda": pro, **value}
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
                "title_block": page.get("title_block"),
                "erc": page.get("erc") or [],
            }
        )
    if not any(p["svg"] for p in cleaned):
        return {"ok": False, "error": "EDA_SVG_EXPORT_FAILED", "value": value, "eda": pro}

    missing = value.get("missing") or []
    missing_mcu = next((m for m in missing if str(m.get("kind") or "").lower() == "mcu" or m.get("pending")), None)
    pending_mcu = _pending_mcu(spec, missing_mcu or value.get("pendingMcu"), project_id)
    if pending_mcu is None and value.get("pendingMcu"):
        pending_mcu = _pending_mcu(spec, value.get("pendingMcu"), project_id)
    if pending_mcu is not None:
        (dst / "eda_pending_mcu.json").write_text(
            json.dumps(pending_mcu, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    erc_all = [item for page in pages for item in (page.get("erc") or [])]
    manifest = _build_manifest(pro, project, value, cleaned, erc_all, meta)
    (dst / "eda_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    placed = [c for p in cleaned for c in p.get("components", [])]
    return {
        "ok": True,
        "title": title,
        "board_name": board_name,
        "version": version,
        "applied_mcu_choice": applied_choice,
        "pages": cleaned,
        "svg": cleaned[0]["svg"],
        "svg2": cleaned[1]["svg"] if len(cleaned) > 1 else None,
        "svg3": cleaned[2]["svg"] if len(cleaned) > 2 else None,
        "project_path": str(project),
        "components": placed,
        "placement": value.get("placement") or [],
        "planned_wires": value.get("plannedWires") or [],
        "placed_count": value.get("totalPlaced", len(placed)),
        "total_components": value.get("totalComponents", 0),
        "bom_qty_total": value.get("bomQtyTotal", 0),
        "missing": missing,
        "pending_mcu": pending_mcu,
        "unresolved": value.get("unresolved") or [],
        "net_conflicts": value.get("netConflicts") or [],
        "failed_routes": value.get("failedRoutes") or [],
        "ports": value.get("ports", 0),
        "labels": value.get("labels", value.get("ports", 0)),
        "power_flags": value.get("powerFlags", 0),
        "wires": value.get("wires", 0),
        "connectivity": value.get("connectivity") or {},
        "erc": erc_all,
        "erc2": cleaned[1].get("erc") if len(cleaned) > 1 else None,
        "erc3": cleaned[2].get("erc") if len(cleaned) > 2 else None,
        "validation": value.get("validation") or {},
        "net_check": value.get("netCheck") or {},
        "erc_summary": value.get("ercSummary") or {},
        "no_connect": value.get("noConnect") or [],
        "units": value.get("units") or [],
        "frames": value.get("frameRects") or [],
        "instances_placed": value.get("instancesPlaced", len(placed)),
        "bom_refs_placed": value.get("bomRefsPlaced") or [],
        "bom_refs_missing": value.get("bomRefsMissing") or [],
        "direct_net_count": (value.get("connectivity") or {}).get("directNetCount", 0),
        "single_pin_nets": (value.get("connectivity") or {}).get("singlePinNets") or [],
        "placed_count": value.get("totalPlaced", len(placed)),
        "manifest": manifest,
        "environment": value.get("environment"),
        "eda": pro,
        "log": value.get("log") or [],
    }
