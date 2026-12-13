"""Power-integrity / high-current planning for the BoardBlocks PCB agent.

This module is pure geometry + estimation; it never calls the EDA API.  The
generator (``app.eda_pcb``) feeds it the real pad readback and the agent route
plan, and creates the geometry this module returns:

* **local shaped fills** around the real copper of high-current pads (inductor /
  MOSFET / terminal / supply-net pads), sized from the real pad geometry and
  kept at the board DRC clearance from foreign copper -- not a whole-board pour;
* **wide tracks** for high-current nets (the router consumes ``net_widths``);
* **dense via arrays** when a high-current net changes layer (a single via is
  never accepted for a high-current net: the count comes from an IPC-style
  ampacity estimate);
* **GND stitching / island vias** that tie isolated GND pads or pour islands to
  the opposite GND plane.

All current/count numbers here are *engineering estimates* from the IPC-2221
(1 oz, 10 degC rise) empirical formula; they are reported as estimates, never
as measured or simulated results.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable

from . import pcb_router

#: Net-name tokens that identify a power rail regardless of the board design.
POWER_NAME_TOKENS = (
    "vcc", "vdd", "vin", "vbus", "vbat", "vss", "vmotor", "vm", "vs",
    "pwr", "power", "v+", "+5v", "+3v3", "+3.3v", "+12v", "12v", "24v", "5v", "3v3", "3.3v",
    "vcc_io", "vdd_io", "vcc5", "vcc3", "vph", "vmain", "vout", "vreg",
)
#: Net-name tokens that identify a high-current load path.
LOAD_NAME_TOKENS = (
    "motor", "pump", "relay", "solenoid", "heater", "fan", "actuator", "coil",
    "stepper", "servo", "lamp", "load", "out+", "out-", "driver_out",
)
#: Direction/control tokens: these are logic-level and must not be widened.
SIGNAL_NAME_TOKENS = (
    "gate", "g_", "enable", "en_", "ctrl", "control", "sense", "feedback", "fb",
    "pwm", "sig", "adc", "ain", "mosi", "miso", "sck", "scl", "sda", "tx", "rx",
    "dp", "dn", "usb", "xtal", "clk", "rst", "reset", "sw", "key", "boot", "nc",
    "buzzer", "led", "d+", "d-", "ch_", "uart", "i2c", "spi",
)
#: Component category / part-name tokens of high-current devices.
HIGH_CURRENT_PART_TOKENS = (
    "inductor", "choke", "mosfet", "mos", "transistor", "triac", "igbt",
    "relay", "fuse", "driver", "regulator", "buck", "boost", "ldo", "dcdc",
    "terminal", "connector", "header", "screw", "power",
)
#: Pad half-extent (mil) above which a terminal/connector pad looks like a
#: high-current pin rather than a 0.5 mm signal pin (0.55 mm here).
MIN_TERMINAL_PAD_HALF_MIL = 22.0
#: Copper thickness of the JLCPCB 1 oz default finish, in mil (1.378 mil).
COPPER_THICKNESS_OZ_MIL = 1.378
#: Via barrel plating thickness assumed for the ampacity estimate, in mil.
VIA_PLATING_MIL = 1.0
#: Default copper temperature rise used by the IPC estimate, in degC.
DEFAULT_TEMP_RISE_C = 10.0
#: Safety factor applied on top of the IPC estimate.
CURRENT_SAFETY = 1.5
#: Default current when the spec gives no usable number, in ampere.
DEFAULT_POWER_CURRENT_A = 1.0
#: Hard cap on how much a high-current net may be widened, in mil.  The router
#: keeps obstacles inflated by this width, so the cap keeps the board routable.
MAX_POWER_TRACK_WIDTH_MIL = 16.0

_AMP_RE = re.compile(r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(?:a|A)(?![A-Za-z0-9])")
_GND_NAMES = {"gnd", "ground", "agnd", "dgnd", "gnd_d", "gnd_a", "earth", "vss"}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def net_kind(net: str) -> str:
    """Classify a net name by generic tokens (``power`` / ``load`` / ``signal``)."""
    name = str(net or "").strip().lower()
    if not name or name in _GND_NAMES:
        return "gnd"
    if any(token in name for token in SIGNAL_NAME_TOKENS):
        return "signal"
    if any(token in name for token in POWER_NAME_TOKENS):
        return "power"
    if any(token in name for token in LOAD_NAME_TOKENS):
        return "load"
    return "signal"


def parse_current_a(text: Any) -> float | None:
    """Largest ``x A`` figure in free text (spec power descriptions)."""
    if not isinstance(text, str):
        return None
    values = [float(match.group(1)) for match in _AMP_RE.finditer(text)]
    if not values:
        return None
    return max(values)


def copper_layers_for(count: int) -> list[int]:
    """Copper layer ids for a stackup: Top=1, Bottom=2, InnerN=14+N."""
    count = int(count)
    if count < 2:
        count = 2
    return [1, 2] + [15 + index for index in range(count - 2)]


def normalize_layer_count(value: Any) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 2
    if count not in (2, 4, 6, 8):
        return 2
    return count


# ---------------------------------------------------------------------------
# IPC-style ampacity estimates
# ---------------------------------------------------------------------------
def ipc_current_a(area_mil2: float, temp_rise_c: float = DEFAULT_TEMP_RISE_C, internal: bool = False) -> float:
    """IPC-2221 empirical conductor current for a copper cross-section.

    ``I = k * dT^0.44 * A^0.725`` with ``k = 0.024`` (internal) / ``0.048``
    (external) and ``A`` in square mil.  This is a rule-of-thumb estimate, not a
    simulation and not a guarantee.
    """
    area = max(0.0, _num(area_mil2))
    if area <= 0:
        return 0.0
    k = 0.024 if internal else 0.048
    rise = max(1.0, _num(temp_rise_c, DEFAULT_TEMP_RISE_C))
    return k * (rise ** 0.44) * (area ** 0.725)


def current_to_area_mil2(current_a: float, temp_rise_c: float = DEFAULT_TEMP_RISE_C, internal: bool = False) -> float:
    """Inverse of :func:`ipc_current_a` (copper area needed for a current)."""
    current = max(0.0, _num(current_a))
    if current <= 0:
        return 0.0
    k = 0.024 if internal else 0.048
    rise = max(1.0, _num(temp_rise_c, DEFAULT_TEMP_RISE_C))
    return (current / (k * (rise ** 0.44))) ** (1.0 / 0.725)


def track_width_mil(
    current_a: float,
    *,
    copper_oz: float = 1.0,
    temp_rise_c: float = DEFAULT_TEMP_RISE_C,
    internal: bool = False,
) -> float:
    """Estimated track width (mil) for a current on an outer/inner layer."""
    area = current_to_area_mil2(current_a, temp_rise_c, internal)
    thickness = max(0.1, _num(copper_oz, 1.0) * COPPER_THICKNESS_OZ_MIL)
    return round(area / thickness, 2) if area > 0 else 0.0


def via_copper_area_mil2(hole_mil: float, plating_mil: float = VIA_PLATING_MIL) -> float:
    """Conducting barrel cross-section of one via (barrel plating only)."""
    hole = max(0.1, _num(hole_mil, pcb_router.VIA_HOLE))
    plating = max(0.1, _num(plating_mil, VIA_PLATING_MIL))
    return math.pi * hole * plating


def via_count_for_current(
    current_a: float,
    *,
    hole_mil: float = pcb_router.VIA_HOLE,
    plating_mil: float = VIA_PLATING_MIL,
    temp_rise_c: float = DEFAULT_TEMP_RISE_C,
    internal: bool = False,
    safety: float = CURRENT_SAFETY,
    max_vias: int = 12,
) -> dict[str, Any]:
    """Estimated size of a via array for a high-current layer change.

    A high-current net must never use a single via: the returned ``count`` is
    at least 2 even when one via would nominally carry the current.
    """
    per_via = ipc_current_a(via_copper_area_mil2(hole_mil, plating_mil), temp_rise_c, internal)
    required = max(0.0, _num(current_a))
    raw = (required * max(1.0, _num(safety, CURRENT_SAFETY))) / per_via if per_via > 0 else max_vias
    count = max(2, int(math.ceil(raw - 1e-9)))
    return {
        "count": min(max_vias, count),
        "current_a": round(required, 3),
        "per_via_a": round(per_via, 3),
        "area_per_via_mil2": round(via_copper_area_mil2(hole_mil, plating_mil), 2),
        "safety": safety,
        "temp_rise_c": temp_rise_c,
        "estimate": "IPC-2221/IPC-2152 经验公式估算（1 oz、dT=10°C），非仿真",
    }


# ---------------------------------------------------------------------------
# Power-net identification
# ---------------------------------------------------------------------------
def identify_power_nets(pads: Iterable[dict[str, Any]], spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Identify high-current nets from spec power data, components and pad size.

    Generic heuristics only -- no designator of any specific board is special
    cased.  A net is high-current when at least one of these holds:

    1. its name is a power-rail token (``5V``/``VCC``/``VBUS``/``VBAT``/...);
    2. its name is a load token (``MOTOR``/``PUMP``/``RELAY``/...) and it is not
       a gate/enable/control signal;
    3. it is connected to a power component (inductor / MOSFET / regulator /
       driver / fuse / relay / terminal / connector) *and* has at least two
       pads and one pad whose half extent exceeds 22 mil.

    Current is parsed from the spec's power descriptions where possible; the
    value is explicitly an estimate.
    """
    spec = spec or {}
    power = spec.get("power") if isinstance(spec.get("power"), dict) else {}
    design = spec.get("design") if isinstance(spec.get("design"), dict) else {}
    components = {
        str(item.get("ref") or ""): item
        for item in (design.get("components") or [])
        if isinstance(item, dict)
    }
    rails = [str(item.get("name") or "") for item in (power.get("rails") or []) if isinstance(item, dict)]
    rail_text = " ".join(
        str(power.get(key) or "")
        for key in ("input", "notes", "summary")
    ) + " " + " ".join(
        " ".join(str(rail.get(key) or "") for key in ("name", "source", "load", "budget", "current"))
        for rail in (power.get("rails") or [])
        if isinstance(rail, dict)
    )
    global_current = parse_current_a(rail_text)

    # net -> pads / refs / max pad half extent
    net_pads: dict[str, list[dict[str, Any]]] = {}
    for pad in pads or []:
        net = str(pad.get("net") or "").strip()
        if not net:
            continue
        net_pads.setdefault(net, []).append(pad)

    nets: list[dict[str, Any]] = []
    for net, net_pad_list in sorted(net_pads.items(), key=lambda item: item[0].lower()):
        kind = net_kind(net)
        if kind in {"gnd", "signal"}:
            continue
        refs = sorted({str(p.get("ref") or "") for p in net_pad_list if p.get("ref")})
        categories: list[str] = []
        power_refs: list[str] = []
        for ref in refs:
            info = components.get(ref) or {}
            label = " ".join(
                str(info.get(key) or "") for key in ("category", "kind", "mpn", "package", "confirmed_mpn")
            ).lower()
            if any(token in label for token in HIGH_CURRENT_PART_TOKENS):
                power_refs.append(ref)
            if label:
                categories.append(label)
        max_half = 0.0
        for pad in net_pad_list:
            size = pad.get("size")
            if isinstance(size, (list, tuple)) and len(size) >= 2:
                hw = abs(_num(size[0])) / 2.0
                hh = abs(_num(size[1])) / 2.0
            else:
                hw = abs(_num(pad.get("hw")))
                hh = abs(_num(pad.get("hh")))
            max_half = max(max_half, hw, hh)

        reasons: list[str] = []
        if kind == "power":
            reasons.append("电源网络命名")
        if kind == "load":
            reasons.append("电机/负载网络命名")
        if power_refs:
            reasons.append("连接功率器件 " + "/".join(power_refs[:4]))
        if not reasons:
            continue
        if kind not in {"power", "load"} and not (power_refs and len(net_pad_list) >= 2 and max_half >= MIN_TERMINAL_PAD_HALF_MIL):
            # A component-side net is only promoted when it also looks like a
            # terminal/inductor high-current pin.
            continue

        current = None
        for rail in rails:
            if rail and rail.lower() == net.lower():
                current = parse_current_a(rail_text)
                break
        if current is None:
            current = global_current
        if current is None:
            current = DEFAULT_POWER_CURRENT_A
        current = min(10.0, max(0.2, current))
        width = track_width_mil(current)
        nets.append(
            {
                "net": net,
                "kind": kind,
                "current_a": round(current, 3),
                "current_source": "spec 电源描述估算" if global_current else "默认估算值",
                "reason": "、".join(reasons),
                "refs": refs,
                "pads": len(net_pad_list),
                "max_pad_half_mil": round(max_half, 2),
                "required_track_mil": width,
                "applied_track_mil": round(min(max(pcb_router.TRACK_WIDTH, width), MAX_POWER_TRACK_WIDTH_MIL), 2),
                "temp_rise_c": DEFAULT_TEMP_RISE_C,
            }
        )
    return {
        "nets": nets,
        "net_names": [entry["net"] for entry in nets],
        "widths": {entry["net"]: entry["applied_track_mil"] for entry in nets},
        "source": "spec 电源/器件通用阈值识别（非按型号特调）",
        "estimate_note": "电流/线宽/过孔数均为 IPC 经验公式估算，未做热仿真",
    }


