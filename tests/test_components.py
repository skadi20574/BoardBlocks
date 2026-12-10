from __future__ import annotations

from app.components import (
    bom_csv,
    netlist,
    schematic_checks,
    select_components,
    selection_from_design,
)
from app.demo import parse_spec
from app.prompts import for_stage


def test_selection_and_netlist() -> None:
    spec = parse_spec("ESP32-S3 I2C OLED 蜂鸣器 LED 按键 50x50")
    selection = select_components(spec)
    assert len(selection["components"]) >= 20
    assert selection["mcu"]["mpn"] == "ESP32-S3-WROOM-1-N8R8"
    net = netlist(selection)
    names = {n["name"] for n in net["nets"]}
    assert {"3V3", "GND", "VBUS", "I2C_SCL", "I2C_SDA"}.issubset(names)
    checks = schematic_checks(selection, net)
    assert checks["state"] in {"pass", "warn"}
    assert any(c["name"] == "i2c_nets" for c in checks["checks"])
    assert "Ref,Value,MPN" in bom_csv(selection)


def test_model_design_becomes_netlist_without_catalog_whitelist() -> None:
    design = {
        "components": [
            {"ref": "U1", "mpn": "AT89C51", "category": "MCU", "package": "DIP-40", "qty": 1},
            {"ref": "U2", "mpn": "DS1302", "category": "RTC", "package": "DIP-8", "qty": 1},
            {"ref": "TP1", "mpn": "TP", "category": "TestPoint", "package": "1mm", "qty": 1},
        ],
        "nets": [
            {"name": "5V", "pins": ["U1.VCC", "U2.VCC", "TP1.1"]},
            {"name": "GND", "pins": ["U1.GND", "U2.GND"]},
            {"name": "RTC_IO", "pins": ["U1.P3.6", "U2.IO"]},
        ],
    }
    selection = selection_from_design(design)
    net = netlist(selection)
    assert len(selection["components"]) == 3
    assert {n["name"] for n in net["nets"]} >= {"5V", "GND", "RTC_IO"}
    checks = schematic_checks(selection, net)
    assert any(c["name"] == "rtc" and c["status"] == "pass" for c in checks["checks"])


def test_stage_prompt_is_stage_specific() -> None:
    assert "器件选型" in for_stage("sourcing")
    assert "原理图审查" in for_stage("schematic")
    assert "需求" in for_stage("intake")
