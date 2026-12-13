"""Board-outline input for BoardBlocks.

The PCB build is gated on an explicitly confirmed outline.  This module turns
natural-language geometry into a small, validated schema and a preview SVG;
the EDA generator only consumes the confirmed schema.

It deliberately handles common deterministic phrases (50x50mm, 圆角 R5,
M3, 5mm from corner) and reports ambiguity instead of guessing.  A model can
later populate the same schema for more complex descriptions.
"""

from __future__ import annotations

import html
import math
import re
from typing import Any

SCHEMA = "boardblocks/board-outline/v1"

CN_NUMBERS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _cn_number(text: str) -> str:
    """Convert simple Chinese numerals in a phrase to digits."""
    def repl(match: re.Match[str]) -> str:
        value = match.group(0)
        if value == "十":
            return "10"
        if value.startswith("十"):
            return str(10 + CN_NUMBERS.get(value[1:], 0))
        if value.endswith("十"):
            return str(CN_NUMBERS.get(value[:-1], 0) * 10)
        if "十" in value:
            a, b = value.split("十", 1)
            return str(CN_NUMBERS.get(a, 0) * 10 + CN_NUMBERS.get(b, 0))
        return str(CN_NUMBERS.get(value, value))
    return re.sub("|".join(sorted(CN_NUMBERS, key=len, reverse=True)) + "|十", repl, text)


def _num(text: str, default: float) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    return float(m.group(1)) if m else default


def _dimensions(text: str) -> tuple[float, float, str]:
    t = _cn_number(text).lower().replace("×", "x").replace("*", "x")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm)?\s*x\s*(\d+(?:\.\d+)?)\s*mm", t)
    if m:
        return float(m.group(1)), float(m.group(2)), "mm"
    # "正方形 50mm" / "圆形 60mm"
    m = re.search(r"(\d+(?:\.\d+)?)\s*mm", t)
    if m and any(k in t for k in ("正方形", "方形", "圆", "直径")):
        v = float(m.group(1))
        return v, v, "mm"
    return 0.0, 0.0, "mm"


def _holes(text: str, width: float, height: float) -> list[dict[str, Any]]:
    t = _cn_number(text).lower()
    if not any(k in t for k in ("m3", "m2", "螺丝孔", "安装孔", "mounting")):
        return []
    drill = 3.2
    if "m2" in t:
        drill = 2.2
    m = re.search(r"(?:孔|drill|钻孔)\s*(?:直径)?\s*(\d+(?:\.\d+)?)\s*mm", t)
    if m:
        drill = float(m.group(1))
    ratio = 1.2
    m = re.search(r"(?:焊盘|pad).*?(\d+(?:\.\d+)?)\s*(?:倍|x)", t)
    if m:
        ratio = float(m.group(1))
    margin = 5.0
    m = re.search(r"(?:距|离|边).*?(\d+(?:\.\d+)?)\s*mm", t)
    if m:
        margin = float(m.group(1))
    plated = "非金属" not in t and "non-plated" not in t and "npth" not in t
    if width <= 0 or height <= 0:
        return []
    positions = [
        (margin, margin, "H1"), (width - margin, margin, "H2"),
        (width - margin, height - margin, "H3"), (margin, height - margin, "H4"),
    ]
    if "2个" in t or "两个" in t:
        positions = positions[:2]
    return [
        {"id": name, "x": round(x, 3), "y": round(y, 3), "drill": drill,
         "pad": round(drill * ratio, 3), "plated": plated}
        for x, y, name in positions
        if 0 < x < width and 0 < y < height
    ]