# ---------------------------------------------------------------------------
# Copper field (obstacle bookkeeping shared by fills / vias)
# ---------------------------------------------------------------------------
class CopperField:
    """Foreign-copper clearance queries used to place fills, vias and tracks."""

    def __init__(
        self,
        pads: list[dict[str, Any]],
        segments: list[dict[str, Any]],
        vias: list[dict[str, Any]],
        board: dict[str, Any],
        *,
        clearance: float = pcb_router.CLEARANCE,
        via_hole: float = pcb_router.VIA_HOLE,
        via_diameter: float = pcb_router.VIA_DIAMETER,
        edge_margin: float = pcb_router.EDGE_MARGIN,
    ) -> None:
        self.pads = [pad for pad in pads if pad.get("net")]
        self.segments = [seg for seg in segments if seg.get("net")]
        self.vias = [via for via in vias if via.get("net")]
        self.clearance = float(clearance)
        self.via_hole = float(via_hole)
        self.via_diameter = float(via_diameter)
        self.edge_margin = float(edge_margin)
        self.x0 = _num(board.get("x0"))
        self.y0 = _num(board.get("y0"))
        self.x1 = _num(board.get("x1"))
        self.y1 = _num(board.get("y1"))

    # -- basic predicates ----------------------------------------------
    def _pad_of(self, pad: dict[str, Any]) -> tuple[float, float, float, float]:
        return (
            _num(pad.get("x")),
            _num(pad.get("y")),
            abs(_num(pad.get("hw"), pcb_router.DEFAULT_PAD_RADIUS)),
            abs(_num(pad.get("hh"), pcb_router.DEFAULT_PAD_RADIUS)),
        )

    def inside_board(self, x: float, y: float, margin: float = 0.0) -> bool:
        return (
            self.x0 + margin <= x <= self.x1 - margin
            and self.y0 + margin <= y <= self.y1 - margin
        )

    def pad_gap(self, x: float, y: float, net: str, layers: Iterable[int], radius: float = 0.0) -> float:
        """Smallest gap from circle (x, y, radius) to a foreign pad on ``layers``."""
        best = 1e18
        layer_set = set(layers)
        for pad in self.pads:
            if pad.get("net") == net:
                continue
            if layer_set and not (set(pad.get("layers") or []) & layer_set):
                continue
            px, py, hw, hh = self._pad_of(pad)
            best = min(best, pcb_router._point_rect_distance(x, y, px, py, hw, hh) - radius)
        return best

    def hole_gap(self, x: float, y: float, radius: float = 0.0, net: str | None = None) -> float:
        best = 1e18
        for pad in self.pads:
            if net is not None and pad.get("net") == net:
                continue
            if pad.get("hole_x") is None:
                continue
            best = min(
                best,
                pcb_router._point_rect_distance(
                    x, y, pad.get("hole_x"), pad.get("hole_y"), pad.get("hole_hw"), pad.get("hole_hh")
                )
                - radius,
            )
        return best

    def track_gap(self, x: float, y: float, net: str, layers: Iterable[int], radius: float = 0.0) -> float:
        best = 1e18
        layer_set = set(layers)
        for seg in self.segments:
            if seg.get("net") == net:
                continue
            if layer_set and int(seg.get("layer") or 1) not in layer_set:
                continue
            best = min(
                best,
                pcb_router._point_seg_distance(x, y, (seg["x1"], seg["y1"]), (seg["x2"], seg["y2"]))
                - float(seg.get("width") or pcb_router.TRACK_WIDTH) / 2.0
                - radius,
            )
        return best

    def via_gap(self, x: float, y: float, net: str, radius: float = 0.0) -> float:
        best = 1e18
        for via in self.vias:
            if via.get("net") == net:
                continue
            best = min(
                best,
                math.hypot(x - _num(via.get("x")), y - _num(via.get("y")))
                - _num(via.get("diameter"), self.via_diameter) / 2.0
                - radius,
            )
        return best

    # -- placement checks ---------------------------------------------
    def via_safe(
        self,
        x: float,
        y: float,
        net: str,
        layers: Iterable[int],
        *,
        extra_clearance: float = 0.0,
    ) -> tuple[bool, str]:
        radius = self.via_diameter / 2.0
        if not self.inside_board(x, y, self.edge_margin + radius):
            return False, "outside_board"
        need = self.clearance + pcb_router.RULE_MARGIN + extra_clearance
        if self.pad_gap(x, y, net, layers, radius) < need:
            return False, "pad_spacing"
        if self.track_gap(x, y, net, layers, radius) < need:
            return False, "track_spacing"
        if self.via_gap(x, y, net, radius) < need:
            return False, "via_spacing"
        if self.hole_gap(x, y, self.via_hole / 2.0) < pcb_router.HOLE_TO_HOLE + pcb_router.RULE_MARGIN:
            return False, "hole_to_hole"
        return True, ""

    def segment_safe(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        net: str,
        layer: int,
        *,
        width: float,
        extra_clearance: float = 0.0,
    ) -> tuple[bool, str]:
        half = width / 2.0
        need = self.clearance + pcb_router.RULE_MARGIN + extra_clearance
        if not (self.inside_board(x1, y1, half) and self.inside_board(x2, y2, half)):
            return False, "outside_board"
        seg = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "net": net, "layer": int(layer)}
        for pad in self.pads:
            if pad.get("net") == net or int(layer) not in (pad.get("layers") or []):
                continue
            px, py, hw, hh = self._pad_of(pad)
            if pcb_router._seg_rect_distance(seg, px, py, hw, hh) - half < need:
                return False, "pad_spacing"
        for other in self.segments:
            if other.get("net") == net or int(other.get("layer") or 1) != int(layer):
                continue
            if pcb_router._seg_seg_distance(seg, other) - half - float(other.get("width") or 0) / 2.0 < need:
                return False, "track_spacing"
        for via in self.vias:
            if via.get("net") == net:
                continue
            if pcb_router._point_seg_distance(_num(via.get("x")), _num(via.get("y")), (x1, y1), (x2, y2)) - (
                _num(via.get("diameter"), self.via_diameter) / 2.0 + half
            ) < need:
                return False, "via_spacing"
        for pad in self.pads:
            if pad.get("hole_x") is None:
                continue
            hole = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
            if pcb_router._seg_rect_distance(hole, pad.get("hole_x"), pad.get("hole_y"),
                                             pad.get("hole_hw") or 0.0, pad.get("hole_hh") or 0.0) - half < (
                pcb_router.HOLE_TO_COPPER + pcb_router.RULE_MARGIN
            ):
                return False, "hole_to_copper"
        return True, ""

    def pad_rect_min_gap(
        self,
        x: float,
        y: float,
        hw: float,
        hh: float,
        net: str,
        layer: int,
        ignore: Iterable[int] = (),
    ) -> float:
        """Smallest gap from a copper rectangle to foreign copper on a layer."""
        best = 1e18
        for index, pad in enumerate(self.pads):
            if index in ignore or pad.get("net") == net or int(layer) not in (pad.get("layers") or []):
                continue
            px, py, phw, phh = self._pad_of(pad)
            dx = max(abs(x - px) - (hw + phw), 0.0)
            dy = max(abs(y - py) - (hh + phh), 0.0)
            best = min(best, math.hypot(dx, dy))
        for seg in self.segments:
            if seg.get("net") == net or int(seg.get("layer") or 1) != int(layer):
                continue
            best = min(
                best,
                pcb_router._seg_rect_distance(seg, x, y, hw, hh) - float(seg.get("width") or 0) / 2.0,
            )
        for via in self.vias:
            if via.get("net") == net:
                continue
            best = min(
                best,
                pcb_router._point_rect_distance(x, y, _num(via.get("x")), _num(via.get("y")), 0.0, 0.0)
                - _num(via.get("diameter"), self.via_diameter) / 2.0,
            )
        return best


