from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from html import escape
from typing import Any

from . import datasheets
from .components import (
    bom_csv,
    netlist,
    schematic_checks,
    schematic_md,
    schematic_svg,
    select_components,
    selection_from_design,
    selection_md,
)

STAGES = [
    {
        "id": "intake",
        "title": "需求",
        "en": "Intake",
        "description": "把一句需求变成可执行的需求与板框规格。",
    },
    {
        "id": "mcu",
        "title": "主控",
        "en": "MCU",
        "description": "选择主控/模组，检查封装、引脚与最小系统资料。",
    },
    {
        "id": "io",
        "title": "IO 规划",
        "en": "IO Map",
        "description": "把屏幕、蜂鸣器、按键等外设映射到接口、引脚和电源。",
    },
    {
        "id": "power",
        "title": "电源",
        "en": "Power",
        "description": "规划输入保护、稳压、去耦和电流预算。",
    },
    {
        "id": "sourcing",
        "title": "选型",
        "en": "Sourcing",
        "description": "从器件目录选料，查 datasheet，生成带证据的 BOM。",
    },
    {
        "id": "schematic",
        "title": "原理图",
        "en": "Schematic",
        "description": "生成逻辑 netlist、网络视图和设计检查。",
    },
    {
        "id": "pcb",
        "title": "PCB",
        "en": "PCB",
        "description": "板框/孔/槽、布局、布线与 DRC，输出可视化。",
    },
    {
        "id": "fab",
        "title": "制造包",
        "en": "Fabrication",
        "description": "Gerber、钻孔、PnP、BOM、STEP 的交付清单。",
    },
    {
        "id": "bringup",
        "title": "上电测试",
        "en": "Bring-up",
        "description": "测试点、上电顺序、故障树与测量协议。",
    },
]

STAGE_BY_ID = {s["id"]: s for s in STAGES}

