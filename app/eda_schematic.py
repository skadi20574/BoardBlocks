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

# A datasheet-derived custom part carries a pin name -> pin number map so the
# schematic generator can resolve a design pin (``U1.P3.0``) on a symbol whose
# wizard-generated pins only have numbers.  The shape is intentionally small and
# lives on the component, never in a fixed part table.
_CUSTOM_DEVICE_FIELDS = (
    "device_uuid",
    "device_name",
    "library_uuid",
    "symbol_uuid",
    "symbol_name",
    "symbol_library_uuid",
    "footprint_uuid",
    "footprint_name",
    "footprint_library_uuid",
    "description",
)


def normalize_pin_map(value: Any) -> dict[str, str]:
    """Normalize ``{pin name: pin number}`` from a UI choice / uploaded part."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for raw_name, raw_number in value.items():
        name = str(raw_name or "").strip()
        number = str(raw_number if raw_number is not None else "").strip()
        if not name or not number:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.+\-/#]+", name):
            continue
        if not re.fullmatch(r"\d{1,3}", number):
            continue
        out[name] = number
    return out


def normalize_custom_device(value: Any) -> dict[str, str] | None:
    """Keep the custom-part record the build needs to place the uploaded device.

    A full result from ``app.custom_part.create_custom_part()`` is accepted too:
    its nested ``custom_device`` record (with the real library UUIDs) wins over
    the top-level summary fields.
    """
    if not isinstance(value, dict):
        return None
    merged = dict(value)
    nested = value.get("custom_device")
    if isinstance(nested, dict):
        merged.update(nested)
    record = {key: str(merged.get(key) or "").strip() for key in _CUSTOM_DEVICE_FIELDS}
    if not record["device_uuid"]:
        return None
    return {key: item for key, item in record.items() if item}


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
        if isinstance(val, dict) and (val.get("mpn") or val.get("lcsc") or val.get("custom_part")):
            return val
        if isinstance(val, str) and val.strip():
            return {"mpn": val.strip()}
    design = spec.get("design") or {}
    for key in ("mcu_choice", "mcu_selection"):
        val = design.get(key)
        if isinstance(val, dict) and (val.get("mpn") or val.get("lcsc") or val.get("custom_part")):
            return val
    comp = find_mcu_component(spec)
    if comp and comp.get("custom_device"):
        # The user created a library part from an uploaded datasheet; that is an
        # explicit confirmation, so a later build may place it directly.
        return {
            "mpn": comp.get("confirmed_mpn") or comp.get("mpn") or "",
            "lcsc": comp.get("lcsc") or "",
            "package": comp.get("package") or "",
            "pin_map": comp.get("pin_map") or {},
            "custom_part": comp["custom_device"],
            "source": comp.get("confirmed_source") or "user_upload_datasheet",
        }
    if comp and (comp.get("confirmed") or comp.get("confirmed_mpn")):
        return {
            "mpn": comp.get("confirmed_mpn") or comp.get("mpn"),
            "lcsc": comp.get("lcsc"),
            "package": comp.get("package"),
            "pin_map": comp.get("pin_map") or {},
            "custom_part": comp.get("custom_device"),
            "source": comp.get("confirmed_source") or "user",
        }
    return None


def apply_mcu_choice(spec: dict[str, Any], choice: dict[str, Any] | str | None) -> dict[str, Any]:
    """Return a spec copy whose MCU component is replaced by the user's exact choice.

    This is the backend half of the MCU confirmation loop: the UI sends one of the
    candidates (or an uploaded part) and re-runs ``build``.  The generator never
    calls this on its own, so an MCU is never auto-substituted.

    A custom part created by :mod:`app.custom_part` is passed as
    ``choice.custom_part`` (the create result) together with
    ``choice.pin_map`` (datasheet pin name -> symbol pin number).  The map is
    stored on the component so the schematic JavaScript can resolve design pins
    such as ``U1.P3.0`` on a wizard-generated numeric-pin symbol.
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
    raw_pin_map = choice.get("pin_map")
    if raw_pin_map is not None and not isinstance(raw_pin_map, dict):
        raise ValueError("choice.pin_map must be an object mapping pin name -> number")
    pin_map = normalize_pin_map(raw_pin_map)
    raw_custom = choice.get("custom_part") or choice.get("custom_device")
    if raw_custom is None and (choice.get("device_uuid") or choice.get("symbol_uuid")):
        # A create_custom_part() result passed directly as the choice.
        raw_custom = choice
    custom_device = normalize_custom_device(raw_custom)
    datasheet_pdf = str(choice.get("datasheet_pdf") or "").strip()
    if not mpn and not lcsc and not custom_device:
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
    if pin_map:
        comp["pin_map"] = pin_map
    if custom_device:
        comp["custom_device"] = custom_device
        comp["confirmed_source"] = str(choice.get("source") or "user_upload_datasheet")
    if datasheet_pdf:
        comp["datasheet_pdf"] = datasheet_pdf
    if choice.get("pins") or choice.get("pin_count"):
        comp["pin_count"] = int(choice.get("pins") or choice.get("pin_count"))
    out.setdefault("mcu", {})
    selection = {
        "mpn": mpn or str(comp.get("mpn") or ""),
        "lcsc": lcsc or str(comp.get("lcsc") or ""),
        "package": comp.get("package") or "",
        "source": comp["confirmed_source"],
    }
    if pin_map:
        selection["pin_map"] = pin_map
    if custom_device:
        selection["custom_part"] = custom_device
    if datasheet_pdf:
        selection["datasheet_pdf"] = datasheet_pdf
    out["mcu"]["selection"] = selection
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
            "pin_map": {"<datasheet pin name>": "<symbol pin number>", "P3.0": "13"},
            "custom_part": {
                "device_uuid": "<uuid returned by app.custom_part.create_custom_part>",
                "library_uuid": "<library uuid from the create result>",
                "symbol_uuid": "<uuid>",
                "footprint_uuid": "<uuid>",
            },
            "datasheet_pdf": "<path of the uploaded PDF>",
            "source": "user_upload",
            "create": (
                "app.custom_part.parse_datasheet_pdf(pdf_path, mpn_hint) -> parsed; "
                "app.custom_part.create_custom_part(parsed, project_id) -> "
                "{symbol_uuid, footprint_uuid, device_uuid, pin_map}"
            ),
        },
        "custom_part": {
            "why": "The exact MPN is not in the system library; the user uploads the official datasheet.",
            "flow": [
                "parse_datasheet_pdf() extracts package + pin table (confidence=low is never turned into a part)",
                "create_custom_part() creates symbol + footprint + device in the writable library",
                "build(project_id, spec, choice={mpn, pin_map, custom_part}) places that exact device",
            ],
            "pin_map": "Maps datasheet pin names (U1.P3.0) to the symbol pin numbers the wizard generated; it is passed on the component and honoured by eda_schematic.js.",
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


def preflight_netlist(spec: dict[str, Any]) -> dict[str, Any]:
    """Check a design netlist before touching the EDA.

    A pin belongs to exactly one net.  Keeping the first assignment (the old
    behaviour) silently changes the electrical design and can hide a real short,
    so the generator refuses such a spec unless the caller explicitly opts into
    a diagnostic build.
    """
    design = spec.get("design") or {}
    nets = design.get("nets") or []
    assignments: dict[str, list[str]] = {}
    net_pin_count: dict[str, int] = {}
    invalid: list[dict[str, Any]] = []
    duplicate_pins: list[dict[str, Any]] = []
    for net in nets:
        if not isinstance(net, dict):
            invalid.append({"net": "", "pin": "", "reason": "net is not an object"})
            continue
        name = str(net.get("name") or "").strip()
        if not name:
            invalid.append({"net": "", "pin": "", "reason": "net has no name"})
            continue
        seen: set[str] = set()
        count = 0
        for raw in net.get("pins") or []:
            text = str(raw or "").strip()
            # Pin names may themselves contain a dot (P3.0, P1.1).  Split at
            # the first dot: ref is before it, the whole remaining token is
            # the pin name.  rpartition() would turn U1.P3.0 into ref U1.P3.
            ref, sep, pin = text.partition(".")
            ref, pin = ref.strip(), pin.strip()
            if not sep or not ref or not pin:
                invalid.append({"net": name, "pin": text, "reason": "expected REF.PIN"})
                continue
            token = f"{ref}.{pin}"
            if token in seen:
                duplicate_pins.append({"net": name, "pin": token})
                continue
            seen.add(token)
            count += 1
            assignments.setdefault(token, [])
            if name not in assignments[token]:
                assignments[token].append(name)
        net_pin_count[name] = count
    conflicts = [
        {
            "ref": token.rsplit(".", 1)[0],
            "pin": token.rsplit(".", 1)[1],
            "token": token,
            "nets": names,
        }
        for token, names in sorted(assignments.items())
        if len(names) > 1
    ]
    single_pins: dict[str, list[str]] = {name: [] for name in net_pin_count}
    for token, names in assignments.items():
        if len(names) == 1:
            single_pins[names[0]].append(token)
    single_pin_nets = [
        {"net": name, "pins": pins}
        for name, pins in single_pins.items()
        if len(pins) < 2
    ]
    return {
        "schema": "boardblocks/eda-netlist-preflight/v1",
        "ok": not conflicts and not invalid,
        "net_conflicts": conflicts,
        "invalid_pins": invalid,
        "duplicate_pins": duplicate_pins,
        "single_pin_nets": single_pin_nets,
        "nets": len(nets),
        "pins": len(assignments),
        "hint": (
            "Every REF.PIN may appear in exactly one net. Re-plan the netlist "
            "(model or user correction) instead of keeping the first net; the "
            "generator never silently drops a conflicting pin."
        ),
    }


def testpoint_pin_report(spec: dict[str, Any], placement: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Verify every placed test point exposes all design pins of that ref.

    A 2-pin test point (signal + GND) must not be received by a 1-pin test-pad
    symbol: the missing pin would silently turn into ``UNRESOLVED_PINS``.  The
    requirement comes from the distinct ``REF.PIN`` references in the netlist
    (or a declared ``pin_count`` when that is larger), never from a fixed part
    table.  The JS matcher enforces the same rule before placement; this report
    is the independent readback guard.
    """
    hints = (
        "测试点", "测试环", "测试针", "test point", "testpoint", "test pad",
        "test-point", "test_th", "test-th", "testring", "test-ring", "焊盘",
    )
    design = spec.get("design") or {}
    components = [c for c in (design.get("components") or []) if isinstance(c, dict)]
    referenced: dict[str, set[str]] = {}
    for net in design.get("nets") or []:
        if not isinstance(net, dict):
            continue
        for raw in net.get("pins") or []:
            text = str(raw or "").strip()
            ref, sep, pin = text.rpartition(".")
            if sep and ref.strip() and pin.strip():
                referenced.setdefault(ref.strip(), set()).add(pin.strip())

    testpoints: set[str] = set()
    declared: dict[str, int] = {}
    for comp in components:
        ref = str(comp.get("ref") or "").strip()
        if not ref:
            continue
        if comp.get("pin_count") is not None:
            try:
                declared[ref] = max(0, int(comp.get("pin_count") or 0))
            except (TypeError, ValueError):
                declared[ref] = 0
        text = " ".join(
            str(comp.get(k) or "") for k in ("category", "mpn", "value", "package")
        ).lower()
        if any(hint in text for hint in hints):
            testpoints.add(ref)

    matched: dict[str, int] = {}
    for item in placement or []:
        if not isinstance(item, dict):
            continue
        ref = str(item.get("bom_ref") or item.get("ref") or "").strip()
        if not ref:
            continue
        kind = str(item.get("kind") or "").lower()
        if kind == "testpoint":
            testpoints.add(ref)
        if ref in testpoints or kind == "testpoint":
            matched[ref] = max(matched.get(ref, 0), len(item.get("pins") or []))

    rows: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for ref in sorted(testpoints):
        required = max(len(referenced.get(ref, set())), declared.get(ref, 0))
        got = matched.get(ref)
        ok = got is not None and got >= required
        row = {"ref": ref, "required_pins": required, "matched_pins": got, "ok": ok}
        rows.append(row)
        if not ok:
            missing.append(
                {
                    **row,
                    "reason": (
                        f"MISSING_TESTPOINT_SYMBOL: {ref} references {required} pin(s) but the "
                        f"matched test-point symbol exposes {got if got is not None else 0}"
                    ),
                }
            )
    ok = not missing
    return {
        "schema": "boardblocks/eda-testpoint-pins/v1",
        "ok": ok,
        "error": None if ok else "MISSING_TESTPOINT_SYMBOL",
        "testpoints": rows,
        "missing": missing,
        "note": (
            "A test-point symbol must expose every REF.PIN used by the design; a 1-pin pad "
            "is never accepted for a 2-pin (signal + GND) test point."
        ),
    }


def _rect_box(item: dict[str, Any]) -> dict[str, float]:
    left = float(item.get("left") or 0)
    top = float(item.get("top") or 0)
    width = float(item.get("width") or 0)
    height = float(item.get("height") or 0)
    return {"minX": left, "maxX": left + width, "minY": top - height, "maxY": top}


def _box_inside(inner: dict[str, float], outer: dict[str, float], tol: float = 1.0) -> bool:
    return (
        inner["minX"] >= outer["minX"] - tol
        and inner["maxX"] <= outer["maxX"] + tol
        and inner["minY"] >= outer["minY"] - tol
        and inner["maxY"] <= outer["maxY"] + tol
    )


def _boxes_overlap(a: dict[str, float], b: dict[str, float], pad: float = 0.5) -> bool:
    return (
        a["minX"] < b["maxX"] - pad
        and a["maxX"] > b["minX"] + pad
        and a["minY"] < b["maxY"] - pad
        and a["maxY"] > b["minY"] + pad
    )


def frame_title_report(value: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify every block title's real text bbox is inside its own frame.

    The JavaScript generator creates the title, reads its BBox back from the
    EDA and records it.  This check is independent: it rebuilds the frame box
    from the frame plan / rectangle readback, requires a visible padding around
    the title, enforces the allowed font range and rejects a title that touches
    a component, label or flag of the same block.
    """
    title_font_min = 10
    title_font_max = 12
    min_pad = 1.5
    titles = value.get("frameTitles") or []
    rects = value.get("frameRects") or []
    plan = value.get("framePlan") or []
    containment = value.get("frameContainment") or []
    rows: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    font_problems: list[dict[str, Any]] = []
    for page in pages:
        name = str(page.get("name") or "")
        page_titles = [t for t in titles if isinstance(t, dict) and str(t.get("page") or "") == name]
        page_rects = [r for r in rects if isinstance(r, dict) and str(r.get("page") or "") == name and not r.get("missing")]
        page_plan = [r for r in plan if isinstance(r, dict) and str(r.get("page") or "") == name]
        for block in (page.get("blocks") or []):
            key = str(block.get("key") or "")
            rec = next((t for t in page_titles if str(t.get("key") or "") == key), None)
            frame = next((r for r in page_rects if str(r.get("key") or "") == key), None)
            if not frame:
                frame = next((r for r in page_plan if str(r.get("key") or "") == key), None)
            item: dict[str, Any] = {
                "page": name,
                "key": key,
                "text": (rec or {}).get("text") or block.get("title"),
                "font": (rec or {}).get("font"),
                "bbox": (rec or {}).get("bbox"),
                "inside": False,
                "overlaps": [],
                "font_ok": False,
                "ok": False,
            }
            if rec is None:
                missing.append({"page": name, "key": key})
                rows.append(item)
                continue
            bbox = rec.get("bbox")
            if not isinstance(bbox, dict) or not all(k in bbox for k in ("minX", "minY", "maxX", "maxY")):
                missing.append({"page": name, "key": key, "reason": "title has no measured bbox"})
                rows.append(item)
                continue
            if not frame:
                outside.append({"page": name, "key": key, "reason": "no frame geometry", "bbox": bbox})
                rows.append(item)
                continue
            frame_box = _rect_box(frame)
            item["inside"] = _box_inside(bbox, frame_box, 0) and all(
                (
                    bbox["minX"] >= frame_box["minX"] + min_pad,
                    bbox["maxX"] <= frame_box["maxX"] - min_pad,
                    bbox["minY"] >= frame_box["minY"] + min_pad,
                    bbox["maxY"] <= frame_box["maxY"] - min_pad,
                )
            )
            touch = []
            for other in containment:
                if not isinstance(other, dict):
                    continue
                if str(other.get("page") or "") != name or str(other.get("block") or "") != key:
                    continue
                ob = other.get("bbox")
                if isinstance(ob, dict) and _boxes_overlap(bbox, ob, 1.0):
                    touch.append({"kind": other.get("kind"), "ref": other.get("ref"), "net": other.get("net")})
            item["overlaps"] = touch
            font = rec.get("font")
            item["font_ok"] = isinstance(font, (int, float)) and title_font_min <= float(font) <= title_font_max
            item["ok"] = bool(item["inside"]) and not touch and bool(item["font_ok"])
            if not item["inside"]:
                outside.append({"page": name, "key": key, "bbox": bbox, "frame": frame_box})
            if touch:
                overlaps.append({"page": name, "key": key, "overlaps": touch})
            if not item["font_ok"]:
                font_problems.append({"page": name, "key": key, "font": font})
            rows.append(item)
    ok = bool(rows) and not missing and not outside and not overlaps and not font_problems
    return {
        "schema": "boardblocks/eda-frame-titles/v1",
        "ok": ok,
        "count": len(rows),
        "titles": rows,
        "missing": missing,
        "outside": outside,
        "overlaps": overlaps,
        "font_problems": font_problems,
        "font_range": [title_font_min, title_font_max],
        "min_padding": min_pad,
        "error": None if ok else "TITLE_OUTSIDE_FRAME",
        "detail": (
            "Block titles are read back with sch_Primitive.getPrimitivesBBox() and "
            "must sit inside their frame with padding, in the allowed font range, "
            "without touching a component / label / flag."
        ),
    }


def frame_readback_report(value: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify block frames from the rectangles read back out of the EDA.

    The manifest used to trust creation return values, which is exactly how a
    page could show fewer frames than blocks.  This check is independent of the
    JS creation loop: it compares the planned frames with ``getAll`` readback,
    checks overlap, and checks every component / label / no-connect flag is
    inside a real frame.
    """
    plan = value.get("framePlan")
    js_validation = value.get("frameValidation")
    reported = js_validation if isinstance(js_validation, dict) and "ok" in js_validation else {}
    if not isinstance(plan, list):
        plan = value.get("frameRects") or []
    actual = value.get("frameRects") or []
    containment = value.get("frameContainment") or []
    page_reports: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    extra: list[dict[str, Any]] = []
    overlaps: list[dict[str, Any]] = []
    unframed = [dict(x) for x in containment if isinstance(x, dict) and not x.get("inside")]
    expected_total = 0
    actual_total = 0
    for page in pages:
        name = str(page.get("name") or "")
        expected_keys = [str(b.get("key") or "") for b in (page.get("blocks") or [])]
        expected_total += len(expected_keys)
        page_plan = [f for f in plan if str(f.get("page") or "") == name]
        page_actual = [f for f in actual if str(f.get("page") or "") == name]
        actual_total += len(page_actual)
        by_key = {str(f.get("key") or ""): f for f in page_actual if f.get("key")}
        page_missing = [k for k in expected_keys if k not in by_key]
        page_extra = [str(f.get("key") or "") for f in page_actual if str(f.get("key") or "") not in expected_keys]
        page_overlaps = []
        for i, a in enumerate(page_actual):
            for b in page_actual[i + 1:]:
                if _boxes_overlap(_rect_box(a), _rect_box(b)):
                    page_overlaps.append({"a": a.get("key"), "b": b.get("key")})
        page_outside = [
            f.get("key")
            for f in page_actual
            if not _box_inside(
                _rect_box(f),
                {"minX": 0, "maxX": 1170, "minY": 0, "maxY": 825},
                0,
            )
        ]
        page_containment = [x for x in containment if str(x.get("page") or "") == name]
        page_unframed = [x for x in page_containment if not x.get("inside")]
        for item in page_missing:
            missing.append({"page": name, "key": item})
        for item in page_extra:
            extra.append({"page": name, "key": item})
        for item in page_overlaps:
            overlaps.append({"page": name, **item})
        page_reports.append(
            {
                "page": name,
                "expected_blocks": len(expected_keys),
                "planned_frames": len(page_plan),
                "readback_frames": len(page_actual),
                "missing": page_missing,
                "extra": page_extra,
                "overlaps": page_overlaps,
                "outside_page": page_outside,
                "unframed": page_unframed,
                "ok": not page_missing and not page_extra and not page_overlaps and not page_outside and not page_unframed,
            }
        )
    ok = (
        not missing
        and not extra
        and not overlaps
        and not unframed
        and all(p["ok"] for p in page_reports)
        and (expected_total == actual_total)
    )
    # A JS-side explicit failure always wins.
    if reported and reported.get("ok") is False:
        ok = False
    return {
        "schema": "boardblocks/eda-frame-readback/v1",
        "ok": ok,
        "pages": page_reports,
        "missing": missing,
        "extra": extra,
        "overlaps": overlaps,
        "unframed": unframed,
        "planned_frames": expected_total,
        "readback_frames": actual_total,
        "error": None if ok else "FRAME_MISSING",
        "detail": (
            "Block frames are verified with sch_PrimitiveRectangle.getAll(); "
            "a creation return value alone is not accepted."
        ),
        "js_validation": reported or None,
    }


def title_readback_report(value: dict[str, Any], pages: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    """Check the schematic-name cell really left the default ``SchematicN``."""
    rows = value.get("titleBlockReadback") or []
    schematic_name = str(value.get("schematicName") or "").strip()
    defaults = {"", "Schematic1", "Schematic2", "Schematic3", "Schematic"}
    page_rows: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    for page in pages:
        name = str(page.get("name") or "")
        row = next((r for r in rows if str(r.get("page") or "") == name), None)
        if not row:
            problems.append({"page": name, "reason": "no title-block readback"})
            page_rows.append({"page": name, "ok": False, "reason": "no title-block readback"})
            continue
        values = row.get("values") or {}
        shown = str(values.get("@Schematic Name") or "").strip()
        page_ok = bool(shown) and shown not in defaults and (not schematic_name or shown == schematic_name)
        if not page_ok:
            problems.append(
                {
                    "page": name,
                    "schematic_cell": shown,
                    "schematic_name": schematic_name,
                    "reason": "title block still shows a default schematic name",
                }
            )
        page_rows.append(
            {
                "page": name,
                "ok": page_ok,
                "schematic_cell": shown,
                "board_cell": str(values.get("@Board Name") or ""),
                "name_cell": str(values.get("Name") or ""),
                "page_cell": str(values.get("@Page Name") or ""),
                "page_no": values.get("@Page No"),
                "page_count": values.get("@Page Count"),
                "version": str(values.get("Version") or ""),
            }
        )
    ok = bool(rows) and not problems
    return {
        "schema": "boardblocks/eda-title-readback/v1",
        "ok": ok,
        "schematic_name": schematic_name,
        "expected_title": str(meta.get("title") or ""),
        "pages": page_rows,
        "problems": problems,
        "error": None if ok else "TITLE_BLOCK_UNRESOLVED",
        "detail": (
            "The @Schematic Name cell is bound to the real schematic document "
            "name; it is verified by reading getSchematicPageInfo() back."
        ),
    }


def label_placement_report(value: dict[str, Any]) -> dict[str, Any]:
    """Report net labels that are still parked on a pin.

    ``labels_at_pin`` must reach zero: a label anchored exactly on a pin has no
    stub and reads as if the pin itself is the net name.  The JS planner emits
    one ``labelPlan`` row per label with the chosen outward distance; when the
    row is missing the aggregate ``connectivity.labelsByBlock`` counts are used
    so a plan without the detail can never silently look clean.
    """
    plan = value.get("labelPlan")
    connectivity = value.get("connectivity") or {}
    conflicts = connectivity.get("labelConflicts") or []
    rows: list[dict[str, Any]] = []
    if isinstance(plan, list) and plan:
        for item in plan:
            if not isinstance(item, dict):
                continue
            dist = item.get("dist")
            overlap = bool(item.get("overlap"))
            at_pin = bool(item.get("at_pin")) or overlap or not dist
            created = item.get("created") is not False
            rows.append(
                {
                    "net": item.get("net"),
                    "ref": item.get("ref"),
                    "pin": item.get("pin"),
                    "block": item.get("block"),
                    "page": item.get("page"),
                    "side": item.get("side"),
                    "rotation": item.get("rotation"),
                    "dist": dist,
                    "at_pin": at_pin,
                    "created": created,
                    "connection": item.get("connection"),
                    "error": item.get("error"),
                }
            )
        source = "labelPlan"
    else:
        for block in connectivity.get("labelsByBlock") or []:
            if not isinstance(block, dict):
                continue
            count = int(block.get("labels") or 0)
            at_pin = int(block.get("labels_at_pin") or 0)
            for index in range(count):
                rows.append(
                    {
                        "net": None,
                        "ref": None,
                        "pin": None,
                        "block": block.get("block"),
                        "page": None,
                        "side": None,
                        "rotation": None,
                        "dist": 0 if index < at_pin else None,
                        "at_pin": index < at_pin,
                        "created": True,
                        "connection": None,
                        "error": None,
                    }
                )
        source = "labelsByBlock"
    at_pin = [row for row in rows if row["at_pin"]]
    not_created = [row for row in rows if not row["created"]]
    distances = [row["dist"] for row in rows if isinstance(row.get("dist"), (int, float)) and row["dist"]]
    return {
        "schema": "boardblocks/eda-label-placement/v1",
        "ok": not at_pin and not not_created and not conflicts,
        "source": source,
        "labels": len(rows),
        "created_count": len(rows) - len(not_created),
        "at_pin_count": len(at_pin),
        "at_pin": at_pin,
        "not_created": not_created,
        "conflicts": conflicts,
        "min_distance": min(distances) if distances else None,
        "by_block": connectivity.get("labelsByBlock") or [],
        "note": (
            "Every net label must sit at least one grid step away from its pin on a wire stub and "
            "must really be created (a failed addNetLabel is reported as not_created, never hidden)."
        ),
    }


def _build_manifest(
    pro: dict[str, Any],
    project: Path,
    value: dict[str, Any],
    pages: list[dict[str, Any]],
    erc: list[dict[str, Any]],
    meta: dict[str, Any],
    frame_report: dict[str, Any] | None = None,
    frame_titles: dict[str, Any] | None = None,
    title_report: dict[str, Any] | None = None,
    preflight: dict[str, Any] | None = None,
    electrical_pass: bool | None = None,
    testpoint_pins: dict[str, Any] | None = None,
    label_placement: dict[str, Any] | None = None,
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
    frame_count = len(frames)
    frame_missing = len((frame_report or {}).get("missing") or [])
    unframed = len((frame_report or {}).get("unframed") or [])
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
        "frames_readback": frame_count,
        "frame_missing": frame_missing,
        "unframed_objects": unframed,
        "titles_readback": len((frame_titles or {}).get("titles") or []),
        "titles_ok": bool((frame_titles or {}).get("ok")) if frame_titles else None,
        "title_fonts": sorted({
            float(t.get("font")) for t in ((frame_titles or {}).get("titles") or [])
            if isinstance(t, dict) and isinstance(t.get("font"), (int, float))
        }),
        "label_min_distance": (connectivity.get("labelMinDistance") if connectivity.get("labelMinDistance") is not None else None),
        "labels_at_pin": connectivity.get("labelsAtPin"),
        "testpoint_pins_ok": bool(testpoint_pins.get("ok")) if testpoint_pins else None,
        "label_placement_ok": bool(label_placement.get("ok")) if label_placement else None,
        "title_readback_ok": bool((title_report or {}).get("ok")) if title_report else None,
        "electrical_pass": bool(electrical_pass) if electrical_pass is not None else None,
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
        "frame_plan": value.get("framePlan") or [],
        "frame_validation": frame_report or value.get("frameValidation") or {},
        "frame_titles": frame_titles or {},
        "title_blocks": title_report or {},
        "preflight": preflight or {},
        "testpoint_pins": testpoint_pins or {},
        "label_placement": label_placement or {},
        "label_creation_failures": value.get("labelCreationFailures") or [],
        "electrical_pass": bool(electrical_pass) if electrical_pass is not None else bool(value.get("netCheck", {}).get("pass")),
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
            "frame_readback": frame_report or value.get("frameValidation") or {},
            "frame_titles": frame_titles or {},
            "title_block_readback": title_report or {},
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


def build(
    project_id: str,
    spec: dict[str, Any],
    choice: dict[str, Any] | str | None = None,
    allow_conflicts: bool = False,
) -> dict[str, Any]:
    """Generate the real JLCEDA Pro schematic for ``spec``.

    ``choice`` is the MCU confirmation payload from the UI (see
    :func:`mcu_choice_contract`).  A selection already stored in
    ``spec.mcu.selection`` / ``spec.mcu.confirmed`` is honoured as well, so a UI
    can either PATCH the project spec or pass ``choice`` explicitly.

    ``allow_conflicts`` is an explicit diagnostic escape hatch: the build still
    produces a schematic but reports ``electrical_pass=False`` and a failed
    net check.  The default is to refuse a netlist where one pin belongs to more
    than one net, because keeping the first assignment would silently change the
    design.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return {"ok": False, "error": "invalid project id"}
    # Test points are a project-level option.  When disabled, do not emit TP
    # symbols/BOM lines/net pins in the schematic; the PCB side receives the
    # same spec.pcb_options flag.
    pcb_options = spec.get("pcb_options") if isinstance(spec.get("pcb_options"), dict) else {}
    if pcb_options.get("allow_test_points") is False:
        spec = copy.deepcopy(spec)
        design = spec.setdefault("design", {})
        comps = [c for c in (design.get("components") or [])
                 if not (str(c.get("ref") or "").upper().startswith("TP")
                         or "test point" in str(c.get("category") or "").lower()
                         or "testpoint" in str(c.get("category") or "").lower())]
        design["components"] = comps
        kept_refs = {str(c.get("ref") or "") for c in comps}
        clean_nets = []
        for net in (design.get("nets") or []):
            pins = []
            for token in (net.get("pins") or []):
                ref = str(token).split(".", 1)[0]
                if ref not in kept_refs and ref.upper().startswith("TP"):
                    continue
                pins.append(token)
            if pins:
                clean_nets.append({**net, "pins": pins})
        design["nets"] = clean_nets

    spec = copy.deepcopy(spec)
    preflight = preflight_netlist(spec)
    if preflight["invalid_pins"]:
        return {
            "ok": False,
            "error": "INVALID_NETLIST",
            "preflight": preflight,
            "detail": preflight["hint"],
        }
    if preflight["net_conflicts"] and not allow_conflicts:
        return {
            "ok": False,
            "error": "NET_CONFLICT",
            "net_conflicts": preflight["net_conflicts"],
            "preflight": preflight,
            "detail": preflight["hint"],
            "action": "replan_netlist",
        }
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
        "allow_conflicts": bool(allow_conflicts),
        "net_conflicts": preflight["net_conflicts"],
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
    frame_report = frame_readback_report(value, cleaned)
    title_report = title_readback_report(value, cleaned, meta)
    frame_titles = frame_title_report(value, cleaned)
    (dst / "eda_frame_readback.json").write_text(
        json.dumps(frame_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (dst / "eda_frame_titles.json").write_text(
        json.dumps(frame_titles, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (dst / "eda_title_readback.json").write_text(
        json.dumps(title_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    net_check = value.get("netCheck") or {}
    net_conflicts = value.get("netConflicts") or []
    unresolved_pins = value.get("unresolved") or []
    testpoint_pins = testpoint_pin_report(spec, value.get("placement") or [])
    (dst / "eda_testpoint_pins.json").write_text(
        json.dumps(testpoint_pins, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    label_placement = label_placement_report(value)
    (dst / "eda_label_placement.json").write_text(
        json.dumps(label_placement, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    erc_summary = value.get("ercSummary") or {}
    erc_errors = int(erc_summary.get("error") or 0) + int(erc_summary.get("fatal") or 0)
    electrical_pass = bool(net_check.get("pass")) and erc_errors == 0 and not net_conflicts and not unresolved_pins
    manifest = _build_manifest(
        pro,
        project,
        value,
        cleaned,
        erc_all,
        meta,
        frame_report=frame_report,
        frame_titles=frame_titles,
        title_report=title_report,
        preflight=preflight,
        electrical_pass=electrical_pass,
        testpoint_pins=testpoint_pins,
        label_placement=label_placement,
    )
    (dst / "eda_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    placed = [c for p in cleaned for c in p.get("components", [])]
    base = {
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
        "net_conflicts": net_conflicts,
        "preflight": preflight,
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
        "frame_validation": frame_report,
        "frame_titles": frame_titles,
        "title_blocks": title_report,
        "net_check": net_check,
        "erc_summary": erc_summary,
        "testpoint_pins": testpoint_pins,
        "label_placement": label_placement,
        "label_creation_failures": value.get("labelCreationFailures") or [],
        "no_connect": value.get("noConnect") or [],
        "units": value.get("units") or [],
        "frames": value.get("frameRects") or [],
        "frame_plan": value.get("framePlan") or [],
        "instances_placed": value.get("instancesPlaced", len(placed)),
        "bom_refs_placed": value.get("bomRefsPlaced") or [],
        "bom_refs_missing": value.get("bomRefsMissing") or [],
        "direct_net_count": (value.get("connectivity") or {}).get("directNetCount", 0),
        "single_pin_nets": (value.get("connectivity") or {}).get("singlePinNets") or [],
        "electrical_pass": electrical_pass,
        "manifest": manifest,
        "environment": value.get("environment"),
        "eda": pro,
        "log": value.get("log") or [],
    }
    if not frame_report["ok"]:
        return {
            **base,
            "ok": False,
            "error": "FRAME_MISSING",
            "detail": (
                "The frame count/geometry read back from the EDA does not match "
                "the block plan; a creation return value is not accepted as proof."
            ),
        }
    if not frame_titles["ok"]:
        return {
            **base,
            "ok": False,
            "error": "TITLE_OUTSIDE_FRAME",
            "detail": (
                "A block title's measured text BBox is outside its frame, touches "
                "the frame border / block content, or uses an out-of-range font."
            ),
        }
    if not title_report["ok"]:
        return {
            **base,
            "ok": False,
            "error": "TITLE_BLOCK_UNRESOLVED",
            "detail": "The title block still shows a default schematic name.",
        }
    if not testpoint_pins["ok"]:
        return {
            **base,
            "ok": False,
            "error": "MISSING_TESTPOINT_SYMBOL",
            "detail": (
                "A test point references more pins than the matched library symbol exposes; "
                "a 1-pin test pad must not receive a 2-pin (signal + GND) test point."
            ),
        }
    if unresolved_pins:
        return {
            **base,
            "ok": False,
            "error": "UNRESOLVED_PINS",
            "detail": (
                "One or more design pins do not exist on the matched library symbol; "
                "the build cannot claim electrical pass."
            ),
        }
    if label_placement.get("not_created"):
        return {
            **base,
            "ok": False,
            "error": "LABEL_NOT_CONNECTED",
            "detail": (
                "A planned net label was never created (or its stub could not be created), so the "
                "pin is not connected even though the label plan lists it."
            ),
        }
    net_blocked = (not net_check.get("pass")) and not (allow_conflicts and net_conflicts)
    if net_blocked:
        return {
            **base,
            "ok": False,
            "error": "NET_CHECK_FAILED",
            "detail": "The EDA netlist readback does not match the planned connectivity.",
        }
    if erc_errors:
        return {
            **base,
            "ok": False,
            "error": "ERC_FAILED",
            "detail": f"EDA ERC reported {erc_errors} error/fatal item(s).",
        }
    return {
        **base,
        "ok": True,
        "status": "conflict_diagnostic" if net_conflicts else "pass",
    }