# ---------------------------------------------------------------------------
# Local shaped fills for high-current pads
# ---------------------------------------------------------------------------
def _pad_layers(pad: dict[str, Any]) -> list[int]:
    layers = [int(layer) for layer in (pad.get("layers") or [1])]
    return layers or [1]


def _pad_half(pad: dict[str, Any]) -> tuple[float, float]:
    hw = abs(_num(pad.get("hw"), pcb_router.DEFAULT_PAD_RADIUS))
    hh = abs(_num(pad.get("hh"), pcb_router.DEFAULT_PAD_RADIUS))
    return hw, hh


def plan_power_fills(
    pads: list[dict[str, Any]],
    power_nets: Iterable[str],
    field: CopperField,
    *,
    fill_line_width: float = 2.0,
    min_margin_mil: float = 3.0,
    max_margin_mil: float = 18.0,
    max_fills: int = 60,
) -> dict[str, Any]:
    """Local pad-shaped fills around the real copper of high-current pads.

    The fill is a rounded rectangle that follows the *real* pad footprint (the
    rotation-adjusted half extents are used) and is inflated by as much copper
    as the nearest foreign copper / board edge allows, keeping the full DRC
    clearance plus a safety margin.  Pads with no room are skipped and reported.
    """
    wanted = {str(net).strip().lower() for net in power_nets}
    fills: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    line_half = max(0.0, fill_line_width) / 2.0
    for pad in pads or []:
        net = str(pad.get("net") or "").strip()
        if not net or net.lower() not in wanted:
            continue
        if len(fills) >= max_fills:
            break
        layer = min(_pad_layers(pad))
        hw, hh = _pad_half(pad)
        px, py = _num(pad.get("x")), _num(pad.get("y"))
        desired = min(max_margin_mil, field.clearance + line_half + 2.0)
        # Room to the nearest foreign copper: the fill edge may sit at
        # gap - clearance - fill-stroke/2 - margin.
        gap = field.pad_rect_min_gap(px, py, hw, hh, net, layer)
        allowed = gap - field.clearance - line_half - pcb_router.RULE_MARGIN
        # Room to the board edge.
        edge = min(
            px - hw - field.x0,
            field.x1 - px - hw,
            py - hh - field.y0,
            field.y1 - py - hh,
        ) - field.clearance - line_half - pcb_router.RULE_MARGIN
        margin = min(desired, allowed, edge)
        if margin < min_margin_mil:
            skipped.append(
                {
                    "net": net,
                    "ref": str(pad.get("ref") or ""),
                    "number": str(pad.get("number") or ""),
                    "x": round(px, 2),
                    "y": round(py, 2),
                    "reason": "周围空间不足",
                    "allowed_margin_mil": round(margin, 2),
                }
            )
            continue
        width = round(2 * (hw + margin), 2)
        height = round(2 * (hh + margin), 2)
        round_radius = round(max(0.0, min(width, height) * 0.18), 2)
        # R-mode polygon (x, y = top-left of the rectangle).  PCB coordinates
        # are used directly, matching how the board outline / pour borders are
        # created by the generator.
        polygon = ["R", round(px - width / 2, 2), round(py - height / 2, 2), width, height, 0, round_radius]
        fills.append(
            {
                "kind": "power_pad_fill",
                "net": net,
                "layer": layer,
                "x": round(px, 2),
                "y": round(py, 2),
                "width": width,
                "height": height,
                "margin_mil": round(margin, 2),
                "line_width": fill_line_width,
                "polygon": polygon,
                "ref": str(pad.get("ref") or ""),
                "number": str(pad.get("number") or ""),
                "pad_half": [round(hw, 2), round(hh, 2)],
            }
        )
    return {
        "fills": fills,
        "skipped": skipped,
        "note": "局部异形铺铜：按真实焊盘尺寸/旋转外扩，保留 DRC 间距；只覆盖大电流焊盘附近，不是整板铺铜",
    }


