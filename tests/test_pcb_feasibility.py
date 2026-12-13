from __future__ import annotations

from app import pcb_feasibility


def _comp(ref: str, package: str, category: str = "ic", qty: int = 1, mpn: str = "") -> dict:
    return {"ref": ref, "package": package, "category": category, "qty": qty, "mpn": mpn}


def test_2_layer_is_default_for_moderate_board() -> None:
    spec = {
        "board": {"width": 50, "height": 50},
        "design": {
            "components": [_comp("U1", "LQFP-44", "MCU"), _comp("C1", "0603", "capacitor")],
            "nets": [{"name": "5V", "pins": []}, {"name": "GND", "pins": []}],
        },
    }
    r = pcb_feasibility.evaluate(spec)
    assert r["recommended"]["layers"] == 2
    assert "2 层" in r["cost_note"]


def test_ddr_forces_multilayer() -> None:
    spec = {
        "board": {"width": 50, "height": 50},
        "design": {
            "components": [_comp("U1", "LQFP-144", "MCU"), _comp("U2", "BGA-96", "DDR")],
            "nets": [{"name": "DDR_DQ0", "pins": []}, {"name": "DDR_CK", "pins": []}],
        },
    }
    r = pcb_feasibility.evaluate(spec)
    assert r["recommended"]["layers"] >= 4
    assert any("DDR" in x for x in r["reasons"])


def test_dense_board_recommends_larger_outline() -> None:
    spec = {
        "board": {"width": 30, "height": 30},
        "design": {
            "components": [_comp(f"U{i}", "LQFP-44", "MCU") for i in range(12)],
            "nets": [{"name": f"N{i}", "pins": []} for i in range(30)],
        },
    }
    r = pcb_feasibility.evaluate(spec)
    assert r["recommended"]["width"] >= 30
    assert r["recommended"]["height"] >= 30
    assert r["warnings"]
