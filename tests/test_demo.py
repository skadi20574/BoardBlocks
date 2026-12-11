from __future__ import annotations

import pytest

from app.demo import build_artifacts, make_project_payload, parse_spec


def _devices(spec: dict) -> str:
    return " ".join(str(item.get("device") or "") for item in spec.get("io") or [])


def test_parse_esp32_board() -> None:
    spec = parse_spec("ESP32-S3 I2C OLED 蜂鸣器 LED 按键 50x40mm 2层")
    assert spec["mcu"]["part"].startswith("ESP32-S3")
    assert spec["board"]["width"] == 50
    assert spec["board"]["height"] == 40
    assert len(spec["board"]["holes"]) == 4
    assert len(spec["board"]["slots"]) == 1
    devices = _devices(spec)
    assert "显示模块" in devices
    assert "蜂鸣器" in devices
    assert "LED" in devices
    assert "按键" in devices
    assert spec["plan_status"] == "DEMO_FALLBACK"


def test_parse_at89c51_fallback_does_not_invent_peripherals() -> None:
    spec = parse_spec("做一块以at89c51为主控的开发板，实现万年历以及闹钟秒表等功能")
    assert spec["mcu"]["part"] == "AT89C51"
    assert spec["mcu"]["supply"] == "5V"
    assert spec["plan_status"] == "NEEDS_MODEL_PLAN"
    devices = _devices(spec)
    # The request implies a time base, but it never asked for DS1302/LCD/keys or
    # a buzzer; the fallback must not put those fixed parts on the board.
    for forbidden in ("DS1302", "LCD1602", "按键", "蜂鸣器", "LED", "屏幕"):
        assert forbidden not in devices
    assert "RTC" in devices
    assert spec["power"]["rails"][0]["name"] == "5V"
    assert all(tp["id"] in {"TP1", "TP2", "TP3"} for tp in spec["testpoints"])


def test_parse_minimal_esp32_needs_a_model_plan() -> None:
    spec = parse_spec("ESP32-S3 最小系统板 50x50mm")
    assert spec["io"] == []
    assert spec["plan_status"] == "NEEDS_MODEL_PLAN"
    with pytest.raises(ValueError, match="NEEDS_MODEL_PLAN"):
        build_artifacts(spec)


def test_parse_stm32_and_defaults() -> None:
    spec = parse_spec("STM32 最小系统板，USB-C 供电，两个 LED")
    assert spec["mcu"]["part"] == "STM32F103C8T6"
    assert spec["board"]["width"] == 50
    assert spec["board"]["layers"] == 2
    assert _devices(spec).count("LED") == 1
    assert "蜂鸣器" not in _devices(spec)


def test_fallback_bom_keeps_only_requested_led() -> None:
    spec = parse_spec("ESP32-S3 只要一个状态 LED，50x50")
    artifacts = build_artifacts(spec)
    selection = next(a for a in artifacts["sourcing"] if a["id"] == "selection_json")["content"]
    refs = {c["ref"] for c in selection["components"]}
    assert "D2" in refs  # LED
    assert "BZ1" not in refs
    assert "SW1" not in refs
    assert "J2" not in refs
    assert not any("蜂鸣器" in str(a.get("content")) for a in artifacts["sourcing"] if a["id"] == "sourcing_bom")


def test_artifacts_cover_all_stages() -> None:
    spec = parse_spec("ESP32-S3 I2C OLED 蜂鸣器 LED 按键 50x50")
    artifacts = build_artifacts(spec)
    assert set(artifacts) == {
        "intake",
        "mcu",
        "io",
        "power",
        "sourcing",
        "schematic",
        "pcb",
        "fab",
        "bringup",
    }
    assert any(a["kind"] == "csv" for a in artifacts["sourcing"])
    assert any(a["kind"] == "json" and "netlist" in a["name"] for a in artifacts["schematic"])
    assert any(a["kind"] == "svg" and "P0 PREVIEW" in a["content"] for a in artifacts["pcb"])


def test_completed_payload() -> None:
    payload = make_project_payload("prj_test", "test", "beginner", "ESP32-S3 I2C OLED")
    assert payload["status"] == "done"
    assert len(payload["stages"]) == 9
    assert all(stage["status"] == "done" for stage in payload["stages"])
    assert sum(len(v) for v in payload["artifacts"].values()) > 0