# ---------------------------------------------------------------------------
# Dense via arrays for high-current layer changes
# ---------------------------------------------------------------------------
def plan_power_via_arrays(
    route_vias: list[dict[str, Any]],
    power_nets: Iterable[str],
    current_by_net: dict[str, float],
    field: CopperField,
    *,
    via_hole: float = pcb_router.VIA_HOLE,
    via_diameter: float = pcb_router.VIA_DIAMETER,
    layer_count: int = 2,
    max_arrays: int = 24,
) -> dict[str, Any]:
    """Replace each high-current single via with a validated dense via array."""
    wanted = {str(net).strip().lower(): str(net) for net in power_nets}
    arrays: list[dict[str, Any]] = []
    extra_vias: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    placed: list[dict[str, Any]] = []
    pitch = via_diameter + field.clearance + 2.0
    offsets = [(0, 0)]
    for ring in (1, 2):
        for dx in range(-ring, ring + 1):
            for dy in range(-ring, ring + 1):
                if max(abs(dx), abs(dy)) != ring:
                    continue
                offsets.append((dx * pitch, dy * pitch))
    for via in route_vias or []:
        net = str(via.get("net") or "").strip()
        key = net.lower()
        if key not in wanted or len(arrays) >= max_arrays:
            continue
        current = _num(current_by_net.get(wanted[key]), DEFAULT_POWER_CURRENT_A)
        estimate = via_count_for_current(current, hole_mil=via_hole)
        wanted_count = max(2, estimate["count"])
        anchor = (_num(via.get("x")), _num(via.get("y")))
        size = {
            "net": wanted[key],
            "kind": "power_via_array",
            "current_a": round(current, 3),
            "estimated_count": wanted_count,
            "hole": via_hole,
            "diameter": via_diameter,
            "via_type": 0,
            "anchor": [round(anchor[0], 2), round(anchor[1], 2)],
            "estimate": estimate,
            "vias": [],
        }
        # Keep the router's own via as the anchor; add the remaining ring.
        ok, _reason = field.via_safe(anchor[0], anchor[1], wanted[key], (1, 2))
        candidates = [(offset, 0) for offset in offsets] if ok else [(offset, 0) for offset in offsets[1:]]
        for (dx, dy), _tag in candidates:
            if len(size["vias"]) >= wanted_count:
                break
            x, y = round(anchor[0] + dx, 2), round(anchor[1] + dy, 2)
            if any(math.hypot(x - p[0], y - p[1]) < via_diameter + field.clearance for p in placed):
                continue
            safe, _why = field.via_safe(x, y, wanted[key], (1, 2))
            if not safe:
                continue
            placed.append((x, y))
            size["vias"].append({"net": wanted[key], "x": x, "y": y, "hole": via_hole, "diameter": via_diameter, "via_type": 0})
            if (dx, dy) != (0, 0):
                extra_vias.append(size["vias"][-1])
        if len(size["vias"]) < 2:
            skipped.append(
                {
                    "net": wanted[key],
                    "x": round(anchor[0], 2),
                    "y": round(anchor[1], 2),
                    "reason": "周围空间不足以放下密集过孔阵列（真实结果，未用单孔冒充）",
                    "placed": len(size["vias"]),
                }
            )
            placed = [p for p in placed if p not in [(v["x"], v["y"]) for v in size["vias"]]]
            continue
        arrays.append(size)
    return {
        "arrays": arrays,
        "extra_vias": extra_vias,
        "skipped": skipped,
        "note": "大电流换层使用密集阵列过孔；孔数按 IPC 经验公式估算并留 1.5 倍安全系数",
    }