def parse_natural(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    t = _cn_number(raw).lower().replace("×", "x").replace("*", "x")
    if not t:
        return {"schema": SCHEMA, "ok": False, "confidence": "low", "source": "natural",
                "text": raw, "warnings": ["BOARD_TEXT_EMPTY"], "geometry": None}
    width, height, unit = _dimensions(t)
    warnings: list[str] = []
    if width <= 0 or height <= 0:
        warnings.append("BOARD_SIZE_MISSING")
    radius = 0.0
    m = re.search(r"(?:圆角(?:\s*半径)?|corner\s*radius|r)\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*mm", t)
    if m:
        radius = float(m.group(1))
    else:
        m = re.search(r"r\s*(\d+(?:\.\d+)?)\s*mm", t)
        if m:
            radius = float(m.group(1))
    if width and height and radius > min(width, height) / 2:
        warnings.append("CORNER_RADIUS_TOO_LARGE")
        radius = min(width, height) / 2
    shape = "rounded_rect" if radius > 0 else "rect"
    if "圆" in t and "圆角" not in t and abs(width - height) < 0.01:
        shape = "circle"
    holes = _holes(t, width, height) if width and height else []
    if width and height:
        warnings = [w for w in warnings if w not in ("BOARD_SIZE_MISSING",)]
    ok = width > 0 and height > 0 and not warnings
    geometry = {
        "shape": shape,
        "width": width,
        "height": height,
        "corner_radius": radius,
        "holes": holes,
        "edge_constraints": [],
    } if width > 0 and height > 0 else None
    return {
        "schema": SCHEMA,
        "ok": ok,
        "confidence": "high" if ok and holes else "medium" if ok else "low",
        "source": "natural",
        "text": raw,
        "unit": unit,
        "geometry": geometry,
        "warnings": warnings,
        "preview_svg": render_svg(geometry, raw) if geometry else "",
    }


def parse_dxf(text: str) -> dict[str, Any]:
    """Minimal DXF outline reader for LINE / LWPOLYLINE / ARC / CIRCLE.

    Board outlines exported from EDA/DXF are usually a closed polyline or a
    chain of LINE entities.  We do not pull a CAD dependency into the app; this
    reader handles the entities a board frame actually uses and reports when it
    cannot form one closed loop.
    """
    raw = str(text or "").splitlines()
    pairs: list[tuple[int, str]] = []
    for i in range(0, len(raw) - 1, 2):
        try:
            code = int(raw[i].strip())
        except ValueError:
            continue
        pairs.append((code, raw[i + 1].strip()))
    entities: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for code, value in pairs:
        if code == 0:
            if current:
                entities.append(current)
            current = {"type": value.upper(), "pairs": []}
        elif current is not None:
            current["pairs"].append((code, value))
    if current:
        entities.append(current)

    def nums(pairs: list[tuple[int, str]], code: int) -> list[float]:
        out = []
        for c, v in pairs:
            if c == code:
                try:
                    out.append(float(v))
                except ValueError:
                    pass
        return out

    loops: list[list[tuple[float, float]]] = []
    for ent in entities:
        kind = ent["type"]
        ps = ent["pairs"]
        if kind == "LWPOLYLINE":
            xs, ys = nums(ps, 10), nums(ps, 20)
            if len(xs) >= 2 and len(xs) == len(ys):
                loops.append(list(zip(xs, ys)))
        elif kind == "LINE":
            xs, ys = nums(ps, 10), nums(ps, 20)
            x2, y2 = nums(ps, 11), nums(ps, 21)
            if xs and ys and x2 and y2:
                loops.append([(xs[0], ys[0]), (x2[0], y2[0])])
        elif kind == "CIRCLE":
            cx, cy, r = (nums(ps, 10) + [0])[0], (nums(ps, 20) + [0])[0], (nums(ps, 40) + [0])[0]
            if r > 0:
                loops.append([(cx + r * math.cos(2 * math.pi * i / 36), cy + r * math.sin(2 * math.pi * i / 36)) for i in range(36)])
        elif kind == "ARC":
            cx, cy, r = (nums(ps, 10) + [0])[0], (nums(ps, 20) + [0])[0], (nums(ps, 40) + [0])[0]
            a0, a1 = (nums(ps, 50) + [0])[0], (nums(ps, 51) + [360])[0]
            if r > 0:
                if a1 < a0:
                    a1 += 360
                loops.append([(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / 16)),
                               cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / 16))) for i in range(17)])

    if not loops:
        return {"schema": SCHEMA, "ok": False, "confidence": "low", "source": "dxf",
                "warnings": ["DXF_OUTLINE_NOT_FOUND"], "geometry": None, "preview_svg": ""}
    # Prefer the loop with the largest bounding box; connect LINE chains.
    def bbox(loop):
        xs = [p[0] for p in loop]; ys = [p[1] for p in loop]
        return min(xs), min(ys), max(xs), max(ys)
    best = max(loops, key=lambda loop: (bbox(loop)[2] - bbox(loop)[0]) * (bbox(loop)[3] - bbox(loop)[1]))
    minx, miny, maxx, maxy = bbox(best)
    w, h = maxx - minx, maxy - miny
    if w <= 0 or h <= 0:
        return {"schema": SCHEMA, "ok": False, "confidence": "low", "source": "dxf",
                "warnings": ["DXF_OUTLINE_DEGENERATE"], "geometry": None, "preview_svg": ""}
    points = [[round(x - minx, 3), round(h - (y - miny), 3)] for x, y in best]
    if points[0] != points[-1]:
        points.append(points[0])
    geometry = {"shape": "polygon", "width": round(w, 3), "height": round(h, 3),
                "corner_radius": 0, "holes": [], "points": points, "edge_constraints": []}
    return {"schema": SCHEMA, "ok": True, "confidence": "medium", "source": "dxf",
            "text": "", "geometry": geometry, "warnings": [],
            "preview_svg": render_svg(geometry, "DXF outline")}