DEFAULT_DESCRIPTION = (
    "做一块 ESP32-S3 桌面环境监测板：USB-C 供电，I2C OLED 显示温湿度，"
    "蜂鸣器报警，两个按键，LED 指示。板子 50×50mm，2 层，4 个 M3 孔，"
    "一个 20×5mm 开槽。"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _mentions(text: str, *words: str) -> bool:
    """ASCII words match as whole tokens (so OLED never counts as LED)."""
    low = text.lower()
    for word in words:
        if not word:
            continue
        if word.isascii():
            if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", low):
                return True
        elif word in low:
            return True
    return False


def _requested_io(text: str, voltage: str) -> list[dict[str, Any]]:
    """Only the peripherals the user actually named.

    The fallback must not invent a screen / RTC / keys / buzzer / LED.  It also
    does not guess a part number or pin: those need a model plan / datasheet.
    """
    out: list[dict[str, Any]] = []

    def add(device: str, interface: str, notes: str) -> None:
        if any(item["device"] == device for item in out):
            return
        out.append(
            {
                "device": device,
                "interface": interface,
                "voltage": voltage,
                "pins": [],
                "notes": notes + "；型号与引脚待模型 plan / datasheet 确认，fallback 不指定具体器件。",
            }
        )

    if _mentions(text, "oled", "lcd", "屏幕", "显示", "数码管"):
        add("显示模块", "待模型确认", "用户明确要求显示")
    if _mentions(text, "温湿度", "sht", "传感器", "sensor"):
        add("传感器", "待模型确认", "用户明确要求传感器")
    if _mentions(text, "rtc", "ds1302", "实时时钟", "万年历", "时钟芯片"):
        add("RTC 时间基准", "待模型确认", "用户要求时间/日历功能")
    if _mentions(text, "蜂鸣器", "buzzer", "报警", "beep"):
        add("蜂鸣器", "GPIO", "用户明确要求蜂鸣器")
    if _mentions(text, "led", "指示灯", "状态灯"):
        add("状态 LED", "GPIO", "用户明确要求 LED")
    if _mentions(text, "按键", "button", "key", "轻触"):
        add("用户按键", "GPIO", "用户明确要求按键")
    return out


def _parse_8051_spec(text: str, width: float, height: float, layers: int) -> dict[str, Any]:
    io = _requested_io(text, "5V")
    return {
        "description": text,
        "mcu": {
            "part": "AT89C51",
            "family": "8051",
            "vendor": "Microchip / Atmel",
            "package": "DIP-40",
            "pin_count": 40,
            "supply": "5V",
            "datasheet_url": "https://www.microchip.com/en-us/product/AT89C51",
            "reason": "用户指定 8051 主控；5V 器件，需要晶振、复位、EA 与编程接口。",
        },
        "io": io,
        "plan_status": "NEEDS_MODEL_PLAN",
        "board": {
            "width": width,
            "height": height,
            "unit": "mm",
            "layers": layers,
            "shape": "rounded_rect",
            "cornerRadius": 4,
            "holes": [
                {"x": 3.5, "y": 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": width - 3.5, "y": 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": 3.5, "y": height - 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": width - 3.5, "y": height - 3.5, "d": 3.2, "plated": False, "label": "M3"},
            ],
            "slots": [
                {"x": max(10, width / 2 - 10), "y": 2, "w": 20, "h": 5, "r": 2.5, "label": "20×5 开槽"}
            ],
        },
        "power": {
            "input": "USB-C 5V",
            "rails": [
                {"name": "5V", "source": "USB-C VBUS → 保险丝", "load": "AT89C51 + 用户明确要求的外设", "budget": "500mA"},
            ],
            "protection": ["自恢复保险丝 500mA", "TVS/ESD", "晶振/复位走线短"],
            "decoupling": ["10uF + 100nF 每个电源入口", "100nF 每个 MCU 电源脚"],
        },
        "testpoints": [
            {"id": "TP1", "net": "VBUS", "expected": "5.0V", "purpose": "输入电源"},
            {"id": "TP2", "net": "GND", "expected": "0V", "purpose": "地参考"},
            {"id": "TP3", "net": "RST", "expected": "5V 复位释放", "purpose": "复位"},
        ],
    }


def parse_spec(description: str) -> dict[str, Any]:
    text = _clean_text(description)
    low = text.lower()
    is_8051 = any(k in low for k in ("at89", "89c51", "89s51", "8051"))

    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*[x×*]\s*(\d+(?:\.\d+)?)", text, re.I)
    width = float(m.group(1)) if m else (70.0 if is_8051 else 50.0)
    height = float(m.group(2)) if m else 50.0

    layers_match = re.search(r"(\d+)\s*层", text)
    layers = int(layers_match.group(1)) if layers_match else 2

    if is_8051:
        return _parse_8051_spec(text, width, height, layers)

    if "stm32" in low:
        mcu = {
            "part": "STM32F103C8T6",
            "family": "STM32F1",
            "vendor": "STMicroelectronics",
            "package": "LQFP-48",
            "supply": "3.3V",
            "reason": "资料完整、生态成熟，适合作为第一块验证板；后续可通过 Adapter 扩展其他主控。",
        }
    else:
        mcu = {
            "part": "ESP32-S3-WROOM-1-N8R8",
            "family": "ESP32-S3",
            "vendor": "Espressif",
            "package": "Module",
            "supply": "3.3V",
            "reason": "模组集成度高，USB/下载/无线齐全，适合桌面设备与第一块验证板。",
        }

    io = _requested_io(text, "3.3V")

    return {
        "description": text,
        "mcu": mcu,
        "io": io,
        "plan_status": "DEMO_FALLBACK" if io else "NEEDS_MODEL_PLAN",
        "board": {
            "width": width,
            "height": height,
            "unit": "mm",
            "layers": layers,
            "shape": "rounded_rect",
            "cornerRadius": 4,
            "holes": [
                {"x": 3.5, "y": 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": width - 3.5, "y": 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": 3.5, "y": height - 3.5, "d": 3.2, "plated": False, "label": "M3"},
                {"x": width - 3.5, "y": height - 3.5, "d": 3.2, "plated": False, "label": "M3"},
            ],
            "slots": [
                {"x": max(10, width / 2 - 10), "y": 2, "w": 20, "h": 5, "r": 2.5, "label": "20×5 开槽"}
            ],
        },
        "power": {
            "input": "USB-C 5V",
            "rails": [
                {"name": "5V", "source": "USB-C VBUS", "load": "LDO 输入 / 风扇等", "budget": "500mA"},
                {"name": "3V3", "source": "AMS1117-3.3", "load": "MCU / OLED / 传感器 / 蜂鸣器", "budget": "300mA"},
            ],
            "protection": ["自恢复保险丝 500mA", "TVS/ESD", "反接/浪涌说明"],
            "decoupling": ["10uF + 100nF 每个电源入口", "100nF 每个 MCU 电源脚", "OLED/传感器就近 100nF"],
        },
        "testpoints": [
            {"id": "TP1", "net": "VBUS", "expected": "5.0V", "purpose": "输入电源"},
            {"id": "TP2", "net": "3V3", "expected": "3.3V", "purpose": "主电源"},
            {"id": "TP3", "net": "GND", "expected": "0V", "purpose": "地参考"},
            {"id": "TP4", "net": "SDA", "expected": "3.3V 空闲", "purpose": "I2C 数据"},
            {"id": "TP5", "net": "SCL", "expected": "3.3V 空闲", "purpose": "I2C 时钟"},
            {"id": "TP6", "net": "EN", "expected": "3.3V", "purpose": "主控复位/使能"},
        ],
        "demo": True,
    }


def _art(aid: str, name: str, kind: str, content: Any, note: str = "") -> dict[str, Any]:
    return {
        "id": aid,
        "name": name,
        "kind": kind,
        "content": content,
        "demo": True,
        "note": note or "P0 演示产物：结构和交互真实，EDA 生成/检查在后续阶段接入。",
    }


def _bom_csv(spec: dict[str, Any]) -> str:
    """Generic placeholder BOM: MCU plus only the explicitly requested IO."""
    rows = [
        ["Ref", "Value", "Package", "Qty", "LCSC", "Note"],
        ["U1", spec["mcu"]["part"], spec["mcu"]["package"], "1", "待绑定", "主控/模组"],
    ]
    for i, item in enumerate(spec.get("io") or [], start=1):
        rows.append([f"X{i}", item["device"], "待确认", "1", "待绑定", "用户明确要求的外设（型号待模型 plan）"])
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue()


def _filter_selection_for_io(selection: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Drop demo-catalog peripherals the user never asked for.

    ``components.select_components`` is a fixed demo profile (buzzer / keys /
    LED / I2C header).  The fallback may only show what the request names, so
    prune the unused groups before the BOM/netlist artifacts are built.
    """
    text = str(spec.get("description") or "")
    wants_display = _mentions(text, "oled", "lcd", "屏幕", "显示", "数码管")
    wants_sensor = _mentions(text, "温湿度", "sht", "传感器", "sensor")
    wants_buzzer = _mentions(text, "蜂鸣器", "buzzer", "报警", "beep")
    wants_led = _mentions(text, "led", "指示灯", "状态灯")
    wants_keys = _mentions(text, "按键", "button", "key", "轻触")
    remove: set[str] = set()
    if not wants_buzzer:
        remove.update({"BZ1", "Q1", "R5", "D1", "JP3"})
    if not wants_led:
        remove.update({"D2", "R6", "JP4"})
    if not wants_keys:
        remove.update({"SW1", "SW2", "R7", "R8"})
    if not (wants_display or wants_sensor):
        remove.update({"J2", "R3", "R4", "JP1", "TP4", "TP5"})
    if not remove:
        return selection
    kept = [row for row in selection.get("components") or [] if str(row.get("ref")) not in remove]
    selection = {**selection, "components": kept, "design_mode": True}
    selection["summary"] = {
        **selection.get("summary", {}),
        "total": len(kept),
        "verified": sum(1 for r in kept if r.get("verified")),
        "needs_review": sum(1 for r in kept if not r.get("verified")),
        "datasheet_pending": sum(1 for r in kept if r.get("datasheet_status") == "pending"),
    }
    return selection


def _board_svg(spec: dict[str, Any]) -> str:
    board = spec["board"]
    w, h = float(board["width"]), float(board["height"])
    size = 360
    pad = 36
    scale = min((size - 2 * pad) / w, (size - 2 * pad) / h)
    bw, bh = w * scale, h * scale
    x0, y0 = (size - bw) / 2, (size - bh) / 2

    def X(x: float) -> float:
        return x0 + x * scale

    def Y(y: float) -> float:
        return y0 + y * scale

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" role="img" aria-label="Board outline preview">',
        '<rect width="360" height="360" fill="#0d131a"/>',
        '<defs><pattern id="grid" width="18" height="18" patternUnits="userSpaceOnUse"><path d="M18 0H0V18" fill="none" stroke="#1b2733" stroke-width="1"/></pattern></defs>',
        '<rect width="360" height="360" fill="url(#grid)"/>',
        f'<rect x="{x0}" y="{y0}" width="{bw}" height="{bh}" rx="{board.get("cornerRadius", 4) * scale}" fill="#0b171a" stroke="#5eead4" stroke-width="1.4"/>',
        f'<rect x="{x0+4}" y="{y0+4}" width="{bw-8}" height="{bh-8}" rx="{max(1, board.get("cornerRadius", 4) * scale - 2)}" fill="none" stroke="#2b3b48" stroke-width="1"/>',
    ]
    for hole in board.get("holes", []):
        cx, cy = X(float(hole["x"])), Y(float(hole["y"]))
        r = max(2.5, float(hole["d"]) * scale / 2)
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="#070c0e" stroke="#5f7f82" stroke-width="1"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r*0.45:.1f}" fill="none" stroke="#6b4a35" stroke-width="1"/>')
    for slot in board.get("slots", []):
        parts.append(
            f'<rect x="{X(float(slot["x"])):.1f}" y="{Y(float(slot["y"])):.1f}" '
            f'width="{float(slot["w"])*scale:.1f}" height="{float(slot["h"])*scale:.1f}" '
            f'rx="{float(slot.get("r", 1))*scale:.1f}" fill="#070c0e" stroke="#5f7f82" stroke-width="1"/>'
        )

    # block placement: only the MCU, power rails and explicitly requested IO.
    blocks: list[tuple[str, str]] = [(str(spec.get("power", {}).get("input") or "INPUT"), "#5eead4")]
    for rail in (spec.get("power", {}).get("rails") or []):
        blocks.append((str(rail.get("name") or "RAIL"), "#7ea7d8" if "3V3" in str(rail.get("name")) else "#5eead4"))
    blocks.append((spec["mcu"]["family"] + " MCU", "#8fb8c0"))
    for item in (spec.get("io") or []):
        blocks.append((str(item.get("device") or "IO"), "#d9b36e"))
    n = len(blocks)
    cols = 1 if n <= 1 else 2 if n <= 4 else 3
    rows = max(1, (n + cols - 1) // cols)
    margin = 10.0
    bw_mm = max(6.0, (w - 2 * margin - (cols - 1) * 3) / cols)
    bh_mm = max(5.0, (h - 2 * margin - (rows - 1) * 3) / rows)
    for i, (label, color) in enumerate(blocks):
        rx = margin + (i % cols) * (bw_mm + 3)
        ry = margin + (i // cols) * (bh_mm + 3)
        parts.append(
            f'<rect x="{X(rx):.1f}" y="{Y(ry):.1f}" width="{bw_mm*scale:.1f}" height="{bh_mm*scale:.1f}" '
            f'rx="3" fill="{color}22" stroke="{color}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{X(rx+bw_mm/2):.1f}" y="{Y(ry+bh_mm/2):.1f}" fill="{color}" font-family="ui-monospace,Consolas,monospace" '
            f'font-size="6" text-anchor="middle" dominant-baseline="middle">{escape(label[:14])}</text>'
        )

    # test point markers
    for i, tp in enumerate(spec.get("testpoints", [])[:6]):
        tx = 6 + (i % 6) * 7.6
        ty = h - 5
        parts.append(f'<circle cx="{X(tx):.1f}" cy="{Y(ty):.1f}" r="2.2" fill="#5eead4"/>')
        parts.append(f'<text x="{X(tx):.1f}" y="{Y(ty)-4:.1f}" fill="#8fe7d9" font-size="6" text-anchor="middle">{tp["id"]}</text>')

    parts.append(f'<text x="14" y="20" fill="#8fa3b5" font-family="ui-monospace,Consolas,monospace" font-size="10">BOARD {w:g} × {h:g} mm · {board.get("layers", 2)}L</text>')
    parts.append(f'<text x="346" y="20" fill="#5b6b78" font-family="ui-monospace,Consolas,monospace" font-size="9" text-anchor="end">P0 PREVIEW</text>')
    parts.append("</svg>")
    return "".join(parts)


def _schematic_svg(spec: dict[str, Any]) -> str:
    """P0 block view generated from the requested rails / IO only."""
    rails = spec.get("power", {}).get("rails") or []
    io = spec.get("io") or []
    boxes: list[tuple[int, int, int, int, str, str]] = []
    boxes.append((20, 50, 110, 50, str(spec.get("power", {}).get("input") or "INPUT"), "#5eead4"))
    for i, rail in enumerate(rails):
        boxes.append((20, 130 + i * 62, 110, 50, str(rail.get("name") or "RAIL"), "#7ea7d8"))
    boxes.append((280, 40, 130, 70, spec["mcu"]["family"] + "\nMCU", "#8fb8c0"))
    for i, item in enumerate(io):
        boxes.append((470, 20 + i * 62, 130, 46, str(item.get("device") or "IO"), "#d9b36e"))
    height = max(290, 80 + 62 * max(len(rails), len(io)))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 {height}" role="img" aria-label="Schematic block plan">',
        f'<rect width="640" height="{height}" fill="#0d131a"/>',
        '<defs><pattern id="grid2" width="16" height="16" patternUnits="userSpaceOnUse"><path d="M16 0H0V16" fill="none" stroke="#17222d" stroke-width="1"/></pattern></defs>',
        f'<rect width="640" height="{height}" fill="url(#grid2)"/>',
    ]
    for x, y, w, h, label, color in boxes:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{color}18" stroke="{color}" stroke-width="1.3"/>')
        lines = label.split("\n")
        for i, line in enumerate(lines):
            parts.append(
                f'<text x="{x+w/2}" y="{y+h/2 + (i-(len(lines)-1)/2)*13}" fill="{color}" '
                f'font-family="ui-monospace,Consolas,monospace" font-size="11" text-anchor="middle" dominant-baseline="middle">{escape(line[:18])}</text>'
            )
    for i in range(len(rails)):
        parts.append(f'<path d="M130 75 H150 V{155 + i * 62} H160" fill="none" stroke="#40515f" stroke-width="1.4"/>')
    for i in range(len(io)):
        y = 43 + i * 62
        parts.append(f'<path d="M410 75 H440 V{y} H470" fill="none" stroke="#40515f" stroke-width="1.4"/>')
    parts.append('<text x="20" y="20" fill="#8fa3b5" font-family="ui-monospace,Consolas,monospace" font-size="10">BLOCK PLAN · P0 PREVIEW · NOT A FABRICATION SCHEMATIC</text>')
    parts.append("</svg>")
    return "".join(parts)


def _power_svg(spec: dict[str, Any]) -> str:
    rails = spec.get("power", {}).get("rails") or []
    height = max(240, 110 + len(rails) * 86)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 {height}" role="img" aria-label="Power tree">',
        f'<rect width="760" height="{height}" fill="#060a0c"/>',
        '<defs><pattern id="pg" width="20" height="20" patternUnits="userSpaceOnUse"><path d="M20 0H0V20" fill="none" stroke="#101c20" stroke-width="1"/></pattern></defs>',
        f'<rect width="760" height="{height}" fill="url(#pg)"/>',
        '<text x="22" y="26" fill="#5eead4" font-family="ui-monospace,Consolas,monospace" font-size="10" letter-spacing="1">POWER TREE · MODEL PLAN</text>',
        f'<text x="738" y="26" fill="#57777a" text-anchor="end" font-family="ui-monospace,Consolas,monospace" font-size="9">{escape(str(spec.get("power", {}).get("input", "")))}</text>',
    ]
    nodes = [(30, 70, 160, 58, str(spec.get("power", {}).get("input", "INPUT")), "#5eead4")]
    nodes.append((220, 70, 140, 58, "FUSE + TVS", "#78909c"))
    for i, rail in enumerate(rails):
        y = 40 + i * 86
        label = f'{rail.get("name", "RAIL")} · {rail.get("budget", "")}'
        color = "#7ea7d8" if "3V3" in str(rail.get("name")) else "#5eead4"
        nodes.append((420, y, 300, 58, label, color))
    for x, y, w, h, label, color in nodes:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="{color}18" stroke="{color}" stroke-width="1.2"/>')
        parts.append(f'<text x="{x+w/2}" y="{y+h/2}" fill="{color}" font-family="ui-monospace,Consolas,monospace" font-size="10" text-anchor="middle" dominant-baseline="middle">{escape(label)}</text>')
    for i in range(len(rails)):
        y = 69 + i * 86
        parts.append(f'<path d="M360 99 H390 V{y} H420" fill="none" stroke="#40515f" stroke-width="1.5"/>')
    parts.append('<text x="30" y="170" fill="#57777a" font-family="ui-monospace,Consolas,monospace" font-size="8">Rails are model-planned; budgets still require datasheet/current calculation.</text>')
    parts.append("</svg>")
    return "".join(parts)


def build_artifacts(spec: dict[str, Any], fetch_datasheets: bool = False) -> dict[str, list[dict[str, Any]]]:
    design = spec.get("design")
    part = (spec.get("mcu") or {}).get("part", "")
    if design and design.get("components") and design.get("nets"):
        selection = selection_from_design(design)
    else:
        # The deterministic fallback only knows the two example profiles, and
        # only when the user actually named the peripherals.  A vague request
        # must come back as NEEDS_MODEL_PLAN instead of a screen/buzzer default.
        if spec.get("plan_status") == "NEEDS_MODEL_PLAN" or not (spec.get("io") or []):
            raise ValueError(
                "NEEDS_MODEL_PLAN: no complete model plan and no explicit peripheral list; "
                "refusing to invent RTC / display / keys / buzzer / LED"
            )
        if part not in {"ESP32-S3-WROOM-1-N8R8", "STM32F103C8T6"}:
            raise ValueError(f"MCU_NOT_READY: no plan supplied for {part or 'unknown MCU'}")
        selection = _filter_selection_for_io(select_components(spec), spec)
    if fetch_datasheets:
        selection = datasheets.enrich(selection)
    net = netlist(selection)
    checks = schematic_checks(selection, net)
    mcu = spec["mcu"]
    board = spec["board"]
    io = spec["io"]
    power = spec["power"]
    req = {
        "name": "BoardBlocks demo board",
        "description": spec["description"],
        "mode": "beginner",
        "mcuPreference": mcu["part"],
        "power": {"input": power["input"], "rails": power["rails"]},
        "io": io,
        "board": {
            "width": board["width"],
            "height": board["height"],
            "unit": board["unit"],
            "layers": board["layers"],
            "shape": board["shape"],
            "holes": len(board["holes"]),
            "slots": len(board["slots"]),
        },
        "debug": ["USB", "UART", "SWD" if "STM32" in mcu["part"] else "USB-JTAG"],
        "testability": [tp["net"] for tp in spec["testpoints"]],
    }

    mcu_artifact = {
        "part": mcu["part"],
        "vendor": mcu["vendor"],
        "family": mcu["family"],
        "package": mcu["package"],
        "supply": mcu["supply"],
        "reason": mcu["reason"],
        "readiness": "P0 demo profile; datasheet/pin/footprint 三方校验待接入 EDA Adapter",
        "minimumSystem": ["3.3V 电源与去耦", "EN/复位", "BOOT/下载", "USB", "晶振/时钟（按主控）"],
        "risk": "P0 使用示例主控资料；正式生成前必须通过 MCU Adapter 的 READY 校验。",
    }

    io_rows = []
    for item in io:
        io_rows.append(
            {
                "device": item["device"],
                "interface": item["interface"],
                "voltage": item["voltage"],
                "pins": item["pins"],
                "notes": item.get("notes", ""),
            }
        )

    power_artifact = {
        "input": power["input"],
        "rails": power["rails"],
        "protection": power["protection"],
        "decoupling": power["decoupling"],
        "budget": {
            "3V3": "300mA design budget",
            "5V": "500mA input budget",
            "headroom": "LDO dropout and thermal check required before fabrication",
        },
    }

    bom = bom_csv(selection)
    return {
        "intake": [
            _art("requirements", "requirements.json", "json", req),
            _art("board_spec", "board_spec.json", "json", board),
            _art("requirements_md", "requirements.md", "markdown", _requirements_md(spec)),
        ],
        "mcu": [
            _art("mcu_choice", "mcu_choice.json", "json", mcu_artifact),
            _art("mcu_notes", "mcu_notes.md", "markdown", _mcu_md(spec)),
        ],
        "io": [
            _art("io_map", "io_map.json", "json", io_rows),
            _art("pin_plan", "pin_plan.md", "markdown", _pin_plan_md(spec)),
        ],
        "power": [
            _art("power_tree", "power_tree.json", "json", power_artifact),
            _art("power_svg", "power_tree.svg", "svg", _power_svg(spec)),
            _art("power_notes", "power_budget.md", "markdown", _power_md(spec)),
        ],
        "sourcing": [
            _art("sourcing_bom", "bom.csv", "csv", bom, "器件选型 BOM；NEEDS_REVIEW 料号需补资料后才能下单。"),
            _art("sourcing_md", "selection.md", "markdown", selection_md(selection)),
            _art(
                "selection_json",
                "selection.json",
                "json",
                {
                    "summary": selection["summary"],
                    "components": [
                        {
                            "ref": r["ref"],
                            "mpn": r["mpn"],
                            "lcsc": r["lcsc"],
                            "package": r["package"],
                            "qty": r["qty"],
                            "verified": r["verified"],
                            "datasheet_status": r.get("datasheet_status"),
                            "datasheet_url": r.get("datasheet_source") or r.get("datasheet_url"),
                            "reason": r["reason"],
                        }
                        for r in selection["components"]
                    ],
                },
            ),
            _art("datasheet_facts", "datasheet_facts.json", "json", datasheets.facts_json(selection)),
        ],
        "schematic": [
            _art("schematic_netlist", "schematic.netlist.json", "json", net),
            _art("schematic_svg", "schematic.svg", "svg", schematic_svg(selection, net)),
            _art("schematic_checks", "schematic_checks.json", "json", checks),
            _art("schematic_md", "schematic.md", "markdown", schematic_md(selection, net, checks)),
        ],
        "pcb": [
            _art("pcb_plan", "pcb_plan.md", "markdown", _pcb_md(spec)),
            _art("board_svg", "board_preview.svg", "svg", _board_svg(spec)),
            _art(
                "drc",
                "drc.json",
                "json",
                {
                    "state": "demo-pass",
                    "totalCount": 0,
                    "note": "P0 模拟 DRC；真实 DRC 在 EDA 写入阶段执行。",
                },
            ),
        ],
        "fab": [
            _art("fab_manifest", "fab_manifest.md", "markdown", _fab_md(spec)),
            _art(
                "gerber_manifest",
                "gerber_manifest.json",
                "json",
                {
                    "layers": ["Top", "Bottom", "Top Silk", "Bottom Silk", "Top Mask", "Bottom Mask", "Drill"],
                    "state": "demo-only",
                    "note": "P0 未写 EDA 工程，因此不声称已生成真实 Gerber。",
                },
            ),
        ],
        "bringup": [
            _art("test_plan", "test_plan.md", "markdown", _test_md(spec)),
            _art("fault_tree", "fault_tree.md", "markdown", _fault_md(spec)),
        ],
    }


def _requirements_md(spec: dict[str, Any]) -> str:
    return f"""# 需求摘要

- 描述：{spec['description']}
- 主控：**{spec['mcu']['part']}**
- 板框：{spec['board']['width']:g} × {spec['board']['height']:g} mm，{spec['board']['layers']} 层
- 电源：{spec['power']['input']}；轨：{', '.join(r.get('name','') for r in spec['power']['rails'])}
- IO：{len(spec['io'])} 个功能块{('（' + '、'.join(i['device'] for i in spec['io']) + '）') if spec['io'] else '（未明确要求外设，待模型 plan）'}
- 测试点：{len(spec['testpoints'])} 个

> 这是 P0 结构化演示；正式项目会由 Intake Agent 追问并生成完整需求。
"""


def _mcu_md(spec: dict[str, Any]) -> str:
    return f"""# 主控选择

**{spec['mcu']['part']}** · {spec['mcu']['package']} · {spec['mcu']['supply']}

选择理由：{spec['mcu']['reason']}

## 最小系统清单

- 3.3V 电源与去耦
- 复位/EN
- BOOT/下载
- USB / 调试接口
- 时钟（按主控）

## P0 边界

这是示例资料，不是最终 BOM。正式生成前必须通过 MCU Adapter：datasheet、pinmap、symbol、footprint、pad map 四方校验。
"""


def _pin_plan_md(spec: dict[str, Any]) -> str:
    lines = ["# 引脚规划", "", "| 设备 | 接口 | 引脚 | 电压 | 备注 |", "|---|---|---|---|---|"]
    for item in spec["io"]:
        lines.append(
            f"| {item['device']} | {item['interface']} | {', '.join(item['pins'])} | {item['voltage']} | {item.get('notes','')} |"
        )
    lines += ["", "> P0 引脚为示例规划；正式项目由 MCU Adapter 的 pinmap 校验复用/启动脚冲突。"]
    return "\n".join(lines) + "\n"


def _power_md(spec: dict[str, Any]) -> str:
    lines = ["# 电源预算", "", "| 轨 | 来源 | 负载 | 预算 |", "|---|---|---|---|"]
    for rail in spec["power"]["rails"]:
        lines.append(f"| {rail['name']} | {rail['source']} | {rail['load']} | {rail['budget']} |")
    lines += [
        "",
        "## 保护/去耦",
        "",
        *[f"- {x}" for x in spec["power"]["protection"]],
        *[f"- {x}" for x in spec["power"]["decoupling"]],
        "",
        "> 正式项目需要计算 LDO 压差/热耗、输入电流和保险丝余量。",
    ]
    return "\n".join(lines) + "\n"


def _schematic_md(spec: dict[str, Any]) -> str:
    io_lines = "\n".join(f"{i}. {item['device']}（{item.get('interface') or '接口待确认'}）" for i, item in enumerate(spec.get('io') or [], start=1))
    return f"""# 原理图方案（P0 预览）

## 块

1. {spec['power']['input']} 输入 + 保护
2. {spec['mcu']['part']} 最小系统
{io_lines or '（用户未明确要求外设，等待模型 plan，不默认屏幕/RTC/按键/蜂鸣器/LED）'}

## 检查

- 电源/地网络命名一致
- 复位/启动脚不被占用
- 只保留用户明确要求的外设

> 这是块级方案，不是可直接制造的原理图。真实 `.eprj3` 生成与 ERC 在 P1 接入。
"""


def _pcb_md(spec: dict[str, Any]) -> str:
    return f"""# PCB 方案（P0 预览）

- 板框：{spec['board']['width']:g} × {spec['board']['height']:g} mm，{spec['board']['layers']} 层
- 安装孔：4 × M3
- 开槽：20 × 5 mm
- USB-C 靠板边，留插拔空间
- 主控居中，I2C 屏幕/传感器靠一侧
- 电源入口 → 保护 → LDO → 负载，减小环路
- 测试点放在板边/易探位置

## 后续

真实 PCB 生成将使用模板布局 + 规则约束 + autorouter + DRC；P0 只展示板框和块级布局。
"""


def _fab_md(spec: dict[str, Any]) -> str:
    return """# 制造包清单（P0）

- BOM：见 `bom.csv`
- Gerber：待 EDA 工程生成
- 钻孔：待 EDA 工程生成
- PnP：待 EDA 工程生成
- STEP：待 EDA 工程生成

> P0 不声称已经生成真实制造文件；这里展示交付结构和检查项。
"""


def _test_md(spec: dict[str, Any]) -> str:
    rows = ["# 上电测试计划", "", "| TP | 网络 | 预期 | 用途 |", "|---|---|---|---|"]
    for tp in spec["testpoints"]:
        rows.append(f"| {tp['id']} | {tp['net']} | {tp['expected']} | {tp['purpose']} |")
    rows += [
        "",
        "## 顺序",
        "",
        "1. 不装主控/负载，限流 100mA，测 TP1 5V。",
        "2. 装 LDO，限流 200mA，测 TP2 3.3V。",
        "3. 装主控，限流 300mA，测 TP6 EN、TP3 GND。",
        "4. 扫描 I2C，测 TP4/TP5 空闲电平。",
        "5. 逐个装外设，观察电流。",
        "",
        "> 任何一步超限流/发热，立即断电。",
    ]
    return "\n".join(rows) + "\n"


def _fault_md(spec: dict[str, Any]) -> str:
    return """# 故障树（P0）

## 3.3V 只有 0.8V

1. 测 TP1（5V）是否正常。
2. 测 TP2（3.3V）对 GND 电阻，排除短路。
3. 测 LDO 输入/输出压差与温度。
4. 断开 3.3V 负载（0Ω/跳线），看电压是否恢复。
5. 检查 EN/复位是否被拉低。

## I2C 无响应

1. 测 TP4/TP5 空闲电平（应为 3.3V）。
2. 检查上拉/地址/0Ω。
3. 用扫描工具确认地址。

> P0 是流程示例；正式项目会把故障树绑定到具体网络和测试点。
"""


def make_project_payload(
    project_id: str,
    name: str,
    mode: str,
    description: str,
    fill_artifacts: bool = True,
) -> dict[str, Any]:
    spec = parse_spec(description)
    artifacts = build_artifacts(spec) if fill_artifacts else {}
    stages = []
    for i, stage in enumerate(STAGES):
        stages.append(
            {
                **stage,
                "status": "done" if fill_artifacts else "pending",
                "artifacts": [a["id"] for a in artifacts.get(stage["id"], [])] if fill_artifacts else [],
            }
        )
    return {
        "id": project_id,
        "name": name or "未命名开发板",
        "mode": mode or "beginner",
        "description": description,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "status": "done" if fill_artifacts else "draft",
        "current_stage": "bringup" if fill_artifacts else "intake",
        "running": False,
        "demo": True,
        "spec": spec,
        "stats": {
            "rounds": 0,
            "steps": 0,
            "tokens": None,
            "tok_per_s": None,
            "cache_hit": None,
            "started_at": now_iso(),
        },
        "stages": stages,
        "artifacts": artifacts,
        "messages": [
            {
                "role": "assistant",
                "content": f"我已经把你的需求拆成 9 个阶段：需求、主控、IO、电源、选型、原理图、PCB、制造包、上电测试。当前先跑到原理图：选型会查 datasheet，原理图会生成逻辑 netlist 和检查结果；EDA 写入/DRC 在后续阶段接入。",
                "at": now_iso(),
            }
        ],
    }
