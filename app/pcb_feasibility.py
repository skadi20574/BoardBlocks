"""PCB feasibility / architecture recommendation.

This is the missing "initial planning" step between schematic and PCB.  It does
not decide by MCU/MPN: it looks at component count, package family/pitch,
connector count, board area, high-speed interfaces, power nets and test points,
then recommends a board size and 2/4/6-layer stackup with a cost note.

Default is always 2 layers.  Multi-layer is recommended only when the real
geometry/interface set justifies it; 6 layers is never a status symbol.
"""

from __future__ import annotations

import math
import re
from typing import Any

SCHEMA = "boardblocks/pcb-feasibility/v1"

# Conservative body/keepout area in mm^2 per BOM line, used only as a first-pass
# density estimate.  Real footprint geometry is read later from EDA; these are
# planning values, not manufacturing dimensions.
PKG_AREA = {
    "0201": 2, "0402": 5, "0603": 9, "0805": 14, "1206": 22, "1210": 28,
    "1812": 45, "2010": 55, "2512": 70,
    "SOT-23": 18, "SOT-223": 35, "SOD-123": 12, "SMA": 30, "SMB": 45, "SMC": 70,
    "SOP-8": 45, "SOP-16": 80, "SOIC-8": 55, "SOIC-16": 100,
    "TSSOP": 60, "SSOP": 60, "QFN": 80, "QFP": 220, "LQFP": 260, "TQFP": 260,
    "BGA": 500, "DIP": 180, "PDIP": 180,
    "USB-C": 140, "TYPE-C": 140, "HEADER": 120, "CONN": 120, "TERMINAL": 140,
    "LCD": 500, "OLED": 350, "RELAY": 400, "CRYSTAL": 40,
}

HIGH_SPEED_PATTERNS = (
    ("USB", r"usb|dp|dn|d\+|d-|vbus"),
    ("Ethernet", r"eth|mdio|rgmii|phy|magnetics"),
    ("PCIe", r"pcie|petp|petn|perp|pern|serdes"),
    ("DDR", r"ddr|dq\d|dqs|addr|cke|odt|zq"),
    ("MIPI/LVDS", r"mipi|lvds|dsi|csi"),
    ("RF", r"rf|ant|antenna|lna|pa_|tx_|rx_|if_"),
)


def _pkg_area(package: str, category: str) -> float:
    text = f"{package} {category}".upper()
    best = 35.0
    for key, area in PKG_AREA.items():
        if key in text:
            best = max(best, float(area))
    if "LQFP" in text or "QFP" in text:
        best = max(best, 260.0)
    if "BGA" in text:
        best = max(best, 500.0)
    return best


def _pitch(package: str) -> float | None:
    t = str(package or "").lower().replace(" ", "")
    m = re.search(r"(?:p|pitch)[-_]?(\d+(?:\.\d+)?)", t)
    if m:
        return float(m.group(1))
    for p in (0.4, 0.5, 0.65, 0.8, 1.0, 1.27, 2.0, 2.54):
        if f"{p:g}" in t or f"{p:.2f}".rstrip("0").rstrip(".") in t:
            return p
    return None


