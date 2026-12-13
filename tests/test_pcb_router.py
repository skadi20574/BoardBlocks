from __future__ import annotations

import json
from pathlib import Path

from app import eda_pcb, pcb_router

BOARD = (-1968.5, 1968.5)  # height y from -1968.5 to 0


def _pad(net: str, x: float, y: float, layers=(1,), size=(30.0, 30.0), ref: str = "U1") -> dict:
    return {"net": net, "x": x, "y": y, "layers": list(layers), "size": list(size), "ref": ref}


def _route(pads: list[dict], width: float = 1968.5, height: float = 1968.5, **kwargs):
    return pcb_router.route_board(pads, width, height, x0=0.0, y0=-height, **kwargs)


def _segment_cells(seg: dict) -> list[tuple[float, float]]:
    """Sample points of a segment (every 1 mil) for obstacle checks."""
    steps = max(1, int(abs(seg["x2"] - seg["x1"]) + abs(seg["y2"] - seg["y1"])))
    return [
        (
            seg["x1"] + (seg["x2"] - seg["x1"]) * k / steps,
            seg["y1"] + (seg["y2"] - seg["y1"]) * k / steps,
        )
        for k in range(steps + 1)
    ]


def _inside_inflated_pad(x: float, y: float, pad: dict, keep: float) -> bool:
    size = pad.get("size") or [30.0, 30.0]
    hw, hh = abs(size[0]) / 2, abs(size[1]) / 2
    return abs(x - pad["x"]) <= hw + keep + 0.5 and abs(y - pad["y"]) <= hh + keep + 0.5


def _connected_geometry(pads: list[dict], segments: list[dict], vias: list[dict]) -> bool:
    """True when all pads of every routed net are joined by the geometry."""
    from collections import defaultdict

    nodes: dict[tuple[float, float, int], int] = {}
    parent: list[int] = []

    def node(key):
        key = (round(key[0], 2), round(key[1], 2), int(key[2]))
        if key not in nodes:
            nodes[key] = len(parent)
            parent.append(len(parent))
        return nodes[key]

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for seg in segments:
        union(
            node((seg["x1"], seg["y1"], seg["layer"])),
            node((seg["x2"], seg["y2"], seg["layer"])),
        )
    for via in vias:
        union(node((via["x"], via["y"], 1)), node((via["x"], via["y"], 2)))
    for pad in pads:
        for layer in pad["layers"]:
            assert any(
                abs(seg["x1"] - pad["x"]) < 0.01 and abs(seg["y1"] - pad["y"]) < 0.01 and seg["layer"] == layer
                for seg in segments
            ) or any(
                abs(seg["x2"] - pad["x"]) < 0.01 and abs(seg["y2"] - pad["y"]) < 0.01 and seg["layer"] == layer
                for seg in segments
            ), f"pad {pad['ref']} {pad['net']} at {pad['x']},{pad['y']} layer {layer} not touched by a track"
        union(node((pad["x"], pad["y"], pad["layers"][0])), node((pad["x"], pad["y"], pad["layers"][-1])))
    same_net: dict[str, list[dict]] = defaultdict(list)
    for pad in pads:
        same_net[pad["net"]].append(pad)
    for net, net_pads in same_net.items():
        roots = {find(node((p["x"], p["y"], p["layers"][0]))) for p in net_pads}
        if len(roots) > 1:
            return False
    return True


def test_router_connects_two_pads_on_one_layer() -> None:
    pads = [
        _pad("SIG", 200.0, -200.0),
        _pad("SIG", 600.0, -200.0),
    ]
    result = _route(pads)
    assert result["ok"] is True
    assert result["engine"] == "agent"
    assert result["routed_nets"] == ["SIG"]
    assert result["failed_nets"] == []
    assert result["vias"] == []
    assert {seg["layer"] for seg in result["segments"]} == {1}
    assert _connected_geometry(pads, result["segments"], result["vias"]) is True
    assert all(seg["width"] == pcb_router.TRACK_WIDTH for seg in result["segments"])


