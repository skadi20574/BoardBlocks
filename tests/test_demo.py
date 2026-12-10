from __future__ import annotations

from app.demo import build_artifacts, make_project_payload, parse_spec


def test_parse_esp32_board() -> None:
    spec = parse_spec("ESP32-S3 I2C OLED 蜂鸣器 LED 按键 50x40mm 2层")
    assert spec["mcu"]["part"].startswith("ESP32-S3")
    assert spec["board"]["width"] == 50
    assert spec["board"]["height"] == 40
    assert len(spec["board"]["holes"]) == 4
    assert len(spec["board"]["slots"]) == 1
    assert any(item["interface"] == "I2C" for item in spec["io"])


def test_parse_at89c51_fallback() -> None:
    spec = parse_spec("做一块以at89c51为主控的开发板，实现万年历以及闹钟秒表等功能")
    assert spec["mcu"]["part"] == "AT89C51"
    assert spec["mcu"]["supply"] == "5V"
    assert any("DS1302" in item["device"] for item in spec["io"])
    assert any("LCD1602" in item["device"] for item in spec["io"])
    assert spec["power"]["rails"][0]["name"] == "5V"


def test_parse_stm32_and_defaults() -> None:
    spec = parse_spec("STM32 最小系统板，USB-C 供电，两个 LED")
    assert spec["mcu"]["part"] == "STM32F103C8T6"
    assert spec["board"]["width"] == 50
    assert spec["board"]["layers"] == 2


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
