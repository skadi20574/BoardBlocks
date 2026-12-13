"""Agent-owned 2-layer PCB router for BoardBlocks.

The EDA's own auto-router is never used.  Every track and via is decided by
this module and then created through ``pcb_PrimitiveLine.create`` /
``pcb_PrimitiveVia.create``.  That keeps the result truthful: if this router
only routes 31 of 38 nets, the report says 31 and lists the 7 failures.

Algorithm (deterministic, pure Python, unit-testable off-line):

1. Real pads are snapped to a 20 mil grid.  SMD pads live on one layer,
   through-hole pads exist on both copper layers.
2. Obstacles: foreign pads inflated by clearance + track width, the board edge,
   previously routed tracks/vias of other nets.
3. Each net is connected by a Manhattan minimum spanning tree over its pads;
   the edges are routed shortest-first with A* over ``(x, y, layer, heading)``
   states.  Layer changes are vias and are expensive, so tracks stay on one
   layer unless a via is genuinely cheaper.
4. Nets that fail get one bounded rip-up/retry pass; whatever still fails is
   reported in ``failed_nets`` -- the board build never silently pretends an
   open net was routed.
"""

from __future__ import annotations

import heapq
import math
from typing import Any, Iterable

#: Grid pitch in mil (PCB coordinates are mil).
GRID = 20.0
#: Default track width in mil.
TRACK_WIDTH = 10.0
#: Default copper clearance in mil.
CLEARANCE = 8.0
#: Default via drill / diameter in mil.
VIA_HOLE = 12.0
VIA_DIAMETER = 24.0
#: Space kept between copper and the board outline, in mil.
EDGE_MARGIN = 20.0
#: Fallback pad radius when the pad shape is unknown, in mil.
DEFAULT_PAD_RADIUS = 30.0
#: Hole-to-hole clearance from the JLCPCB capability preset (0.3 mm).
HOLE_TO_HOLE = 11.81
#: Hole-to-copper clearance from the preset (0.176 mm).
HOLE_TO_COPPER = 6.93
#: Extra safety margin the agent keeps on top of the real DRC rules, in mil.
RULE_MARGIN = 2.0

#: A* costs (grid steps are 1.0 each).
TURN_COST = 1.0
VIA_COST = 12.0
OWN_TRACK_COST = 2.0
LAYER_COST = {1: 0.0, 2: 0.1}
OUTSIDE_BOARD_COST = 25.0
EDGE_BAND_COST = 6.0
MAX_EXPANDED = 60000

#: Nets handled by the copper pour instead of tracks.
POURED_NETS = {"gnd"}

_LAYERS = (1, 2)


def _round_mil(value: float) -> float:
    return round(float(value), 2)


def nice_net(net: Any) -> str:
    """Canonical net name used by the EDA primitives."""
    return str(net or "").strip()


def pad_radius(pad: dict[str, Any]) -> float:
    """Largest copper half-extent of a pad (used for a circle approximation)."""
    hw = float(pad.get("hw") or 0.0)
    hh = float(pad.get("hh") or 0.0)
    if hw > 0 or hh > 0:
        return max(hw, hh)
    size = pad.get("size")
    if isinstance(size, (list, tuple)) and len(size) >= 2:
        try:
            w = float(size[0])
            h = float(size[1])
        except (TypeError, ValueError):
            w = h = 0.0
        if w > 0 or h > 0:
            return max(w, h) / 2.0
    try:
        r = float(pad.get("radius") or 0.0)
    except (TypeError, ValueError):
        r = 0.0
    return r if r > 0 else DEFAULT_PAD_RADIUS


def _half_extents(item: dict[str, Any]) -> tuple[float, float]:
    """Board-frame half width/height of the real pad copper.

    ``pcb_PrimitiveComponent`` reports the pad shape in footprint-local
    coordinates plus the pad rotation; a 90 degree rotation swaps the extents.
    """
    size = item.get("size")
    if not (isinstance(size, (list, tuple)) and len(size) >= 2):
        radius = pad_radius(item)
        return radius, radius
    try:
        w = float(size[0])
        h = float(size[1])
    except (TypeError, ValueError):
        w = h = 0.0
    if w <= 0 and h <= 0:
        radius = pad_radius(item)
        return radius, radius
    try:
        rot = float(item.get("rotation") or 0.0)
    except (TypeError, ValueError):
        rot = 0.0
    turn = abs(rot) % 180.0
    if 45.0 < turn < 135.0:
        return h / 2.0, w / 2.0
    return w / 2.0, h / 2.0


