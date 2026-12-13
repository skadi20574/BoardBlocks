from __future__ import annotations

from app import board_outline


def test_natural_language_rounded_board_and_m3_holes() -> None:
    parsed = board_outline.parse_natural(
        "正方形 50×50mm，圆角半径 5mm；距边角 5mm 打 4 个 M3 金属化螺丝孔"
    )
    assert parsed["ok"] is True
    geom = parsed["geometry"]
    assert geom["shape"] == "rounded_rect"
    assert geom["width"] == 50
    assert geom["height"] == 50
    assert geom["corner_radius"] == 5
    assert len(geom["holes"]) == 4
    hole = geom["holes"][0]
    assert hole["drill"] == 3.2
    assert hole["pad"] == round(3.2 * 1.2, 3)
    assert hole["plated"] is True
    assert "<svg" in parsed["preview_svg"]


def test_missing_size_is_not_guessed() -> None:
    parsed = board_outline.parse_natural("做一个圆角板子，放四个 M3 孔")
    assert parsed["ok"] is False
    assert "BOARD_SIZE_MISSING" in parsed["warnings"]
    assert parsed["geometry"] is None


def test_corner_radius_is_clamped_and_reported() -> None:
    parsed = board_outline.parse_natural("矩形 20x10mm，圆角半径 20mm")
    assert parsed["geometry"]["corner_radius"] == 5
    assert "CORNER_RADIUS_TOO_LARGE" in parsed["warnings"]


def test_normalize_outline_requires_positive_geometry() -> None:
    assert board_outline.normalize_outline(None) is None
    assert board_outline.normalize_outline({"geometry": {"width": 0, "height": 50}}) is None
    norm = board_outline.normalize_outline({
        "ok": True, "confirmed": True, "source": "natural", "text": "x",
        "geometry": {"width": 50, "height": 50, "corner_radius": 0, "holes": []},
    })
    assert norm and norm["confirmed"] is True
    assert norm["geometry"]["width"] == 50
