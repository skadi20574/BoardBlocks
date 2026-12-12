from __future__ import annotations

from pathlib import Path

from app import eda_schematic


def _spec(components: list[dict], nets: list[dict]) -> dict:
    return {"design": {"components": components, "nets": nets}}


def _placement(ref: str, pins: int, kind: str = "testpoint") -> dict:
    return {
        "ref": ref,
        "bom_ref": ref,
        "kind": kind,
        "pins": [{"number": str(i + 1), "name": str(i + 1)} for i in range(pins)],
    }


def test_two_pin_testpoint_rejects_a_one_pin_symbol() -> None:
    spec = _spec(
        [
            {"ref": "TP1", "mpn": "测试点", "category": "Testpoint", "package": "焊盘 1.5mm", "qty": 1},
        ],
        [
            {"name": "NRST", "pins": ["U1.1", "TP1.1"]},
            {"name": "GND", "pins": ["U1.2", "TP1.2"]},
        ],
    )
    report = eda_schematic.testpoint_pin_report(spec, [_placement("TP1", 1)])
    assert report["ok"] is False
    assert report["error"] == "MISSING_TESTPOINT_SYMBOL"
    assert report["testpoints"] == [
        {"ref": "TP1", "required_pins": 2, "matched_pins": 1, "ok": False}
    ]
    assert report["missing"][0]["reason"].startswith("MISSING_TESTPOINT_SYMBOL")


def test_two_pin_testpoint_accepts_a_two_pin_symbol() -> None:
    spec = _spec(
        [
            {"ref": "TP41", "mpn": "测试点", "category": "Testpoint", "package": "焊盘 1.5mm", "qty": 1},
        ],
        [
            {"name": "NRST", "pins": ["IC3.7", "TP41.1"]},
            {"name": "GND", "pins": ["IC3.8", "TP41.2"]},
        ],
    )
    report = eda_schematic.testpoint_pin_report(spec, [_placement("TP41", 2)])
    assert report["ok"] is True
    assert report["error"] is None
    assert report["testpoints"][0]["matched_pins"] == 2


def test_testpoint_requirement_uses_declared_pin_count_when_larger() -> None:
    # The design only references pin 1 today, but the part declares 2 pins.
    spec = _spec(
        [
            {"ref": "TP9", "mpn": "test point", "category": "Testpoint", "pin_count": 2, "qty": 1},
        ],
        [{"name": "SIG", "pins": ["U1.1", "TP9.1"]}],
    )
    assert eda_schematic.testpoint_pin_report(spec, [_placement("TP9", 1)])["ok"] is False
    assert eda_schematic.testpoint_pin_report(spec, [_placement("TP9", 2)])["ok"] is True


def test_testpoint_missing_symbol_is_reported_not_silently_unresolved() -> None:
    spec = _spec(
        [{"ref": "TP2", "mpn": "测试点", "category": "Testpoint", "qty": 1}],
        [{"name": "A", "pins": ["U1.1", "TP2.1"]}, {"name": "B", "pins": ["U1.2", "TP2.2"]}],
    )
    report = eda_schematic.testpoint_pin_report(spec, [])
    assert report["ok"] is False
    assert report["missing"][0]["matched_pins"] is None
    assert report["missing"][0]["required_pins"] == 2


def test_a_non_testpoint_component_is_not_policed_by_the_testpoint_rule() -> None:
    spec = _spec(
        [{"ref": "R1", "mpn": "10k", "category": "Resistor", "package": "0603", "qty": 1}],
        [{"name": "A", "pins": ["R1.1", "R1.2"]}],
    )
    report = eda_schematic.testpoint_pin_report(spec, [_placement("R1", 1, kind="resistor")])
    assert report["ok"] is True
    assert report["testpoints"] == []


def _manifest_value(**extra) -> dict:
    value = {
        "totalPlaced": 1,
        "totalComponents": 1,
        "connectivity": {"directNets": [], "directNetCount": 0, "singlePinNets": []},
        "netCheck": {"pass": True, "opens": [], "shorts": [], "missing": [], "checked": 1},
        "ercSummary": {"total": 0, "error": 0, "fatal": 0, "warn": 0, "byRule": {}, "pass": True, "severe": []},
        "netConflicts": [],
    }
    value.update(extra)
    return value


