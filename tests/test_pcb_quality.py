from __future__ import annotations

from app import pcb_quality


def test_quality_scores_edges_alignment_and_drc() -> None:
    q = pcb_quality.evaluate(
        [
            {"designator": "U1", "x": 25, "y": 25, "rotation": 0},
            {"designator": "J1", "x": 48, "y": 25, "rotation": 0},
            {"designator": "TP1", "x": 10, "y": 45, "rotation": 0},
            {"designator": "TP2", "x": 20, "y": 45, "rotation": 0},
            {"designator": "C1", "x": 24, "y": 22, "rotation": 90},
        ],
        board={"width": 50, "height": 50},
        outline={"geometry": {"width": 50, "height": 50, "holes": [
            {"x": 5, "y": 5}, {"x": 45, "y": 5}, {"x": 45, "y": 45}, {"x": 5, "y": 45}
        ]}},
        tracks=100, vias=10, teardrops=4, pours=2, drc_count=0,
        routed_nets=10, total_nets=10,
    )
    assert q["schema"] == "boardblocks/pcb-quality/v1"
    assert q["grade"] in {"A", "B"}
    assert q["ok"] is True
    keys = {f["key"] for f in q["findings"]}
    assert {"connector_edges", "alignment", "testpoint_row", "teardrops", "drc"} <= keys


def test_quality_penalizes_missing_teardrops_and_drc() -> None:
    q = pcb_quality.evaluate(
        [{"designator": "U1", "x": 10, "y": 10, "rotation": 37}],
        board={"width": 50, "height": 50}, tracks=0, vias=0, teardrops=0,
        pours=0, drc_count=3, routed_nets=0, total_nets=2,
    )
    assert q["ok"] is False
    assert q["grade"] in {"C", "D"}
    assert any(f["key"] == "drc" and f["score"] == 0 for f in q["findings"])
