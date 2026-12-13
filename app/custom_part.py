"""Custom EDA part creation from an uploaded datasheet PDF.

This module is the backend half of the "the exact MPN is not in the JLCEDA Pro
system library" loop:

1. :func:`parse_datasheet_pdf` extracts the package and pin table from an
   official datasheet PDF.  It never fabricates a pin table: when the text
   cannot be parsed reliably it returns ``confidence="low"`` with a text
   summary and an empty ``pins`` list.
2. :func:`create_custom_part` creates a symbol, a footprint and a device in the
   writable JLCEDA Pro library and returns the UUIDs plus ``pin_map``
   (datasheet pin name -> symbol pin number).

The EDA side runs through the real ``lceda-pro`` CLI.  Every stage is reported
honestly (``stages`` / ``warnings`` / ``errors``); a failed wizard or an
unavailable library never becomes a fake success.  ``create_custom_part``
accepts an ``adapter`` so tests can run without the EDA.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "eda_scratch"
DESIGN_ROOT = ROOT / "data" / "eda_designs"
CUSTOM_ROOT = ROOT / "data" / "custom_parts"

SCHEMA = "boardblocks/custom-part/v1"
CREATE_SCHEMA = "boardblocks/custom-part-create/v1"

INVOKE_TIMEOUT_MS = 180_000

# Package family -> symbol wizard layout / footprint wizard type.
SYMBOL_FAMILIES = {"QFP": "QFP", "QFN": "QFP", "BGA": "QFP", "DIP": "DIP", "SOP": "DIP", "SIP": "SIP"}
FOOTPRINT_FAMILY = {"QFP": "QFP", "QFN": "QFN", "BGA": "BGA", "DIP": "DIP", "SOP": "SOIC_SOP", "SIP": "Header-V"}

_PACKAGE_PATTERNS = (
    (r"\bLQFP[-_ ]?(\d{1,3})\b", "QFP", "LQFP"),
    (r"\bTQFP[-_ ]?(\d{1,3})\b", "QFP", "TQFP"),
    (r"\bQFP[-_ ]?(\d{1,3})\b", "QFP", "QFP"),
    (r"\bQFN[-_ ]?(\d{1,3})\b", "QFN", "QFN"),
    (r"\bBGA[-_ ]?(\d{1,3})\b", "BGA", "BGA"),
    (r"\b(?:P?DIP|DIL)[-_ ]?(\d{1,3})\b", "DIP", "DIP"),
    (r"\bTSSOP[-_ ]?(\d{1,3})\b", "SOP", "TSSOP"),
    (r"\bSSOP[-_ ]?(\d{1,3})\b", "SOP", "SSOP"),
    (r"\bSOIC[-_ ]?(\d{1,3})\b", "SOP", "SOIC"),
    (r"\bSOP[-_ ]?(\d{1,3})\b", "SOP", "SOP"),
    (r"\bSIP[-_ ]?(\d{1,3})\b", "SIP", "SIP"),
)

_PACKAGE_LABEL_FAMILY = {
    "LQFP": "QFP", "TQFP": "QFP", "QFP": "QFP", "QFN": "QFN", "BGA": "BGA",
    "DIP": "DIP", "PDIP": "DIP", "DIL": "DIP", "SOIC": "SOP", "SOP": "SOP",
    "TSSOP": "SOP", "SSOP": "SOP", "SIP": "SIP",
}

# Words that appear next to a pin number in prose/table headers but are not pin
# names.  Keeping this list generous is what stops "44 Datasheet" from becoming
# pin 44 of an LQFP-44.
_PIN_NAME_STOPWORDS = {
    "pin", "pins", "number", "numbers", "name", "names", "type", "types",
    "symbol", "package", "packages", "description", "function", "functions",
    "pinout", "diagram", "table", "tables", "figure", "figures", "page",
    "pages", "document", "datasheet", "data", "sheet", "revision", "rev",
    "version", "date", "body", "pitch", "size", "span", "lead", "leads",
    "width", "height", "length", "thickness", "material", "weight", "temp",
    "temperature", "voltage", "current", "power", "storage", "operating",
    "conditions", "condition", "parameter", "parameters", "min", "max",
    "typ", "typical", "unit", "units", "notes", "note", "features",
    "applications", "ordering", "information", "electrical", "characteristics",
    "absolute", "maximum", "ratings", "thermal", "mechanical", "outline",
    "dimensions", "dimension", "mm", "mil", "mils", "inch", "inches",
    "mhz", "khz", "hz", "ma", "ua", "na", "pa", "ohm", "kohm", "mohm",
    "pf", "nf", "uf", "ms", "us", "ns", "lqfp", "tqfp", "qfp", "qfn",
    "bga", "dip", "pdip", "dil", "sop", "soic", "tssop", "ssop", "sip",
    "io", "i/o", "input", "output", "reserved", "bit", "bits", "byte",
    "bytes", "true", "false", "yes", "no",
}

_PIN_TYPE_WORDS = {
    "I/O": "I/O", "IO": "I/O", "BIDIR": "I/O", "BIDIRECTIONAL": "I/O",
    "IN": "IN", "INPUT": "IN", "OUT": "OUT", "OUTPUT": "OUT",
    "PWR": "POWER", "POWER": "POWER", "GND": "GND", "VSS": "GND",
    "AI": "ANALOG", "AO": "ANALOG", "ANALOG": "ANALOG",
    "DIO": "I/O", "DI": "IN", "DO": "OUT",
}


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _clean_line(line: str) -> str:
    line = str(line or "")
    line = line.replace("\u00a0", " ").replace("\u3000", " ")
    line = line.replace("\uff08", "(").replace("\uff09", ")")
    line = line.replace("\u00d7", "x").replace("\u2013", "-").replace("\u2014", "-")
    line = re.sub(r"^[\s\u2022\u25cf\u25aa\u00b7\u25e6|\-]+", "", line)
    line = re.sub(r"[|,;:\t]+", " ", line)
    return _squash(line)


def _slug(value: str, fallback: str = "part") -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip("-")
    return (text[:80] or fallback)


def _safe_library_name(value: str, fallback: str = "CUSTOM_PART") -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("_.-")
    return (text[:120] or fallback)


def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0 or number > 10_000:
        return None
    return round(number, 4)


def _pin_name_like(token: str, pin_count: int) -> bool:
    """Conservative datasheet pin-name test.

    Pin names look like ``P1.0``, ``PA0``, ``VDD``, ``XTAL1``, ``D+/D-``.  A
    name must contain a digit, or be a short all-caps token; prose words such as
    ``Datasheet`` / ``body`` are rejected.  Single letters are only accepted on
    very small parts (diode A/K, FET G/D/S).
    """
    text = str(token or "").strip()
    if not text or len(text) > 24:
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.\/+\-]*", text):
        return False
    core = text.strip("+-/.")
    if not core:
        return False
    lower = core.lower()
    if lower in _PIN_NAME_STOPWORDS:
        return False
    # Reject package tokens embedded in prose/ordering codes ("I-LQFP44").
    letters_only = re.sub(r"[^a-z]", "", lower)
    if any(token in letters_only for token in ("lqfp", "tqfp", "qfp", "qfn", "bga", "pdip", "dip", "soic", "tssop", "ssop", "sop", "sip")):
        return False
    if re.fullmatch(r"[A-Za-z]", core):
        return pin_count <= 8
    if len(core) == 1:
        return pin_count <= 8
    if any(ch.isdigit() for ch in core):
        return True
    # All-caps abbreviations (VDD, RESET, XTAL) are pin names; title-case or
    # lower-case words are almost always prose in the extracted text.
    letters = re.sub(r"[^A-Za-z]", "", core)
    return bool(letters) and letters.isupper() and len(letters) >= 2


def _number_like(token: str, max_pin: int) -> int | None:
    text = str(token or "").strip()
    if not re.fullmatch(r"\d{1,3}", text):
        return None
    number = int(text)
    if number < 1 or number > max_pin:
        return None
    return number


# ---------------------------------------------------------------------------
# Package detection
# ---------------------------------------------------------------------------
def detect_package(text: str, mpn_hint: str = "") -> dict[str, Any]:
    """Detect package family, pin count, pitch and body size from datasheet text."""
    flat = _squash(str(text or "").replace("\u00d7", "x"))
    low = flat.lower()
    hits: list[tuple[int, int, str, str, int]] = []
    for order, (pattern, family, label) in enumerate(_PACKAGE_PATTERNS):
        for match in re.finditer(pattern, flat, re.IGNORECASE):
            count = int(match.group(1))
            if count < 2 or count > 2000:
                continue
            hits.append((100 - order, count, family, label, match.start()))
    # "44-pin LQFP" / "44 pins QFP" written the other way round.
    for match in re.finditer(
        r"\b(\d{1,3})[\s-]*(?:pins?|pin count)\b[^.\n]{0,40}?\b(LQFP|TQFP|QFP|QFN|BGA|DIP|PDIP|DIL|SOP|SOIC|TSSOP|SSOP|SIP)\b",
        flat, re.IGNORECASE,
    ):
        count = int(match.group(1))
        label = match.group(2).upper()
        family = _PACKAGE_LABEL_FAMILY.get(label, "")
        if family and 2 <= count <= 2000:
            hits.append((90, count, family, label, match.start()))

    package: dict[str, Any] = {}
    if hits:
        hits.sort(key=lambda item: (-item[0], item[4]))
        _, count, family, label, start = hits[0]
        package = {
            "family": family,
            "name": f"{label}-{count}",
            "pin_count": count,
            "evidence": _squash(flat[max(0, start - 40): start + 60]),
        }
    else:
        count_match = re.search(r"\b(\d{1,3})[\s-]*(?:pins?|pin count)\b", low)
        if count_match:
            count = int(count_match.group(1))
            if 2 <= count <= 2000:
                package = {
                    "family": "",
                    "name": f"{count}-pin",
                    "pin_count": count,
                    "evidence": _squash(count_match.group(0)),
                }

    pitch_match = (
        re.search(r"\bpitch\b[^.\n]{0,20}?(\d+(?:\.\d+)?)\s*(?:mm)?", flat, re.IGNORECASE)
        or re.search(r"(?:^|[\s(])P\s*[=:]?\s*(0?\.\d{1,2})\s*(?:mm)?(?=[\s),])", flat, re.IGNORECASE)
        or re.search(r"(\d+(?:\.\d+)?)\s*mm\s*(?:pitch|pin pitch)", flat, re.IGNORECASE)
    )
    if pitch_match:
        pitch = _to_float(pitch_match.group(1))
        if pitch and package:
            package["pitch_mm"] = pitch
    if package and not package.get("pitch_mm") and package.get("family") == "DIP":
        package["pitch_mm_default"] = 2.54

    body = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*[x*]\s*(\d+(?:\.\d+)?)\s*mm", flat, re.IGNORECASE)
    if body and package:
        width = _to_float(body.group(1))
        height = _to_float(body.group(2))
        if width and height:
            package["body_mm"] = [width, height]

    span = re.search(r"(?:lead\s*span|span|LS)\s*[=:]?\s*(\d+(?:\.\d+)?)\s*mm", flat, re.IGNORECASE)
    if span and package:
        lead = _to_float(span.group(1))
        if lead:
            package["lead_span_mm"] = lead
    if package.get("family") == "DIP" and package.get("pin_count"):
        # 300 mil / 600 mil are the two common DIP lead spans; record it as an
        # explicit default (not as parsed data) so callers can report it.
        package["lead_span_mm_default"] = 7.62 if package["pin_count"] <= 20 else 15.24
    if mpn_hint:
        package["mpn_hint"] = str(mpn_hint)
    return package


# ---------------------------------------------------------------------------
# Pin table detection
# ---------------------------------------------------------------------------
def _type_from_line(line: str) -> str:
    tokens = re.findall(r"[A-Za-z][A-Za-z/]{0,15}", line.upper())
    for token in reversed(tokens):
        if token in _PIN_TYPE_WORDS:
            return _PIN_TYPE_WORDS[token]
    return ""


def _extract_pairs(line: str, max_pin: int) -> list[dict[str, Any]]:
    """Extract (number, name) rows from one datasheet line.

    Supported layouts (all found in vendor datasheets):
      * ``1 P1.0``            (number first)
      * ``P1.0 1``            (name first)
      * ``Pin 1 ... P1.0``    (explicit "Pin" word)
      * ``1 P1.0  2 P1.1``    (multiple rows on one line)
    """
    pairs: list[dict[str, Any]] = []
    pin_type = _type_from_line(line)
    for match in re.finditer(r"(?<![\w.])(\d{1,3})\s*(?:[-.)]\s*)?([A-Za-z][A-Za-z0-9_.\/+\-#]*)", line):
        number = _number_like(match.group(1), max_pin)
        name = match.group(2)
        if number is None or not _pin_name_like(name, max_pin):
            continue
        pairs.append({"number": number, "name": name, "type": pin_type, "layout": "number-first"})
    # Name first: "P1.0 1" (a dot may only separate name segments, never trail).
    for match in re.finditer(
        r"(?<![\w.])([A-Za-z][A-Za-z0-9_\/+\-]*(?:\.[A-Za-z0-9_\/+\-]+)*)\s+(?:pin\s*)?(\d{1,3})(?![\d.])",
        line,
    ):
        number = _number_like(match.group(2), max_pin)
        name = match.group(1)
        if number is None or not _pin_name_like(name, max_pin):
            continue
        pairs.append({"number": number, "name": name, "type": pin_type, "layout": "name-first"})
    for match in re.finditer(r"\bpin\s*#?\s*(\d{1,3})\b\s*[-:)\s]*([A-Za-z][A-Za-z0-9_.\/+\-#]*)", line, re.IGNORECASE):
        number = _number_like(match.group(1), max_pin)
        name = match.group(2)
        if number is None or not _pin_name_like(name, max_pin):
            continue
        pairs.append({"number": number, "name": name, "type": pin_type, "layout": "pin-word"})
    return pairs


def parse_pin_table(text: str, declared_pin_count: int = 0) -> dict[str, Any]:
    """Parse a datasheet pin table out of extracted PDF text.

    Returns ``{"pins": [...], "confidence": "high|medium|low", "warnings": [...]}``.
    A ``low`` result always has an empty ``pins`` list: no guessed pin data is
    ever forwarded to part creation.
    """
    declared = int(declared_pin_count or 0)
    max_pin = min(declared if declared > 0 else 400, 2000)
    lines = [line for line in str(text or "").splitlines() if line.strip()]
    candidates: list[dict[str, Any]] = []
    for raw in lines:
        line = _clean_line(raw)
        if len(line) < 3 or len(line) > 400:
            continue
        candidates.extend(_extract_pairs(line, max_pin))
    if not candidates:
        return {
            "pins": [],
            "confidence": "low",
            "warnings": ["PIN_TABLE_NOT_FOUND: no '<number> <name>' or '<name> <number>' rows in the extracted text"],
            "raw_candidates": [],
        }

    # The same row can match more than one layout pattern; keep one copy.
    unique: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, str]] = set()
    for pair in candidates:
        key = (int(pair["number"]), str(pair["name"]).upper())
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        unique.append(pair)
    candidates = unique

    by_number: dict[int, dict[str, Any]] = {}
    name_numbers: dict[str, set[int]] = {}
    conflicts: set[int] = set()
    for pair in candidates:
        number = int(pair["number"])
        name = str(pair["name"])
        current = by_number.get(number)
        if current is None:
            by_number[number] = {"number": str(number), "name": name, "type": pair.get("type") or ""}
        elif str(current["name"]).upper() != name.upper():
            conflicts.add(number)
        name_numbers.setdefault(name.upper(), set()).add(number)

    warnings: list[str] = []
    if conflicts:
        warnings.append("PIN_NUMBER_CONFLICT: numbers " + ", ".join(str(n) for n in sorted(conflicts)) + " have more than one name")
    pins: list[dict[str, Any]] = []
    for number in sorted(by_number):
        if number in conflicts:
            continue
        row = by_number[number]
        if declared and number > declared:
            continue
        if not row.get("type"):
            row.pop("type", None)
        pins.append(row)
    ambiguous = {name for name, numbers in name_numbers.items() if len(numbers) > 1}
    if ambiguous:
        warnings.append("PIN_NAME_CONFLICT: repeated names " + ", ".join(sorted(ambiguous)[:8]))
    if not pins:
        return {
            "pins": [],
            "confidence": "low",
            "warnings": warnings + ["PIN_TABLE_UNRELIABLE: every candidate pin was ambiguous"],
            "raw_candidates": candidates[:40],
        }

    coverage = len(pins) / declared if declared else 0.0
    if declared:
        if len(pins) == declared and not conflicts:
            confidence = "high"
        elif coverage >= 0.5:
            confidence = "medium"
        else:
            confidence = "low"
    else:
        confidence = "high" if len(pins) >= 8 and not conflicts else ("medium" if len(pins) >= 4 else "low")
    if confidence == "low":
        return {
            "pins": [],
            "confidence": "low",
            "warnings": warnings + [
                f"PIN_TABLE_UNRELIABLE: parsed {len(pins)} of {declared or '?'} declared pins"
            ],
            "raw_candidates": candidates[:40],
        }
    return {"pins": pins, "confidence": confidence, "warnings": warnings, "raw_candidates": candidates[:40]}


# ---------------------------------------------------------------------------
# Datasheet parsing
# ---------------------------------------------------------------------------
def _pin_map_from_pins(pins: list[dict[str, Any]]) -> dict[str, str]:
    """Return an unambiguous ``pin name -> pin number`` map."""
    seen: dict[str, set[str]] = {}
    for pin in pins:
        name = str(pin.get("name") or "").strip()
        number = str(pin.get("number") or "").strip()
        if name and number:
            seen.setdefault(name.upper(), set()).add(number)
    mapping: dict[str, str] = {}
    for pin in pins:
        name = str(pin.get("name") or "").strip()
        number = str(pin.get("number") or "").strip()
        if not name or not number:
            continue
        if len(seen.get(name.upper(), set())) > 1:
            continue  # ambiguous name: never silently map it
        mapping[name] = number
    return mapping


def _raw_summary(text: str, limit: int = 2000) -> str:
    return _squash(text)[:limit]


def _empty_parsed(mpn_hint: str, source_pdf: str, warning: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "mpn": str(mpn_hint or "").strip(),
        "source_pdf": str(source_pdf or ""),
        "page_count": 0,
        "extracted_chars": 0,
        "package": {},
        "pins": [],
        "pin_map": {},
        "confidence": "low",
        "warnings": [warning],
        "raw_text": "",
        "raw_lines": 0,
        "parsed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def parse_pdf_text(
    text: str,
    mpn_hint: str = "",
    source_pdf: str = "",
    page_count: int = 0,
) -> dict[str, Any]:
    """Parse already-extracted datasheet text (public so tests need no PDF)."""
    package = detect_package(text, mpn_hint)
    declared = int(package.get("pin_count") or 0)
    table = parse_pin_table(text, declared)
    pins = table["pins"]
    warnings = list(table.get("warnings") or [])

    if not declared and pins:
        package["pin_count"] = max(int(p["number"]) for p in pins)
        package.setdefault("name", f"{package['pin_count']}-pin")
        declared = package["pin_count"]
    if pins and not package.get("family"):
        warnings.append("PACKAGE_UNDETECTED: pins were parsed but no QFP/DIP/SOP/BGA family was found")

    confidence = table["confidence"]
    if not package.get("family") and confidence != "low":
        # Without a package family there is no honest footprint to build.
        warnings.append("PACKAGE_UNDETECTED: symbol/footprint creation needs a recognised package")
    if not package.get("family"):
        confidence = "low"
    pin_map = _pin_map_from_pins(pins) if confidence != "low" else {}
    parsed: dict[str, Any] = {
        "schema": SCHEMA,
        "mpn": str(mpn_hint or "").strip(),
        "source_pdf": str(source_pdf or ""),
        "page_count": int(page_count or 0),
        "extracted_chars": len(str(text or "")),
        "package": package,
        "pins": pins if confidence != "low" else [],
        "pin_map": pin_map,
        "confidence": confidence,
        "warnings": warnings,
        "raw_text": _raw_summary(text),
        "raw_lines": len([line for line in str(text or "").splitlines() if line.strip()]),
        "parsed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if confidence == "low":
        parsed["raw_pin_candidates"] = (table.get("raw_candidates") or [])[:40]
    return parsed


def parse_datasheet_pdf(
    path: str | Path,
    mpn_hint: str = "",
    out_path: str | Path | None = None,
    max_pages: int | None = None,
) -> dict[str, Any]:
    """Extract a datasheet PDF and return the parsed custom-part JSON.

    The JSON always carries ``source_pdf`` and ``page_count``; it is persisted
    verbatim when ``out_path`` is given.
    """
    pdf_path = Path(path)
    if not pdf_path.exists():
        parsed = _empty_parsed(mpn_hint, str(pdf_path), "PDF_NOT_FOUND: " + str(pdf_path))
        _maybe_save(parsed, out_path)
        return parsed
    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001
        parsed = _empty_parsed(mpn_hint, str(pdf_path), f"PDF_PARSER_UNAVAILABLE: {type(exc).__name__}")
        _maybe_save(parsed, out_path)
        return parsed
    try:
        reader = PdfReader(str(pdf_path))
        pages = reader.pages[:max_pages] if max_pages else reader.pages
        texts: list[str] = []
        failed_pages = 0
        for page in pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001
                failed_pages += 1
        text = "\n".join(texts)
        page_count = len(reader.pages)
    except Exception as exc:  # noqa: BLE001
        parsed = _empty_parsed(mpn_hint, str(pdf_path), f"PDF_EXTRACT_FAILED: {type(exc).__name__}: {str(exc)[:160]}")
        _maybe_save(parsed, out_path)
        return parsed
    parsed = parse_pdf_text(text, mpn_hint=mpn_hint, source_pdf=str(pdf_path), page_count=page_count)
    if failed_pages:
        parsed["warnings"].append(f"PDF_PAGE_EXTRACT_FAILED: {failed_pages} page(s)")
    _maybe_save(parsed, out_path)
    return parsed


def _maybe_save(parsed: dict[str, Any], out_path: str | Path | None) -> None:
    if not out_path:
        return
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Symbol / footprint planning
# ---------------------------------------------------------------------------
def _assign_sides(pins: list[dict[str, Any]], family: str) -> dict[str, list[dict[str, Any]]]:
    """Split pins over the symbol edges (number order, counter-clockwise)."""
    ordered = sorted(pins, key=lambda p: int(str(p["number"])))
    count = len(ordered)
    groups: dict[str, list[dict[str, Any]]] = {"left": [], "right": [], "top": [], "bottom": []}
    if family == "SIP":
        groups["left"] = ordered
        return groups
    if family in {"DIP", "SOP"}:
        half = (count + 1) // 2
        groups["left"] = ordered[:half]
        groups["right"] = list(reversed(ordered[half:]))
        return groups
    if count <= 4:
        groups["left"] = ordered[:half]
        groups["right"] = list(reversed(ordered[half:])) if count > 2 else []
        return groups
    left_count = (count + 3) // 4
    bottom_count = (count - left_count + 2) // 3
    right_count = (count - left_count - bottom_count + 1) // 2
    top_count = count - left_count - bottom_count - right_count
    cursor = 0
    groups["left"] = ordered[cursor: cursor + left_count]
    cursor += left_count
    groups["bottom"] = ordered[cursor: cursor + bottom_count]
    cursor += bottom_count
    groups["right"] = ordered[cursor: cursor + right_count]
    cursor += right_count
    groups["top"] = ordered[cursor: cursor + top_count]
    return groups


def _symbol_pin_distance(package: dict[str, Any]) -> float | None:
    """Schematic pin spacing in EDA units (10 units = 0.1 inch)."""
    pitch = _to_float(package.get("pitch_mm"))
    if not pitch:
        return None
    units = round(pitch / 0.254, 1)
    if units < 4:  # too cramped to draw; prefer the wizard default
        return None
    return units


def symbol_wizard_params(parsed: dict[str, Any]) -> dict[str, Any]:
    package = parsed.get("package") or {}
    family = str(package.get("family") or "")
    sides = _assign_sides(parsed.get("pins") or [], family)
    params: dict[str, Any] = {}
    layout = SYMBOL_FAMILIES.get(family, "")
    if layout == "QFP":
        params = {
            "type": "QFP",
            "pinsOnLeft": len(sides["left"]),
            "pinsOnRight": len(sides["right"]),
            "pinsOnTop": len(sides["top"]),
            "pinsOnBottom": len(sides["bottom"]),
        }
    elif layout == "DIP":
        params = {
            "type": "DIP",
            "pinsOnLeft": len(sides["left"]),
            "pinsOnRight": len(sides["right"]),
            "pinNumberDirection": "counterClockwise",
        }
    elif layout == "SIP":
        params = {"type": "SIP", "pinsOnLeft": len(sides["left"])}
    distance = _symbol_pin_distance(package)
    if distance:
        params["pinDistance"] = distance
    return params


def footprint_wizard_params(parsed: dict[str, Any], footprint_name: str) -> dict[str, Any]:
    package = parsed.get("package") or {}
    family = str(package.get("family") or "")
    count = len(parsed.get("pins") or [])
    sides = _assign_sides(parsed.get("pins") or [], family)
    pitch = _to_float(package.get("pitch_mm")) or _to_float(package.get("pitch_mm_default"))
    body = package.get("body_mm") or []
    body_w = _to_float(body[0]) if len(body) > 0 else None
    body_h = _to_float(body[1]) if len(body) > 1 else None
    lead = _to_float(package.get("lead_span_mm")) or _to_float(package.get("lead_span_mm_default"))
    wiz_type = FOOTPRINT_FAMILY.get(family, "DIP")
    params: dict[str, Any] = {"footprintName": footprint_name, "type": wiz_type}
    if wiz_type in {"QFP", "QFN", "BGA"}:
        params["rowsPins"] = max(1, len(sides["left"]) or len(sides["right"]) or 1)
        params["columnsPins"] = max(1, len(sides["top"]) or len(sides["bottom"]) or 1)
        if pitch:
            params["pinPitch"] = pitch
        if lead:
            params["leadSpan"] = lead
            if wiz_type == "QFP":
                params["leadSpan2"] = lead
        if body_w:
            params["bodyLength"] = body_w
        if body_h:
            params["bodyWidth"] = body_h
        if wiz_type == "BGA":
            params["padShape"] = "ELLIPSE"
    elif wiz_type == "SOIC_SOP":
        params["pins"] = count
        if pitch:
            params["pinPitch"] = pitch
        if lead:
            params["leadSpan"] = lead
        if body_w:
            params["bodyLength"] = body_w
        if body_h:
            params["bodyWidth"] = body_h
    elif wiz_type == "Header-V":
        params["rowsPins"] = 1
        params["columnsPins"] = count
        if pitch:
            params["pinPitch"] = pitch
    else:
        params["pins"] = count
        if pitch:
            params["pinPitch"] = pitch
        if lead:
            params["leadSpan"] = lead
        if body_w:
            params["bodyLength"] = body_w
        if body_h:
            params["bodyWidth"] = body_h
    return params


# ---------------------------------------------------------------------------
# EDA source builders (fallback when the interactive wizard cannot run)
# ---------------------------------------------------------------------------
def _esym_line(kind: str, ticket: int, atom_id: str | None, payload: dict[str, Any], client: str = "boardblocks1") -> str:
    head: dict[str, Any] = {"type": kind, "ticket": ticket}
    if atom_id is not None:
        head["id"] = atom_id
    if client:
        head["client"] = client
    return json.dumps(head, ensure_ascii=False) + "||" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "|"


def build_symbol_source(
    symbol_uuid: str,
    symbol_name: str,
    pins: list[dict[str, Any]],
    description: str = "",
    family: str = "DIP",
    pin_distance: float = 10,
    pin_length: float = 20,
) -> str:
    """Build a 3.0 (esym) symbol document with real pin numbers/names.

    Documented fallback for environments where the interactive symbol wizard
    cannot open a library editor page: the source is written with
    ``lib_Symbol.updateDocumentSource``.  Coordinates are schematic units.
    """
    ordered = sorted(pins, key=lambda p: int(str(p["number"])))
    sides = _assign_sides(ordered, family)
    left, right = len(sides["left"]), len(sides["right"])
    top, bottom = len(sides["top"]), len(sides["bottom"])
    half_h = ((max(left, right) - 1) * pin_distance) / 2 if max(left, right) > 0 else 0
    half_w = ((max(top, bottom) - 1) * pin_distance) / 2 if max(top, bottom) > 0 else 0
    body_w = max(40.0, half_w * 2 + pin_distance * 2)
    body_h = max(30.0, half_h * 2 + pin_distance * 2)
    min_x, max_x = -body_w / 2, body_w / 2
    min_y, max_y = -body_h / 2, body_h / 2
    part_id = f"{symbol_name}.1"
    now = int(time.time() * 1000)
    lines: list[str] = [
        _esym_line("DOCHEAD", 0, None, {"docType": "SYMBOL", "client": "boardblocks1", "uuid": symbol_uuid, "updateTime": now, "version": str(now), "editVersion": "4.1.126", "user": {}}, client=""),
        _esym_line("META", 1, "META", {"title": symbol_name, "description": description, "tags": [], "docType": 2, "source": "", "images": [], "attributes": {}}),
        _esym_line("CANVAS", 2, "CANVAS", {"originX": 0, "originY": 0}),
        _esym_line("PART", 3, part_id, {"BBOX": [min_x, min_y, max_x, max_y], "title": part_id}),
    ]
    ticket = 4
    lines.append(_esym_line("ATTR", ticket, "e1", {
        "partId": part_id, "groupId": "", "locked": False, "zIndex": 1, "parentId": "",
        "key": "Symbol", "value": symbol_name, "keyVisible": False, "valueVisible": False,
        "x": None, "y": None, "rotation": 0, "color": None, "fillColor": None, "fontFamily": None,
        "fontSize": None, "strikeout": False, "underline": False, "italic": False,
        "fontWeight": False, "align": "LEFT_BOTTOM", "version": "2.0",
    }))
    ticket += 1
    lines.append(_esym_line("ATTR", ticket, "e2", {
        "partId": part_id, "groupId": "", "locked": False, "zIndex": 2, "parentId": "",
        "key": "Designator", "value": "U?", "keyVisible": False, "valueVisible": False,
        "x": None, "y": None, "rotation": 0, "color": None, "fillColor": None, "fontFamily": None,
        "fontSize": None, "strikeout": False, "underline": False, "italic": False,
        "fontWeight": False, "align": "LEFT_BOTTOM", "version": "2.0",
    }))
    ticket += 1
    lines.append(_esym_line("RECT", ticket, "e3", {
        "partId": part_id, "groupId": "", "locked": False, "zIndex": 3,
        "dotX1": min_x, "dotY1": min_y, "dotX2": max_x, "dotY2": max_y,
        "radiusX": 0, "radiusY": 0, "rotation": 0, "strokeColor": None, "strokeStyle": None,
        "fillColor": None, "strokeWidth": None, "fillStyle": None,
    }))
    ticket += 1
    sequence = 4

    def add_pin(pin: dict[str, Any], x: float, y: float, rotation: int) -> None:
        nonlocal ticket, sequence
        pin_id = f"p{sequence}"
        lines.append(_esym_line("PIN", ticket, pin_id, {
            "partId": part_id, "groupId": "", "locked": False, "zIndex": ticket, "display": True,
            "x": x, "y": y, "length": pin_length, "rotation": rotation, "color": None, "pinShape": "NONE",
        }))
        ticket += 1
        if rotation == 0:
            nx, ny, align, number_align = x + pin_length + 3.7, y + 5.9, "LEFT_BOTTOM", "RIGHT_BOTTOM"
        elif rotation == 180:
            nx, ny, align, number_align = x - pin_length - 3.7, y + 5.9, "RIGHT_BOTTOM", "RIGHT_BOTTOM"
        elif rotation == 90:
            nx, ny, align, number_align = x - 5.9, y + pin_length + 3.7, "LEFT_BOTTOM", "LEFT_BOTTOM"
        else:
            nx, ny, align, number_align = x - 5.9, y - pin_length - 3.7, "LEFT_BOTTOM", "LEFT_BOTTOM"
        name = str(pin.get("name") or pin.get("number") or "")
        number = str(pin.get("number") or "")
        lines.append(_esym_line("ATTR", ticket, f"e{sequence}b", {
            "partId": part_id, "groupId": "", "locked": False, "zIndex": ticket, "parentId": pin_id,
            "key": "Pin Name", "value": name, "keyVisible": False, "valueVisible": True,
            "x": nx, "y": ny, "rotation": 0, "color": None, "fillColor": None, "fontFamily": None,
            "fontSize": None, "strikeout": False, "underline": False, "italic": False,
            "fontWeight": False, "align": align, "version": "2.0",
        }))
        ticket += 1
        lines.append(_esym_line("ATTR", ticket, f"e{sequence}c", {
            "partId": part_id, "groupId": "", "locked": False, "zIndex": ticket, "parentId": pin_id,
            "key": "Pin Number", "value": number, "keyVisible": False, "valueVisible": True,
            "x": nx - 1.5 if rotation in (0, 180) else nx,
            "y": ny - 5 if rotation in (0, 180) else ny,
            "rotation": 0, "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
            "strikeout": False, "underline": False, "italic": False, "fontWeight": False,
            "align": number_align, "version": "2.0",
        }))
        ticket += 1
        lines.append(_esym_line("ATTR", ticket, f"e{sequence}d", {
            "partId": part_id, "groupId": "", "locked": False, "zIndex": ticket, "parentId": pin_id,
            "key": "Pin Type", "value": str(pin.get("type") or "Undefined"), "keyVisible": False,
            "valueVisible": False, "x": x, "y": y, "rotation": 0, "color": None, "fillColor": None,
            "fontFamily": None, "fontSize": None, "strikeout": None, "underline": None,
            "italic": None, "fontWeight": None, "align": "LEFT_BOTTOM", "version": "2.0",
        }))
        ticket += 1
        sequence += 1

    for index, pin in enumerate(sides["left"]):
        add_pin(pin, min_x - pin_length, round(half_h - index * pin_distance, 3), 0)
    for index, pin in enumerate(sides["bottom"]):
        add_pin(pin, round(-half_w + index * pin_distance, 3), min_y - pin_length, 90)
    for index, pin in enumerate(reversed(sides["right"])):
        add_pin(pin, max_x + pin_length, round(-half_h + index * pin_distance, 3), 180)
    for index, pin in enumerate(reversed(sides["top"])):
        add_pin(pin, round(half_w - index * pin_distance, 3), max_y + pin_length, 270)
    return "\n".join(lines) + "\n"


def build_footprint_source(
    footprint_uuid: str,
    footprint_name: str,
    pads: list[dict[str, Any]],
    description: str = "",
    smd: bool = False,
) -> str:
    """Build a 3.0 (efp) footprint document with numbered pads.

    ``pads`` are given in millimetres (as in the datasheet); the PCB format
    stores coordinates in mil, so values are converted before writing.
    """
    mil = 39.3701
    now = int(time.time() * 1000)
    lines: list[str] = [
        _esym_line("DOCHEAD", 0, None, {"docType": "FOOTPRINT", "client": "boardblocks1", "uuid": footprint_uuid, "updateTime": now, "version": str(now), "editVersion": "4.1.126", "user": {}}, client=""),
        _esym_line("META", 1, "META", {"title": footprint_name, "description": description, "tags": [], "docType": 4, "source": "", "images": [], "attributes": {}}),
        _esym_line("CANVAS", 2, "CANVAS", {
            "originX": 0, "originY": 0, "unit": "mm", "gridXSize": 10, "gridYSize": 10,
            "snapXSize": 0.5, "snapYSize": 0.5, "gridType": "NONE", "multiGridType": "NONE",
            "highlightValue": 0.5, "layerBrightness": "NORMAL",
        }),
    ]
    layers = (
        ("TOP", "Top Layer", 1), ("BOTTOM", "Bottom Layer", 2),
        ("TOP_SILK", "Top Silkscreen Layer", 3), ("BOT_SILK", "Bottom Silkscreen Layer", 4),
        ("TOP_SOLDER_MASK", "Top Solder Mask Layer", 5), ("BOT_SOLDER_MASK", "Bottom Solder Mask Layer", 6),
        ("TOP_PASTE_MASK", "Top Paste Mask Layer", 7), ("BOT_PASTE_MASK", "Bottom Paste Mask Layer", 8),
        ("MULTI", "Multi-Layer", 12),
    )
    ticket = 3
    for layer_type, layer_name, layer_id in layers:
        lines.append(_esym_line("LAYER", ticket, json.dumps(["LAYER", layer_id], separators=(",", ":")), {
            "layerType": layer_type, "layerName": layer_name, "use": True, "show": True,
            "locked": False, "activeColor": "#FF0000", "activateTransparency": 1,
            "inactiveColor": "#7F0000", "inactiveTransparency": 0.5,
        }))
        ticket += 1
    for index, pad in enumerate(pads):
        number = str(pad.get("number") or index + 1)
        payload: dict[str, Any] = {
            "groupId": 0, "netName": "", "layerId": 1 if smd else 12, "num": number,
            "centerX": round(float(pad.get("x") or 0) * mil, 4),
            "centerY": round(float(pad.get("y") or 0) * mil, 4), "padAngle": 0,
            "defaultPad": {
                "padType": "RECT" if smd else "OVAL",
                "width": round(float(pad.get("width") or (0.6 if smd else 1.6)) * mil, 4),
                "height": round(float(pad.get("height") or (1.5 if smd else 1.6)) * mil, 4),
            },
            "specialPad": [], "padOffsetX": 0, "padOffsetY": 0, "relativeAngle": 0, "plated": True,
            "padType": "NORMAL", "topSolderExpansion": None, "bottomSolderExpansion": None,
            "topPasteExpansion": None, "bottomPasteExpansion": None, "locked": False, "zIndex": ticket,
            "connectMode": None, "spokeSpace": None, "spokeWidth": None, "spokeAngle": None, "padLen": 0,
        }
        if smd:
            payload["hole"] = None
        else:
            hole = round(float(pad.get("hole") or 0.8) * mil, 4)
            payload["hole"] = {"holeType": "ROUND", "width": hole, "height": hole}
        lines.append(_esym_line("PAD", ticket, f"p{index + 1}", payload))
        ticket += 1
    lines.append(_esym_line("ATTR", ticket, "fpattr1", {
        "groupId": 0, "parentId": "", "layerId": 3, "x": None, "y": None, "key": "Footprint",
        "value": footprint_name, "keyVisible": False, "valueVisible": False,
        "fontFamily": "default", "fontSize": 67.5, "strokeWidth": 6, "bold": False, "italic": False,
        "origin": "LEFT_BOTTOM", "angle": 0, "reverse": False, "expansion": 0, "mirror": False,
        "locked": False, "zIndex": ticket,
    }))
    return "\n".join(lines) + "\n"


def footprint_pads_plan(parsed: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Return ``(pads, smd)`` for the footprint source fallback (all sizes mm)."""
    package = parsed.get("package") or {}
    family = str(package.get("family") or "").upper()
    pins = sorted(parsed.get("pins") or [], key=lambda p: int(str(p["number"])))
    pitch = _to_float(package.get("pitch_mm")) or _to_float(package.get("pitch_mm_default")) or 2.54
    lead = (_to_float(package.get("lead_span_mm")) or _to_float(package.get("lead_span_mm_default"))
            or pitch * (2 + len(pins) / 4))
    smd = family in {"QFP", "QFN", "BGA", "SOP"}
    pads: list[dict[str, Any]] = []
    if family in {"QFP", "QFN", "BGA"}:
        sides = _assign_sides(pins, family)
        half = max(lead / 2.0, pitch)
        for index, pin in enumerate(sides["left"]):
            y = (len(sides["left"]) - 1) * pitch / 2.0 - index * pitch
            pads.append({"number": pin["number"], "x": -half, "y": round(y, 3), "width": 0.5, "height": 1.5})
        for index, pin in enumerate(sides["bottom"]):
            x = -(len(sides["bottom"]) - 1) * pitch / 2.0 + index * pitch
            pads.append({"number": pin["number"], "x": round(x, 3), "y": -half, "width": 1.5, "height": 0.5})
        for index, pin in enumerate(sides["right"]):
            y = -(len(sides["right"]) - 1) * pitch / 2.0 + index * pitch
            pads.append({"number": pin["number"], "x": half, "y": round(y, 3), "width": 0.5, "height": 1.5})
        for index, pin in enumerate(sides["top"]):
            x = (len(sides["top"]) - 1) * pitch / 2.0 - index * pitch
            pads.append({"number": pin["number"], "x": round(x, 3), "y": half, "width": 1.5, "height": 0.5})
        return pads, smd
    if family == "SOP":
        rows = (len(pins) + 1) // 2
        for index, pin in enumerate(pins[:rows]):
            y = (rows - 1) * pitch / 2.0 - index * pitch
            pads.append({"number": pin["number"], "x": -(lead / 2.0), "y": round(y, 3), "width": 0.6, "height": 1.5})
        for index, pin in enumerate(reversed(pins[rows:])):
            y = -(rows - 1) * pitch / 2.0 + index * pitch
            pads.append({"number": pin["number"], "x": lead / 2.0, "y": round(y, 3), "width": 0.6, "height": 1.5})
        return pads, smd
    if family == "SIP":
        for index, pin in enumerate(pins):
            x = (len(pins) - 1) * pitch / 2.0 - index * pitch
            pads.append({"number": pin["number"], "x": round(x, 3), "y": 0.0})
        return pads, smd
    rows = (len(pins) + 1) // 2
    for index, pin in enumerate(pins[:rows]):
        y = (rows - 1) * pitch / 2.0 - index * pitch
        pads.append({"number": pin["number"], "x": -(lead / 2.0), "y": round(y, 3)})
    for index, pin in enumerate(reversed(pins[rows:])):
        y = -(rows - 1) * pitch / 2.0 + index * pitch
        pads.append({"number": pin["number"], "x": lead / 2.0, "y": round(y, 3)})
    return pads, smd