# ---------------------------------------------------------------------------
# GND stitching / island vias
# ---------------------------------------------------------------------------
def _gnd_pads(pads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [pad for pad in pads or [] if str(pad.get("net") or "").strip().lower() in _GND_NAMES]


def plan_gnd_stitch_vias(
    pads: list[dict[str, Any]],
    field: CopperField,
    *,
    via_hole: float = pcb_router.VIA_HOLE,
    via_diameter: float = pcb_router.VIA_DIAMETER,
    track_width: float = pcb_router.TRACK_WIDTH,
    max_total: int = 80,
    grid_step: float | None = None,
) -> dict[str, Any]:
    """Plan GND stitching vias that tie isolated pads/islands to the GND plane.

    1. One stitching via beside every *SMD* GND pad that has room (a short
       same-net track joins pad and via, so the pad is no longer floating).
    2. A coarse grid of GND vias over the board to tie the top and bottom GND
       pours together, bounded by ``max_total``.

    Every via (and the pad-to-via stitch track) is validated against all foreign
    pads/tracks/vias and the hole-to-hole rule before it is planned.
    """
    gnd = _gnd_pads(pads)
    vias: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    used: list[tuple[float, float]] = []

    def _free(x: float, y: float) -> bool:
        for px, py in used:
            if math.hypot(x - px, y - py) < via_diameter + field.clearance:
                return False
        return True

    def _add(net: str, x: float, y: float, via_type: int, track: dict[str, Any] | None = None) -> None:
        vias.append(
            {
                "net": net,
                "x": round(x, 2),
                "y": round(y, 2),
                "hole": via_hole,
                "diameter": via_diameter,
                "via_type": via_type,
                "track": track,
            }
        )
        used.append((x, y))

    direction = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    for pad in sorted(gnd, key=lambda p: (str(p.get("ref") or ""), str(p.get("number") or ""))):
        if len(vias) >= max_total:
            break
        net = str(pad.get("net") or "").strip()
        hw, hh = _pad_half(pad)
        px, py = _num(pad.get("x")), _num(pad.get("y"))
        through = len(_pad_layers(pad)) > 1 or pad.get("hole_x") is not None
        if through:
            continue  # a through-hole GND pad already joins both copper layers
        best = None
        for dx, dy in direction:
            reach = max(hw, hh) + via_diameter / 2.0 + field.clearance + 2.0
            x, y = px + dx * reach, py + dy * reach
            safe, _why = field.via_safe(x, y, net, (1, 2))
            if not safe:
                continue
            track_ok, _why = field.segment_safe(px, py, x, y, net, min(_pad_layers(pad)), width=track_width)
            if not track_ok:
                continue
            if not _free(x, y):
                continue
            best = (x, y)
            break
        if best is None:
            skipped.append(
                {
                    "net": net,
                    "ref": str(pad.get("ref") or ""),
                    "number": str(pad.get("number") or ""),
                    "x": round(px, 2),
                    "y": round(py, 2),
                    "reason": "GND 焊盘周围没有可放置缝合过孔的安全位置",
                }
            )
            continue
        x, y = best
        track = {
            "net": net,
            "layer": min(_pad_layers(pad)),
            "x1": round(px, 2),
            "y1": round(py, 2),
            "x2": round(x, 2),
            "y2": round(y, 2),
            "width": float(track_width),
        }
        _add(net, x, y, 2, track)

    # Coarse stitching grid for the top/bottom GND plane tie.
    if field.x1 > field.x0 and field.y1 > field.y0:
        step = float(grid_step or max(200.0, min(field.x1 - field.x0, field.y1 - field.y0) / 7.0))
        x = field.x0 + field.edge_margin + step / 2.0
        while x < field.x1 - field.edge_margin and len(vias) < max_total:
            y = field.y0 + field.edge_margin + step / 2.0
            while y < field.y1 - field.edge_margin and len(vias) < max_total:
                safe, _why = field.via_safe(x, y, "GND", (1, 2))
                if safe and _free(x, y) and not any(
                    math.hypot(x - _num(pad.get("x")), y - _num(pad.get("y"))) < 40.0 for pad in gnd
                ):
                    _add("GND", x, y, 2, None)
                y += step
            x += step
    return {
        "vias": vias,
        "skipped": skipped,
        "counts": {
            "total": len(vias),
            "stitch_tracks": sum(1 for via in vias if via.get("track")),
            "grid_vias": sum(1 for via in vias if not via.get("track")),
        },
        "note": "GND 缝合/孤岛过孔：SMD GND 焊盘旁加过孔+短走线接到另一层 GND 平面，并用网格缝合过孔连通上下铺铜",
    }


def plan_stitch_for_unconnected(
    violations: Iterable[dict[str, Any]],
    pads: list[dict[str, Any]],
    field: CopperField,
    *,
    via_hole: float = pcb_router.VIA_HOLE,
    via_diameter: float = pcb_router.VIA_DIAMETER,
    track_width: float = pcb_router.TRACK_WIDTH,
    max_total: int = 40,
    match_tol_mil: float = 6.0,
) -> dict[str, Any]:
    """Plan vias for the objects the DRC still reports as unconnected GND.

    The pour fill geometry cannot be read back reliably from the current EDA
    API (the poured object exposes only partial sub-polygons), so island/pad
    detection is driven by the board's own DRC ``No Connection`` report.  A
    DRC position that matches a GND pad gets a pad stitch via; a floating
    copper-region position gets a via placed exactly on that copper if the
    location is clear on both layers.
    """
    gnd = _gnd_pads(pads)
    planned: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    used: list[tuple[float, float]] = []
    for violation in violations or []:
        if len(planned) >= max_total:
            break
        position = violation.get("position") or {}
        try:
            vx = float(position.get("x"))
            vy = float(position.get("y"))
        except (TypeError, ValueError):
            continue
        obj_type = str(violation.get("obj1Type") or "")
        match = None
        for pad in gnd:
            if math.hypot(vx - _num(pad.get("x")), vy - _num(pad.get("y"))) <= (
                match_tol_mil + max(abs(_num(pad.get("hw"))), abs(_num(pad.get("hh"))))
            ):
                match = pad
                break
        if match is not None:
            net = str(match.get("net") or "GND")
            hw, hh = _pad_half(match)
            # A via beside the pad (with a short stitch track) is preferred over
            # via-in-pad: easier to manufacture and visually verifiable.
            candidates = [
                (vx + hw + via_diameter / 2.0 + field.clearance + 2.0, vy),
                (vx - hw - via_diameter / 2.0 - field.clearance - 2.0, vy),
                (vx, vy + hh + via_diameter / 2.0 + field.clearance + 2.0),
                (vx, vy - hh - via_diameter / 2.0 - field.clearance - 2.0),
                (vx, vy),
            ]
            for x, y in candidates:
                if any(math.hypot(x - px, y - py) < via_diameter + field.clearance for px, py in used):
                    continue
                safe, _why = field.via_safe(x, y, net, (1, 2), extra_clearance=0.5)
                if not safe:
                    continue
                track = None
                if math.hypot(x - vx, y - vy) > 0.5:
                    ok, _why = field.segment_safe(vx, vy, x, y, net, min(_pad_layers(match)), width=track_width)
                    if not ok:
                        continue
                    track = {
                        "net": net,
                        "layer": min(_pad_layers(match)),
                        "x1": round(vx, 2),
                        "y1": round(vy, 2),
                        "x2": round(x, 2),
                        "y2": round(y, 2),
                        "width": float(track_width),
                    }
                planned.append(
                    {
                        "net": net,
                        "x": round(x, 2),
                        "y": round(y, 2),
                        "hole": via_hole,
                        "diameter": via_diameter,
                        "via_type": 2,
                        "track": track,
                        "reason": "DRC 报告该 GND 焊盘/孤岛未连接",
                    }
                )
                used.append((x, y))
                break
        elif "Copper Region" in obj_type or "Fill" in obj_type:
            # A floating pour island: drop a GND via on the DRC position (it is
            # inside the island copper) when both layers are clear there.
            safe, why = field.via_safe(vx, vy, "GND", (1, 2), extra_clearance=0.5)
            if safe:
                planned.append(
                    {
                        "net": "GND",
                        "x": round(vx, 2),
                        "y": round(vy, 2),
                        "hole": via_hole,
                        "diameter": via_diameter,
                        "via_type": 2,
                        "track": None,
                        "reason": "DRC 报告 GND 铺铜孤岛未连接（真实结果）",
                    }
                )
                used.append((vx, vy))
            else:
                unmatched.append(
                    {
                        "x": round(vx, 2),
                        "y": round(vy, 2),
                        "object": obj_type,
                        "reason": f"孤岛内该点放不下过孔（{why}），如实报告",
                    }
                )
        else:
            unmatched.append(
                {
                    "x": round(vx, 2),
                    "y": round(vy, 2),
                    "object": obj_type,
                    "reason": "DRC 报告的未连接对象不是 GND 焊盘/铺铜，交由走线/铺铜本身处理",
                }
            )
    return {
        "vias": planned,
        "unmatched": unmatched,
        "note": "按 DRC No Connection 报告为 GND 孤岛/焊盘补打缝合过孔（铺铜填充几何 API 回读不完整，故用 DRC 驱动）",
    }


# ---------------------------------------------------------------------------
# Layer / stackup plan
# ---------------------------------------------------------------------------
def plan_stackup(requested_layers: int, active_layers: Iterable[int] | None = None) -> dict[str, Any]:
    """Decide the copper stackup actually usable by the generator.

    ``active_layers`` is the real readback (``layerStatus === 1``); when the EDA
    reports fewer copper layers than requested the generator falls back to the
    active set instead of pretending the board is multi-layer.
    """
    requested = normalize_layer_count(requested_layers)
    active = sorted({int(layer) for layer in (active_layers or []) if int(layer) in (1, 2)}
                    | {int(layer) for layer in (active_layers or []) if 15 <= int(layer) <= 46})
    if 1 not in active:
        active.insert(0, 1)
    if 2 not in active:
        active.append(2)
    active = sorted(active)
    effective = len(active)
    inner = [layer for layer in active if layer not in (1, 2)]
    return {
        "requested_layers": requested,
        "active_layers": active,
        "effective_layers": effective,
        "fell_back": effective < requested,
        "route_layers": [1, 2],
        "inner_layers": inner,
        "gnd_plane_layers": inner,
        "note": (
            f"请求 {requested} 层，EDA 回读 {effective} 层"
            + ("（回退到实际可用层数）" if effective < requested else "")
            + "；外层 1/2 走线，内层作为 GND 平面"
        ),
    }