def test_manifest_exposes_testpoint_and_label_placement_guards() -> None:
    spec = _spec(
        [{"ref": "TP1", "mpn": "测试点", "category": "Testpoint", "qty": 1}],
        [{"name": "GND", "pins": ["U1.1", "TP1.1", "TP1.2"]}],
    )
    tp_report = eda_schematic.testpoint_pin_report(spec, [_placement("TP1", 1)])
    label_report = eda_schematic.label_placement_report(
        {
            "labelPlan": [
                {"net": "GND", "ref": "TP1", "pin": "1", "block": "TEST", "dist": 0, "at_pin": True},
            ],
            "connectivity": {"labelConflicts": []},
        }
    )
    manifest = eda_schematic._build_manifest(
        {"product": "JLCEDA Pro"},
        Path("x.eprj3"),
        _manifest_value(),
        [{"name": "P1", "blocks": []}],
        [],
        {"title": "Demo"},
        testpoint_pins=tp_report,
        label_placement=label_report,
    )
    assert manifest["stats"]["testpoint_pins_ok"] is False
    assert manifest["stats"]["label_placement_ok"] is False
    assert manifest["testpoint_pins"]["error"] == "MISSING_TESTPOINT_SYMBOL"
    assert manifest["label_placement"]["at_pin_count"] == 1


def test_label_placement_report_flags_labels_parked_on_pins() -> None:
    clean = eda_schematic.label_placement_report(
        {
            "labelPlan": [
                {"net": "A", "ref": "U1", "pin": "1", "block": "MCU", "dist": 10, "at_pin": False},
                {"net": "B", "ref": "U1", "pin": "2", "block": "MCU", "dist": 20, "at_pin": False},
            ],
            "connectivity": {"labelConflicts": []},
        }
    )
    assert clean["ok"] is True
    assert clean["at_pin_count"] == 0
    assert clean["min_distance"] == 10

    dirty = eda_schematic.label_placement_report(
        {
            "labelPlan": [
                {"net": "A", "ref": "U1", "pin": "1", "block": "MCU", "dist": 10, "at_pin": False},
                {"net": "KEY3", "ref": "U1", "pin": "3", "block": "MCU", "dist": 0, "at_pin": True},
            ],
            "connectivity": {"labelConflicts": [{"net": "KEY3", "ref": "U1", "pin": "3"}]},
        }
    )
    assert dirty["ok"] is False
    assert dirty["at_pin_count"] == 1
    assert dirty["at_pin"][0]["net"] == "KEY3"


def test_label_placement_falls_back_to_block_counts_without_detail() -> None:
    report = eda_schematic.label_placement_report(
        {
            "connectivity": {
                "labelsByBlock": [
                    {"block": "MCU", "labels": 3, "labels_at_pin": 2},
                    {"block": "RTC", "labels": 2, "labels_at_pin": 0},
                ],
                "labelConflicts": [],
            }
        }
    )
    assert report["ok"] is False
    assert report["labels"] == 5
    assert report["at_pin_count"] == 2
    assert report["source"] == "labelsByBlock"


def test_label_placement_flags_a_planned_label_that_was_not_created() -> None:
    # The plan can list a label while addNetLabel (or its stub wire) failed; the
    # build must not claim the label exists in that case.
    report = eda_schematic.label_placement_report(
        {
            "labelPlan": [
                {"net": "DS1302_SCLK", "ref": "U1", "pin": "16", "block": "MCU", "dist": 10,
                 "at_pin": False, "created": False, "error": "wire failed"},
                {"net": "DS1302_IO", "ref": "U1", "pin": "17", "block": "MCU", "dist": 10,
                 "at_pin": False, "created": True, "connection": "stub+label"},
            ],
            "connectivity": {"labelConflicts": []},
        }
    )
    assert report["ok"] is False
    assert report["at_pin_count"] == 0
    assert report["created_count"] == 1
    assert report["not_created"][0]["net"] == "DS1302_SCLK"
    assert report["not_created"][0]["error"] == "wire failed"


def test_manifest_exposes_label_creation_failures() -> None:
    report = eda_schematic.label_placement_report(
        {
            "labelPlan": [
                {"net": "A", "ref": "U1", "pin": "1", "block": "MCU", "dist": 10,
                 "at_pin": False, "created": False, "error": "label rejected"},
            ],
            "connectivity": {"labelConflicts": []},
        }
    )
    manifest = eda_schematic._build_manifest(
        {"product": "JLCEDA Pro"},
        Path("x.eprj3"),
        _manifest_value(labelCreationFailures=[{"net": "A", "ref": "U1", "pin": "1", "error": "label rejected"}]),
        [{"name": "P1", "blocks": []}],
        [],
        {"title": "Demo"},
        label_placement=report,
    )
    assert manifest["label_placement"]["not_created"][0]["net"] == "A"
    assert manifest["label_creation_failures"][0]["error"] == "label rejected"