def test_router_routes_around_foreign_pad() -> None:
    blocker = _pad("BLOCK", 400.0, -200.0, size=(120.0, 120.0))
    pads = [
        _pad("SIG", 200.0, -200.0),
        _pad("SIG", 600.0, -200.0),
        blocker,
    ]
    result = _route(pads)
    assert result["ok"] is True
    keep = pcb_router.CLEARANCE + pcb_router.TRACK_WIDTH / 2
    for seg in result["segments"]:
        assert seg["net"] == "SIG"
        for x, y in _segment_cells(seg):
            assert not _inside_inflated_pad(x, y, blocker, keep), "track crossed the foreign pad keepout"
    # A straight 400 mil track is impossible: the detour must be longer.
    length = sum(abs(s["x2"] - s["x1"]) + abs(s["y2"] - s["y1"]) for s in result["segments"])
    assert length > 400.0


def test_router_uses_vias_when_one_layer_is_walled() -> None:
    wall = []
    y = 20.0
    index = 0
    while y >= -1980.0:
        wall.append(_pad(f"W{index}", 400.0, y, size=(40.0, 40.0)))
        y -= 40.0
        index += 1
    pads = [
        _pad("SIG", 200.0, -400.0),
        _pad("SIG", 600.0, -400.0),
    ] + wall
    result = _route(pads)
    assert result["ok"] is True
    assert len(result["vias"]) >= 2
    assert {via["net"] for via in result["vias"]} == {"SIG"}
    assert {seg["layer"] for seg in result["segments"]} == {1, 2}
    assert _connected_geometry(pads[:2], result["segments"], result["vias"]) is True


def test_router_reports_failed_net_and_keeps_routing_others() -> None:
    # A sealed box of foreign copper around one pad: the net cannot escape.
    walls = [
        _pad("WA", 500.0, -400.0, layers=(1, 2), size=(400.0, 40.0)),
        _pad("WB", 500.0, -600.0, layers=(1, 2), size=(400.0, 40.0)),
        _pad("WC", 400.0, -500.0, layers=(1, 2), size=(40.0, 400.0)),
        _pad("WD", 600.0, -500.0, layers=(1, 2), size=(40.0, 400.0)),
    ]
    pads = [
        _pad("TRAPPED", 500.0, -500.0),
        _pad("TRAPPED", 500.0, -900.0),
        _pad("GOOD", 300.0, -800.0),
        _pad("GOOD", 900.0, -800.0),
    ] + walls
    result = _route(pads)
    assert "TRAPPED" in [item["net"] for item in result["failed_nets"]]
    assert "GOOD" in result["routed_nets"]
    assert result["ok"] is False  # honest: some nets failed
    failed = next(item for item in result["failed_nets"] if item["net"] == "TRAPPED")
    assert failed["reason"]


def test_router_skips_gnd_pour_net_and_handles_multipad_net() -> None:
    pads = [
        _pad("GND", 100.0, -100.0),
        _pad("GND", 300.0, -100.0),
        _pad("MULTI", 400.0, -300.0),
        _pad("MULTI", 800.0, -300.0),
        _pad("MULTI", 800.0, -700.0),
        _pad("MULTI", 400.0, -700.0),
    ]
    result = _route(pads)
    assert "GND" not in result["routed_nets"]
    assert all(seg["net"] != "GND" for seg in result["segments"])
    assert "MULTI" in result["routed_nets"]
    assert _connected_geometry([p for p in pads if p["net"] == "MULTI"], result["segments"], result["vias"]) is True


def test_router_can_route_gnd_when_pour_cannot_fill() -> None:
    pads = [
        _pad("GND", 200.0, -200.0),
        _pad("GND", 500.0, -200.0),
    ]
    result = _route(pads, include_poured_nets=True)
    assert "GND" in result["routed_nets"]
    assert result["failed_nets"] == []
    assert all(seg["net"] == "GND" for seg in result["segments"])


def test_router_is_deterministic() -> None:
    pads = [
        _pad("A", 200.0, -300.0),
        _pad("A", 700.0, -300.0),
        _pad("B", 300.0, -500.0),
        _pad("B", 600.0, -500.0),
    ]
    first = _route(pads)
    second = _route(pads)
    assert json.dumps(first["segments"], sort_keys=True) == json.dumps(second["segments"], sort_keys=True)
    assert json.dumps(first["vias"], sort_keys=True) == json.dumps(second["vias"], sort_keys=True)


def test_router_report_contract() -> None:
    pads = [_pad("A", 200.0, -200.0), _pad("A", 500.0, -200.0)]
    result = _route(pads)
    for key in ("engine", "segments", "vias", "routed_nets", "failed_nets", "route_log", "stats"):
        assert key in result
    assert result["engine"] == "agent"
    assert isinstance(result["route_log"], list) and result["route_log"]
    stats = result["stats"]
    assert stats["nets_routed"] == 1
    assert stats["nets_failed"] == 0
    assert stats["grid_mil"] == pcb_router.GRID
    assert stats["segments"] == len(result["segments"])
    assert stats["vias"] == len(result["vias"])


