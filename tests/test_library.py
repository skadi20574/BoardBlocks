from __future__ import annotations

from app.eda_library import _normalize


def test_lcd1602_is_found_as_module_alternative() -> None:
    rows = [
        {
            "name": "LCM1602K-NSW-BBW",
            "supplierId": "C83275",
            "package": "MODULE-TH_LCM1602K",
            "description": "LCD 5V 字符显示",
        }
    ]
    result = _normalize(rows, "LCD1602A", "")
    assert result["status"] == "alternative"
    assert result["alternatives"][0]["supplierId"] == "C83275"


def test_at89_alternatives_are_not_random_parts() -> None:
    rows = [
        {"name": "AT89C2051-24PU", "supplierId": "C5363", "package": "DIP-20", "description": ""},
        {"name": "0603WAF1602T5E", "supplierId": "C4210", "package": "R0603", "description": "16k resistor"},
    ]
    result = _normalize(rows, "AT89C51-24PU", "")
    assert result["status"] == "alternative"
    assert [r["name"] for r in result["alternatives"]] == ["AT89C2051-24PU"]


def test_ds1302_exact_match() -> None:
    result = _normalize(
        [{"name": "DS1302+", "supplierId": "C14785", "package": "DIP-8", "description": ""}],
        "DS1302+",
        "",
    )
    assert result["status"] == "found"
    assert result["match"]["supplierId"] == "C14785"