# ---------------------------------------------------------------------------
# EDA adapter
# ---------------------------------------------------------------------------
class EdaAdapter(Protocol):
    def open(self, project_path: str) -> dict[str, Any]: ...

    def invoke(self, session: str, code: str, timeout: int = INVOKE_TIMEOUT_MS) -> dict[str, Any]: ...

    def close(self, session: str) -> None: ...


def _run_cli(args: list[str], timeout: int | None = None) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            [str(EXE), *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT"}}
    except OSError as exc:
        return {"ok": False, "error": {"code": "EXE_FAILED", "message": str(exc)}}
    try:
        return json.loads((proc.stdout or "").strip())
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": {"code": "BAD_OUTPUT", "raw": (proc.stdout or "")[:800], "stderr": (proc.stderr or "")[:800]}}


class CliEdaAdapter:
    """Real ``lceda-pro`` CLI adapter (headless sessions)."""

    def open(self, project_path: str) -> dict[str, Any]:
        data = _run_cli(["open", "--path", project_path.replace("\\", "/"), "--headless", "true"], timeout=120)
        session = (data.get("value") or {}).get("sessionId")
        if not data.get("ok") or not session:
            return {"ok": False, "error": "EDA_OPEN_FAILED", "detail": data.get("error")}
        return {"ok": True, "session": session}

    def invoke(self, session: str, code: str, timeout: int = INVOKE_TIMEOUT_MS) -> dict[str, Any]:
        fd, path = tempfile.mkstemp(prefix="bb_custom_", suffix=".js", text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(code)
            return _run_cli(
                ["invoke", "--session", session, "--code-file", path, "--ext-uuid", "eda", "--timeout", str(timeout)],
                timeout=timeout / 1000 + 120,
            )
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def close(self, session: str) -> None:
        try:
            _run_cli(["session", "close", "--session", session, "--destroy"], timeout=30)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# EDA JavaScript (single invoke: create -> wizard/source fallback -> verify)
# ---------------------------------------------------------------------------
_JS_TEMPLATE = r"""
const P = __PARAMS__;
const PROJECT = __PROJECT__;
const out = {
  schema: 'boardblocks/custom-part-eda/v1',
  stages: [], warnings: [], errors: [],
  library_uuid: null, library_scope: '', library_source: '',
  symbol_uuid: null, footprint_uuid: null, device_uuid: null,
  symbol_pins: [], footprint_pads: [], symbol_pin_count: 0, footprint_pad_count: 0,
  pin_names_applied: false, pin_names_generic: true,
  wizard_symbol: false, wizard_footprint: false,
  verified: { symbol: false, footprint: false, device: false },
  device_record: null,
};
function errText(e) {
  try {
    if (e && e.message) return String(e.message);
    if (e && e.code) return String(e.code);
    return String(e);
  } catch (_) { return 'unknown error'; }
}
function stage(name, ok, extra) { const row = { stage: name, ok: !!ok }; if (extra) { for (const k of Object.keys(extra)) row[k] = extra[k]; } out.stages.push(row); return ok; }
function fail(name, extra) { stage(name, false, extra); out.errors.push(name + (extra && extra.error ? ': ' + extra.error : '')); }
// Rewrite the DOCHEAD uuid of a 3.0 (esym/efp) source so a source built with a
// placeholder can be written to the created library item.
function patchDocheadUuid(source, uuid) {
  if (!uuid) return source;
  return String(source || '').split('\n').map((line) => {
    const ix = line.indexOf('||');
    if (ix < 0) return line;
    try {
      const head = JSON.parse(line.slice(0, ix));
      if (!head || head.type !== 'DOCHEAD') return line;
      const body = JSON.parse(line.slice(ix + 2).replace(/\|\s*$/, ''));
      body.uuid = uuid;
      return JSON.stringify(head) + '||' + JSON.stringify(body) + '|';
    } catch (_) { return line; }
  }).join('\n');
}
// Rename "Pin Name" ATTR values of a 3.0 esym source by pin number.
function patchSymbolPinNames(source, pins) {
  const byNumber = new Map();
  for (const p of (pins || [])) byNumber.set(String(p.number), String(p.name));
  const lines = String(source || '').split('\n');
  const parsed = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const ix = line.indexOf('||');
    if (ix < 0) { parsed.push(null); continue; }
    try {
      const head = JSON.parse(line.slice(0, ix));
      const body = JSON.parse(line.slice(ix + 2).replace(/\|\s*$/, ''));
      parsed.push({ head: head, body: body });
    } catch (_) { parsed.push(null); }
  }
  const numberByPinId = new Map();
  for (const rec of parsed) {
    if (rec && rec.head && rec.head.type === 'PIN') numberByPinId.set(String(rec.head.id), null);
  }
  for (const rec of parsed) {
    if (rec && rec.head && rec.head.type === 'ATTR' && rec.body && rec.body.key === 'Pin Number' && numberByPinId.has(String(rec.body.parentId))) {
      numberByPinId.set(String(rec.body.parentId), String(rec.body.value));
    }
  }
  let changed = 0;
  for (let i = 0; i < lines.length; i++) {
    const rec = parsed[i];
    if (!rec || !rec.head || rec.head.type !== 'ATTR' || !rec.body || rec.body.key !== 'Pin Name') continue;
    const num = numberByPinId.get(String(rec.body.parentId));
    if (num == null) continue;
    const wanted = byNumber.get(String(num));
    if (wanted == null || String(rec.body.value) === String(wanted)) continue;
    rec.body.value = String(wanted);
    lines[i] = JSON.stringify(rec.head) + '||' + JSON.stringify(rec.body) + '|';
    changed++;
  }
  return { source: lines.join('\n'), changed: changed };
}
try {
  await eda.dmt_Project.waitForReady(PROJECT, 120000);
  for (let i = 0; i < 60; i++) {
    const info = await eda.dmt_Project.getCurrentProjectInfo();
    if (info && info.data && info.data.length) break;
    await new Promise((r) => eda.sys_Timer.setTimeoutTimer('bbr' + i + '-' + Date.now(), 500, r));
  }
  const personal = await eda.lib_LibrariesList.getPersonalLibraryUuid();
  const projectLib = await eda.lib_LibrariesList.getProjectLibraryUuid();
  const lib = P.library_uuid || personal || projectLib;
  out.library_uuid = lib || null;
  out.library_scope = personal ? 'personal' : (projectLib ? 'project' : '');
  out.library_source = personal ? 'getPersonalLibraryUuid' : (projectLib ? 'getProjectLibraryUuid' : '');
  if (!lib) {
    fail('library', { error: 'EDA_NO_EDITABLE_LIBRARY: personal library unavailable and no project library' });
    out.error = 'EDA_NO_EDITABLE_LIBRARY';
    return out;
  }
  if (!personal) out.warnings.push('PERSONAL_LIBRARY_UNAVAILABLE: getPersonalLibraryUuid() returned undefined (half-offline / private workspace); falling back to the project library');
  stage('library', true, { library_uuid: lib, scope: out.library_scope });

  // ---- symbol -----------------------------------------------------------
  try { out.symbol_uuid = await eda.lib_Symbol.create(lib, P.symbol_name, [], 2, P.description); }
  catch (e) { fail('symbol.create', { error: errText(e) }); }
  if (out.symbol_uuid) stage('symbol.create', true, { symbol_uuid: out.symbol_uuid });
  if (out.symbol_uuid) {
    let symbolTab = null;
    try { symbolTab = await eda.lib_Symbol.openInEditor(out.symbol_uuid, lib); }
    catch (e) { out.warnings.push('SYMBOL_OPEN_IN_EDITOR_FAILED: ' + errText(e)); }
    if (!symbolTab) {
      try { symbolTab = await eda.dmt_EditorControl.openLibraryDocument(lib, '2', out.symbol_uuid); }
      catch (e) { out.warnings.push('SYMBOL_OPEN_LIBRARY_DOCUMENT_FAILED: ' + errText(e)); }
    }
    let ready = false;
    if (symbolTab) { try { ready = await eda.dmt_EditorControl.waitForDocumentReady(symbolTab, 30000); } catch (e) { ready = false; } }
    if (symbolTab && ready) {
      try { out.wizard_symbol = (await eda.lib_Symbol.generateSymbolByWizard(P.symbol_wizard)) === true; }
      catch (e) { out.warnings.push('SYMBOL_WIZARD_FAILED: ' + errText(e)); }
    }
    stage('symbol.wizard', out.wizard_symbol);
    if (!out.wizard_symbol && P.symbol_source) {
      out.warnings.push('SYMBOL_WIZARD_UNAVAILABLE: writing the datasheet symbol with updateDocumentSource fallback');
      try {
        const source = patchDocheadUuid(P.symbol_source, out.symbol_uuid);
        const updated = await eda.lib_Symbol.updateDocumentSource(out.symbol_uuid, lib, source);
        stage('symbol.updateDocumentSource', updated === true, { error: updated === true ? '' : 'returned false' });
      } catch (e) { stage('symbol.updateDocumentSource', false, { error: errText(e) }); }
    }
    let geo = null;
    for (let i = 0; i < 20; i++) {
      try { geo = await eda.lib_Symbol.getGeometry(out.symbol_uuid, lib); } catch (e) { geo = null; }
      if (geo && geo.pins && geo.pins.length) break;
      await new Promise((r) => eda.sys_Timer.setTimeoutTimer('bbg' + i + '-' + Date.now(), 300, r));
    }
    if (geo && geo.pins && geo.pins.length) {
      out.symbol_pins = geo.pins.map((p) => ({ number: String(p.pinNumber || ''), name: String(p.pinName || '') }));
      out.symbol_pin_count = out.symbol_pins.length;
      try {
        const source = await eda.lib_Symbol.getDocumentSource(out.symbol_uuid, lib);
        if (source) {
          const patched = patchSymbolPinNames(source, P.pins);
          if (patched.changed > 0) {
            const updated = await eda.lib_Symbol.updateDocumentSource(out.symbol_uuid, lib, patched.source);
            stage('symbol.pinNames', updated === true, { changed: patched.changed });
            if (updated === true) {
              geo = await eda.lib_Symbol.getGeometry(out.symbol_uuid, lib);
              out.symbol_pins = (geo && geo.pins ? geo.pins : []).map((p) => ({ number: String(p.pinNumber || ''), name: String(p.pinName || '') }));
            }
          } else {
            stage('symbol.pinNames', true, { changed: 0 });
          }
        }
      } catch (e) { out.warnings.push('SYMBOL_PIN_NAME_UPDATE_FAILED: ' + errText(e)); }
      const wanted = new Map();
      for (const p of (P.pins || [])) wanted.set(String(p.number), String(p.name));
      const numbers = new Set(out.symbol_pins.map((p) => String(p.number)));
      let covered = 0;
      for (const p of (P.pins || [])) { if (numbers.has(String(p.number))) covered++; }
      let named = 0;
      for (const p of out.symbol_pins) {
        const want = wanted.get(String(p.number));
        if (want != null && String(p.name) === String(want)) named++;
      }
      out.verified.symbol = covered >= P.pins.length;
      out.pin_names_applied = named >= P.pins.length;
      out.pin_names_generic = !out.pin_names_applied;
      if (out.pin_names_generic) out.warnings.push('PIN_NAMES_GENERIC: the symbol only exposes generated pin numbers; pin_map still maps design pin names to those numbers');
    } else {
      out.warnings.push('SYMBOL_HAS_NO_PINS: the symbol could not be populated with pins');
    }
    stage('symbol.verify', out.verified.symbol, { pin_count: out.symbol_pin_count, names_generic: out.pin_names_generic });
    if (symbolTab) { try { await eda.dmt_EditorControl.closeDocument(symbolTab); } catch (e) {} }
  }

  // ---- footprint --------------------------------------------------------
  try { out.footprint_uuid = await eda.lib_Footprint.create(lib, P.footprint_name, [], P.description); }
  catch (e) { fail('footprint.create', { error: errText(e) }); }
  if (out.footprint_uuid) stage('footprint.create', true, { footprint_uuid: out.footprint_uuid });
  if (out.footprint_uuid) {
    let fpTab = null;
    try { fpTab = await eda.lib_Footprint.openInEditor(out.footprint_uuid, lib); }
    catch (e) { out.warnings.push('FOOTPRINT_OPEN_IN_EDITOR_FAILED: ' + errText(e)); }
    if (!fpTab) {
      try { fpTab = await eda.dmt_EditorControl.openLibraryDocument(lib, '4', out.footprint_uuid); }
      catch (e) { out.warnings.push('FOOTPRINT_OPEN_LIBRARY_DOCUMENT_FAILED: ' + errText(e)); }
    }
    let ready = false;
    if (fpTab) { try { ready = await eda.dmt_EditorControl.waitForDocumentReady(fpTab, 30000); } catch (e) { ready = false; } }
    if (fpTab && ready) {
      try { out.wizard_footprint = (await eda.lib_Footprint.generateFootprintByWizard(P.footprint_wizard)) === true; }
      catch (e) { out.warnings.push('FOOTPRINT_WIZARD_FAILED: ' + errText(e)); }
    }
    stage('footprint.wizard', out.wizard_footprint);
    if (!out.wizard_footprint && P.footprint_source) {
      out.warnings.push('FOOTPRINT_WIZARD_UNAVAILABLE: writing the datasheet footprint with updateDocumentSource fallback');
      try {
        const source = patchDocheadUuid(P.footprint_source, out.footprint_uuid);
        const updated = await eda.lib_Footprint.updateDocumentSource(out.footprint_uuid, lib, source);
        stage('footprint.updateDocumentSource', updated === true, { error: updated === true ? '' : 'returned false' });
      } catch (e) { stage('footprint.updateDocumentSource', false, { error: errText(e) }); }
    }
    let fpGeo = null;
    for (let i = 0; i < 20; i++) {
      try { fpGeo = await eda.lib_Footprint.getGeometry(out.footprint_uuid, lib); } catch (e) { fpGeo = null; }
      if (fpGeo && fpGeo.pads && fpGeo.pads.length) break;
      await new Promise((r) => eda.sys_Timer.setTimeoutTimer('bbf' + i + '-' + Date.now(), 300, r));
    }
    if (fpGeo && fpGeo.pads && fpGeo.pads.length) {
      out.footprint_pads = fpGeo.pads.map((p) => ({ number: String(p.padNumber || ''), x: Number(p.x), y: Number(p.y) }));
      out.footprint_pad_count = out.footprint_pads.length;
      out.verified.footprint = out.footprint_pad_count >= P.pins.length;
    } else {
      out.warnings.push('FOOTPRINT_HAS_NO_PADS: the footprint could not be populated with pads');
    }
    stage('footprint.verify', out.verified.footprint, { pad_count: out.footprint_pad_count });
    if (fpTab) { try { await eda.dmt_EditorControl.closeDocument(fpTab); } catch (e) {} }
  }

  // ---- device -----------------------------------------------------------
  if (out.symbol_uuid && out.footprint_uuid) {
    try {
      out.device_uuid = await eda.lib_Device.create(
        lib, P.device_name, [],
        { symbolUuid: out.symbol_uuid, footprintUuid: out.footprint_uuid },
        P.device_description,
        { designator: P.designator, addIntoBom: true, addIntoPcb: true, otherProperty: P.device_properties }
      );
    } catch (e) { fail('device.create', { error: errText(e) }); }
    if (out.device_uuid) {
      stage('device.create', true, { device_uuid: out.device_uuid });
      try {
        const rows = await eda.lib_Device.search(P.device_name, lib, undefined, undefined, 5, 1);
        const row = (rows || [])[0];
        if (row) {
          out.device_record = {
            device_uuid: String(row.uuid || out.device_uuid),
            device_name: String(row.name || P.device_name),
            library_uuid: String(row.libraryUuid || lib),
            symbol_uuid: String((row.symbol && row.symbol.uuid) || out.symbol_uuid),
            symbol_name: String((row.symbol && row.symbol.name) || P.symbol_name),
            symbol_library_uuid: String((row.symbol && row.symbol.libraryUuid) || lib),
            footprint_uuid: String((row.footprint && row.footprint.uuid) || out.footprint_uuid),
            footprint_name: String((row.footprint && row.footprint.name) || P.footprint_name),
            footprint_library_uuid: String((row.footprint && row.footprint.libraryUuid) || lib),
            description: P.device_description,
          };
        }
      } catch (e) { out.warnings.push('DEVICE_SEARCH_FAILED: ' + errText(e)); }
      if (!out.device_record) {
        out.device_record = {
          device_uuid: out.device_uuid, device_name: P.device_name, library_uuid: lib,
          symbol_uuid: out.symbol_uuid, symbol_name: P.symbol_name, symbol_library_uuid: lib,
          footprint_uuid: out.footprint_uuid, footprint_name: P.footprint_name, footprint_library_uuid: lib,
          description: P.device_description,
        };
      }
      out.verified.device = true;
      stage('device.verify', true);
    }
  } else {
    fail('device.create', { error: 'symbol/footprint missing' });
  }
  out.ok = !!(out.symbol_uuid && out.footprint_uuid && out.device_uuid && out.verified.symbol && out.verified.footprint);
  if (!out.ok && !out.error) out.error = 'CUSTOM_PART_INCOMPLETE';
} catch (e) {
  out.error = 'EDA_INVOKE_FAILED';
  out.detail = errText(e);
  out.errors.push('EDA_INVOKE_FAILED: ' + errText(e));
}
return out;
"""


# ---------------------------------------------------------------------------
# Project / persistence helpers
# ---------------------------------------------------------------------------
def _project_path_for(project_id: str) -> Path:
    """Return a scratch EDA project for the library session.

    A throwaway copy of the fixture is used instead of the project's build
    output so this call can never race a running schematic build on the same
    ``.eprj3``.  The writable library is global (personal library in online
    mode); the opened project only provides the editor/library session.
    """
    scratch = CUSTOM_ROOT / project_id / "eda_scratch"
    if not scratch.exists():
        scratch.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(FIXTURE, scratch)
    candidates = sorted(scratch.glob("*.eprj3"))
    return candidates[0] if candidates else scratch / "blink.eprj3"


def _device_properties(parsed: dict[str, Any]) -> dict[str, Any]:
    package = parsed.get("package") or {}
    return {
        "MPN": str(parsed.get("mpn") or ""),
        "Package": str(package.get("name") or ""),
        "Datasheet": str(parsed.get("source_pdf") or ""),
        "PinMap": json.dumps(parsed.get("pin_map") or {}, ensure_ascii=False, separators=(",", ":")),
        "Source": "BoardBlocks datasheet upload",
    }


def _device_description(parsed: dict[str, Any]) -> str:
    package = parsed.get("package") or {}
    pins = parsed.get("pins") or []
    head = (
        f"BoardBlocks custom part from datasheet upload. MPN {parsed.get('mpn') or '?'}; "
        f"package {package.get('name') or '?'}."
    )
    pin_text = "; ".join(f"{p['number']}={p['name']}" for p in pins[:120])
    return (head + " Pins: " + pin_text)[:990]


def _persist(parsed: dict[str, Any], result: dict[str, Any], project_id: str) -> None:
    try:
        folder = CUSTOM_ROOT / project_id
        folder.mkdir(parents=True, exist_ok=True)
        slug = _slug(str(parsed.get("mpn") or "custom"))
        (folder / f"{slug}.parsed.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / f"{slug}.create.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Public creation entry point
# ---------------------------------------------------------------------------
def create_custom_part(
    parsed: dict[str, Any],
    project_id: str,
    *,
    adapter: EdaAdapter | None = None,
    project_path: str | Path | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Create a symbol + footprint + device in the JLCEDA Pro library.

    ``parsed`` is the object returned by :func:`parse_datasheet_pdf`.  The
    result never claims success when the library could not be written: it
    reports the created UUIDs (when any), the stage that failed and why.
    ``adapter`` / ``project_path`` exist so tests can run without the EDA.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return {
            "ok": False, "schema": CREATE_SCHEMA, "error": "invalid project id",
            "warnings": [], "errors": ["invalid project id"], "stages": [],
        }
    if not isinstance(parsed, dict):
        return {
            "ok": False, "schema": CREATE_SCHEMA, "error": "invalid parsed datasheet",
            "warnings": [], "errors": ["parsed is not an object"], "stages": [],
        }

    pins = parsed.get("pins") or []
    package = parsed.get("package") or {}
    confidence = str(parsed.get("confidence") or "low")
    warnings: list[str] = list(parsed.get("warnings") or [])
    base: dict[str, Any] = {
        "schema": CREATE_SCHEMA,
        "project_id": project_id,
        "mpn": str(parsed.get("mpn") or ""),
        "source_pdf": str(parsed.get("source_pdf") or ""),
        "page_count": int(parsed.get("page_count") or 0),
        "parsed_path": str(CUSTOM_ROOT / project_id / f"{_slug(str(parsed.get('mpn') or 'custom'))}.parsed.json"),
        "package": package,
        "pin_map": parsed.get("pin_map") or {},
        "pins": pins,
        "confidence": confidence,
        "warnings": warnings,
        "errors": [],
        "stages": [],
        "pin_names_generic": True,
        "custom_device": None,
        "partial_device": None,
        "symbol_uuid": None,
        "footprint_uuid": None,
        "device_uuid": None,
        "device_name": "",
        "library_uuid": None,
        "library_scope": "",
    }
    # Never create from a low-confidence / guessed pin list.
    if confidence == "low" or len(pins) < 2:
        errors = ["INSUFFICIENT_PARSED_PINS"]
        return {
            **base,
            "ok": False,
            "error": "INSUFFICIENT_PARSED_PINS",
            "detail": "The datasheet did not yield a reliable package + pin table; nothing was created.",
            "errors": errors,
        }
    family = str(package.get("family") or "")
    if family not in SYMBOL_FAMILIES:
        return {
            **base,
            "ok": False,
            "error": "UNSUPPORTED_PACKAGE_FAMILY",
            "detail": f"Package family '{family or 'unknown'}' has no symbol wizard mapping.",
            "errors": ["UNSUPPORTED_PACKAGE_FAMILY"],
        }

    mpn = _safe_library_name(str(parsed.get("mpn") or "CUSTOM_PART"), "CUSTOM_PART")
    device_name = mpn
    symbol_name = mpn
    footprint_name = _safe_library_name(str(package.get("name") or family or "CUSTOM"))
    if package.get("pitch_mm"):
        footprint_name += f"_P{package['pitch_mm']}"
    if not package.get("body_mm") and not package.get("lead_span_mm"):
        warnings.append("FOOTPRINT_DIMENSIONS_DEFAULTED: no body/lead-span dimensions in the datasheet; wizard defaults are used")
    if family == "BGA":
        warnings.append("BGA_SYMBOL_APPROXIMATED: the QFP symbol layout is used for a BGA package")

    symbol_wizard = symbol_wizard_params(parsed)
    footprint_wizard = footprint_wizard_params(parsed, footprint_name)
    if not symbol_wizard:
        warnings.append("SYMBOL_WIZARD_PARAMS_MISSING: no symbol wizard could be selected")
    if "pinDistance" not in symbol_wizard:
        warnings.append("SYMBOL_PIN_PITCH_DEFAULTED: the datasheet pitch is missing or too small in schematic units; wizard default used")

    symbol_source = build_symbol_source(
        "", symbol_name, pins,
        description=f"BoardBlocks custom symbol for {mpn}",
        family=family,
        pin_distance=float(symbol_wizard.get("pinDistance") or 10),
    )
    pads, smd = footprint_pads_plan(parsed)
    footprint_source = build_footprint_source(
        "", footprint_name, pads,
        description=f"BoardBlocks custom footprint for {mpn}",
        smd=smd,
    )
    params = {
        "project_id": project_id,
        "library_uuid": "",
        "symbol_name": symbol_name,
        "footprint_name": footprint_name,
        "device_name": device_name,
        "description": f"BoardBlocks custom part {mpn} from {Path(str(parsed.get('source_pdf') or '')).name or 'uploaded datasheet'}",
        "device_description": _device_description(parsed),
        "device_properties": _device_properties(parsed),
        "designator": "U",
        "pins": [{"number": str(p.get("number")), "name": str(p.get("name")), "type": str(p.get("type") or "")} for p in pins],
        "pin_map": parsed.get("pin_map") or {},
        "symbol_wizard": symbol_wizard,
        "footprint_wizard": footprint_wizard,
        "symbol_source": symbol_source,
        "footprint_source": footprint_source,
    }

    project = Path(project_path) if project_path else _project_path_for(project_id)
    js = _JS_TEMPLATE.replace("__PARAMS__", json.dumps(params, ensure_ascii=False))
    js = js.replace("__PROJECT__", json.dumps(str(project).replace("\\", "/")))

    engine = adapter or CliEdaAdapter()
    stages: list[dict[str, Any]] = []
    try:
        opened = engine.open(str(project))
    except Exception as exc:  # noqa: BLE001
        opened = {"ok": False, "error": "EDA_OPEN_FAILED", "detail": f"{type(exc).__name__}: {exc}"}
    stages.append({"stage": "eda.open", "ok": bool(opened.get("ok")), "detail": opened.get("detail")})
    if not opened.get("ok"):
        result = {
            **base,
            "stages": stages,
            "ok": False,
            "error": "EDA_UNAVAILABLE",
            "detail": opened.get("detail") or "lceda-pro could not open a project session",
            "errors": ["EDA_UNAVAILABLE"],
        }
        if save:
            _persist(parsed, result, project_id)
        return result

    session = str(opened.get("session"))
    value: dict[str, Any] = {}
    try:
        invoked = engine.invoke(session, js)
        if not invoked.get("ok"):
            stages.append({"stage": "eda.invoke", "ok": False, "error": json.dumps(invoked.get("error"), ensure_ascii=False)[:500]})
            result = {
                **base,
                "stages": stages,
                "ok": False,
                "error": "EDA_INVOKE_FAILED",
                "detail": invoked.get("error"),
                "errors": ["EDA_INVOKE_FAILED"],
            }
            if save:
                _persist(parsed, result, project_id)
            return result
        value = invoked.get("value") or {}
        stages.extend(value.get("stages") or [])
    finally:
        try:
            engine.close(session)
        except Exception:  # noqa: BLE001
            pass

    warnings.extend(value.get("warnings") or [])
    errors = list(value.get("errors") or [])
    ok = bool(value.get("ok"))
    if not ok and not errors:
        errors.append(str(value.get("error") or "CUSTOM_PART_INCOMPLETE"))
    result = {
        **base,
        "ok": ok,
        "error": None if ok else str(value.get("error") or (errors[0] if errors else "CUSTOM_PART_INCOMPLETE")),
        "detail": value.get("detail"),
        "symbol_uuid": value.get("symbol_uuid"),
        "footprint_uuid": value.get("footprint_uuid"),
        "device_uuid": value.get("device_uuid"),
        "device_name": device_name,
        "symbol_name": symbol_name,
        "footprint_name": footprint_name,
        "library_uuid": value.get("library_uuid"),
        "library_scope": value.get("library_scope") or "",
        "library_source": value.get("library_source") or "",
        "pin_map": parsed.get("pin_map") or {},
        "pin_names_generic": bool(value.get("pin_names_generic", True)),
        "pin_names_applied": bool(value.get("pin_names_applied")),
        "symbol_pin_count": int(value.get("symbol_pin_count") or 0),
        "footprint_pad_count": int(value.get("footprint_pad_count") or 0),
        "symbol_pins": value.get("symbol_pins") or [],
        "footprint_pads": value.get("footprint_pads") or [],
        "verified": value.get("verified") or {"symbol": False, "footprint": False, "device": False},
        # Only a functional (symbol pins + footprint pads verified) part may be
        # handed to eda_schematic.build(); a partial shell is exposed for
        # diagnostics but never as buildable custom_device.
        "custom_device": value.get("device_record") if ok else None,
        "partial_device": None if ok else value.get("device_record"),
        "stages": stages,
        "warnings": warnings,
        "errors": errors,
    }
    if save:
        _persist(parsed, result, project_id)
    return result
