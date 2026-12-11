from __future__ import annotations

from pathlib import Path

import pytest

from app import agent, eda_schematic


def _spec(nets: list[dict]) -> dict:
    return {
        "mcu": {"part": "AT89C51", "package": "PDIP-40", "pin_count": 40},
        "design": {
            "components": [
                {"ref": "U1", "mpn": "AT89C51-24PU", "category": "MCU", "package": "PDIP-40", "qty": 1},
                {"ref": "R1", "mpn": "1k", "category": "电阻", "package": "0603", "qty": 1},
                {"ref": "R2", "mpn": "1k", "category": "电阻", "package": "0603", "qty": 1},
            ],
            "nets": nets,
        },
    }


CONFLICT_SPEC = _spec(
    [
        {"name": "A", "pins": ["U1.1", "R1.1"]},
        {"name": "B", "pins": ["U1.1", "R2.1"]},
        {"name": "GND", "pins": ["U1.20", "R1.2", "R2.2"]},
    ]
)


def test_preflight_reports_structured_net_conflict() -> None:
    report = eda_schematic.preflight_netlist(CONFLICT_SPEC)
    assert report["ok"] is False
    assert report["net_conflicts"] == [
        {"ref": "U1", "pin": "1", "token": "U1.1", "nets": ["A", "B"]}
    ]
    assert report["pins"] == 6


def test_build_blocks_net_conflict_before_eda(monkeypatch) -> None:
    def boom() -> dict:
        raise AssertionError("the EDA must not be opened for a conflicting netlist")

    monkeypatch.setattr(eda_schematic, "verify_professional", boom)
    result = eda_schematic.build("prj_unit_conflict", CONFLICT_SPEC)
    assert result["ok"] is False
    assert result["error"] == "NET_CONFLICT"
    assert result["net_conflicts"][0]["ref"] == "U1"
    assert result["action"] == "replan_netlist"


def test_preflight_flags_invalid_pin_tokens_and_single_pin_nets() -> None:
    spec = _spec([{"name": "A", "pins": ["U1.1", "not-a-pin"]}, {"name": "B", "pins": ["R1.1"]}])
    report = eda_schematic.preflight_netlist(spec)
    assert report["invalid_pins"][0]["pin"] == "not-a-pin"
    assert report["single_pin_nets"] == [
        {"net": "A", "pins": ["U1.1"]},
        {"net": "B", "pins": ["R1.1"]},
    ]


def _frame(page: str, key: str, left: float, top: float, width: float, height: float) -> dict:
    return {"page": page, "key": key, "left": left, "top": top, "width": width, "height": height}


def test_frame_readback_detects_missing_rectangle() -> None:
    pages = [{"name": "P1", "blocks": [{"key": "MCU"}, {"key": "RTC"}]}]
    value = {
        "framePlan": [_frame("P1", "MCU", 30, 795, 600, 200), _frame("P1", "RTC", 660, 795, 480, 200)],
        # RTC was returned by create() but is absent from getAll() readback.
        "frameRects": [_frame("P1", "MCU", 30, 795, 600, 200)],
        "frameContainment": [],
    }
    report = eda_schematic.frame_readback_report(value, pages)
    assert report["ok"] is False
    assert report["error"] == "FRAME_MISSING"
    assert report["missing"] == [{"page": "P1", "key": "RTC"}]
    assert report["pages"][0]["readback_frames"] == 1


def test_frame_readback_detects_overlap_and_unframed_objects() -> None:
    pages = [{"name": "P1", "blocks": [{"key": "MCU"}, {"key": "RTC"}]}]
    value = {
        "framePlan": [_frame("P1", "MCU", 30, 795, 600, 200), _frame("P1", "RTC", 400, 795, 480, 200)],
        "frameRects": [_frame("P1", "MCU", 30, 795, 600, 200), _frame("P1", "RTC", 400, 795, 480, 200)],
        "frameContainment": [
            {"page": "P1", "kind": "component", "ref": "U1", "inside": True},
            {"page": "P1", "kind": "label", "net": "X", "ref": "U1", "pin": "1", "inside": False},
        ],
    }
    report = eda_schematic.frame_readback_report(value, pages)
    assert report["ok"] is False
    assert report["overlaps"]
    assert report["unframed"][0]["kind"] == "label"


def test_title_readback_rejects_default_schematic_name() -> None:
    pages = [{"name": "P1"}]
    bad = {"schematicName": "Schematic2", "titleBlockReadback": [{"page": "P1", "values": {"@Schematic Name": "Schematic2"}}]}
    report = eda_schematic.title_readback_report(bad, pages, {"title": "Demo"})
    assert report["ok"] is False
    assert report["error"] == "TITLE_BLOCK_UNRESOLVED"
    good = {"schematicName": "Demo Board", "titleBlockReadback": [{"page": "P1", "values": {"@Schematic Name": "Demo Board"}}]}
    assert eda_schematic.title_readback_report(good, pages, {"title": "Demo Board"})["ok"] is True


def test_manifest_exposes_frame_and_title_readback() -> None:
    pages = [{"name": "P1", "blocks": [{"key": "MCU"}]}]
    value = {
        "totalPlaced": 1,
        "totalComponents": 1,
        "frameRects": [_frame("P1", "MCU", 30, 795, 600, 200)],
        "validation": {"frames": [], "blockOverlaps": [], "clippedComponents": [], "duplicateSegments": [], "plannedCrossings": 0, "gridAudit": {"count": 0}, "pinMismatch": []},
        "connectivity": {"directNets": [], "directNetCount": 0, "singlePinNets": []},
        "netCheck": {"pass": True, "opens": [], "shorts": [], "missing": [], "checked": 1},
        "ercSummary": {"total": 0, "error": 0, "fatal": 0, "warn": 0, "byRule": {}, "pass": True, "severe": []},
        "netConflicts": [],
    }
    frame_report = eda_schematic.frame_readback_report(value, pages)
    title_report = {"ok": True, "schematic_name": "Demo"}
    manifest = eda_schematic._build_manifest(
        {"product": "JLCEDA Pro"},
        Path("x.eprj3"),
        value,
        pages,
        [],
        {"title": "Demo"},
        frame_report=frame_report,
        title_report=title_report,
        preflight=eda_schematic.preflight_netlist({"design": {"nets": []}}),
        electrical_pass=True,
    )
    assert manifest["frame_validation"]["ok"] is True
    assert manifest["frame_validation"]["pages"][0]["readback_frames"] == 1
    assert manifest["title_blocks"]["ok"] is True
    assert manifest["stats"]["frames_readback"] == 1
    assert manifest["stats"]["title_readback_ok"] is True


def test_agent_empty_plan_never_invents_peripherals() -> None:
    spec = {
        "description": "做一个最小系统板",
        "mcu": {"part": "ESP32-S3"},
        "io": [],
        "board": {"width": 50, "height": 50, "layers": 2},
        "power": {"input": "", "rails": []},
    }
    updated, accepted = agent.apply_plan(spec, {"needs_model_plan": True, "components": [], "nets": []})
    assert updated["plan_status"] == "NEEDS_MODEL_PLAN"
    assert updated["design"] == {"components": [], "nets": []}
    assert "needs_model_plan" in accepted
    assert updated["io"] == []


def test_agent_empty_plan_preserves_a_confirmed_design() -> None:
    spec = _spec([{"name": "A", "pins": ["U1.1", "R1.1"]}])
    before = spec["design"]
    updated, _ = agent.apply_plan(spec, {"needs_model_plan": True, "components": [], "nets": []})
    assert updated["design"] == before
    assert updated["plan_status"] == "NEEDS_MODEL_PLAN"