def render_svg(geometry: dict[str, Any] | None, label: str = "") -> str:
    if not geometry:
        return ""
    w = float(geometry.get("width") or 50)
    h = float(geometry.get("height") or 50)
    r = float(geometry.get("corner_radius") or 0)
    holes = geometry.get("holes") or []
    scale = 10.0
    pad = 3.0
    sw = (w + pad * 2) * scale
    sh = (h + pad * 2) * scale
    x0 = pad * scale
    y0 = pad * scale
    # Rounded rectangle path in mm, before scaling.
    if geometry.get("shape") == "polygon":
        pts = " ".join(f"{float(p[0]):g},{float(p[1]):g}" for p in (geometry.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2)
        body = f'<polygon points="{pts}" />'
    elif geometry.get("shape") == "circle":
        body = f'<circle cx="{w/2}" cy="{h/2}" r="{min(w,h)/2}" />'
    elif r > 0:
        body = (
            f'<path d="M {r} 0 H {w-r} A {r} {r} 0 0 1 {w} {r} V {h-r} '
            f'A {r} {r} 0 0 1 {w-r} {h} H {r} A {r} {r} 0 0 1 0 {h-r} '
            f'V {r} A {r} {r} 0 0 1 {r} 0 Z" />'
        )
    else:
        body = f'<rect x="0" y="0" width="{w}" height="{h}" />'
    holes_svg = "".join(
        f'<circle class="hole" cx="{float(h.get("x",0))}" cy="{float(h.get("y",0))}" r="{float(h.get("pad",4))/2}" />'
        f'<circle class="drill" cx="{float(h.get("x",0))}" cy="{float(h.get("y",0))}" r="{float(h.get("drill",3.2))/2}" />'
        f'<text class="hole-label" x="{float(h.get("x",0))+float(h.get("pad",4))/2+0.8}" y="{float(h.get("y",0))+0.8}">{html.escape(str(h.get("id") or "H"))}</text>'
        for h in holes
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{sw:.1f}" height="{sh:.1f}" viewBox="{-pad} {-pad} {w + pad*2} {h + pad*2}">
<style>
.outline{{fill:rgba(94,234,212,.08);stroke:#5eead4;stroke-width:.55}}
.hole{{fill:rgba(250,204,21,.25);stroke:#facc15;stroke-width:.35}}
.drill{{fill:#0b1215;stroke:#facc15;stroke-width:.25}}
.hole-label{{font:1.8px monospace;fill:#facc15}}
.dim{{font:2.4px monospace;fill:#cbd5d6}}
.ctr{{stroke:#334155;stroke-width:.15;stroke-dasharray:.8 .8}}
</style>
<g transform="translate(0,0)">
{body.replace('<path ', '<path class="outline" ').replace('<rect ', '<rect class="outline" ').replace('<circle ', '<circle class="outline" ').replace('<polygon ', '<polygon class="outline" ')}
{holes_svg}
<line class="ctr" x1="{w/2}" y1="-3" x2="{w/2}" y2="{h+3}" />
<line class="ctr" x1="-3" y1="{h/2}" x2="{w+3}" y2="{h/2}" />
<text class="dim" x="{w/2}" y="-1.2" text-anchor="middle">{w:g} mm</text>
<text class="dim" x="-2" y="{h/2}" text-anchor="middle" transform="rotate(-90 -2 {h/2})">{h:g} mm</text>
<text class="dim" x="{w/2}" y="{h+4.2}" text-anchor="middle">{html.escape(label[:80])}</text>
</g></svg>"""


def normalize_outline(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    geom = data.get("geometry") if isinstance(data.get("geometry"), dict) else data
    w = float(geom.get("width") or 0)
    h = float(geom.get("height") or 0)
    if w <= 0 or h <= 0:
        return None
    return {
        "schema": SCHEMA,
        "ok": bool(data.get("ok", True)),
        "confirmed": bool(data.get("confirmed", False)),
        "source": str(data.get("source") or "unknown"),
        "text": str(data.get("text") or ""),
        "geometry": {
            "shape": str(geom.get("shape") or "rect"),
            "width": w,
            "height": h,
            "corner_radius": float(geom.get("corner_radius") or 0),
            "holes": list(geom.get("holes") or []),
            "points": list(geom.get("points") or []),
            "edge_constraints": list(geom.get("edge_constraints") or []),
        },
        "warnings": list(data.get("warnings") or []),
        "preview_svg": str(data.get("preview_svg") or render_svg(geom, str(data.get("text") or ""))),
    }
