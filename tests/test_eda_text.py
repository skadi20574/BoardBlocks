from __future__ import annotations

from pathlib import Path

from app import eda_schematic


def _frame(page: str, key: str, left: float, top: float, width: float, height: float) -> dict:
    return {"page": page, "key": key, "left": left, "top": top, "width": width, "height": height}


def _title(page: str, key: str, text: str, bbox: dict, font: int = 11) -> dict:
    return {"page": page, "key": key, "text": text, "font": font, "bbox": bbox, "inside": True}


def _pages(*blocks: tuple[str, str]) -> list[dict]:
    return [{"name": "P1", "blocks": [{"key": k, "title": t} for k, t in blocks]}]


def test_title_report_accepts_inside_titles_for_generic_blocks() -> None:
    # Arbitrary block keys / refs: this must not depend on an AT89 sample.
    pages = _pages(("SENSOR", "SENSOR"), ("RADIO", "RADIO"), ("UI", "UI"), ("DEBUG", "DEBUG"))
    frames = [
        _frame("P1", "SENSOR", 30, 795, 520, 240),
        _frame("P1", "RADIO", 570, 795, 470, 240),
        _frame("P1", "UI", 30, 529, 600, 240),
        _frame("P1", "DEBUG", 650, 529, 390, 240),
    ]
    titles = [
        _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 760, "maxX": 105, "maxY": 771}),
        _title("P1", "RADIO", "RADIO", {"minX": 580, "minY": 760, "maxX": 632, "maxY": 771}),
        _title("P1", "UI", "UI", {"minX": 40, "minY": 494, "maxX": 62, "maxY": 505}),
        _title("P1", "DEBUG", "DEBUG", {"minX": 660, "minY": 494, "maxX": 718, "maxY": 505}),
    ]
    value = {
        "framePlan": frames,
        "frameRects": frames,
        "frameTitles": titles,
        "frameContainment": [
            {"page": "P1", "kind": "component", "block": "SENSOR", "ref": "U22", "inside": True, "bbox": {"minX": 50, "minY": 600, "maxX": 150, "maxY": 700}},
            {"page": "P1", "kind": "label", "block": "RADIO", "net": "SPI_MOSI", "ref": "IC7", "inside": True, "bbox": {"minX": 600, "minY": 600, "maxX": 660, "maxY": 610}},
        ],
    }
    report = eda_schematic.frame_title_report(value, pages)
    assert report["ok"] is True
    assert report["count"] == 4
    assert report["outside"] == []
    assert report["font_range"] == [10, 12]


def test_title_report_rejects_title_on_frame_border() -> None:
    pages = _pages(("SENSOR", "SENSOR"))
    frame = _frame("P1", "SENSOR", 30, 795, 500, 240)
    # maxY == frame top: glyphs would sit on the border even though minX/minY pass.
    title = _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 784, "maxX": 105, "maxY": 795})
    report = eda_schematic.frame_title_report(
        {"framePlan": [frame], "frameRects": [frame], "frameTitles": [title], "frameContainment": []},
        pages,
    )
    assert report["ok"] is False
    assert report["error"] == "TITLE_OUTSIDE_FRAME"
    assert report["outside"][0]["key"] == "SENSOR"


def test_title_report_rejects_oversized_legacy_font() -> None:
    pages = _pages(("SENSOR", "SENSOR"))
    frame = _frame("P1", "SENSOR", 30, 795, 500, 240)
    title = _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 760, "maxX": 160, "maxY": 780}, font=18)
    report = eda_schematic.frame_title_report(
        {"framePlan": [frame], "frameRects": [frame], "frameTitles": [title], "frameContainment": []},
        pages,
    )
    assert report["ok"] is False
    assert report["font_problems"][0]["font"] == 18