def test_pcb_generator_does_not_use_eda_autorouting() -> None:
    source = Path(eda_pcb.__file__).read_text(encoding="utf-8")
    for forbidden in (
        "startAutoRouting",
        "importAutoRouteJsonFile",
        "getAutoJobStatus",
        "autoRouting",
        "auto_route",
    ):
        assert forbidden not in source, f"EDA autorouter hook {forbidden!r} is still referenced"
    # The agent route primitives must be the only way tracks/vias are created.
    assert "pcb_PrimitiveLine.create" in source
    assert "pcb_PrimitiveVia.create" in source
    assert "pcb_router.route_board" in source
    assert '"route_engine": "agent"' in source
    for key in ("routed_nets", "failed_nets", "route_log"):
        assert key in source


def test_pcb_router_source_is_agent_astar() -> None:
    source = Path(pcb_router.__file__).read_text(encoding="utf-8")
    assert "A*" in source or "heapq" in source
    assert "via" in source
    assert "startAutoRouting" not in source
    assert "pcb_Document" not in source  # router stays pure geometry, no EDA calls


def test_merge_collinear_merges_same_net_overlaps() -> None:
    merged = pcb_router._merge_collinear(
        [
            {"net": "A", "layer": 1, "x1": 0.0, "y1": -100.0, "x2": 100.0, "y2": -100.0, "width": 10.0},
            {"net": "A", "layer": 1, "x1": 60.0, "y1": -100.0, "x2": 160.0, "y2": -100.0, "width": 10.0},
            {"net": "B", "layer": 1, "x1": 0.0, "y1": -100.0, "x2": 100.0, "y2": -100.0, "width": 10.0},
            {"net": "A", "layer": 2, "x1": 0.0, "y1": -100.0, "x2": 100.0, "y2": -100.0, "width": 10.0},
            {"net": "A", "layer": 1, "x1": 200.0, "y1": -100.0, "x2": 210.0, "y2": -90.0, "width": 10.0},
        ]
    )
    a_layer1 = [
        s
        for s in merged
        if s["net"] == "A" and s["layer"] == 1 and abs(s["y1"] + 100) < 0.01 and abs(s["y2"] + 100) < 0.01
    ]
    lengths = sorted((round(abs(s["x2"] - s["x1"]), 2) for s in a_layer1))
    # Overlapping A tracks on layer 1 collapse to their 160 mil union.
    assert sum(lengths) == 160.0
    # Other nets/layers/diagonal stubs are untouched.
    assert len([s for s in merged if s["net"] == "B"]) == 1
    assert len([s for s in merged if s["net"] == "A" and s["layer"] == 2]) == 1
    assert len([s for s in merged if abs(s["x2"] - s["x1"]) > 0.01 and abs(s["y2"] - s["y1"]) > 0.01]) == 1


def test_route_settings_follow_real_drc_rules() -> None:
    mm = 1.0 / 39.37007874
    settings = eda_pcb._route_settings(
        {
            "spacing_mm": {
                "Track|Track": 0.10199878,
                "SMD Pad|Track": 0.15200122,
                "Board Outline|Track": 0.29972,
            },
            "track_default_mm": 0.254,
            "via_outer_default_mm": 0.61000132,
            "via_inner_default_mm": 0.30499812,
        }
    )
    # Fine-pitch boards use a 6 mil floor; the real pad rule + margin still wins.
    assert settings["clearance_mil"] >= 8.0
    assert settings["edge_margin_mil"] >= 0.29972 * 39.37007874
    assert settings["track_width_mil"] >= 10.0
    assert settings["via_diameter_mil"] >= 24.0
    assert settings["via_hole_mil"] >= 12.0
    assert abs(settings["via_diameter_mil"] - 0.61000132 * 39.37007874) < 0.01
    # Even a permissive rule set keeps the deterministic defaults as floor.
    base = eda_pcb._route_settings(None)
    assert base["clearance_mil"] == eda_pcb.CLEARANCE_MIL
    assert base["grid_mil"] == eda_pcb.GRID_MIL
    assert base["stub_width_mil"] <= base["track_width_mil"]
    assert base["stub_width_mil"] >= 6.0
    assert mm > 0
