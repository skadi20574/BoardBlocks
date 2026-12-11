from __future__ import annotations

from pathlib import Path

import pytest

from app import eda_schematic


SPEC = {
    "mcu": {"part": "AT89C51", "package": "PDIP-40", "pin_count": 40},
    "design": {
        "components": [
            {"ref": "U1", "mpn": "AT89C51-24PU", "category": "MCU", "package": "PDIP-40", "qty": 1},
            {"ref": "C2", "mpn": "100nF/50V X7R", "category": "电容", "package": "0603", "qty": 4},
            {"ref": "R3", "mpn": "1k", "category": "电阻", "package": "0603", "qty": 2},
        ],
        "nets": [
            {"name": "5V", "pins": ["U1.40", "C2.1", "C2.3"]},
            {"name": "GND", "pins": ["U1.20", "C2.2", "C2.4"]},
            {"name": "BUZZ", "pins": ["U1.21", "R3.1"]},
        ],
    },
}


def test_invalid_project_id_is_rejected_before_eda() -> None:
    result = eda_schematic.build("bad id!", SPEC)
    assert result["ok"] is False
    assert result["error"] == "invalid project id"


def test_choice_replaces_mcu_by_exact_part_only() -> None:
    chosen = eda_schematic.apply_mcu_choice(SPEC, {"mpn": "AT89C51RC-24PU", "lcsc": "C613530", "package": "PDIP-40"})
    mcu = eda_schematic.find_mcu_component(chosen)
    assert mcu is not None
    assert mcu["mpn"] == "AT89C51RC-24PU"
    assert mcu["lcsc"] == "C613530"
    assert mcu["confirmed"] is True
    # the original spec must not be mutated (the UI can retry with another choice)
    assert eda_schematic.find_mcu_component(SPEC)["mpn"] == "AT89C51-24PU"


def test_choice_requires_a_part() -> None:
    with pytest.raises(ValueError):
        eda_schematic.apply_mcu_choice(SPEC, {"lcsc": ""})


def test_choice_contract_documents_select_and_upload() -> None:
    contract = eda_schematic.mcu_choice_contract()
    assert contract["schema"] == "boardblocks/eda-mcu-choice/v1"
    assert contract["select"]["action"] == "select"
    assert contract["upload"]["action"] == "upload"
    assert "choice" in contract["regenerate"]["python"]
    assert "never" in contract["rule"].lower()


def test_pending_mcu_exposes_lcsc_candidates_and_contract() -> None:
    pending = eda_schematic._pending_mcu(
        SPEC,
        {
            "ref": "U1",
            "mpn": "AT89C51-24PU",
            "reason": "exact MCU MPN not found",
            "candidates": [{"mpn": "AT89C51RC-24PU", "lcsc": "C613530", "package": "PDIP-40", "pin_count": 40}],
        },
        "prj_x",
    )
    assert pending is not None
    assert pending["status"] == "pending"
    assert pending["ref"] == "U1"
    assert pending["candidates"][0]["mpn"] == "AT89C51RC-24PU"
    assert pending["candidates"][0]["lcsc"] == "C613530"
    assert pending["can_auto_place"] is False
    assert pending["choice"]["schema"] == "boardblocks/eda-mcu-choice/v1"


def test_manifest_classifies_erc_and_keeps_serious_rules_visible() -> None:
    value = {
        "totalComponents": 3,
        "totalPlaced": 3,
        "instancesPlaced": 4,
        "bomQtyTotal": 7,
        "environment": {"halfOffline": True},
        "units": [{"ref": "C2", "pin_count": 2, "units": 2}],
        "frameRects": [{"page": "P1-MCU", "key": "MCU", "left": 30, "top": 795, "width": 500, "height": 300}],
        "validation": {
            "frames": [{"key": "MCU", "all_inside": True}],
            "blockOverlaps": [{"page": "P1-MCU", "overlaps": []}],
            "clippedComponents": [],
            "duplicateSegments": [],
            "plannedCrossings": 0,
            "gridAudit": {"count": 0, "offGrid": []},
            "pinMismatch": [],
        },
        "connectivity": {"directNets": [{"net": "XTAL1"}], "directNetCount": 1, "localBranches": 1, "singlePinNets": []},
        "netCheck": {"pass": True, "opens": [], "shorts": [], "missing": [], "checked": 3},
        "ercSummary": {
            "total": 3, "warn": 3, "error": 0, "fatal": 0,
            "byRule": {"NETOBJECTONGRID": 2, "SHOWDANDLING": 1},
            "pass": True, "severe": [], "notes": {"NETOBJECTONGRID": "off grid"},
        },
        "noConnect": [{"ref": "U1", "pin": "1"}],
        "unresolved": [],
        "netConflicts": [],
        "missing": [],
        "pages": [{"name": "P1-MCU", "count": 3, "blocks": [{"key": "MCU"}]}],
    }
    pages = [{"name": "P1-MCU", "blocks": [{"key": "MCU"}]}]
    erc = [
        {"type": "warn", "rule": "NETOBJECTONGRID", "pages": ["P1-MCU"]},
        {"type": "warn", "rule": "NETOBJECTONGRID", "pages": ["P1-MCU"]},
        {"type": "warn", "rule": "SHOWDANDLING", "pages": ["P1-MCU"]},
    ]
    manifest = eda_schematic._build_manifest({"product": "JLCEDA Pro"}, Path("x.eprj3"), value, pages, erc, {"title": "T", "board_name": "B", "version": "V0.1"})
    assert manifest["schema"] == "boardblocks/eda-schematic/v3"
    assert manifest["stats"]["direct_nets"] == 1
    assert manifest["stats"]["instances_placed"] == 4
    assert manifest["stats"]["grid_off_objects"] == 0
    assert manifest["erc"]["pass"] is True
    assert manifest["erc"]["by_rule"]["NETOBJECTONGRID"] == 2
    assert manifest["erc"]["notes"]["NETOBJECTONGRID"] == "off grid"
    assert manifest["validation"]["net_check"]["pass"] is True
    assert manifest["frames"][0]["key"] == "MCU"
    # a real error must never be reported as passing
    erc_bad = erc + [{"type": "error", "rule": "ONENETNAME", "pages": ["P1-MCU"]}]
    manifest_bad = eda_schematic._build_manifest({"product": "JLCEDA Pro"}, Path("x.eprj3"), value, pages, erc_bad, {"title": "T"})
    assert manifest_bad["erc"]["by_type"]["error"] == 1