def normalize_pads(
    raw: Iterable[dict[str, Any]],
    layers: Iterable[int] | None = None,
) -> list[dict[str, Any]]:
    """Normalize the EDA pad payload into router pads.

    Each pad is ``{net, x, y, layers, ref, number, hw, hh}``.  Pads without a
    net or with broken coordinates are dropped (a pad that belongs to no net
    cannot create a track).

    ``layers`` is the set of copper layers this router may use (default
    ``_LAYERS``).  For a multi-layer board the router still only uses the two
    outer layers; inner layers are reserved for GND/power planes.
    """
    copper_layers = tuple(int(layer) for layer in (layers or _LAYERS))
    pads: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        net = nice_net(item.get("net"))
        try:
            x = float(item.get("x"))
            y = float(item.get("y"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        layers = item.get("layers")
        if not isinstance(layers, (list, tuple)) or not layers:
            layers = (1, 2) if item.get("through_hole") else (1,)
        clean_layers: list[int] = []
        for layer in layers:
            try:
                layer = int(layer)
            except (TypeError, ValueError):
                continue
            if layer in copper_layers and layer not in clean_layers:
                clean_layers.append(layer)
        if not clean_layers:
            clean_layers = [1]
        clean_layers.sort()
        hw, hh = _half_extents(item)
        pad: dict[str, Any] = {
            "net": net,
            "x": x,
            "y": y,
            "layers": tuple(clean_layers),
            "ref": str(item.get("ref") or ""),
            "number": str(item.get("number") or ""),
            "hw": hw,
            "hh": hh,
        }
        hole = item.get("hole")
        if isinstance(hole, dict):
            try:
                hole_w = float(hole.get("w") or 0.0)
                hole_h = float(hole.get("h") or 0.0)
                off_x = float(hole.get("offset_x") or 0.0)
                off_y = float(hole.get("offset_y") or 0.0)
            except (TypeError, ValueError):
                hole_w = hole_h = off_x = off_y = 0.0
            if hole_w > 0 or hole_h > 0:
                try:
                    rot = float(item.get("rotation") or 0.0)
                except (TypeError, ValueError):
                    rot = 0.0
                turn = abs(rot) % 180.0
                if 45.0 < turn < 135.0:
                    hole_hw, hole_hh = hole_h / 2.0, hole_w / 2.0
                else:
                    hole_hw, hole_hh = hole_w / 2.0, hole_h / 2.0
                theta = math.radians(rot)
                cos_t, sin_t = math.cos(theta), math.sin(theta)
                hole_x = x + off_x * cos_t - off_y * sin_t
                hole_y = y + off_x * sin_t + off_y * cos_t
                pad["hole_x"] = hole_x
                pad["hole_y"] = hole_y
                pad["hole_hw"] = hole_hw
                pad["hole_hh"] = hole_hh
        pads.append(pad)
    return pads


class _Grid:
    """Board gridding plus the obstacle bookkeeping."""

    def __init__(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        pads: list[dict[str, Any]],
        *,
        grid: float = GRID,
        track_width: float = TRACK_WIDTH,
        clearance: float = CLEARANCE,
        via_hole: float = VIA_HOLE,
        via_diameter: float = VIA_DIAMETER,
        edge_margin: float = EDGE_MARGIN,
        copper_layers: Iterable[int] | None = None,
    ) -> None:
        self.grid = float(grid)
        self.layers = tuple(int(layer) for layer in (copper_layers or _LAYERS))
        self.x0 = float(x0)
        self.y0 = float(y0)
        self.x1 = float(x1)
        self.y1 = float(y1)
        self.width = self.x1 - self.x0
        self.height = self.y1 - self.y0
        self.track_width = float(track_width)
        self.clearance = float(clearance)
        self.via_hole = float(via_hole)
        self.via_diameter = float(via_diameter)
        self.edge_margin = float(edge_margin)
        self.pads = pads

        # Bounds cover the board plus any pad that sits outside it (for
        # example a test-point row): such pads are reachable but the router
        # pays a penalty for leaving the board outline.
        xs = [self.x0, self.x1] + [p["x"] for p in pads]
        ys = [self.y0, self.y1] + [p["y"] for p in pads]
        pad_pad = 3 * self.grid
        self.ix_min = int(math.floor((min(xs) - pad_pad) / self.grid))
        self.ix_max = int(math.ceil((max(xs) + pad_pad) / self.grid))
        self.iy_min = int(math.floor((min(ys) - pad_pad) / self.grid))
        self.iy_max = int(math.ceil((max(ys) + pad_pad) / self.grid))

        #: cell -> set of pad owners whose keepout covers it (static)
        #: a track of net N may only use a cell whose owners are exactly {N}
        self.pad_owners: list[dict[tuple[int, int], set[str]]] = [{}, {}, {}, {}]
        #: cells where a via may not be placed (pad copper + via clearance)
        self.via_pad_block: set[tuple[int, int]] = set()
        #: cells where a via drill would violate the hole-to-hole rule
        self.via_hole_block: set[tuple[int, int]] = set()
        #: dynamic: cell -> net occupying it with a track
        self.track_owner: list[dict[tuple[int, int], str]] = [{}, {}, {}, {}]
        #: dynamic: cells blocked around a placed via (foreign nets keep out)
        self.via_keepout: list[dict[tuple[int, int], str]] = [{}, {}, {}, {}]
        #: a track's copper clearance can need a whole extra grid cell when the
        #: pitch is finer than width + clearance (for example a 10 mil grid)
        self.need_corridor = (self.track_width + self.clearance) > self.grid + 1e-9
        #: via centre must be this far from foreign track centre lines
        self.via_clear = self.via_diameter / 2.0 + self.track_width / 2.0 + self.clearance
        radius = int(math.ceil(self.via_clear / self.grid))
        self.via_offsets = [
            (dx, dy)
            for dx in range(-radius, radius + 1)
            for dy in range(-radius, radius + 1)
            if math.hypot(dx * self.grid, dy * self.grid) <= self.via_clear + 1e-6
        ]

        self._mark_pads()

    # -- coordinates ----------------------------------------------------
    def snap(self, value: float) -> int:
        return int(round(float(value) / self.grid))

    def coord(self, index: int) -> float:
        return _round_mil(index * self.grid)

    def node_xy(self, ix: int, iy: int) -> tuple[float, float]:
        return self.coord(ix), self.coord(iy)

    def in_bounds(self, ix: int, iy: int) -> bool:
        return self.ix_min <= ix <= self.ix_max and self.iy_min <= iy <= self.iy_max

    def outside_board(self, ix: int, iy: int) -> bool:
        x, y = self.node_xy(ix, iy)
        return not (self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1)

    def in_edge_band(self, ix: int, iy: int) -> bool:
        x, y = self.node_xy(ix, iy)
        return (
            x < self.x0 + self.edge_margin
            or y < self.y0 + self.edge_margin
            or x > self.x1 - self.edge_margin
            or y > self.y1 - self.edge_margin
        )

    # -- obstacles ------------------------------------------------------
    def _cells_within(self, cx: float, cy: float, radius: float) -> set[tuple[int, int]]:
        cells: set[tuple[int, int]] = set()
        r = max(self.grid, radius)
        i0 = self.snap(cx - r)
        i1 = self.snap(cx + r)
        j0 = self.snap(cy - r)
        j1 = self.snap(cy + r)
        for ix in range(i0 - 1, i1 + 2):
            for iy in range(j0 - 1, j1 + 2):
                if not self.in_bounds(ix, iy):
                    continue
                dx = self.coord(ix) - cx
                dy = self.coord(iy) - cy
                if math.hypot(dx, dy) <= radius + 1e-6:
                    cells.add((ix, iy))
        return cells

    def _cells_in_rect(self, cx: float, cy: float, hx: float, hy: float) -> set[tuple[int, int]]:
        """Grid nodes whose centre falls inside an axis-aligned inflated pad."""
        cells: set[tuple[int, int]] = set()
        hx = max(hx, self.grid / 2.0)
        hy = max(hy, self.grid / 2.0)
        i0 = self.snap(cx - hx)
        i1 = self.snap(cx + hx)
        j0 = self.snap(cy - hy)
        j1 = self.snap(cy + hy)
        for ix in range(i0 - 1, i1 + 2):
            for iy in range(j0 - 1, j1 + 2):
                if not self.in_bounds(ix, iy):
                    continue
                if abs(self.coord(ix) - cx) <= hx + 1e-6 and abs(self.coord(iy) - cy) <= hy + 1e-6:
                    cells.add((ix, iy))
        return cells

    def _cells_near_rect(self, cx: float, cy: float, hw: float, hh: float, keep: float) -> set[tuple[int, int]]:
        """Grid nodes whose true distance to a rectangle is within ``keep``.

        Using the real (rounded) distance instead of an axis-aligned inflated
        box matters in dense connector rows: the diagonal escape gap between two
        neighbouring pads is legal but a box keepout would block it.
        """
        cells: set[tuple[int, int]] = set()
        reach_x = abs(hw) + keep
        reach_y = abs(hh) + keep
        i0 = self.snap(cx - reach_x)
        i1 = self.snap(cx + reach_x)
        j0 = self.snap(cy - reach_y)
        j1 = self.snap(cy + reach_y)
        for ix in range(i0 - 1, i1 + 2):
            for iy in range(j0 - 1, j1 + 2):
                if not self.in_bounds(ix, iy):
                    continue
                if _point_rect_distance(self.coord(ix), self.coord(iy), cx, cy, hw, hh) <= keep + 1e-6:
                    cells.add((ix, iy))
        return cells

    def _mark_pads(self) -> None:
        track_keep = self.track_width / 2.0 + self.clearance
        via_keep = self.via_diameter / 2.0 + self.clearance
        hole_track_keep = self.track_width / 2.0 + max(self.clearance, HOLE_TO_COPPER + RULE_MARGIN)
        hole_via_keep = self.via_hole / 2.0 + HOLE_TO_HOLE + RULE_MARGIN
        for pad in self.pads:
            net = pad["net"]
            hx = float(pad.get("hw") or DEFAULT_PAD_RADIUS)
            hy = float(pad.get("hh") or DEFAULT_PAD_RADIUS)
            via_cells = self._cells_near_rect(pad["x"], pad["y"], hx, hy, via_keep)
            self.via_pad_block |= via_cells
            for layer in pad["layers"]:
                owners = self.pad_owners[layer - 1]
                for cell in self._cells_near_rect(pad["x"], pad["y"], hx, hy, track_keep):
                    owners.setdefault(cell, set()).add(net)
            hole_x = pad.get("hole_x")
            hole_y = pad.get("hole_y")
            if hole_x is not None and hole_y is not None:
                hole_hw = float(pad.get("hole_hw") or 0.0)
                hole_hh = float(pad.get("hole_hh") or 0.0)
                # Copper-to-hole clearance is net-aware (a track/pad may enter
                # its own through-hole pad), but hole-to-hole is not: two drills
                # may never be closer than the 0.3 mm rule whatever the nets.
                for layer in self.layers:
                    owners = self.pad_owners[layer - 1]
                    for cell in self._cells_near_rect(hole_x, hole_y, hole_hw, hole_hh, hole_track_keep):
                        owners.setdefault(cell, set()).add(net)
                self.via_hole_block |= self._cells_near_rect(
                    hole_x, hole_y, hole_hw, hole_hh, hole_via_keep
                )

    def pad_cell(self, pad: dict[str, Any]) -> tuple[int, int]:
        return self.snap(pad["x"]), self.snap(pad["y"])

    # -- passability ----------------------------------------------------
    def passable(
        self,
        net: str,
        ix: int,
        iy: int,
        layer: int,
        *,
        override: frozenset[tuple[int, int, int]] = frozenset(),
    ) -> bool:
        if not self.in_bounds(ix, iy):
            return False
        if (ix, iy, layer) in override:
            return True
        owners = self.pad_owners[layer - 1].get((ix, iy))
        if owners and any(owner_net != net for owner_net in owners):
            return False
        owner = self.track_owner[layer - 1].get((ix, iy))
        if owner is not None and owner != net:
            return False
        keeper = self.via_keepout[layer - 1].get((ix, iy))
        if keeper is not None and keeper != net:
            return False
        return True

    def static_passable(self, net: str, ix: int, iy: int, layer: int) -> bool:
        """Pad/hole-only passability (ignores already routed copper)."""
        if not self.in_bounds(ix, iy):
            return False
        owners = self.pad_owners[layer - 1].get((ix, iy))
        if owners and any(owner_net != net for owner_net in owners):
            return False
        return True

    def via_allowed(self, net: str, ix: int, iy: int) -> bool:
        if not self.in_bounds(ix, iy):
            return False
        if self.outside_board(ix, iy) or self.in_edge_band(ix, iy):
            return False
        if (ix, iy) in self.via_pad_block:
            return False
        if (ix, iy) in self.via_hole_block:
            return False
        for layer in self.layers:
            if self.track_owner[layer - 1].get((ix, iy)) not in (None, net):
                return False
            if (ix, iy) in self.via_keepout[layer - 1]:
                return False
        # A via needs its full copper clearance from the tracks that already
        # exist: checking only the centre cell would allow a 0-mil overlap.
        for dx, dy in self.via_offsets:
            cx, cy = ix + dx, iy + dy
            for layer in self.layers:
                owner = self.track_owner[layer - 1].get((cx, cy))
                if owner is not None and owner != net:
                    return False
        return True

    # -- dynamic occupancy ---------------------------------------------
    def clear_dynamic(self) -> None:
        self.track_owner = [{}, {}, {}, {}]
        self.via_keepout = [{}, {}, {}, {}]

    def add_segment(self, net: str, layer: int, a: tuple[float, float], b: tuple[float, float]) -> None:
        neighbours = ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)) if self.need_corridor else ((0, 0),)
        for cell in cells_on_segment(self.grid, a, b):
            for dx, dy in neighbours:
                self.track_owner[layer - 1][(cell[0] + dx, cell[1] + dy)] = net

    def add_via(self, net: str, ix: int, iy: int) -> None:
        # A foreign via centre must stay a full via-diameter + clearance away:
        # the DRC checks copper-ring to copper-ring, not only drill to drill.
        radius = self.via_diameter + self.clearance + 0.5
        for layer in self.layers:
            for cell in self._cells_within(self.coord(ix), self.coord(iy), radius):
                self.via_keepout[layer - 1][cell] = net


