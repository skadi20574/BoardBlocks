from __future__ import annotations

import csv
import io
from html import escape
from typing import Any

# A small, explicit catalog. Items with verified=True have a known LCSC /
# manufacturer reference and an accessible datasheet. Items with verified=False
# are deliberate "needs review" placeholders; the agent must not present them as
# fully validated.
CATALOG: dict[str, dict[str, Any]] = {
    "AT89C51": {
        "mpn": "AT89C51-24PU",
        "manufacturer": "Microchip / Atmel",
        "lcsc": "",
        "package": "DIP-40",
        "category": "MCU",
        "verified": False,
        "datasheet_url": "https://www.microchip.com/en-us/product/AT89C51",
        "pins": {
            "VCC": "5V",
            "GND": "GND",
            "RST": "RST",
            "XTAL1": "XTAL1",
            "XTAL2": "XTAL2",
            "EA": "5V",
            "P0.0": "LCD_D0",
            "P0.1": "LCD_D1",
            "P0.2": "LCD_D2",
            "P0.3": "LCD_D3",
            "P0.4": "LCD_D4",
            "P0.5": "LCD_D5",
            "P0.6": "LCD_D6",
            "P0.7": "LCD_D7",
            "P1.0": "KEY1",
            "P1.1": "KEY2",
            "P1.2": "KEY3",
            "P1.3": "KEY4",
            "P2.0": "BUZZER_CTRL",
            "P2.1": "LED_CTRL",
            "P3.0": "UART_RX",
            "P3.1": "UART_TX",
            "P3.5": "DS1302_CE",
            "P3.6": "DS1302_IO",
            "P3.7": "DS1302_CLK",
        },
    },
    "ESP32-S3-WROOM-1-N8R8": {
        "mpn": "ESP32-S3-WROOM-1-N8R8",
        "manufacturer": "Espressif",
        "lcsc": "C2913201",
        "package": "Module",
        "category": "MCU",
        "verified": True,
        "datasheet_url": "https://documentation.espressif.com/esp32-s3-wroom-1_wroom-1u_datasheet_en.pdf",
        "pins": {
            "3V3": "3V3",
            "GND": "GND",
            "EN": "EN",
            "IO4": "I2C_SCL",
            "IO5": "I2C_SDA",
            "IO6": "BUZZER_CTRL",
            "IO7": "LED_CTRL",
            "IO8": "KEY1",
            "IO9": "KEY2",
            "TXD": "UART_TX",
            "RXD": "UART_RX",
            "BOOT": "BOOT",
        },
    },
    "STM32F103C8T6": {
        "mpn": "STM32F103C8T6",
        "manufacturer": "STMicroelectronics",
        "lcsc": "C8734",
        "package": "LQFP-48",
        "category": "MCU",
        "verified": False,
        "datasheet_url": "https://www.st.com/resource/en/datasheet/stm32f103c8.pdf",
        "pins": {
            "3V3": "3V3",
            "GND": "GND",
            "NRST": "NRST",
            "PB6": "I2C_SCL",
            "PB7": "I2C_SDA",
            "PA0": "KEY1",
            "PA1": "KEY2",
            "PA8": "LED_CTRL",
            "PA9": "UART_TX",
            "PA10": "UART_RX",
            "BOOT0": "BOOT",
        },
    },
    "AMS1117-3.3": {
        "mpn": "AMS1117-3.3",
        "manufacturer": "AMS / UMW",
        "lcsc": "C6186",
        "package": "SOT-223",
        "category": "LDO",
        "verified": True,
        "datasheet_url": "https://www.umw-ic.com/static/pdf/12cf597ee1853984ec69a12a52a042b3.pdf",
        "pins": {"VI": "VBUS_PROT", "VO": "3V3", "GND": "GND"},
    },
    "USB-C-16P": {
        "mpn": "USB-C 16P SMD",
        "manufacturer": "Generic",
        "lcsc": "C165948",
        "package": "SMD-16P",
        "category": "Connector",
        "verified": False,
        "datasheet_url": "",
        "pins": {"VBUS": "VBUS", "GND": "GND", "CC1": "CC1", "CC2": "CC2"},
    },
    "R-0603-1K": {
        "mpn": "0603WAF1001T5E",
        "manufacturer": "UNI-ROYAL",
        "lcsc": "C21190",
        "package": "0603",
        "category": "Resistor",
        "verified": True,
        "datasheet_url": "https://atta.szlcsc.com/upload/public/pdf/source/20170920/C21190_1505887441885980538.pdf",
        "pins": {"1": "", "2": ""},
    },
    "R-0603-4K7": {
        "mpn": "0603WAF4701T5E",
        "manufacturer": "UNI-ROYAL",
        "lcsc": "",
        "package": "0603",
        "category": "Resistor",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "R-0603-10K": {
        "mpn": "0603WAF1002T5E",
        "manufacturer": "UNI-ROYAL",
        "lcsc": "",
        "package": "0603",
        "category": "Resistor",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "R-0603-0R": {
        "mpn": "0603 0Ω jumper",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "0603",
        "category": "Jumper",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "C-0603-100N": {
        "mpn": "0603B104K500NT",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "0603",
        "category": "Capacitor",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "C-0805-10U": {
        "mpn": "0805 10uF 25V",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "0805",
        "category": "Capacitor",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "LED-0603-RED": {
        "mpn": "0603 red LED",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "0603",
        "category": "LED",
        "verified": False,
        "datasheet_url": "",
        "pins": {"A": "", "K": ""},
    },
    "BUZZER-12MM": {
        "mpn": "12mm active buzzer 3.3V",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "THT-12mm",
        "category": "Buzzer",
        "verified": False,
        "datasheet_url": "",
        "pins": {"+": "", "-": ""},
    },
    "S8050": {
        "mpn": "S8050 NPN",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "SOT-23",
        "category": "Transistor",
        "verified": False,
        "datasheet_url": "",
        "pins": {"B": "", "C": "", "E": ""},
    },
    "1N4148": {
        "mpn": "1N4148W",
        "manufacturer": "Vishay",
        "lcsc": "",
        "package": "SOD-123",
        "category": "Diode",
        "verified": False,
        "datasheet_url": "https://www.vishay.com/docs/81857/1n4148.pdf",
        "pins": {"A": "", "K": ""},
    },
    "SW-3X4": {
        "mpn": "3×4mm tactile switch",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "SMD-3x4",
        "category": "Switch",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": "", "2": ""},
    },
    "TP-1MM": {
        "mpn": "1.0mm test point",
        "manufacturer": "Generic",
        "lcsc": "",
        "package": "THT-1.0mm",
        "category": "TestPoint",
        "verified": False,
        "datasheet_url": "",
        "pins": {"1": ""},
    },
}


def _part(key: str) -> dict[str, Any]:
    return {"key": key, **CATALOG[key]}


def _add(
    rows: list[dict[str, Any]],
    ref: str,
    key: str,
    qty: int,
    reason: str,
    value: str = "",
    nets: dict[str, str] | None = None,
) -> dict[str, Any]:
    part = _part(key)
    row = {
        "ref": ref,
        "mpn": part["mpn"],
        "manufacturer": part["manufacturer"],
        "lcsc": part["lcsc"] or "待绑定",
        "package": part["package"],
        "category": part["category"],
        "qty": qty,
        "value": value or part.get("value", ""),
        "reason": reason,
        "verified": bool(part.get("verified")),
        "datasheet_url": part.get("datasheet_url", ""),
        "datasheet_status": "pending" if part.get("datasheet_url") else "missing",
        "datasheet_facts": [],
        "pins": [{"name": k, "net": (nets or part.get("pins", {})).get(k, "")} for k in part.get("pins", {})],
    }
    rows.append(row)
    return row


def select_components(spec: dict[str, Any]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    mcu_key = spec["mcu"]["part"]
    if mcu_key not in CATALOG:
        mcu_key = "ESP32-S3-WROOM-1-N8R8"
    mcu = _add(rows, "U1", mcu_key, 1, "主控/模组；按 MCU Adapter 资料选择", spec["mcu"]["part"])

    ldo = _add(rows, "U2", "AMS1117-3.3", 1, "USB-C 5V 输入，3.3V/300mA 预算")
    usb = _add(rows, "J1", "USB-C-16P", 1, "5V 输入与下载/调试")
    _add(rows, "F1", "R-0603-0R", 1, "输入保护占位；量产按保险丝规格替换", "0Ω / fuse placeholder")
    _add(rows, "C1", "C-0805-10U", 1, "USB-C 输入储能")
    _add(rows, "C2", "C-0603-100N", 1, "USB-C 输入高频去耦")
    _add(rows, "C3", "C-0603-100N", 1, "LDO 输出高频去耦")
    _add(rows, "C4", "C-0805-10U", 1, "3V3 主轨储能")
    _add(rows, "R1", "R-0603-10K", 1, "EN 上拉")
    _add(rows, "R2", "R-0603-10K", 1, "BOOT 下拉")
    _add(rows, "R3", "R-0603-4K7", 1, "I2C SCL 上拉")
    _add(rows, "R4", "R-0603-4K7", 1, "I2C SDA 上拉")
    _add(rows, "J2", "SW-3X4", 1, "I2C 外设接口占位（实际用 1×4 排针）", "1×4 header")
    _add(rows, "BZ1", "BUZZER-12MM", 1, "有源蜂鸣器，低边驱动")
    _add(rows, "Q1", "S8050", 1, "蜂鸣器低边开关")
    _add(rows, "R5", "R-0603-1K", 1, "蜂鸣器基极限流")
    _add(rows, "D1", "1N4148", 1, "蜂鸣器续流")
    _add(rows, "D2", "LED-0603-RED", 1, "状态指示")
    _add(rows, "R6", "R-0603-1K", 1, "LED 限流")
    _add(rows, "SW1", "SW-3X4", 1, "用户按键 1")
    _add(rows, "SW2", "SW-3X4", 1, "用户按键 2")
    _add(rows, "R7", "R-0603-10K", 1, "按键 1 上拉")
    _add(rows, "R8", "R-0603-10K", 1, "按键 2 上拉")
    _add(rows, "TP1", "TP-1MM", 1, "VBUS 测试点")
    _add(rows, "TP2", "TP-1MM", 1, "3V3 测试点")
    _add(rows, "TP3", "TP-1MM", 1, "GND 测试点")
    _add(rows, "TP4", "TP-1MM", 1, "SDA 测试点")
    _add(rows, "TP5", "TP-1MM", 1, "SCL 测试点")
    _add(rows, "TP6", "TP-1MM", 1, "EN/复位测试点")
    _add(rows, "JP1", "R-0603-0R", 1, "I2C 总线隔离")
    _add(rows, "JP2", "R-0603-0R", 1, "3V3 电流测量/隔离")
    _add(rows, "JP3", "R-0603-0R", 1, "蜂鸣器调试隔离")
    _add(rows, "JP4", "R-0603-0R", 1, "LED 调试隔离")

    # Assign logical nets. These are intentionally logical, not physical pin
    # numbers; physical pin mapping is an MCU Adapter responsibility.
    net_map = {
        "U1": {
            "3V3": "3V3",
            "GND": "GND",
            "EN": "EN",
            "IO4": "I2C_SCL",
            "IO5": "I2C_SDA",
            "IO6": "BUZZER_CTRL",
            "IO7": "LED_CTRL",
            "IO8": "KEY1",
            "IO9": "KEY2",
            "TXD": "UART_TX",
            "RXD": "UART_RX",
            "BOOT": "BOOT",
        },
        "U2": {"VI": "VBUS_PROT", "VO": "3V3", "GND": "GND"},
        "J1": {"VBUS": "VBUS", "GND": "GND", "CC1": "CC1", "CC2": "CC2"},
        "C1": {"1": "VBUS", "2": "GND"},
        "C2": {"1": "VBUS", "2": "GND"},
        "C3": {"1": "3V3", "2": "GND"},
        "C4": {"1": "3V3", "2": "GND"},
        "R1": {"1": "3V3", "2": "EN"},
        "R2": {"1": "BOOT", "2": "GND"},
        "R3": {"1": "3V3", "2": "I2C_SCL"},
        "R4": {"1": "3V3", "2": "I2C_SDA"},
        "J2": {"1": "3V3", "2": "GND"},
        "BZ1": {"+": "3V3", "-": "BUZZER_NEG"},
        "Q1": {"B": "BUZZER_BASE", "C": "BUZZER_NEG", "E": "GND"},
        "R5": {"1": "BUZZER_CTRL", "2": "BUZZER_BASE"},
        "D1": {"A": "BUZZER_NEG", "K": "3V3"},
        "D2": {"A": "LED_A", "K": "GND"},
        "R6": {"1": "LED_CTRL", "2": "LED_A"},
        "SW1": {"1": "KEY1", "2": "GND"},
        "SW2": {"1": "KEY2", "2": "GND"},
        "R7": {"1": "3V3", "2": "KEY1"},
        "R8": {"1": "3V3", "2": "KEY2"},
        "TP1": {"1": "VBUS"},
        "TP2": {"1": "3V3"},
        "TP3": {"1": "GND"},
        "TP4": {"1": "I2C_SDA"},
        "TP5": {"1": "I2C_SCL"},
        "TP6": {"1": "EN"},
        "JP1": {"1": "I2C_SDA", "2": "I2C_SDA_ISO"},
        "JP2": {"1": "3V3", "2": "3V3_ISO"},
        "JP3": {"1": "BUZZER_CTRL", "2": "BUZZER_CTRL_ISO"},
        "JP4": {"1": "LED_CTRL", "2": "LED_CTRL_ISO"},
    }
    for row in rows:
        row["pins"] = [{"name": p["name"], "net": net_map.get(row["ref"], {}).get(p["name"], p["net"])} for p in row["pins"]]

    # Replace the placeholder I2C header pin map with a real 4-pin header.
    for row in rows:
        if row["ref"] == "J2":
            row["pins"] = [
                {"name": "1", "net": "3V3"},
                {"name": "2", "net": "GND"},
                {"name": "3", "net": "I2C_SCL"},
                {"name": "4", "net": "I2C_SDA"},
            ]
            row["mpn"] = "1×4 2.54mm header"
            row["package"] = "THT-1x4"

    return {
        "components": rows,
        "mcu": mcu,
        "net_map": net_map,
        "summary": {
            "total": len(rows),
            "verified": sum(1 for r in rows if r["verified"]),
            "needs_review": sum(1 for r in rows if not r["verified"]),
            "datasheet_pending": sum(1 for r in rows if r["datasheet_status"] == "pending"),
        },
    }


def selection_from_design(design: dict[str, Any]) -> dict[str, Any]:
    """Convert the model's design plan into the same selection shape used by
    BOM/netlist/checks. Nothing is silently marked verified: datasheet status
    starts as pending and verification is a separate tool step."""
    nets = design.get("nets") or []
    rows: list[dict[str, Any]] = []
    for raw in design.get("components") or []:
        ref = str(raw.get("ref") or "").strip()
        if not ref:
            continue
        pins = []
        for net in nets:
            name = str(net.get("name") or "")
            for pin_ref in net.get("pins") or []:
                if "." not in str(pin_ref):
                    continue
                r, p = str(pin_ref).split(".", 1)
                if r == ref:
                    pins.append({"name": p, "net": name})
        rows.append(
            {
                "ref": ref,
                "mpn": str(raw.get("mpn") or "needs_evidence"),
                "manufacturer": str(raw.get("manufacturer") or ""),
                "lcsc": str(raw.get("lcsc") or "待绑定"),
                "package": str(raw.get("package") or "needs_evidence"),
                "category": str(raw.get("category") or "Other"),
                "qty": int(raw.get("qty") or 1),
                "value": str(raw.get("value") or ""),
                "reason": str(raw.get("reason") or "模型设计计划"),
                "verified": False,
                "datasheet_url": str(raw.get("datasheet_url") or ""),
                "datasheet_status": "pending" if raw.get("datasheet_url") else "missing",
                "datasheet_facts": [],
                "pins": pins,
            }
        )
    return {
        "components": rows,
        "mcu": {},
        "net_map": {},
        "design_mode": True,
        "summary": {
            "total": len(rows),
            "verified": 0,
            "needs_review": len(rows),
            "datasheet_pending": sum(1 for r in rows if r["datasheet_status"] == "pending"),
            "datasheet_ok": 0,
            "datasheet_failed": 0,
        },
    }


def bom_csv(selection: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Ref", "Value", "MPN", "Package", "Qty", "LCSC", "Verified", "Datasheet"])
    for row in selection["components"]:
        writer.writerow(
            [
                row["ref"],
                row.get("value") or row["mpn"],
                row["mpn"],
                row["package"],
                row["qty"],
                row["lcsc"],
                "YES" if row["verified"] else "NEEDS_REVIEW",
                row.get("datasheet_url", ""),
            ]
        )
    return buf.getvalue()


def netlist(selection: dict[str, Any]) -> dict[str, Any]:
    nets: dict[str, list[str]] = {}
    for row in selection["components"]:
        for pin in row["pins"]:
            net = pin.get("net") or ""
            if not net:
                continue
            nets.setdefault(net, []).append(f"{row['ref']}.{pin['name']}")
    components = [
        {
            "ref": row["ref"],
            "mpn": row["mpn"],
            "value": row.get("value", ""),
            "package": row["package"],
            "pins": row["pins"],
        }
        for row in selection["components"]
    ]
    return {
        "format": "boardblocks.logical-netlist.v1",
        "note": "Logical netlist generated from the selected catalog. Physical pin/pad mapping is an MCU Adapter responsibility.",
        "components": components,
        "nets": [{"name": k, "pins": v} for k, v in sorted(nets.items())],
    }


def schematic_checks(selection: dict[str, Any], net: dict[str, Any]) -> dict[str, Any]:
    checks = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "status": "pass" if ok else "warn", "detail": detail})

    net_names = {n["name"] for n in net["nets"]}
    supply_nets = {"VBUS", "5V", "3V3", "VCC"}
    found_power = sorted(net_names & supply_nets)
    add("power_rails", "GND" in net_names and bool(found_power), f"nets={found_power or 'none'}")
    nets_with_few = [n["name"] for n in net["nets"] if len(n["pins"]) < 2]
    add("net_integrity", not nets_with_few, f"one-pin nets: {', '.join(nets_with_few[:5]) or 'none'}")
    i2c = [n for n in net["nets"] if n["name"].upper().startswith("I2C")]
    if i2c:
        add("i2c_nets", len(i2c) >= 2, f"{len(i2c)} I2C nets")
    tps = [r for r in selection["components"] if r["ref"].upper().startswith("TP") or r["category"].lower() == "testpoint"]
    add("testpoints", len(tps) >= 3, f"{len(tps)} test points")
    mcu = next((r for r in selection["components"] if r["ref"].upper() == "U1"), None)
    mcu_name = (mcu or {}).get("mpn", "").upper()
    if "89C" in mcu_name or "8051" in mcu_name:
        add("mcu_clock_reset", {"XTAL1", "XTAL2", "RST"}.issubset(net_names), "XTAL1/XTAL2/RST")
        add("ea_pin", "EA" in net_names or any("EA" in n["name"].upper() for n in net["nets"]), "EA net")
        add("rtc", any("DS1302" in (r.get("mpn") or "").upper() for r in selection["components"]), "DS1302")
        add("display", any("LCD" in (r.get("mpn") or "").upper() for r in selection["components"]), "LCD")
    else:
        add("enable", "EN" in net_names, "EN net")
        add("boot_strap", "BOOT" in net_names, "BOOT net")
    buzzer_nets = [n for n in net_names if "BUZZ" in n.upper()]
    if buzzer_nets:
        add("buzzer", len(buzzer_nets) >= 1, f"nets={buzzer_nets}")
    evidence_ok = [r["ref"] for r in selection["components"] if r.get("datasheet_status") == "ok"]
    add("datasheet_evidence", len(evidence_ok) >= 1, f"datasheet ok: {', '.join(evidence_ok[:8]) or 'none'}")
    missing = [r["ref"] for r in selection["components"] if not r["verified"]]
    add("evidence_review", len(missing) == 0, f"NEEDS_REVIEW: {', '.join(missing[:10]) or 'none'}")
    return {
        "state": "pass" if all(c["status"] == "pass" for c in checks) else "warn",
        "note": "BoardBlocks logical checks, not EDA ERC. EDA-native ERC/DRC is the next milestone.",
        "checks": checks,
    }


def generic_design_svg(selection: dict[str, Any], net: dict[str, Any]) -> str:
    cards = selection["components"]
    cols = 3
    card_w, card_h = 300, 148
    gap = 22
    width = cols * (card_w + gap) + gap
    rows = (len(cards) + cols - 1) // cols
    height = max(520, 90 + rows * (card_h + gap))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="BoardBlocks design netlist">',
        f'<rect width="{width}" height="{height}" fill="#060a0c"/>',
        '<defs><pattern id="gg" width="22" height="22" patternUnits="userSpaceOnUse"><path d="M22 0H0V22" fill="none" stroke="#101c20" stroke-width="1"/></pattern></defs>',
        f'<rect width="{width}" height="{height}" fill="url(#gg)"/>',
        '<text x="24" y="30" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="11" letter-spacing="1">BOARD BLOCKS / MODEL DESIGN NETLIST</text>',
        f'<text x="{width-24}" y="30" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="9">{len(cards)} COMPONENTS · {len(net["nets"])} NETS · NEEDS REVIEW</text>',
        '<text x="24" y="50" fill="#57777a" font-family="ui-monospace,Consolas,monospace" font-size="8">COMPONENT CARDS ARE GENERATED FROM THE MODEL PLAN. OPEN THE NETLIST JSON FOR REF.PIN DETAIL.</text>',
    ]
    for i, c in enumerate(cards):
        col, row = i % cols, i // cols
        x = gap + col * (card_w + gap)
        y = 70 + row * (card_h + gap)
        accent = "#5eead4" if c["category"].lower() in {"mcu", "power"} else ("#7ea7d8" if "i2c" in c["mpn"].lower() else "#d9b36e")
        parts.append(f'<rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="4" fill="#0a1215" stroke="#1d3034"/>')
        parts.append(f'<rect x="{x}" y="{y}" width="3" height="{card_h}" rx="1" fill="{accent}"/>')
        parts.append(f'<text x="{x+14}" y="{y+22}" fill="#dbe7e7" font-family="ui-monospace,Consolas,monospace" font-size="12">{escape(c["ref"])}</text>')
        parts.append(f'<text x="{x+card_w-12}" y="{y+22}" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(c["package"])}</text>')
        parts.append(f'<text x="{x+14}" y="{y+40}" fill="{accent}" font-family="ui-monospace,Consolas,monospace" font-size="9">{escape(c["mpn"][:38])}</text>')
        for j, pin in enumerate(c["pins"][:5]):
            py = y + 60 + j * 15
            parts.append(f'<text x="{x+14}" y="{py}" fill="#71888c" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(pin["name"])}</text>')
            parts.append(f'<text x="{x+card_w-12}" y="{py}" fill="#b8c9cb" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(pin["net"] or "NC")}</text>')
    parts.append("</svg>")
    return "".join(parts)


def schematic_svg(selection: dict[str, Any], net: dict[str, Any]) -> str:
    if selection.get("design_mode"):
        return generic_design_svg(selection, net)
    """A readable connection view built from the logical netlist.

    It deliberately looks like a schematic sheet, but the header says it is not
    EDA-native. Physical pin/pad mapping and .eprj3 writing remain separate.
    """
    by_ref = {c["ref"]: c for c in selection["components"]}
    W, H = 1220, 820
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" aria-label="BoardBlocks logical schematic">',
        f'<rect width="{W}" height="{H}" fill="#060a0c"/>',
        '<defs><pattern id="sheetgrid" width="22" height="22" patternUnits="userSpaceOnUse"><path d="M22 0H0V22" fill="none" stroke="#101c20" stroke-width="1"/></pattern></defs>',
        f'<rect width="{W}" height="{H}" fill="url(#sheetgrid)"/>',
        '<text x="24" y="28" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="11" letter-spacing="1">BOARD BLOCKS / LOGICAL SCHEMATIC</text>',
        f'<text x="{W-24}" y="28" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="9">P1 · {len(selection["components"])} COMPONENTS · {len(net["nets"])} NETS · NOT EDA-NATIVE</text>',
        '<text x="24" y="47" fill="#57777a" font-family="ui-monospace,Consolas,monospace" font-size="8">NET COLORS: 3V3/VBUS = TEAL · I2C = BLUE · CONTROL = AMBER · GND = GRAY</text>',
    ]

    colors = {
        "3V3": "#5eead4",
        "VBUS": "#5eead4",
        "VBUS_PROT": "#5eead4",
        "GND": "#61777b",
        "I2C_SCL": "#7ea7d8",
        "I2C_SDA": "#7ea7d8",
        "BUZZER_CTRL": "#d9b36e",
        "BUZZER_BASE": "#d9b36e",
        "BUZZER_NEG": "#d9b36e",
        "LED_CTRL": "#d9b36e",
        "LED_A": "#d9b36e",
        "KEY1": "#9aa7b2",
        "KEY2": "#9aa7b2",
        "EN": "#d9b36e",
        "BOOT": "#d9b36e",
    }

    def box(x: int, y: int, w: int, h: int, ref: str, subtitle: str, pins: list[dict[str, Any]], accent: str) -> None:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="#0a1215" stroke="#1c3034"/>')
        parts.append(f'<rect x="{x}" y="{y}" width="3" height="{h}" rx="1" fill="{accent}"/>')
        parts.append(f'<text x="{x+12}" y="{y+18}" fill="#dbe7e7" font-family="ui-monospace,Consolas,monospace" font-size="10">{escape(ref)}</text>')
        parts.append(f'<text x="{x+w-10}" y="{y+18}" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="7">{escape(subtitle[:26])}</text>')
        for i, pin in enumerate(pins[:7]):
            py = y + 36 + i * 14
            net_name = pin.get("net") or "NC"
            color = colors.get(net_name, "#8da0a4")
            parts.append(f'<text x="{x+12}" y="{py}" fill="#71888c" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(pin["name"])}</text>')
            parts.append(f'<text x="{x+w-10}" y="{py}" fill="{color}" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(net_name)}</text>')

    # Power chain
    box(36, 80, 150, 86, "J1", "USB-C 5V", by_ref["J1"]["pins"], "#5eead4")
    box(216, 96, 86, 54, "F1", "fuse / 0Ω", by_ref["F1"]["pins"], "#d9b36e")
    box(332, 76, 150, 96, "U2", "AMS1117-3.3", by_ref["U2"]["pins"], "#5eead4")
    box(332, 190, 100, 56, "C1/C2", "input caps", [{"name": "1", "net": "VBUS"}, {"name": "2", "net": "GND"}], "#61777b")
    box(490, 190, 100, 56, "C3/C4", "3V3 caps", [{"name": "1", "net": "3V3"}, {"name": "2", "net": "GND"}], "#61777b")

    # MCU
    box(520, 78, 250, 300, "U1", by_ref["U1"]["mpn"], by_ref["U1"]["pins"], "#8fb8c0")

    # I2C and peripherals
    box(850, 80, 170, 86, "J2", "I2C header", by_ref["J2"]["pins"], "#7ea7d8")
    box(850, 190, 170, 86, "BZ1", by_ref["BZ1"]["mpn"], by_ref["BZ1"]["pins"], "#d9b36e")
    box(850, 300, 100, 80, "Q1", "S8050", by_ref["Q1"]["pins"], "#d9b36e")
    box(970, 300, 100, 80, "D1", "1N4148", by_ref["D1"]["pins"], "#d9b36e")
    box(850, 404, 170, 72, "D2", by_ref["D2"]["mpn"], by_ref["D2"]["pins"], "#d9b36e")
    box(850, 500, 170, 86, "SW1/SW2", "user keys", [{"name": "KEY1", "net": "KEY1"}, {"name": "KEY2", "net": "KEY2"}, {"name": "GND", "net": "GND"}], "#9aa7b2")

    # Test point rail
    parts.append('<text x="36" y="635" fill="#57777a" font-family="ui-monospace,Consolas,monospace" font-size="8">TEST POINTS</text>')
    testpoints = [c for c in selection["components"] if c["ref"].startswith("TP")]
    for i, c in enumerate(testpoints):
        x = 36 + i * 120
        parts.append(f'<rect x="{x}" y="648" width="72" height="42" rx="3" fill="#0a1215" stroke="#1c3034"/>')
        parts.append(f'<text x="{x+8}" y="665" fill="#dbe7e7" font-family="ui-monospace,Consolas,monospace" font-size="8">{c["ref"]}</text>')
        parts.append(f'<text x="{x+8}" y="679" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="7">{escape(c["pins"][0]["net"])}</text>')

    # Key power and bus connections (net labels are authoritative; lines are a
    # visual aid, not a full EDA wire geometry).
    def line(x1: int, y1: int, x2: int, y2: int, color: str = "#2c4549", dash: str = "") -> None:
        d = f' stroke-dasharray="{dash}"' if dash else ""
        parts.append(f'<path d="M{x1} {y1} H{(x1+x2)//2} V{y2} H{x2}" fill="none" stroke="{color}" stroke-width="1.2"{d}/>')

    line(186, 112, 216, 112, "#5eead4")
    line(302, 112, 332, 112, "#5eead4")
    line(482, 112, 520, 112, "#5eead4")
    line(270, 112, 270, 640, "#5eead4", "2 4")
    parts.append('<text x="278" y="628" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="8">3V3 RAIL</text>')
    line(186, 145, 186, 655, "#61777b", "2 4")
    parts.append('<text x="194" y="642" fill="#61777b" font-family="ui-monospace,Consolas,monospace" font-size="8">GND</text>')
    line(770, 150, 850, 110, "#7ea7d8")
    line(770, 164, 850, 140, "#7ea7d8")
    parts.append('<text x="790" y="176" fill="#7ea7d8" font-family="ui-monospace,Consolas,monospace" font-size="7">I2C SCL/SDA</text>')
    line(770, 210, 850, 220, "#d9b36e")
    parts.append('<text x="790" y="204" fill="#d9b36e" font-family="ui-monospace,Consolas,monospace" font-size="7">BUZZER_CTRL</text>')
    line(770, 238, 850, 430, "#d9b36e")
    parts.append('<text x="790" y="254" fill="#d9b36e" font-family="ui-monospace,Consolas,monospace" font-size="7">LED_CTRL</text>')
    line(770, 266, 850, 540, "#9aa7b2")
    parts.append('<text x="790" y="282" fill="#9aa7b2" font-family="ui-monospace,Consolas,monospace" font-size="7">KEY1/KEY2</text>')

    parts.append('<text x="36" y="740" fill="#57777a" font-family="ui-monospace,Consolas,monospace" font-size="8">Logical netlist generated from selected catalog. Physical pin/pad mapping and .eprj3 write are the next milestone.</text>')
    parts.append("</svg>")
    return "".join(parts)


def netlist_svg(net: dict[str, Any]) -> str:
    # A compact netlist dashboard: components as cards, pins with their nets.
    # This is deliberately a netlist view, not a fabricated EDA schematic.
    cards = [c for c in net["components"] if c["pins"]]
    per_col = 5
    cols = 4
    card_w, card_h = 220, 122
    gap = 18
    width = cols * (card_w + gap) + gap
    rows = (len(cards) + cols - 1) // cols
    height = max(520, rows * (card_h + gap) + 70)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-label="Logical netlist schematic">',
        f'<rect width="{width}" height="{height}" fill="#060a0c"/>',
        '<defs><pattern id="grid" width="20" height="20" patternUnits="userSpaceOnUse"><path d="M20 0H0V20" fill="none" stroke="#122024" stroke-width="1"/></pattern></defs>',
        f'<rect width="{width}" height="{height}" fill="url(#grid)"/>',
        f'<text x="18" y="26" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="10" letter-spacing="1">LOGICAL NETLIST · P1 · NOT EDA-NATIVE</text>',
        f'<text x="{width-18}" y="26" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="9">{len(cards)} components · {len(net["nets"])} nets</text>',
    ]
    for i, c in enumerate(cards[:20]):
        col, row = i % cols, i // cols
        x = gap + col * (card_w + gap)
        y = 48 + row * (card_h + gap)
        parts.append(f'<rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="4" fill="#0a1215" stroke="#1d3034"/>')
        parts.append(f'<text x="{x+10}" y="{y+18}" fill="#dbe7e7" font-family="ui-monospace,Consolas,monospace" font-size="10">{escape(c["ref"])} · {escape(c["package"])}</text>')
        parts.append(f'<text x="{x+10}" y="{y+32}" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="8">{escape(c["mpn"][:30])}</text>')
        for j, pin in enumerate(c["pins"][:5]):
            py = y + 50 + j * 13
            parts.append(f'<text x="{x+10}" y="{py}" fill="#71888c" font-family="ui-monospace,Consolas,monospace" font-size="7">{escape(pin["name"])}</text>')
            parts.append(f'<text x="{x+58}" y="{py}" fill="#b8c9cb" font-family="ui-monospace,Consolas,monospace" font-size="7">{escape(pin["net"] or "NC")}</text>')
    parts.append("</svg>")
    return "".join(parts)


def selection_md(selection: dict[str, Any]) -> str:
    s = selection["summary"]
    lines = [
        "# 器件选型",
        "",
        f"- 器件总数：{s['total']}",
        f"- 已验证：{s['verified']}",
        f"- 待复核：{s['needs_review']}",
        f"- 待查手册：{s['datasheet_pending']}",
        f"- 手册已取：{s.get('datasheet_ok', 0)}",
        f"- 手册失败：{s.get('datasheet_failed', 0)}",
        "",
        "| Ref | MPN | Package | LCSC | 状态 | 理由 |",
        "|---|---|---|---|---|---|",
    ]
    for r in selection["components"]:
        status = "VERIFIED" if r["verified"] else "NEEDS_REVIEW"
        lines.append(f"| {r['ref']} | {r['mpn']} | {r['package']} | {r['lcsc']} | {status} | {r['reason']} |")
    lines += [
        "",
        "> 这是从显式目录中选择的 P1 BOM。`NEEDS_REVIEW` 的料号必须补 datasheet / LCSC / 封装后才能进入真实下单。",
    ]
    return "\n".join(lines) + "\n"


def schematic_md(selection: dict[str, Any], net: dict[str, Any], checks: dict[str, Any]) -> str:
    lines = [
        "# 原理图网络表（P1）",
        "",
        "本阶段生成逻辑 netlist 和可读网络视图；物理 pin/pad 映射由 MCU Adapter 负责，EDA `.eprj3` 写入是下一里程碑。",
        "",
        f"- 器件：{len(net['components'])}",
        f"- 网络：{len(net['nets'])}",
        f"- 检查：{checks['state']}",
        "",
        "## 网络",
        "",
        "| Net | Pins |",
        "|---|---|",
    ]
    for n in net["nets"]:
        lines.append(f"| {n['name']} | {', '.join(n['pins'])} |")
    lines += ["", "## 检查", ""]
    for c in checks["checks"]:
        lines.append(f"- [{c['status'].upper()}] {c['name']}：{c['detail']}")
    lines += ["", "> 这是逻辑原理图数据，不是可直接制造的 EDA 原理图。"]
    return "\n".join(lines) + "\n"
