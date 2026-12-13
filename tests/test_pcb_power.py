from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from app import eda_pcb, pcb_power, pcb_router


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
def _raw_pad(net: str, x: float, y: float, *, size=(30.0, 30.0), layers=(1,), ref="U1", number="1") -> dict:
    return {
        "net": net,
        "x": x,
        "y": y,
        "size": list(size),
        "layers": list(layers),
        "through_hole": bool(layers and (1 in layers and 2 in layers)),
        "rotation": 0.0,
        "ref": ref,
        "number": number,
    }


def _board(width: float = 1000.0, height: float = 1000.0) -> dict:
    return {"x0": 0.0, "y0": -height, "x1": width, "y1": 0.0}


def _field(router_pads, segments=None, vias=None, **kwargs) -> pcb_power.CopperField:
    return pcb_power.CopperField(
        router_pads,
        segments or [],
        vias or [],
        _board(),
        clearance=kwargs.pop("clearance", 8.0),
        via_hole=kwargs.pop("via_hole", 12.0),
        via_diameter=kwargs.pop("via_diameter", 24.0),
        edge_margin=kwargs.pop("edge_margin", 20.0),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_pcb_settings_reads_spec_options_and_layers() -> None:
    spec = {
        "board": {"width": 50, "height": 50, "layers": 4},
        "pcb_options": {"allow_blind_buried_vias": True, "allow_stamp_holes_panelization": True},
    }
    options = eda_pcb._pcb_settings(spec, "")
    assert options["layers_requested"] == 4
    assert options["allow_blind_buried_vias"] is True
    assert options["allow_stamp_holes_panelization"] is True
    # Default global setting allows test points.
    assert options["allow_test_points"] in {True, False}
    assert options["sources"]["allow_blind_buried_vias"] == "spec.pcb_options"


def test_pcb_settings_six_layers_requires_permission() -> None:
    denied = eda_pcb._pcb_settings({"board": {"layers": 6}}, "")
    assert denied["layers_requested"] == 2
    assert denied["fallback_notes"], "denied 6-layer request must be reported"
    allowed = eda_pcb._pcb_settings(
        {"board": {"layers": 6}, "pcb_options": {"allow_six_layers": True}}, ""
    )
    assert allowed["layers_requested"] == 6


def test_pcb_settings_invalid_layer_count_falls_back_to_two() -> None:
    options = eda_pcb._pcb_settings({"board": {"layers": 3}}, "")
    assert options["layers_requested"] == 2
    assert any("不受支持" in note for note in options["fallback_notes"])


def test_pcb_settings_reads_project_json_options(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(eda_pcb, "PROJECTS_ROOT", tmp_path)
    (tmp_path / "prj_x.json").write_text(
        json.dumps({"pcb_options": {"allow_test_points": False, "allow_blind_buried_vias": True}, "pcb_layers": 4}),
        encoding="utf-8",
    )
    options = eda_pcb._pcb_settings({"board": {}}, "prj_x")
    assert options["allow_test_points"] is False
    assert options["allow_blind_buried_vias"] is True
    assert options["layers_requested"] == 4
    assert options["sources"]["allow_test_points"] == "project.pcb_options"


def test_blind_buried_policy_reports_fallback() -> None:
    options = eda_pcb._pcb_settings({"pcb_options": {"allow_blind_buried_vias": True}}, "")
    assert "通孔" in options["blind_buried_policy"]
    options = eda_pcb._pcb_settings({"pcb_options": {"allow_blind_buried_vias": False}}, "")
    assert "通孔" in options["blind_buried_policy"]
    assert "邮票孔" in options["stamp_holes_policy"]


# ---------------------------------------------------------------------------
# Power-net identification (generic, not model specific)
# ---------------------------------------------------------------------------
def test_identify_power_nets_generic_tokens_and_signals() -> None:
    pads = [
        _raw_pad("5V", 100, -100, ref="F1"),
        _raw_pad("5V", 200, -100, ref="U1"),
        _raw_pad("PUMP_NEG", 300, -100, size=(60, 60), ref="Q1"),
        _raw_pad("PUMP_NEG", 400, -100, size=(60, 60), ref="J1"),
        _raw_pad("PUMP_GATE", 500, -100, ref="Q1"),
        _raw_pad("I2C_SDA", 600, -100, ref="U2"),
        _raw_pad("GND", 700, -100, ref="C1"),
    ]
    spec = {
        "power": {"input": "USB-C 5V 输入 2A", "rails": [{"name": "5V", "budget": "典型 1.2A，峰值 2A"}]},
        "design": {
            "components": [
                {"ref": "Q1", "category": "transistor"},
                {"ref": "J1", "category": "connector"},
                {"ref": "U2", "category": "USB-UART"},
                {"ref": "F1", "category": "fuse"},
            ]
        },
    }
    report = pcb_power.identify_power_nets(pads, spec)
    names = set(report["net_names"])
    assert "5V" in names
    assert "PUMP_NEG" in names
    assert "PUMP_GATE" not in names  # gate/enable signals stay thin
    assert "I2C_SDA" not in names
    assert "GND" not in names
    five = next(entry for entry in report["nets"] if entry["net"] == "5V")
    assert five["current_a"] >= 1.0
    assert 10.0 <= five["applied_track_mil"] <= pcb_power.MAX_POWER_TRACK_WIDTH_MIL
    assert report["widths"]["5V"] == five["applied_track_mil"]


def test_identify_power_nets_small_signal_connector_not_promoted() -> None:
    pads = [
        _raw_pad("UART_TX", 100, -100, size=(10, 10), ref="J1"),
        _raw_pad("UART_TX", 400, -100, size=(10, 10), ref="U2"),
    ]
    spec = {"design": {"components": [{"ref": "J1", "category": "connector"}, {"ref": "U2", "category": "USB-UART"}]}}
    report = pcb_power.identify_power_nets(pads, spec)
    assert report["net_names"] == []


# ---------------------------------------------------------------------------
# IPC estimates
# ---------------------------------------------------------------------------
def test_parse_current_ignores_part_numbers() -> None:
    # Part numbers such as AO3400A / SMBJ5.0A must not be read as 3400 A / 5 A.
    text = "USB-C 5V 输入 5V/2A 峰值；AO3400A 驱动；SMBJ5.0A TVS；约 1.2A 典型"
    assert pcb_power.parse_current_a(text) == 2.0
    assert pcb_power.parse_current_a("AO3400A") is None
    assert pcb_power.parse_current_a("no current here") is None


def test_ipc_track_width_and_via_count_are_estimates_that_grow() -> None:
    assert pcb_power.track_width_mil(2.0) > pcb_power.track_width_mil(0.5)
    assert pcb_power.via_count_for_current(0.2)["count"] >= 2  # never a single via
    low = pcb_power.via_count_for_current(1.0)["count"]
    high = pcb_power.via_count_for_current(8.0)["count"]
    assert high >= low
    estimate = pcb_power.via_count_for_current(2.0)
    assert "估算" in estimate["estimate"]
    assert estimate["per_via_a"] > 0
    assert pcb_power.current_to_area_mil2(1.0) > 0
    assert pcb_power.ipc_current_a(100.0) > pcb_power.ipc_current_a(10.0)


# ---------------------------------------------------------------------------
# Local high-current fills
# ---------------------------------------------------------------------------
def test_local_power_fill_follows_real_pad_and_keeps_clearance() -> None:
    pads = [
        _raw_pad("5V", 300, -500, size=(80, 40), ref="L1", number="1"),
        _raw_pad("SIG", 300, -400, size=(30, 30), ref="C1"),  # foreign copper 100 mil away
    ]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    field = _field(router_pads)
    plan = pcb_power.plan_power_fills(router_pads, ["5V"], field)
    assert plan["fills"], "a pad with room must get a local fill"
    fill = plan["fills"][0]
    assert fill["net"] == "5V"
    assert fill["layer"] == 1
    # The fill is the real pad (80x40) inflated by the safe margin, not a
    # board-wide pour.
    assert fill["width"] >= 80
    assert fill["height"] >= 40
    assert fill["width"] < 400
    # Foreign copper is still at least the DRC clearance away from the fill edge
    # (the fill's own stroke is included).
    top = fill["y"] + fill["height"] / 2
    foreign_bottom = -400 - 15
    gap = foreign_bottom - top
    assert gap >= field.clearance - 0.01
    # Polygon is an R-mode source in PCB coordinates.
    assert fill["polygon"][0] == "R"


def test_local_power_fill_skipped_without_room() -> None:
    pads = [
        _raw_pad("5V", 300, -500, size=(80, 80), ref="L1"),
        _raw_pad("SIG", 300, -450, size=(80, 80), ref="C1"),  # 10 mil edge gap
    ]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    field = _field(router_pads)
    plan = pcb_power.plan_power_fills(router_pads, ["5V"], field)
    assert plan["fills"] == []
    assert plan["skipped"]
    assert plan["skipped"][0]["reason"]


# ---------------------------------------------------------------------------
# Dense via arrays
# ---------------------------------------------------------------------------
def test_power_via_array_replaces_single_via() -> None:
    pads = [
        _raw_pad("5V", 200, -200, size=(60, 60), ref="L1"),
        _raw_pad("5V", 800, -200, size=(60, 60), ref="L1"),
        _raw_pad("SIG", 500, -300, size=(30, 30), ref="C1"),
    ]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    route_vias = [{"net": "5V", "x": 800.0, "y": -200.0, "hole": 12.0, "diameter": 24.0}]
    field = _field(router_pads, vias=route_vias)
    plan = pcb_power.plan_power_via_arrays(
        route_vias, ["5V"], {"5V": 2.0}, field, via_hole=12.0, via_diameter=24.0
    )
    assert plan["arrays"], "expected a dense via array plan"
    array = plan["arrays"][0]
    assert len(array["vias"]) >= 2
    assert len(plan["extra_vias"]) == len(array["vias"]) - 1
    # Every array via keeps the via copper rule from the others.
    for i, first in enumerate(array["vias"]):
        for second in array["vias"][i + 1:]:
            assert math.hypot(first["x"] - second["x"], first["y"] - second["y"]) >= 24.0 + 8.0 - 0.01


def test_power_via_array_reports_insufficient_room_instead_of_single_via() -> None:
    pads = [_raw_pad("SIG", 200, -200, size=(300, 300), ref="U1")]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    route_vias = [{"net": "5V", "x": 200.0, "y": -200.0, "hole": 12.0, "diameter": 24.0}]
    field = _field(router_pads, vias=route_vias)
    plan = pcb_power.plan_power_via_arrays(route_vias, ["5V"], {"5V": 2.0}, field)
    # A pad right at the via position blocks the ring; the plan must not claim a
    # single via is fine.
    assert plan["arrays"] == []
    assert plan["skipped"]


# ---------------------------------------------------------------------------
# GND stitching / islands
# ---------------------------------------------------------------------------
def test_gnd_stitch_skips_through_hole_and_places_safe_smd_via() -> None:
    pads = [
        _raw_pad("GND", 300, -300, size=(40, 40), layers=(1,), ref="C1", number="2"),
        _raw_pad("GND", 600, -600, size=(40, 40), layers=(1, 2), ref="C2", number="2"),
        _raw_pad("5V", 300, -500, size=(30, 30), ref="C1", number="1"),
    ]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    field = _field(router_pads)
    plan = pcb_power.plan_gnd_stitch_vias(router_pads, field, max_total=10)
    planned_for_smd = [via for via in plan["vias"] if via.get("track")]
    assert planned_for_smd, "SMD GND pad should get a stitching via + track"
    assert any(via["via_type"] == 2 for via in plan["vias"])
    # All planned vias are inside the board and clear of foreign copper.
    for via in plan["vias"]:
        assert field.inside_board(via["x"], via["y"], 0)
        safe, _reason = field.via_safe(via["x"], via["y"], via["net"], (1, 2))
        assert safe
    # The through-hole GND pad is not stitched with a redundant via.
    assert not any(via.get("track") and abs(via["y"] + 600) < 5 for via in plan["vias"])


def test_stitch_for_unconnected_uses_drc_report() -> None:
    pads = [_raw_pad("GND", 300, -300, size=(40, 40), layers=(1,), ref="C1", number="2")]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    field = _field(router_pads)
    violations = [
        {"errorType": "No Connection", "obj1Type": "SMD Pad", "position": {"x": 300.0, "y": -300.0}},
        {"errorType": "No Connection", "obj1Type": "Copper Region(Filled)", "position": {"x": 700.0, "y": -700.0}},
    ]
    plan = pcb_power.plan_stitch_for_unconnected(violations, router_pads, field)
    assert len(plan["vias"]) == 2
    pad_via = next(via for via in plan["vias"] if via.get("track"))
    assert pad_via["track"]["net"] == "GND"
    island_via = next(via for via in plan["vias"] if not via.get("track"))
    assert abs(island_via["x"] - 700.0) < 0.01 and abs(island_via["y"] + 700.0) < 0.01
    assert island_via["reason"]


def test_stitch_for_unconnected_reports_unsafe_island() -> None:
    pads = [_raw_pad("SIG", 700, -700, size=(90, 90), ref="U1")]
    router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
    field = _field(router_pads)
    violations = [
        {"errorType": "No Connection", "obj1Type": "Copper Region(Filled)", "position": {"x": 700.0, "y": -700.0}}
    ]
    plan = pcb_power.plan_stitch_for_unconnected(violations, router_pads, field)
    assert plan["vias"] == []
    assert plan["unmatched"]
    assert "放不下" in plan["unmatched"][0]["reason"]


# ---------------------------------------------------------------------------
# Stackup
# ---------------------------------------------------------------------------
def test_stackup_plan_uses_real_active_layers() -> None:
    two = pcb_power.plan_stackup(2, [1, 2])
    assert two["effective_layers"] == 2 and two["gnd_plane_layers"] == []
    four = pcb_power.plan_stackup(4, [1, 2, 15, 16])
    assert four["effective_layers"] == 4
    assert four["route_layers"] == [1, 2]
    assert four["gnd_plane_layers"] == [15, 16]
    six = pcb_power.plan_stackup(6, [1, 2, 15, 16, 17, 18])
    assert six["effective_layers"] == 6
    assert six["gnd_plane_layers"] == [15, 16, 17, 18]
    fallback = pcb_power.plan_stackup(4, [1, 2])
    assert fallback["effective_layers"] == 2
    assert fallback["fell_back"] is True


def test_copper_layers_for_layer_ids() -> None:
    assert pcb_power.copper_layers_for(2) == [1, 2]
    assert pcb_power.copper_layers_for(4) == [1, 2, 15, 16]
    assert pcb_power.copper_layers_for(6) == [1, 2, 15, 16, 17, 18]


# ---------------------------------------------------------------------------
# Router contract changes
# ---------------------------------------------------------------------------
def test_router_reports_gnd_skipped() -> None:
    pads = [
        _raw_pad("GND", 100, -100),
        _raw_pad("GND", 300, -100),
        _raw_pad("SIG", 150, -300),
        _raw_pad("SIG", 350, -300),
    ]
    result = pcb_router.route_board(pads, 600, 600, x0=0, y0=-600)
    assert result["gnd_skipped"] is True
    assert result["poured_nets"] == ["GND"]
    assert "GND" not in result["routed_nets"]
    assert all(seg["net"] != "GND" for seg in result["segments"])
    assert result["stats"]["gnd_skipped"] is True
    assert result["stats"]["poured_nets_skipped"] == ["GND"]
    assert "铺铜" in result["poured_net_policy"]


def test_router_gnd_pads_are_still_obstacles() -> None:
    blocker = _raw_pad("GND", 300, -300, size=(120, 120))
    pads = [
        _raw_pad("SIG", 150, -300),
        _raw_pad("SIG", 450, -300),
        blocker,
    ]
    result = pcb_router.route_board(pads, 600, 600, x0=0, y0=-600)
    assert result["ok"] is True
    keep = pcb_router.CLEARANCE + pcb_router.TRACK_WIDTH / 2
    for seg in result["segments"]:
        steps = max(1, int(abs(seg["x2"] - seg["x1"]) + abs(seg["y2"] - seg["y1"])))
        for k in range(steps + 1):
            x = seg["x1"] + (seg["x2"] - seg["x1"]) * k / steps
            y = seg["y1"] + (seg["y2"] - seg["y1"]) * k / steps
            assert not (abs(x - 300) <= 60 + keep and abs(y + 300) <= 60 + keep)


def test_router_wide_net_width_is_used() -> None:
    pads = [
        _raw_pad("PWR", 150, -300),
        _raw_pad("PWR", 450, -300),
    ]
    result = pcb_router.route_board(
        pads, 600, 600, x0=0, y0=-600, net_widths={"PWR": 16.0}
    )
    assert result["ok"] is True
    widths = {round(seg["width"], 2) for seg in result["segments"]}
    assert 16.0 in widths, "the routed grid run of a wide net must use its width"
    # The last few mil from the pad centre stay a thin escape stub.
    assert widths <= {10.0, 16.0}
    assert result["stats"]["wide_net_count"] == 1
    assert result["stats"]["wide_nets_mil"] == {"pwr": 16.0}


def test_router_final_vias_keep_copper_spacing() -> None:
    # A wall forces vias; the final list must keep via-copper spacing.
    wall = []
    y = 40.0
    index = 0
    while y >= -1040.0:
        wall.append(_raw_pad(f"W{index}", 300.0, y, size=(40.0, 40.0), layers=(1,)))
        y -= 40.0
        index += 1
    pads = [_raw_pad("SIG", 150, -500), _raw_pad("SIG", 450, -500)] + wall
    result = pcb_router.route_board(pads, 1000, 1000, x0=0, y0=-1000)
    assert result["ok"] is True
    vias = result["vias"]
    assert vias
    for i, first in enumerate(vias):
        for second in vias[i + 1:]:
            distance = math.hypot(first["x"] - second["x"], first["y"] - second["y"])
            assert distance >= pcb_router.VIA_DIAMETER + pcb_router.CLEARANCE - 0.01
    assert result["stats"]["via_spacing_conflicts"] == 0


# ---------------------------------------------------------------------------
# Generator source contract (no auto-router; GND/pour/power wiring present)
# ---------------------------------------------------------------------------
def test_generator_uses_gnd_skip_pours_and_power_module() -> None:
    source = Path(eda_pcb.__file__).read_text(encoding="utf-8")
    for required in (
        "include_poured_nets=False",
        "pcb_PrimitivePour.create",
        "rebuildAllCopperRegions",
        "pcb_PrimitiveFill.create",
        "pcb_PrimitiveVia.create",
        "gnd_skipped",
        "allow_test_points",
        "TP_PAD_MIL",
        "setState_Hole(null)",
        "toAsync",
        "setState_Pad",
        "plan_power_fills",
        "plan_power_via_arrays",
        "plan_gnd_stitch_vias",
        "plan_stitch_for_unconnected",
        "preserveSilos",
    ):
        assert required in source, f"missing generator contract: {required}"
    for forbidden in ("startAutoRouting", "importAutoRouteJsonFile", "getAutoJobStatus", "autoRouting", "auto_route"):
        assert forbidden not in source


def test_power_module_is_pure_geometry() -> None:
    source = Path(pcb_power.__file__).read_text(encoding="utf-8")
    assert "eda." not in source.replace("eda_pcb", "")
    assert "pcb_Primitive" not in source
    assert "IPC" in source


def test_build_result_contract_fields_exist_in_source() -> None:
    source = Path(eda_pcb.__file__).read_text(encoding="utf-8")
    for key in (
        '"gnd_plan"',
        '"power_plan"',
        '"pcb_settings"',
        '"testpoints"',
        '"drc_stages"',
        '"drc_no_connection"',
    ):
        assert key in source, f"missing build-result field {key}"