def test_title_report_rejects_title_overlapping_a_component() -> None:
    pages = _pages(("SENSOR", "SENSOR"))
    frame = _frame("P1", "SENSOR", 30, 795, 500, 240)
    title = _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 700, "maxX": 105, "maxY": 711})
    value = {
        "framePlan": [frame],
        "frameRects": [frame],
        "frameTitles": [title],
        "frameContainment": [
            {"page": "P1", "kind": "component", "block": "SENSOR", "ref": "U22", "inside": True,
             "bbox": {"minX": 50, "minY": 690, "maxX": 150, "maxY": 720}},
        ],
    }
    report = eda_schematic.frame_title_report(value, pages)
    assert report["ok"] is False
    assert report["overlaps"][0]["key"] == "SENSOR"


def test_title_report_rejects_a_missing_title() -> None:
    pages = _pages(("SENSOR", "SENSOR"), ("RADIO", "RADIO"))
    frames = [_frame("P1", "SENSOR", 30, 795, 500, 240), _frame("P1", "RADIO", 550, 795, 450, 240)]
    title = _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 760, "maxX": 105, "maxY": 771})
    report = eda_schematic.frame_title_report(
        {"framePlan": frames, "frameRects": frames, "frameTitles": [title], "frameContainment": []},
        pages,
    )
    assert report["ok"] is False
    assert report["missing"] == [{"page": "P1", "key": "RADIO"}]


def test_title_report_does_not_require_at89_block_names() -> None:
    # A completely different block taxonomy still works; the function reads the
    # result rows rather than any fixed MCU/RTC/DISPLAY list.
    pages = _pages(("FIELDBUS", "FIELDBUS"), ("POWER_TREE", "POWER TREE"))
    frames = [_frame("P1", "FIELDBUS", 20, 800, 680, 300), _frame("P1", "POWER_TREE", 720, 800, 420, 300)]
    titles = [
        _title("P1", "FIELDBUS", "FIELDBUS", {"minX": 30, "minY": 765, "maxX": 95, "maxY": 776}),
        _title("P1", "POWER_TREE", "POWER TREE", {"minX": 730, "minY": 765, "maxX": 810, "maxY": 776}),
    ]
    report = eda_schematic.frame_title_report(
        {"framePlan": frames, "frameRects": frames, "frameTitles": titles, "frameContainment": []},
        pages,
    )
    assert report["ok"] is True
    assert {row["key"] for row in report["titles"]} == {"FIELDBUS", "POWER_TREE"}


def test_manifest_records_frame_title_readback() -> None:
    pages = _pages(("SENSOR", "SENSOR"))
    frame = _frame("P1", "SENSOR", 30, 795, 500, 240)
    title = _title("P1", "SENSOR", "SENSOR", {"minX": 40, "minY": 760, "maxX": 105, "maxY": 771})
    value = {
        "totalPlaced": 1,
        "totalComponents": 1,
        "frameRects": [frame],
        "frameTitles": [title],
        "frameContainment": [],
        "validation": {"frames": [], "blockOverlaps": [], "clippedComponents": [], "duplicateSegments": [], "plannedCrossings": 0, "gridAudit": {"count": 0}, "pinMismatch": []},
        "connectivity": {"directNets": [], "directNetCount": 0, "singlePinNets": []},
        "netCheck": {"pass": True, "opens": [], "shorts": [], "missing": [], "checked": 1},
        "ercSummary": {"total": 0, "error": 0, "fatal": 0, "warn": 0, "byRule": {}, "pass": True, "severe": []},
        "netConflicts": [],
    }
    frame_report = eda_schematic.frame_readback_report(value, pages)
    title_report = eda_schematic.frame_title_report(value, pages)
    manifest = eda_schematic._build_manifest(
        {"product": "JLCEDA Pro"},
        Path("x.eprj3"),        value,
        pages,
        [],
        {"title": "Demo"},
        frame_report=frame_report,
        frame_titles=title_report,
        title_report={"ok": True, "schematic_name": "Demo"},
        preflight=eda_schematic.preflight_netlist({"design": {"nets": []}}),
        electrical_pass=True,
    )
    assert manifest["frame_titles"]["ok"] is True
    assert manifest["stats"]["titles_readback"] == 1
    assert manifest["stats"]["titles_ok"] is True
    assert manifest["stats"]["title_fonts"] == [11.0]
