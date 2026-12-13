from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from app import custom_part, eda_schematic

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def make_simple_pdf(lines: list[str]) -> bytes:
    """Build a tiny single-page PDF with real text (no network, no external lib).

    pypdf can extract the text, so the PDF path of ``parse_datasheet_pdf`` is
    exercised for real instead of being mocked away.
    """
    content = "BT /F1 9 Tf 14 TL 40 780 Td\n" + "".join(
        f"({line.replace('(', '[').replace(')', ']')}) Tj T*\n" for line in lines
    ) + "ET"
    stream = content.encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{index} 0 obj\n".encode())
        out.write(obj + b"\n")
        out.write(b"endobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def lqfp44_text() -> str:
    names = [f"P{port}.{bit}" for port in (1, 0, 2, 3) for bit in range(8)]
    names += ["XTAL1", "XTAL2", "RST", "ALE", "PSEN", "EA", "VCC", "GND"]
    names += ["P4.0", "P4.1", "P4.2", "P4.3"]
    assert len(names) == 44 and len(set(names)) == 44
    rows = [
        "STC89C52RC-40I-LQFP44 Datasheet",
        "Features",
        "- 8-bit microcontroller, 44 pins",
        "Package: LQFP-44, body 10 x 10 mm, pitch 0.8 mm",
        "Pin table",
    ]
    for index, name in enumerate(names):
        number = index + 1
        if index == 0:
            rows.append(f"Pin {number} {name} I/O")
        elif index % 4 == 1:
            rows.append(f"{number} {name} I/O")
        elif index % 4 == 2:
            rows.append(f"{name} {number}")
        elif index % 4 == 3:
            rows.append(f"Pin {number} {name}")
        else:
            rows.append(f"{number} {name} I/O")
    return "\n".join(rows)


def dip40_text() -> str:
    names = [f"P{port}.{bit}" for port in range(4) for bit in range(8)]
    names += ["XTAL1", "XTAL2", "RST", "ALE", "PSEN", "EA", "VCC", "GND"]
    rows = ["AT89C51 Datasheet", "Package: PDIP-40, pitch 2.54 mm", "Pin table"]
    for index, name in enumerate(names, 1):
        if index % 3 == 0:
            rows.append(f"{name} {index}")
        elif index % 3 == 1:
            rows.append(f"{index} {name} I/O")
        else:
            rows.append(f"Pin {index} {name}")
    return "\n".join(rows)


def sample_parsed(**overrides) -> dict:
    parsed = custom_part.parse_pdf_text(
        lqfp44_text(), "STC89C52RC-40I-LQFP44", source_pdf="C:/tmp/STC89C52RC.pdf", page_count=42
    )
    parsed.update(overrides)
    return parsed


SPEC = {
    "mcu": {"part": "AT89C51", "package": "PDIP-40", "pin_count": 40},
    "design": {
        "components": [
            {"ref": "U1", "mpn": "AT89C51-24PU", "category": "MCU", "package": "PDIP-40", "qty": 1},
            {"ref": "C2", "mpn": "100nF/50V X7R", "category": "电容", "package": "0603", "qty": 4},
        ],
        "nets": [
            {"name": "5V", "pins": ["U1.40", "C2.1"]},
            {"name": "GND", "pins": ["U1.20", "C2.2"]},
            {"name": "BUZZ", "pins": ["U1.P3.0", "C2.1"]},
        ],
    },
}


# ---------------------------------------------------------------------------
# Parsing: package + pin table
# ---------------------------------------------------------------------------
def test_parse_lqfp44_package_and_pin_table() -> None:
    parsed = custom_part.parse_pdf_text(lqfp44_text(), "STC89C52RC-40I-LQFP44")
    assert parsed["schema"] == custom_part.SCHEMA
    assert parsed["confidence"] == "high"
    assert parsed["page_count"] == 0  # parse_pdf_text has no PDF page count
    package = parsed["package"]
    assert package["family"] == "QFP"
    assert package["name"] == "LQFP-44"
    assert package["pin_count"] == 44
    assert package["pitch_mm"] == 0.8
    assert package["body_mm"] == [10.0, 10.0]
    assert len(parsed["pins"]) == 44
    by_number = {pin["number"]: pin["name"] for pin in parsed["pins"]}
    assert by_number["1"] == "P1.0"
    assert by_number["3"] == "P1.2"  # name-first layout row
    assert by_number["5"] == "P1.4"
    assert by_number["33"] == "XTAL1"  # "Pin N name" row
    assert by_number["38"] == "EA"
    # pin_map is name -> number (both directions are unambiguous here)
    assert parsed["pin_map"]["P1.0"] == "1"
    assert parsed["pin_map"]["P3.0"] == "25"
    assert parsed["pin_map"]["XTAL1"] == "33"
    assert parsed["pin_map"]["EA"] == "38"
    # the type column is optional and parsed when present
    assert next(p for p in parsed["pins"] if p["number"] == "1").get("type") == "I/O"


def test_parse_dip40_number_first_name_first_and_pin_word() -> None:
    parsed = custom_part.parse_pdf_text(dip40_text(), "AT89C51")
    assert parsed["confidence"] == "high"
    assert parsed["package"]["family"] == "DIP"
    assert parsed["package"]["name"] == "DIP-40"
    assert len(parsed["pins"]) == 40
    names = {pin["name"] for pin in parsed["pins"]}
    assert {"P0.0", "P3.7", "XTAL1", "VCC", "GND"} <= names
    assert parsed["pin_map"]["P0.0"] == "1"
    assert parsed["pin_map"]["GND"] == "40"


def test_parse_low_confidence_never_guesses_pins() -> None:
    text = (
        "Application note for a display module.\n"
        "The board uses a 1602 character LCD and a buzzer.\n"
        "No package drawing or pin table is included in this excerpt.\n"
    )
    parsed = custom_part.parse_pdf_text(text, "LCD1602")
    assert parsed["confidence"] == "low"
    assert parsed["pins"] == []
    assert parsed["pin_map"] == {}
    assert parsed["raw_text"]
    assert any("PIN_TABLE_NOT_FOUND" in warning or "PACKAGE_UNDETECTED" in warning for warning in parsed["warnings"])


def test_parse_conflicting_pin_numbers_are_dropped_not_fabricated() -> None:
    text = "\n".join([
        "DIP-8 datasheet",
        "Package: PDIP-8, pitch 2.54 mm",
        "1 VDD",
        "1 VSS",
        "2 P1.0",
        "3 P1.1",
        "4 P1.2",
        "5 P1.3",
        "6 P1.4",
        "7 P1.5",
        "8 GND",
    ])
    parsed = custom_part.parse_pdf_text(text, "TESTDIP8")
    numbers = {pin["number"] for pin in parsed["pins"]}
    assert "1" not in numbers  # contradicting rows are dropped, never chosen
    assert "2" in numbers
    assert any("PIN_NUMBER_CONFLICT" in warning for warning in parsed["warnings"])
    assert parsed["pin_map"].get("VDD") is None
    assert parsed["pin_map"].get("VSS") is None


def test_parse_datasheet_pdf_extracts_generated_pdf_and_persists(tmp_path) -> None:
    pdf_path = tmp_path / "STC89C52RC.pdf"
    pdf_path.write_bytes(make_simple_pdf(lqfp44_text().splitlines()))
    out_path = tmp_path / "parsed.json"
    parsed = custom_part.parse_datasheet_pdf(pdf_path, "STC89C52RC-40I-LQFP44", out_path=out_path)
    assert parsed["confidence"] == "high"
    assert parsed["page_count"] == 1
    assert parsed["source_pdf"] == str(pdf_path)
    assert len(parsed["pins"]) == 44
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["source_pdf"] == str(pdf_path)
    assert saved["page_count"] == 1
    assert saved["pin_map"]["P1.0"] == "1"


def test_parse_missing_pdf_is_low_confidence_not_success(tmp_path) -> None:
    parsed = custom_part.parse_datasheet_pdf(tmp_path / "not-there.pdf", "NOPE")
    assert parsed["confidence"] == "low"
    assert parsed["pins"] == []
    assert parsed["page_count"] == 0
    assert any("PDF_NOT_FOUND" in warning for warning in parsed["warnings"])


# ---------------------------------------------------------------------------
# Wizard planning / source fallbacks
# ---------------------------------------------------------------------------
def test_wizard_params_follow_the_parsed_package() -> None:
    parsed = sample_parsed()
    symbol = custom_part.symbol_wizard_params(parsed)
    assert symbol["type"] == "QFP"
    assert sum(symbol[key] for key in ("pinsOnLeft", "pinsOnRight", "pinsOnTop", "pinsOnBottom")) == 44
    footprint = custom_part.footprint_wizard_params(parsed, "LQFP-44_P0.8")
    assert footprint["type"] == "QFP"
    assert footprint["pinPitch"] == 0.8
    assert footprint["bodyLength"] == 10.0
    assert "leadSpan" not in footprint  # no fabricated dimension: datasheet gives none

    dip = custom_part.parse_pdf_text(dip40_text(), "AT89C51")
    dips = custom_part.symbol_wizard_params(dip)
    assert dips["type"] == "DIP"
    assert dips["pinsOnLeft"] + dips["pinsOnRight"] == 40
    dipf = custom_part.footprint_wizard_params(dip, "PDIP-40_P2.54")
    assert dipf["type"] == "DIP"
    assert dipf["pins"] == 40
    assert dipf["pinPitch"] == 2.54


def test_source_fallbacks_contain_every_pin_name_and_number() -> None:
    parsed = sample_parsed()
    symbol_source = custom_part.build_symbol_source(
        "0123456789abcdef",
        "TEST_PART",
        parsed["pins"],
        family="QFP",
        pin_distance=3.1,
    )
    assert '"DOCHEAD"' in symbol_source
    assert "0123456789abcdef" in symbol_source
    assert "Pin Name" in symbol_source
    assert "Pin Number" in symbol_source
    for pin in parsed["pins"]:
        assert f'"{pin["name"]}"' in symbol_source
        assert f'"{pin["number"]}"' in symbol_source

    pads, smd = custom_part.footprint_pads_plan(parsed)
    assert smd is True
    assert len(pads) == 44
    footprint_source = custom_part.build_footprint_source("fedcba9876543210", "TEST_FP", pads, smd=smd)
    assert '"PAD"' in footprint_source
    assert "fedcba9876543210" in footprint_source
    for pad in pads:
        assert f'"num":"{pad["number"]}"' in footprint_source


# ---------------------------------------------------------------------------
# pin_map integration with the schematic builder
# ---------------------------------------------------------------------------
def test_apply_mcu_choice_attaches_pin_map_and_custom_device() -> None:
    parsed = sample_parsed()
    create_result = {
        "ok": True,
        "device_uuid": "dev123",
        "device_name": parsed["mpn"],
        "library_uuid": "project",
        "symbol_uuid": "sym123",
        "symbol_name": parsed["mpn"],
        "symbol_library_uuid": "project",
        "footprint_uuid": "fp123",
        "footprint_name": "LQFP-44_P0.8",
        "footprint_library_uuid": "project",
        "pin_map": parsed["pin_map"],
    }
    chosen = eda_schematic.apply_mcu_choice(
        SPEC,
        {
            "mpn": parsed["mpn"],
            "package": "LQFP-44",
            "pin_map": parsed["pin_map"],
            "custom_part": create_result,
            "datasheet_pdf": "C:/tmp/STC89C52RC.pdf",
            "source": "user_upload_datasheet",
        },
    )
    mcu = eda_schematic.find_mcu_component(chosen)
    assert mcu is not None
    assert mcu["mpn"] == parsed["mpn"]
    assert mcu["pin_map"]["P3.0"] == parsed["pin_map"]["P3.0"]
    assert mcu["custom_device"]["device_uuid"] == "dev123"
    assert mcu["confirmed_source"] == "user_upload_datasheet"
    assert mcu["datasheet_pdf"] == "C:/tmp/STC89C52RC.pdf"
    selection = chosen["mcu"]["selection"]
    assert selection["pin_map"]["P1.0"] == "1"
    assert selection["custom_part"]["symbol_uuid"] == "sym123"
    # the caller's spec must not be mutated
    assert "pin_map" not in eda_schematic.find_mcu_component(SPEC)
    assert "custom_device" not in eda_schematic.find_mcu_component(SPEC)


def test_create_result_can_be_passed_straight_back_as_choice() -> None:
    parsed = sample_parsed()
    create_result = {
        "ok": True,
        "device_uuid": "dev123",
        "device_name": parsed["mpn"],
        "symbol_uuid": "sym123",
        "symbol_name": parsed["mpn"],
        "footprint_uuid": "fp123",
        "footprint_name": "LQFP-44_P0.8",
        "library_uuid": "project",
        "pin_map": parsed["pin_map"],
    }
    # The UI may hand the whole create result to build() instead of wrapping it.
    chosen = eda_schematic.apply_mcu_choice(
        SPEC,
        {
            "mpn": parsed["mpn"],
            "pin_map": create_result["pin_map"],
            "device_uuid": create_result["device_uuid"],
            "device_name": create_result["device_name"],
            "symbol_uuid": create_result["symbol_uuid"],
            "footprint_uuid": create_result["footprint_uuid"],
            "library_uuid": "project",
        },
    )
    mcu = eda_schematic.find_mcu_component(chosen)
    assert mcu["custom_device"]["device_uuid"] == "dev123"
    assert mcu["custom_device"]["symbol_uuid"] == "sym123"
    assert chosen["mcu"]["selection"]["custom_part"]["footprint_uuid"] == "fp123"


def test_apply_mcu_choice_rejects_bad_pin_map() -> None:
    with pytest.raises(ValueError):
        eda_schematic.apply_mcu_choice(SPEC, {"mpn": "X", "pin_map": ["P1.0", "1"]})
    # non-numeric pin numbers are dropped rather than used
    chosen = eda_schematic.apply_mcu_choice(SPEC, {"mpn": "X", "pin_map": {"P1.0": "one", "P1.1": 2}})
    assert eda_schematic.find_mcu_component(chosen)["pin_map"] == {"P1.1": "2"}


def test_choice_from_spec_picks_custom_device_for_a_later_build() -> None:
    parsed = sample_parsed()
    spec = json.loads(json.dumps(SPEC))
    spec["design"]["components"][0]["custom_device"] = {
        "device_uuid": "dev123",
        "device_name": parsed["mpn"],
        "library_uuid": "project",
        "symbol_uuid": "sym123",
        "footprint_uuid": "fp123",
    }
    spec["design"]["components"][0]["pin_map"] = parsed["pin_map"]
    choice = eda_schematic._choice_from_spec(spec)
    assert choice is not None
    assert choice["custom_part"]["device_uuid"] == "dev123"
    assert choice["pin_map"]["P1.0"] == "1"
    assert choice["source"] == "user_upload_datasheet"


def test_schematic_js_honours_pin_map_and_custom_device() -> None:
    js = (ROOT / "app" / "eda_schematic.js").read_text(encoding="utf-8")
    assert "c.custom_device" in js
    assert "c.pin_map" in js
    assert "pin_map: c.pin_map" in js  # the instance record keeps the map
    assert "custom_datasheet" in js
    # the custom-device branch must run before the system-library candidate loop
    assert js.index("c.custom_device") < js.index("const candidates = [];")
    template = custom_part._JS_TEMPLATE
    assert "patchDocheadUuid" in template
    assert "updateDocumentSource" in template
    assert "generateSymbolByWizard" in template
    assert "generateFootprintByWizard" in template
    assert "PERSONAL_LIBRARY_UNAVAILABLE" in template


# ---------------------------------------------------------------------------
# create_custom_part: honest failure and result assembly
# ---------------------------------------------------------------------------
class FakeAdapter:
    def __init__(self, *, open_ok: bool = True, invoke_ok: bool = True, value: dict | None = None) -> None:
        self.open_ok = open_ok
        self.invoke_ok = invoke_ok
        self.value = value or {}
        self.opened: list[str] = []
        self.invoked: list[str] = []
        self.closed: list[str] = []

    def open(self, project_path: str) -> dict:
        self.opened.append(project_path)
        if not self.open_ok:
            return {"ok": False, "error": "EDA_OPEN_FAILED", "detail": "not available"}
        return {"ok": True, "session": "sess-1"}

    def invoke(self, session: str, code: str, timeout: int = 0) -> dict:
        self.invoked.append(code)
        if not self.invoke_ok:
            return {"ok": False, "error": {"code": "INVOKE_FAILED"}}
        return {"ok": True, "value": self.value}

    def close(self, session: str) -> None:
        self.closed.append(session)


def test_create_custom_part_refuses_unreliable_parse_without_eda() -> None:
    adapter = FakeAdapter()
    parsed = custom_part.parse_pdf_text("random prose, no table", "NOPE")
    result = custom_part.create_custom_part(parsed, "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is False
    assert result["error"] == "INSUFFICIENT_PARSED_PINS"
    assert adapter.opened == []  # no EDA call was made
    assert result["symbol_uuid"] is None
    assert result["device_uuid"] is None


def test_create_custom_part_reports_unavailable_eda() -> None:
    adapter = FakeAdapter(open_ok=False)
    result = custom_part.create_custom_part(sample_parsed(), "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is False
    assert result["error"] == "EDA_UNAVAILABLE"
    assert result["symbol_uuid"] is None
    assert result["stages"][0]["stage"] == "eda.open"


def test_create_custom_part_reports_invoke_failure() -> None:
    adapter = FakeAdapter(invoke_ok=False)
    result = custom_part.create_custom_part(sample_parsed(), "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is False
    assert result["error"] == "EDA_INVOKE_FAILED"
    assert adapter.closed == ["sess-1"]


def test_create_custom_part_assembles_success_result_and_keeps_pin_map() -> None:
    adapter = FakeAdapter(value={
        "ok": True,
        "symbol_uuid": "sym123",
        "footprint_uuid": "fp123",
        "device_uuid": "dev123",
        "library_uuid": "project",
        "library_scope": "project",
        "library_source": "getProjectLibraryUuid",
        "symbol_pin_count": 44,
        "footprint_pad_count": 44,
        "symbol_pins": [{"number": str(n), "name": f"PIN{n}"} for n in range(1, 45)],
        "footprint_pads": [{"number": str(n), "x": 0, "y": 0} for n in range(1, 45)],
        "verified": {"symbol": True, "footprint": True, "device": True},
        "pin_names_applied": False,
        "pin_names_generic": True,
        "warnings": ["PIN_NAMES_GENERIC: test"],
        "errors": [],
        "stages": [{"stage": "library", "ok": True}],
        "device_record": {
            "device_uuid": "dev123",
            "device_name": "STC89C52RC-40I-LQFP44",
            "library_uuid": "project",
            "symbol_uuid": "sym123",
            "footprint_uuid": "fp123",
        },
    })
    parsed = sample_parsed()
    result = custom_part.create_custom_part(parsed, "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is True
    assert result["symbol_uuid"] == "sym123"
    assert result["footprint_uuid"] == "fp123"
    assert result["device_uuid"] == "dev123"
    assert result["pin_map"] == parsed["pin_map"]
    assert result["pin_map"]["P1.0"] == "1"
    assert result["pin_names_generic"] is True  # honest: names stayed numeric
    assert result["custom_device"]["device_uuid"] == "dev123"
    assert "PIN_NAMES_GENERIC" in " ".join(result["warnings"])
    # one invoke, the EDA script really contains the parsed pin table + wizards
    assert len(adapter.invoked) == 1
    js = adapter.invoked[0]
    assert "generateSymbolByWizard" in js
    assert "generateFootprintByWizard" in js
    assert "P1.0" in js
    assert "STC89C52RC-40I-LQFP44" in js
    assert adapter.closed == ["sess-1"]


def test_incomplete_creation_is_not_returned_as_buildable_device() -> None:
    adapter = FakeAdapter(value={
        "ok": False,
        "error": "CUSTOM_PART_INCOMPLETE",
        "errors": ["CUSTOM_PART_INCOMPLETE"],
        "warnings": ["SYMBOL_HAS_NO_PINS"],
        "symbol_uuid": "sym123",
        "footprint_uuid": "fp123",
        "device_uuid": "dev123",
        "pin_names_generic": True,
        "device_record": {"device_uuid": "dev123", "symbol_uuid": "sym123", "footprint_uuid": "fp123"},
    })
    result = custom_part.create_custom_part(sample_parsed(), "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is False
    # Diagnostics keep the shell UUIDs, but build() must never treat a shell as
    # a usable custom device.
    assert result["custom_device"] is None
    assert result["partial_device"]["device_uuid"] == "dev123"
    assert result["symbol_uuid"] == "sym123"


def test_create_custom_part_passes_device_properties_and_pin_map_in_js() -> None:
    adapter = FakeAdapter(value={"ok": False, "error": "CUSTOM_PART_INCOMPLETE", "errors": ["x"], "warnings": []})
    parsed = sample_parsed()
    result = custom_part.create_custom_part(parsed, "prj_test", adapter=adapter, project_path="x.eprj3", save=False)
    assert result["ok"] is False
    assert result["pin_map"]["XTAL1"] == "33"
    js = adapter.invoked[0]
    payload_start = js.index("const P = ") + len("const P = ")
    payload = json.loads(js[payload_start: js.index(";\nconst PROJECT")])
    assert payload["device_properties"]["MPN"] == parsed["mpn"]
    assert json.loads(payload["device_properties"]["PinMap"]) == parsed["pin_map"]
    assert payload["pin_map"] == parsed["pin_map"]
    assert payload["symbol_wizard"]["type"] == "QFP"
    assert payload["footprint_wizard"]["type"] == "QFP"