def evaluate(spec: dict[str, Any], outline: dict[str, Any] | None = None) -> dict[str, Any]:
    design = spec.get("design") or {}
    comps = design.get("components") or []
    nets = design.get("nets") or []
    board = spec.get("board") or {}
    geom = ((outline or {}).get("geometry") or {}) if isinstance(outline, dict) else {}
    width = float(geom.get("width") or board.get("width") or 50)
    height = float(geom.get("height") or board.get("height") or 50)
    area = max(1.0, width * height)
    qty = sum(max(1, int(c.get("qty") or 1)) for c in comps) or len(comps)
    component_area = sum(max(1, int(c.get("qty") or 1)) * _pkg_area(str(c.get("package") or ""), str(c.get("category") or "")) for c in comps)
    # Placement needs routing channels, keepouts, mounting/test access.
    required_area = max(component_area * 1.35, qty * 45.0) + 250.0
    min_side = max(35.0, math.sqrt(required_area) * 1.08)
    density = qty / max(1.0, area / 100.0)  # components per cm^2
    pitches = [p for p in (_pitch(str(c.get("package") or "")) for c in comps) if p]
    min_pitch = min(pitches) if pitches else None

    names = " ".join(str(n.get("name") or "") for n in nets).lower()
    highs = [label for label, pat in HIGH_SPEED_PATTERNS if re.search(pat, names, re.I)]
    connectors = [c for c in comps if re.search(r"usb|connector|header|terminal|type-c|rj45|hdmi", f"{c.get('category')} {c.get('package')} {c.get('mpn')}", re.I)]
    has_bga = any("bga" in str(c.get("package") or "").lower() for c in comps)
    has_fine = (min_pitch is not None and min_pitch <= 0.65) or has_bga
    power_nets = [n for n in nets if re.search(r"gnd|vcc|vdd|vbus|5v|3v3|12v|24v|pump|motor", str(n.get("name") or ""), re.I)]

    reasons: list[str] = []
    warnings: list[str] = []
    layers = 2

    # 2 layers is the default.  A single 0.5mm-pitch connector by itself is not
    # enough to force 4 layers; it is a fanout/local-rule issue.  DDR/PCIe/RF,
    # BGA, or dense fine-pitch + many nets justify the cost.
    if highs and any(h in highs for h in ("DDR", "PCIe", "RF", "Ethernet")):
        layers = 4
        reasons.append(f"存在 {', '.join(highs)} 等高速/射频接口，需要连续参考平面和回流路径")
    if has_bga:
        layers = max(layers, 4)
        reasons.append("存在 BGA/高密度封装，2 层难以完成扇出与参考平面")
    if density > 2.8 or (has_fine and len(nets) > 25) or (has_bga and density > 2.0):
        layers = max(layers, 4)
        reasons.append(f"器件密度 {density:.1f} 个/cm²、{len(connectors)} 个连接器、{len(nets)} 个网络，2 层布线余量不足")
    if layers >= 4 and (has_bga or "DDR" in highs or "PCIe" in highs) and density > 3.0:
        layers = 6
        reasons.append("高密度 + DDR/PCIe/BGA，建议 6 层以获得完整参考平面和电源层")

    # Recommended outline: keep the user's aspect ratio when possible, but grow
    # to the planning area.  Round to 5mm; never shrink a user outline silently.
    aspect = width / height if height else 1.0
    rec_w = max(width, min_side * math.sqrt(aspect))
    rec_h = max(height, min_side / math.sqrt(aspect))
    rec_w = math.ceil(rec_w / 5.0) * 5.0
    rec_h = math.ceil(rec_h / 5.0) * 5.0
    if rec_w * rec_h < required_area:
        scale = math.sqrt(required_area / (rec_w * rec_h))
        rec_w = math.ceil(rec_w * scale / 5.0) * 5.0
        rec_h = math.ceil(rec_h * scale / 5.0) * 5.0

    if width * height < required_area * 0.75:
        warnings.append(f"当前 {width:g}×{height:g}mm 对 {qty} 个器件偏紧；建议至少约 {rec_w:g}×{rec_h:g}mm")
    if min_pitch and min_pitch <= 0.5:
        warnings.append(f"最细 pitch {min_pitch:g}mm，需要局部 fine-pitch fanout；不要用普通 10/8mil 规则硬布")
    if layers >= 4:
        warnings.append("多层会增加成本；仅当 2 层无法满足密度/参考平面/高速接口时采用")
    else:
        reasons.append("当前密度/接口在 2 层可接受；优先 2 层控制成本")

    stackups = {
        2: ["L1 信号/器件", "L2 信号/地（尽量完整 GND）"],
        4: ["L1 信号/器件", "L2 完整 GND", "L3 电源", "L4 信号/器件"],
        6: ["L1 信号", "L2 GND", "L3 信号", "L4 电源", "L5 GND", "L6 信号"],
    }
    return {
        "schema": SCHEMA,
        "ok": True,
        "component_count": qty,
        "net_count": len(nets),
        "connector_count": len(connectors),
        "power_net_count": len(power_nets),
        "density_per_cm2": round(density, 2),
        "estimated_component_area_mm2": round(component_area, 1),
        "estimated_required_area_mm2": round(required_area, 1),
        "min_pitch_mm": min_pitch,
        "high_speed": highs,
        "recommended": {
            "width": rec_w,
            "height": rec_h,
            "layers": layers,
            "stackup": stackups[layers],
            "keep_current_size": rec_w <= width and rec_h <= height,
        },
        "cost_note": "2 层成本最低；4 层约增加板费/工程费；6 层仅在高密度高速设计中使用。"
                     if layers > 2 else "优先 2 层，成本最低。",
        "reasons": reasons,
        "warnings": warnings,
        "confidence": "medium" if min_pitch is None else "high",
    }