def cells_on_segment(grid: float, a: tuple[float, float], b: tuple[float, float]) -> list[tuple[int, int]]:
    """Grid cells a track centreline passes through (supercover-ish sampling)."""
    x0, y0 = a
    x1, y1 = b
    length = math.hypot(x1 - x0, y1 - y0)
    steps = max(1, int(math.ceil(length / (grid / 2.0))))
    cells: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for k in range(steps + 1):
        t = k / steps
        cell = (int(round((x0 + (x1 - x0) * t) / grid)), int(round((y0 + (y1 - y0) * t) / grid)))
        if cell not in seen:
            seen.add(cell)
            cells.append(cell)
    return cells


def _merge_collinear(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge collinear overlapping same-net tracks into their union.

    Multi-pad nets are routed as a set of MST edges; identical/overlapping
    stretches would otherwise be sent to the EDA twice (and double-counted in
    the plan length).  Only tracks that are exactly horizontal / vertical and
    lie on the same line are merged; pad stubs stay untouched.
    """
    horizontal: dict[tuple[str, int, float, float], list[tuple[float, float]]] = {}
    vertical: dict[tuple[str, int, float, float], list[tuple[float, float]]] = {}
    diagonal: list[dict[str, Any]] = []
    for seg in segments:
        width = round(float(seg.get("width") or TRACK_WIDTH), 2)
        if abs(seg["y1"] - seg["y2"]) < 0.01:
            key = (seg["net"], int(seg["layer"]), round(float(seg["y1"]), 2), width)
            horizontal.setdefault(key, []).append((min(seg["x1"], seg["x2"]), max(seg["x1"], seg["x2"])))
        elif abs(seg["x1"] - seg["x2"]) < 0.01:
            key = (seg["net"], int(seg["layer"]), round(float(seg["x1"]), 2), width)
            vertical.setdefault(key, []).append((min(seg["y1"], seg["y2"]), max(seg["y1"], seg["y2"])))
        else:
            diagonal.append(seg)

    merged: list[dict[str, Any]] = []
    for (net, layer, line, width), spans in horizontal.items():
        for start, end in _merge_spans(spans):
            merged.append(
                {"net": net, "layer": layer, "x1": _round_mil(start), "y1": _round_mil(line),
                 "x2": _round_mil(end), "y2": _round_mil(line), "width": width}
            )
    for (net, layer, line, width), spans in vertical.items():
        for start, end in _merge_spans(spans):
            merged.append(
                {"net": net, "layer": layer, "x1": _round_mil(line), "y1": _round_mil(start),
                 "x2": _round_mil(line), "y2": _round_mil(end), "width": width}
            )
    merged.extend(diagonal)
    merged.sort(key=lambda s: (str(s["net"]), int(s["layer"]), float(s["y1"]), float(s["x1"]), float(s["y2"]), float(s["x2"])))
    return merged


def _merge_spans(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    ordered = sorted(spans)
    out: list[tuple[float, float]] = []
    for start, end in ordered:
        if out and start <= out[-1][1] + 0.01:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return [span for span in out if span[1] - span[0] > 0.01]



    """Manhattan minimum spanning tree edges as ``(i, j, length)``."""
    n = len(nodes)
    if n < 2:
        return []
    inside = [0]
    outside = list(range(1, n))
    edges: list[tuple[int, int, float]] = []
    while outside:
        best = None
        for i in inside:
            for j in outside:
                d = abs(nodes[i][0] - nodes[j][0]) + abs(nodes[i][1] - nodes[j][1])
                if best is None or d < best[2]:
                    best = (i, j, float(d))
        if best is None:
            break
        edges.append(best)
        inside.append(best[1])
        outside.remove(best[1])
    return edges


def _mst_edges(nodes: list[tuple[int, int]]) -> list[tuple[int, int, float]]:
    """Manhattan minimum spanning tree edges as ``(i, j, length)``."""
    n = len(nodes)
    if n < 2:
        return []
    inside = [0]
    outside = list(range(1, n))
    edges: list[tuple[int, int, float]] = []
    while outside:
        best = None
        for i in inside:
            for j in outside:
                d = abs(nodes[i][0] - nodes[j][0]) + abs(nodes[i][1] - nodes[j][1])
                if best is None or d < best[2]:
                    best = (i, j, float(d))
        if best is None:
            break
        edges.append(best)
        inside.append(best[1])
        outside.remove(best[1])
    return edges


def _simplify(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Drop collinear intermediate points so the EDA gets fewer line primitives."""
    if len(points) < 3:
        return points
    out = [points[0]]
    for i in range(1, len(points) - 1):
        ax, ay = out[-1]
        bx, by = points[i]
        cx, cy = points[i + 1]
        collinear = (abs(ax - bx) < 0.01 and abs(bx - cx) < 0.01) or (
            abs(ay - by) < 0.01 and abs(by - cy) < 0.01
        )
        if not collinear:
            out.append(points[i])
    out.append(points[-1])
    return out


def _point_rect_distance(px: float, py: float, cx: float | None, cy: float | None,
                          hw: float | None, hh: float | None) -> float:
    """Distance from a point to an axis-aligned rectangle (0 when inside)."""
    if cx is None or cy is None:
        return 1e9
    dx = max(abs(px - float(cx)) - abs(float(hw or 0.0)), 0.0)
    dy = max(abs(py - float(cy)) - abs(float(hh or 0.0)), 0.0)
    return math.hypot(dx, dy)


def _point_seg_distance(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx = bx - ax
    dy = by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 <= 0 else ((px - ax) * dx + (py - ay) * dy) / length2
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segments_intersect(a: dict[str, Any], b: dict[str, Any]) -> bool:
    def orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    ax1, ay1, ax2, ay2 = a["x1"], a["y1"], a["x2"], a["y2"]
    bx1, by1, bx2, by2 = b["x1"], b["y1"], b["x2"], b["y2"]
    d1 = orient(bx1, by1, bx2, by2, ax1, ay1)
    d2 = orient(bx1, by1, bx2, by2, ax2, ay2)
    d3 = orient(ax1, ay1, ax2, ay2, bx1, by1)
    d4 = orient(ax1, ay1, ax2, ay2, bx2, by2)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def _seg_seg_distance(a: dict[str, Any], b: dict[str, Any]) -> float:
    if _segments_intersect(a, b):
        return 0.0
    return min(
        _point_seg_distance(a["x1"], a["y1"], (b["x1"], b["y1"]), (b["x2"], b["y2"])),
        _point_seg_distance(a["x2"], a["y2"], (b["x1"], b["y1"]), (b["x2"], b["y2"])),
        _point_seg_distance(b["x1"], b["y1"], (a["x1"], a["y1"]), (a["x2"], a["y2"])),
        _point_seg_distance(b["x2"], b["y2"], (a["x1"], a["y1"]), (a["x2"], a["y2"])),
    )


def _seg_rect_distance(seg: dict[str, Any], cx: float, cy: float, hw: float, hh: float) -> float:
    """Minimum distance from a segment to an axis-aligned rectangle."""
    length = math.hypot(seg["x2"] - seg["x1"], seg["y2"] - seg["y1"])
    steps = max(1, int(math.ceil(length / 2.0)))
    best = 1e9
    for k in range(steps + 1):
        t = k / steps
        px = seg["x1"] + (seg["x2"] - seg["x1"]) * t
        py = seg["y1"] + (seg["y2"] - seg["y1"]) * t
        best = min(best, _point_rect_distance(px, py, cx, cy, hw, hh))
    return best


def _segment_in_box(seg: dict[str, Any], box: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = box
    return (
        min(seg["x1"], seg["x2"]) <= x1
        and max(seg["x1"], seg["x2"]) >= x0
        and min(seg["y1"], seg["y2"]) <= y1
        and max(seg["y1"], seg["y2"]) >= y0
    )


class Router:
    """Deterministic 2-layer grid router."""

    def __init__(
        self,
        pads: list[dict[str, Any]],
        board: tuple[float, float, float, float],
        *,
        grid: float = GRID,
        track_width: float = TRACK_WIDTH,
        stub_width: float | None = None,
        clearance: float = CLEARANCE,
        via_hole: float = VIA_HOLE,
        via_diameter: float = VIA_DIAMETER,
        edge_margin: float = EDGE_MARGIN,
        max_ripup: int = 3,
        include_poured_nets: bool = False,
        priority_nets: Iterable[str] = (),
        max_ripup_victims: int = 3,
        max_expanded: int = MAX_EXPANDED,
        net_widths: dict[str, float] | None = None,
        copper_layers: Iterable[int] | None = None,
    ) -> None:
        self.raw_pads = pads
        self.track_width = float(track_width)
        # The last few mil from a pad centre to the first grid node are a pad
        # escape stub; a slightly narrower stub keeps dense connectors legal.
        self.stub_width = float(stub_width) if stub_width else float(track_width)
        #: high-current nets may use a wider track than the default.  The grid
        #: keeps obstacles inflated by the widest track so a wide power track is
        #: still spacing-safe; each net gets its own segment width.
        self.net_widths = {
            str(name).strip().lower(): float(width)
            for name, width in (net_widths or {}).items()
            if str(name).strip() and float(width or 0) > 0
        }
        grid_track_width = max([self.track_width, *self.net_widths.values()])
        self.clearance = float(clearance)
        self.via_hole = float(via_hole)
        self.via_diameter = float(via_diameter)
        self.max_ripup = int(max_ripup)
        self.include_poured_nets = bool(include_poured_nets)
        self.priority_nets = {str(name).strip().lower() for name in priority_nets}
        self.max_ripup_victims = max(1, int(max_ripup_victims))
        self.max_expanded = max(1000, int(max_expanded))
        self.copper_layers = tuple(int(layer) for layer in (copper_layers or _LAYERS))
        self.grid = _Grid(
            *board,
            pads,
            grid=grid,
            track_width=grid_track_width,
            clearance=clearance,
            via_hole=via_hole,
            via_diameter=via_diameter,
            edge_margin=edge_margin,
            copper_layers=self.copper_layers,
        )
        self.log: list[str] = []
        self._net_state: dict[str, dict[str, Any]] = {}
        self._nets: dict[str, list[dict[str, Any]]] = {}
        self._pad_node_cache: dict[tuple[float, float], tuple[int, int]] = {}
        for pad in pads:
            if pad["net"]:
                self._nets.setdefault(pad["net"], []).append(pad)

    def net_width(self, net: str) -> float:
        """Track width for one net (high-current nets may be wider)."""
        return self.net_widths.get(str(net).strip().lower(), self.track_width)

    # -- pad escape -----------------------------------------------------
    def _pad_candidates(self, pad: dict[str, Any]) -> list[dict[str, Any]]:
        """Ordered grid-node / stub combinations for entering a pad.

        Dense connector rows make the nearest grid node unsafe: a diagonal stub
        can cut into the neighbouring pad.  Several nodes (nearest, the four
        cell corners and nodes beyond the pad's long axis) are combined with
        straight / L-shaped stubs, statically checked against foreign pad and
        hole copper, and sorted by stub length and conflict count.
        """
        key = (float(pad["x"]), float(pad["y"]))
        cached = self._pad_node_cache.get(key)
        if cached is not None:
            return cached
        grid = self.grid
        pitch = grid.grid
        cx, cy = float(pad["x"]), float(pad["y"])
        hw = float(pad.get("hw") or 0.0)
        hh = float(pad.get("hh") or 0.0)
        fx = math.floor(cx / pitch)
        fy = math.floor(cy / pitch)
        nodes: list[tuple[int, int]] = [(grid.snap(cx), grid.snap(cy))]
        for ix in (fx, fx + 1):
            for iy in (fy, fy + 1):
                if (ix, iy) not in nodes:
                    nodes.append((ix, iy))
        # Nodes beyond the pad's long axis let a dense connector pad escape in
        # the only direction where neighbouring pads are not in the way.
        for sign in (1, -1):
            if hh >= hw:
                node = (grid.snap(cx), grid.snap(cy + sign * (hh + 55.0)))
            else:
                node = (grid.snap(cx + sign * (hw + 55.0)), grid.snap(cy))
            if node not in nodes:
                nodes.append(node)
        candidates: list[dict[str, Any]] = []
        for ix, iy in nodes:
            if not grid.in_bounds(ix, iy):
                continue
            node = grid.node_xy(ix, iy)
            dx = node[0] - cx
            dy = node[1] - cy
            # The node itself must be passable for this net on every layer the
            # pad exists on; the A* start/goal override would otherwise let a
            # track squat inside a foreign pad keepout.
            node_blocked = any(not grid.static_passable(pad["net"], ix, iy, layer) for layer in pad["layers"])
            variants: list[tuple[str, list[tuple[float, float]]]] = [("straight", [])]
            if abs(dx) > 0.01 and abs(dy) > 0.01:
                variants.append(("v", [(_round_mil(cx), _round_mil(node[1]))]))
                variants.append(("h", [(_round_mil(node[0]), _round_mil(cy))]))
            for variant, stub in variants:
                points = [(cx, cy)] + stub + [node]
                conflict = self._stub_static_conflicts(pad, points)
                if node_blocked:
                    conflict += 1000.0
                length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))
                candidates.append(
                    {
                        "node": (ix, iy),
                        "points": stub,
                        "variant": variant,
                        "conflict": conflict,
                        "score": conflict * 100.0 + length + 0.05 * math.hypot(dx, dy),
                    }
                )
        candidates.sort(key=lambda c: (c["conflict"], c["score"]))
        self._pad_node_cache[key] = candidates
        return candidates

    def pad_cell(self, pad: dict[str, Any]) -> tuple[int, int]:
        """Cheapest safe grid node for a pad (used for MST/ordering)."""
        candidates = self._pad_candidates(pad)
        if candidates:
            return candidates[0]["node"]
        return self.grid.snap(pad["x"]), self.grid.snap(pad["y"])

    def _stub_static_conflicts(self, pad: dict[str, Any], points: list[tuple[float, float]]) -> float:
        """Static (pads/holes/board) conflicts of a pad-escape stub."""
        half = self.stub_width / 2.0
        pad_keep = max(self.clearance, HOLE_TO_COPPER + RULE_MARGIN)
        total = 0.0
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        margin = half + max(self.clearance, pad_keep) + 40.0
        nearby = [
            other
            for other in self.raw_pads
            if other["net"] != pad["net"]
            and (set(other["layers"]) & set(pad["layers"]))
            and other["x"] + float(other.get("hw") or 0) + margin >= min(xs)
            and other["x"] - float(other.get("hw") or 0) - margin <= max(xs)
            and other["y"] + float(other.get("hh") or 0) + margin >= min(ys)
            and other["y"] - float(other.get("hh") or 0) - margin <= max(ys)
        ]
        for a, b in zip(points, points[1:]):
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            steps = max(1, int(math.ceil(length / 2.0)))
            for k in range(steps + 1):
                t = k / steps
                px = a[0] + (b[0] - a[0]) * t
                py = a[1] + (b[1] - a[1]) * t
                for other in nearby:
                    if _point_rect_distance(px, py, other["x"], other["y"], other.get("hw"), other.get("hh")) < half + self.clearance:
                        total += 1.0
                    if other.get("hole_x") is not None:
                        if _point_rect_distance(px, py, other["hole_x"], other["hole_y"], other.get("hole_hw"), other.get("hole_hh")) < half + pad_keep:
                            total += 1.0
        return total

    # -- logging --------------------------------------------------------
    def note(self, message: str) -> None:
        self.log.append(message)

    # -- public ---------------------------------------------------------
    def route(self) -> dict[str, Any]:
        skipped = []
        if not self.include_poured_nets:
            skipped = sorted(n for n in self._nets if n.strip().lower() in POURED_NETS)
        #: True when copper-pour nets (GND) were excluded from A* routing.
        gnd_skipped = bool(skipped)
        routed_names: list[str] = []
        failed: dict[str, dict[str, Any]] = {}
        if self.include_poured_nets:
            for net in sorted(self._nets):
                if net.strip().lower() in POURED_NETS:
                    self.note(
                        f"net {net}: 铺铜边框无法在纯 API 下生成填充，改用 agent 走线连接 "
                        f"{len(self._nets[net])} 个 pad（铺铜边框仍然创建）"
                    )

        todo: list[str] = []
        for net, pads in self._nets.items():
            if net in skipped:
                self.note(f"net {net}: 跳过布线（由铺铜处理，共 {len(pads)} pad）")
                continue
            if len(pads) < 2:
                self.note(f"net {net}: 只有 {len(pads)} 个 pad，无需布线")
                continue
            if len({(self.grid.snap(p["x"]), self.grid.snap(p["y"])) for p in pads}) < 2:
                self.note(f"net {net}: 所有 pad 落在同一网格点，无需布线")
                continue
            todo.append(net)

        # Shortest nets go first: they are the most likely to be pinched off by
        # long routes, and a long net usually has more detour options.
        def net_cost(net: str) -> float:
            # Use the plain snapped nodes here: calling pad_cell() for every net
            # up front would freeze the escape-node choice before any track
            # exists, and the choice should avoid the copper routed so far.
            nodes = [(self.grid.snap(p["x"]), self.grid.snap(p["y"])) for p in self._nets[net]]
            return sum(edge[2] for edge in _mst_edges(nodes))

        def net_order(net: str) -> tuple[float, float, str]:
            priority = 0.0 if net.strip().lower() in self.priority_nets else 1.0
            return (priority, net_cost(net), net)

        todo.sort(key=net_order)

        for net in todo:
            state = self._route_net(net)
            if state["ok"]:
                self._net_state[net] = state
                routed_names.append(net)
                self._mark_state(state)
                self.note(
                    f"net {net}: 布线成功（{len(state['segments'])} 段、{len(state['vias'])} via，"
                    f"A* 展开 {state['expanded']} 次）"
                )
            else:
                failed[net] = state
                # Keep whatever copper was routed: it is same-net copper and
                # may still connect most pads, but the net is reported as
                # failed because it is not fully connected.
                if state["segments"] or state["vias"]:
                    self._net_state[net] = state
                    self._mark_state(state)
                self.note(
                    f"net {net}: 首次布线失败（{state['reason']}，已保留 "
                    f"{len(state['segments'])} 段部分走线）"
                )

        # Bounded rip-up/retry for the nets that failed.
        attempts = 0
        for net in sorted(failed):
            if attempts >= self.max_ripup:
                break
            attempts += 1
            before = failed[net]
            partial = self._net_state.pop(net, None)
            self._rebuild_occupancy()
            state = self._ripup_retry(net)
            if state is None or (not state["ok"] and state["connected_pads"] <= before["connected_pads"]):
                # No improvement: keep the original (possibly partial) route.
                if partial is not None:
                    self._net_state[net] = partial
                    self._rebuild_occupancy()
                self.note(f"net {net}: rip-up 重试后仍失败")
                continue
            failed.pop(net, None)
            self._net_state[net] = state
            self._rebuild_occupancy()
            if state["ok"]:
                routed_names.append(net)
                self.note(
                    f"net {net}: rip-up 重试成功（{len(state['segments'])} 段、"
                    f"{len(state['vias'])} via，A* 展开 {state['expanded']} 次）"
                )
            else:
                failed[net] = state
                self.note(
                    f"net {net}: rip-up 后有改善但仍未完全连通（{state['reason']}）"
                )

        self._rebuild_occupancy()
        # Copper restored during rip-up can overlap the freshly routed net;
        # repair such conflicts deterministically before reporting.
        self._repair_conflicts(failed)
        self._rebuild_occupancy()
        routed_names = sorted(net for net, state in self._net_state.items() if state.get("ok"))
        final_failed: dict[str, dict[str, Any]] = {
            net: state for net, state in self._net_state.items() if not state.get("ok")
        }
        for net, state in failed.items():
            if net not in final_failed:
                final_failed[net] = state
        failed = final_failed

        # Overlapping same-net MST edges are common (a multi-pad net connects
        # into its own tree).  Merge collinear/overlapping tracks before they
        # reach the EDA: fewer primitives, no double-counted copper.  Partially
        # routed failed nets keep their same-net copper in the plan.
        raw_segments: list[dict[str, Any]] = []
        for net in sorted(self._net_state):
            raw_segments.extend(self._net_state[net]["segments"])
        segments = _merge_collinear(raw_segments)
        per_net_segments: dict[str, int] = {}
        per_net_length: dict[str, float] = {}
        per_net_vias: dict[str, int] = {}
        for seg in segments:
            per_net_segments[seg["net"]] = per_net_segments.get(seg["net"], 0) + 1
            per_net_length[seg["net"]] = per_net_length.get(seg["net"], 0.0) + math.hypot(
                seg["x2"] - seg["x1"], seg["y2"] - seg["y1"]
            )
        vias: list[dict[str, Any]] = []
        seen_via: set[tuple[str, float, float]] = set()
        for net in sorted(self._net_state):
            state = self._net_state[net]
            for via in state["vias"]:
                key = (str(via["net"]), round(float(via["x"]), 2), round(float(via["y"]), 2))
                if key in seen_via:
                    continue
                seen_via.add(key)
                vias.append(dict(via))
        # A via centre must keep via-diameter + clearance from every other via
        # centre (copper ring to copper ring).  Redundant same-net duplicates are
        # dropped; a cross-net pair that still violates is reported instead of
        # being silently kept.
        vias, dropped_duplicate_vias, via_spacing_conflicts = self._finalize_vias(vias)
        for via in vias:
            net = str(via["net"])
            per_net_vias[net] = per_net_vias.get(net, 0) + 1

        routed_report: list[dict[str, Any]] = []
        for net in sorted(routed_names):
            routed_report.append(
                {
                    "net": net,
                    "pads": len(self._nets[net]),
                    "segments": per_net_segments.get(net, 0),
                    "vias": per_net_vias.get(net, 0),
                    "length_mil": _round_mil(per_net_length.get(net, 0.0)),
                }
            )

        failed_report = [
            {
                "net": net,
                "pads": len(self._nets[net]),
                "reason": state["reason"],
                "connected_pads": state.get("connected_pads", 0),
                "component_count": state.get("component_count", len(self._nets[net])),
                "segments": per_net_segments.get(net, 0),
                "vias": per_net_vias.get(net, 0),
                "pads_detail": [
                    {"ref": p["ref"], "number": p["number"], "x": _round_mil(p["x"]), "y": _round_mil(p["y"])}
                    for p in self._nets[net]
                ],
            }
            for net, state in sorted(failed.items())
        ]

        stats = {
            "pad_count": sum(1 for p in self.raw_pads if p["net"]),
            "poured_nets_skipped": list(skipped),
            "gnd_skipped": gnd_skipped,
            "dropped_duplicate_vias": dropped_duplicate_vias,
            "via_spacing_conflicts": via_spacing_conflicts,
            "wide_net_count": len(self.net_widths),
            "wide_nets_mil": {name: _round_mil(width) for name, width in sorted(self.net_widths.items())},
            "obstacle_pads": sum(1 for p in self.raw_pads if not p["net"]),
            "nets_total": len(self._nets),
            "nets_routed": len(routed_names),
            "nets_failed": len(failed_report),
            "nets_skipped": len(skipped)
            + len([n for n in self._nets if len(self._nets[n]) < 2 and n.strip().lower() not in POURED_NETS]),
            "segments": len(segments),
            "vias": len(vias),
            "stub_width_mil": self.stub_width,
            "grid_mil": self.grid.grid,
            "grid_cells": (self.grid.ix_max - self.grid.ix_min + 1) * (self.grid.iy_max - self.grid.iy_min + 1),
            "board_width_mil": _round_mil(self.grid.width),
            "board_height_mil": _round_mil(self.grid.height),
            "board_x0_mil": _round_mil(self.grid.x0),
            "board_y0_mil": _round_mil(self.grid.y0),
            "board_x1_mil": _round_mil(self.grid.x1),
            "board_y1_mil": _round_mil(self.grid.y1),
        }
        self.note(
            "summary: "
            f"{stats['nets_routed']} 个 net 已布 / {stats['nets_failed']} 个失败 / "
            f"{stats['segments']} 段线 / {stats['vias']} 个 via / 引擎 agent"
        )
        return {
            "ok": stats["nets_failed"] == 0 and stats["segments"] > 0,
            "engine": "agent",
            "gnd_skipped": gnd_skipped,
            "poured_nets": list(skipped),
            "poured_net_policy": (
                "GND 不参与 A* 布线，GND 焊盘只作为其它网络的障碍保留；GND 由铺铜/孤岛过孔连接"
                if gnd_skipped
                else "include_poured_nets=True：铺铜网络也由 agent 走线连接"
            ),
            "grid_mil": self.grid.grid,
            "track_width_mil": self.track_width,
            "clearance_mil": self.clearance,
            "via_hole_mil": self.via_hole,
            "via_diameter_mil": self.via_diameter,
            "segments": segments,
            "vias": vias,
            "routed_nets": [entry["net"] for entry in routed_report],
            "routed_net_details": routed_report,
            "failed_nets": failed_report,
            "route_log": self.log,
            "stats": stats,
        }

    # -- net level ------------------------------------------------------
    def _route_net(self, net: str) -> dict[str, Any]:
        pads = self._nets[net]
        count = len(pads)
        nodes = [self.pad_cell(p) for p in pads]
        edges = _mst_edges(nodes)
        edges.sort(key=lambda e: e[2])
        parent = list(range(count))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        state = {
            "ok": False,
            "segments": [],
            "vias": [],
            "length": 0.0,
            "expanded": 0,
            "reason": "",
            "failed_edges": [],
            "component_count": count,
            "connected_pads": 0,
        }
        for i, j, _length in edges:
            found = self._route_edge(net, pads[i], pads[j])
            if found is None:
                state["failed_edges"].append(
                    {"from": self._pad_label(pads[i]), "to": self._pad_label(pads[j])}
                )
                continue
            state["segments"].extend(found["segments"])
            state["vias"].extend(found["vias"])
            state["expanded"] += found["expanded"]
            state["length"] += found["length"]
            union(i, j)
        groups: dict[int, list[int]] = {}
        for index in range(count):
            groups.setdefault(find(index), []).append(index)
        largest = max((len(group) for group in groups.values()), default=0)
        state["component_count"] = len(groups)
        state["connected_pads"] = largest
        if len(groups) <= 1:
            state["ok"] = True
            return state
        missing = []
        for group in groups.values():
            if len(group) == largest:
                continue
            missing.append("、".join(self._pad_label(pads[index]) for index in group))
        state["reason"] = f"{count - largest} 个 pad 未连通（{len(groups)} 组）"
        if missing:
            state["reason"] += "：" + "；".join(missing[:4])
        return state

    @staticmethod
    def _pad_label(pad: dict[str, Any]) -> str:
        ref = pad.get("ref") or "?"
        number = pad.get("number") or "?"
        return f"{ref}.{number}"

    # -- individual edge ------------------------------------------------
    def _astar(
        self,
        net: str,
        start_node: tuple[int, int],
        goal_node: tuple[int, int],
        start_layers: tuple[int, ...],
        goal_layers: tuple[int, ...],
        allow_cells: frozenset[tuple[int, int, int]],
    ) -> dict[str, Any] | None:
        grid = self.grid
        sx, sy = start_node
        gx, gy = goal_node
        open_heap: list[tuple[float, int, int, int, int, int]] = []
        best: dict[tuple[int, int, int, int], float] = {}
        prev: dict[tuple[int, int, int, int], tuple[int, int, int, int] | None] = {}
        serial = 0
        for layer in start_layers:
            key = (sx, sy, layer, -1)
            best[key] = 0.0
            prev[key] = None
            h = abs(gx - sx) + abs(gy - sy)
            heapq.heappush(open_heap, (h, serial, sx, sy, layer, -1))
            serial += 1
        goal_key: tuple[int, int, int, int] | None = None
        expanded = 0
        dirs = ((1, 0), (-1, 0), (0, 1), (0, -1))
        while open_heap and expanded < self.max_expanded:
            _f, _s, cx, cy, layer, heading = heapq.heappop(open_heap)
            key = (cx, cy, layer, heading)
            g = best.get(key)
            if g is None:
                continue
            if (cx, cy) == (gx, gy) and layer in goal_layers:
                goal_key = key
                break
            expanded += 1
            neighbours: list[tuple[int, int, int, int, float]] = []
            for d, (dx, dy) in enumerate(dirs):
                nx, ny = cx + dx, cy + dy
                if not grid.passable(net, nx, ny, layer, override=allow_cells):
                    continue
                step = 1.0
                if heading != -1 and heading != d:
                    step += TURN_COST
                if grid.outside_board(nx, ny):
                    step += OUTSIDE_BOARD_COST
                elif grid.in_edge_band(nx, ny):
                    step += EDGE_BAND_COST
                if grid.track_owner[layer - 1].get((nx, ny)) == net:
                    step += OWN_TRACK_COST
                step += LAYER_COST.get(layer, 0.0)
                neighbours.append((nx, ny, layer, d, step))
            for other in grid.layers:
                if other == layer:
                    continue
                if not grid.via_allowed(net, cx, cy):
                    continue
                if not grid.passable(net, cx, cy, other, override=allow_cells):
                    continue
                neighbours.append((cx, cy, other, -1, VIA_COST))
            for nx, ny, nlayer, heading2, step in neighbours:
                nkey = (nx, ny, nlayer, heading2)
                ng = g + step
                if best.get(nkey) is not None and best[nkey] <= ng + 1e-9:
                    continue
                best[nkey] = ng
                prev[nkey] = key
                h = abs(gx - nx) + abs(gy - ny)
                heapq.heappush(open_heap, (ng + h, serial, nx, ny, nlayer, heading2))
                serial += 1
        if goal_key is None:
            return None
        steps: list[tuple[int, int, int]] = []
        cursor: tuple[int, int, int, int] | None = goal_key
        while cursor is not None:
            steps.append((cursor[0], cursor[1], cursor[2]))
            cursor = prev[cursor]
        steps.reverse()
        steps = [s for i, s in enumerate(steps) if i == 0 or s != steps[i - 1]]
        return {"steps": steps, "expanded": expanded}

    def _route_edge(
        self,
        net: str,
        start_pad: dict[str, Any],
        goal_pad: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Route one pad-to-pad edge, trying several safe escape stubs."""
        start_all = self._pad_candidates(start_pad)
        goal_all = self._pad_candidates(goal_pad)
        starts = [c for c in start_all if c["conflict"] < 1000.0][:4] or start_all[:2]
        goals = [c for c in goal_all if c["conflict"] < 1000.0][:4] or goal_all[:2]
        combos = []
        for si, start in enumerate(starts):
            for gi, goal in enumerate(goals):
                combos.append((start["score"] + goal["score"], si, gi))
        combos.sort()
        attempts = 0
        for _score, si, gi in combos:
            if attempts >= 6:
                break
            start = starts[si]
            goal = goals[gi]
            attempts += 1
            allow = frozenset(
                {(start["node"][0], start["node"][1], layer) for layer in start_pad["layers"]}
                | {(goal["node"][0], goal["node"][1], layer) for layer in goal_pad["layers"]}
            )
            astar = self._astar(net, start["node"], goal["node"], start_pad["layers"], goal_pad["layers"], allow)
            if astar is None:
                continue
            geometry = self._steps_to_geometry(
                net,
                astar["steps"],
                start_pad,
                goal_pad,
                astar["expanded"],
                start["points"],
                goal["points"],
            )
            if self._geometry_conflicts(net, geometry["segments"], geometry["vias"]) == 0:
                geometry["attempts"] = attempts
                return geometry
        self.note(
            f"net {net}: {self._pad_label(start_pad)} -> {self._pad_label(goal_pad)} "
            f"未找到满足间距的走线（尝试 {attempts} 组逃逸节点）"
        )
        return None

    def _steps_to_geometry(
        self,
        net: str,
        steps: list[tuple[int, int, int]],
        start_pad: dict[str, Any],
        goal_pad: dict[str, Any],
        expanded: int,
        start_stub: list[tuple[float, float]] | None = None,
        goal_stub: list[tuple[float, float]] | None = None,
    ) -> dict[str, Any]:
        grid = self.grid
        pitch = float(self.grid.grid)
        segments: list[dict[str, Any]] = []
        vias: list[dict[str, Any]] = []
        length = 0.0
        start_actual = (_round_mil(start_pad["x"]), _round_mil(start_pad["y"]))
        goal_actual = (_round_mil(goal_pad["x"]), _round_mil(goal_pad["y"]))
        start_stub = list(start_stub or [])
        goal_stub = list(goal_stub or [])

        runs: list[tuple[int, list[tuple[int, int]]]] = []
        run_layer = steps[0][2]
        run_points: list[tuple[int, int]] = [(steps[0][0], steps[0][1])]
        for px, py, player in steps[1:]:
            if player != run_layer:
                runs.append((run_layer, run_points))
                vias.append(
                    {
                        "net": net,
                        "x": grid.coord(px),
                        "y": grid.coord(py),
                        "hole": self.via_hole,
                        "diameter": self.via_diameter,
                    }
                )
                run_layer = player
                run_points = [(px, py)]
            else:
                run_points.append((px, py))
        runs.append((run_layer, run_points))

        def is_grid_point(point: tuple[float, float]) -> bool:
            gx = point[0] / pitch
            gy = point[1] / pitch
            return abs(gx - round(gx)) < 1e-6 and abs(gy - round(gy)) < 1e-6

        for run_index, (layer, run) in enumerate(runs):
            points = [(grid.coord(ix), grid.coord(iy)) for ix, iy in run]
            if run_index == 0 and points and points[0] != start_actual:
                points = [start_actual] + start_stub + points
            if run_index == len(runs) - 1 and points and points[-1] != goal_actual:
                points = points + list(reversed(goal_stub)) + [goal_actual]
            cleaned: list[tuple[float, float]] = []
            for point in points:
                if cleaned and abs(cleaned[-1][0] - point[0]) < 0.01 and abs(cleaned[-1][1] - point[1]) < 0.01:
                    continue
                cleaned.append(point)
            # Do not merge across the grid/non-grid boundary here: a high
            # current net's grid run must keep its wide width while the last
            # few mil from the pad stay a thin escape stub.  Collinear pieces of
            # equal width are merged later by ``_merge_collinear``.
            points = cleaned
            for a, b in zip(points, points[1:]):
                if abs(a[0] - b[0]) < 0.01 and abs(a[1] - b[1]) < 0.01:
                    continue
                net_width = self.net_width(net)
                width = net_width if (is_grid_point(a) and is_grid_point(b)) else min(self.stub_width, net_width)
                segments.append(
                    {
                        "net": net,
                        "layer": layer,
                        "x1": _round_mil(a[0]),
                        "y1": _round_mil(a[1]),
                        "x2": _round_mil(b[0]),
                        "y2": _round_mil(b[1]),
                        "width": width,
                    }
                )
                length += math.hypot(b[0] - a[0], b[1] - a[1])
        deduped: list[dict[str, Any]] = []
        seen: set[tuple[float, float]] = set()
        for via in vias:
            key = (via["x"], via["y"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(via)
        return {"segments": segments, "vias": deduped, "length": length, "expanded": expanded}

    # -- spacing validation --------------------------------------------
    def _geometry_conflicts(self, net: str, segments: list[dict[str, Any]], vias: list[dict[str, Any]]) -> int:
        """Count spacing conflicts of candidate geometry against real copper."""
        conflicts = 0
        foreign_pads = [p for p in self.raw_pads if p["net"] != net]
        foreign_segments: list[dict[str, Any]] = []
        foreign_vias: list[dict[str, Any]] = []
        for other, state in self._net_state.items():
            if other == net:
                continue
            foreign_segments.extend(state["segments"])
            foreign_vias.extend(state["vias"])
        pad_keep = max(self.clearance, HOLE_TO_COPPER + RULE_MARGIN)
        half_via = self.via_diameter / 2.0
        half_hole = self.via_hole / 2.0
        hole_keep = HOLE_TO_HOLE + RULE_MARGIN
        seg_boxes = []
        for other in foreign_segments:
            seg_boxes.append(
                (
                    other,
                    min(other["x1"], other["x2"]),
                    max(other["x1"], other["x2"]),
                    min(other["y1"], other["y2"]),
                    max(other["y1"], other["y2"]),
                )
            )
        for seg in segments:
            half = float(seg["width"]) / 2.0
            sx1, sy1, sx2, sy2 = seg["x1"], seg["y1"], seg["x2"], seg["y2"]
            bx0, bx1 = min(sx1, sx2), max(sx1, sx2)
            by0, by1 = min(sy1, sy2), max(sy1, sy2)
            reach = half + max(self.clearance, pad_keep) + 40.0
            for pad in foreign_pads:
                if seg["layer"] not in pad["layers"]:
                    continue
                phw = float(pad.get("hw") or DEFAULT_PAD_RADIUS)
                phh = float(pad.get("hh") or DEFAULT_PAD_RADIUS)
                if pad["x"] + phw + reach < bx0 or pad["x"] - phw - reach > bx1:
                    continue
                if pad["y"] + phh + reach < by0 or pad["y"] - phh - reach > by1:
                    continue
                if _seg_rect_distance(seg, pad["x"], pad["y"], phw, phh) - half < self.clearance - 0.01:
                    conflicts += 1
                if pad.get("hole_x") is not None:
                    if _seg_rect_distance(seg, pad["hole_x"], pad["hole_y"], pad.get("hole_hw") or 0.0, pad.get("hole_hh") or 0.0) - half < pad_keep - 0.01:
                        conflicts += 1
            seg_reach = half + 20.0
            for other, ox0, ox1, oy0, oy1 in seg_boxes:
                if other["layer"] != seg["layer"]:
                    continue
                if ox0 > bx1 + seg_reach or ox1 < bx0 - seg_reach or oy0 > by1 + seg_reach or oy1 < by0 - seg_reach:
                    continue
                if _seg_seg_distance(seg, other) - (half + float(other["width"]) / 2.0) < self.clearance - 0.01:
                    conflicts += 1
            for other in foreign_vias:
                if _point_seg_distance(other["x"], other["y"], (sx1, sy1), (sx2, sy2)) - half_via - half < self.clearance - 0.01:
                    conflicts += 1
        for via in vias:
            vx, vy = via["x"], via["y"]
            for pad in foreign_pads:
                if _point_rect_distance(vx, vy, pad["x"], pad["y"], pad.get("hw"), pad.get("hh")) - half_via < self.clearance - 0.01:
                    conflicts += 1
            for pad in self.raw_pads:
                if pad.get("hole_x") is None:
                    continue
                if _point_rect_distance(vx, vy, pad["hole_x"], pad["hole_y"], pad.get("hole_hw"), pad.get("hole_hh")) - half_hole < hole_keep - 0.01:
                    conflicts += 1
            for other in foreign_segments:
                if _point_seg_distance(vx, vy, (other["x1"], other["y1"]), (other["x2"], other["y2"])) - half_via - float(other["width"]) / 2.0 < self.clearance - 0.01:
                    conflicts += 1
            for other in foreign_vias:
                # Copper-ring to copper-ring (not only drill to drill): the
                # board DRC flags overlapping via rings even when the drills
                # themselves are apart.
                if math.hypot(vx - other["x"], vy - other["y"]) - self.via_diameter < self.clearance - 0.01:
                    conflicts += 1
        return conflicts

    def _plan_conflicts(self) -> set[str]:
        """Nets whose routed geometry still violates spacing (e.g. after rip-up)."""
        bad: set[str] = set()
        states = list(self._net_state.items())
        for net, state in states:
            if self._geometry_conflicts(net, state["segments"], state["vias"]) > 0:
                bad.add(net)
        all_vias = [(net, via) for net, state in states for via in state["vias"]]
        hole_keep = HOLE_TO_HOLE + RULE_MARGIN
        for i in range(len(all_vias)):
            ni, vi = all_vias[i]
            for j in range(i + 1, len(all_vias)):
                nj, vj = all_vias[j]
                center = math.hypot(vi["x"] - vj["x"], vi["y"] - vj["y"])
                # Both rules apply: hole-to-hole and copper-ring to copper-ring.
                if center - self.via_hole < hole_keep - 0.01 or center - self.via_diameter < self.clearance - 0.01:
                    bad.add(ni)
                    bad.add(nj)
        return bad

    def _repair_conflicts(self, failed: dict[str, dict[str, Any]], rounds: int = 4) -> None:
        """Remove every net whose copper conflicts and re-route it cleanly.

        Re-routing the whole conflicting set at once is what makes the result
        conflict-free: each removed net is routed again against the current
        occupancy (which already contains every other kept net), and every edge
        geometry is spacing-validated before it is accepted.  Rip-up restores
        are the only way a stale overlap can survive, and they are always part
        of the conflicting set, so they are removed here.
        """
        for _round in range(rounds):
            bad = self._plan_conflicts()
            if not bad:
                return
            saved = {net: self._net_state.pop(net) for net in bad if net in self._net_state}
            self._rebuild_occupancy()
            order = sorted(bad, key=lambda n: (len(self._nets.get(n, [])), n))
            for net in order:
                state = self._route_net(net)
                self._net_state[net] = state
                self._rebuild_occupancy()
                if state["ok"]:
                    failed.pop(net, None)
                    self.note(f"net {net}: 间距修复重布成功")
                else:
                    failed[net] = state
                    self.note(f"net {net}: 间距修复后仍未完全连通（{state['reason']}）")
            # If the same conflicting set is still present something is wrong;
            # keep the re-routed states and let the next round try again.
            if not saved:
                return

    # -- occupancy ------------------------------------------------------
    def _mark_state(self, state: dict[str, Any]) -> None:
        for seg in state["segments"]:
            self.grid.add_segment(seg["net"], seg["layer"], (seg["x1"], seg["y1"]), (seg["x2"], seg["y2"]))
        for via in state["vias"]:
            self.grid.add_via(via["net"], self.grid.snap(via["x"]), self.grid.snap(via["y"]))

    def _rebuild_occupancy(self) -> None:
        self.grid.clear_dynamic()
        for state in self._net_state.values():
            self._mark_state(state)

    def _finalize_vias(self, vias: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
        """Enforce via-to-via copper spacing on the final via list.

        Returns ``(kept, dropped_same_net_duplicates, cross_net_conflicts)``.
        Same-net vias closer than ``via_diameter + clearance`` are redundant
        (the remaining one carries the connection); a close pair of *different*
        nets is counted and reported instead of being quietly accepted.
        """
        min_center = self.via_diameter + self.clearance - 0.01
        kept: list[dict[str, Any]] = []
        dropped = 0
        conflicts = 0
        for via in sorted(
            vias,
            key=lambda v: (str(v.get("net")), round(float(v.get("x")), 2), round(float(v.get("y")), 2)),
        ):
            neighbours = [
                other
                for other in kept
                if math.hypot(float(via["x"]) - other["x"], float(via["y"]) - other["y"]) < min_center
            ]
            if neighbours:
                if all(str(other["net"]) == str(via["net"]) for other in neighbours):
                    dropped += 1
                    continue
                conflicts += len(neighbours)
            kept.append(via)
        return kept, dropped, conflicts

    # -- rip-up ---------------------------------------------------------
    def _ripup_retry(self, net: str) -> dict[str, Any] | None:
        pads = self._nets[net]
        xs = [p["x"] for p in pads]
        ys = [p["y"] for p in pads]
        margin = 6 * self.grid.grid
        box = (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)
        victims: list[str] = []
        for other, state in self._net_state.items():
            if other == net:
                continue
            for seg in state["segments"]:
                if _segment_in_box(seg, box) and other not in victims:
                    victims.append(other)
                    break
        victims.sort(key=lambda name: (len(self._net_state[name]["segments"]), name))
        victims = victims[: self.max_ripup_victims]
        if not victims:
            self.note(f"net {net}: rip-up 找不到可移除的阻挡 net")
            return None
        self.note(f"net {net}: rip-up 临时移除 {', '.join(victims)}")
        saved = {name: self._net_state.pop(name) for name in victims}
        self._rebuild_occupancy()
        state = self._route_net(net)
        if not state["segments"] and not state["vias"]:
            for name, old in saved.items():
                self._net_state[name] = old
            self._rebuild_occupancy()
            return None
        self._net_state[net] = state
        self._rebuild_occupancy()
        for name, old in saved.items():
            again = self._route_net(name)
            if again["ok"] or (
                again["component_count"] < old.get("component_count", len(self._nets[name]))
            ):
                self._net_state[name] = again
                self._rebuild_occupancy()
                self.note(f"net {name}: rip-up 后重新布线成功")
            else:
                self.note(f"net {name}: rip-up 后重新布线失败，恢复原走线")
                self._net_state[name] = old
                self._rebuild_occupancy()
        return state


def _segment_in_box(seg: dict[str, Any], box: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = box
    return (
        min(seg["x1"], seg["x2"]) <= x1
        and max(seg["x1"], seg["x2"]) >= x0
        and min(seg["y1"], seg["y2"]) <= y1
        and max(seg["y1"], seg["y2"]) >= y0
    )


def route_board(
    pads: Iterable[dict[str, Any]],
    width: float,
    height: float,
    *,
    x0: float = 0.0,
    y0: float = 0.0,
    grid: float = GRID,
    track_width: float = TRACK_WIDTH,
    stub_width: float | None = None,
    clearance: float = CLEARANCE,
    via_hole: float = VIA_HOLE,
    via_diameter: float = VIA_DIAMETER,
    edge_margin: float = EDGE_MARGIN,
    max_ripup: int = 3,
    include_poured_nets: bool = False,
    priority_nets: Iterable[str] = (),
    max_ripup_victims: int = 3,
    max_expanded: int = MAX_EXPANDED,
    net_widths: dict[str, float] | None = None,
    copper_layers: Iterable[int] | None = None,
) -> dict[str, Any]:
    """Route a whole board from real pad positions.

    ``(x0, y0, width, height)`` is the real board rectangle in PCB mil (the
    EDA layout canvas uses negative Y).  Returns the route plan consumed by
    ``app.eda_pcb`` plus the honest report (``route_log`` / ``routed_nets`` /
    ``failed_nets``).
    """
    copper = tuple(int(layer) for layer in (copper_layers or _LAYERS))
    clean_pads = normalize_pads(pads, layers=copper)
    router = Router(
        clean_pads,
        (float(x0), float(y0), float(x0) + float(width), float(y0) + float(height)),
        grid=grid,
        track_width=track_width,
        stub_width=stub_width,
        clearance=clearance,
        via_hole=via_hole,
        via_diameter=via_diameter,
        edge_margin=edge_margin,
        max_ripup=max_ripup,
        include_poured_nets=include_poured_nets,
        priority_nets=priority_nets,
        max_ripup_victims=max_ripup_victims,
        max_expanded=max_expanded,
        net_widths=net_widths,
        copper_layers=copper,
    )
    result = router.route()
    result["pads"] = [
        {
            "net": p["net"],
            "x": _round_mil(p["x"]),
            "y": _round_mil(p["y"]),
            "layers": list(p["layers"]),
            "ref": p["ref"],
            "number": p["number"],
        }
        for p in clean_pads
    ]
    return result
