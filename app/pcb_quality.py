"""PCB design-quality scoring for BoardBlocks.

DRC only proves electrical/manufacturing constraints.  This module evaluates the
things that make a board look and behave like a deliberate design: connector
edge access, component alignment, functional grouping, decoupling proximity,
test-point presentation, mechanical symmetry, routing/via discipline and
copper/teardrop quality.

Inputs are always the real EDA readback (component positions, track/via counts,
board outline), never a synthetic ideal.  The score is advisory, not a claim of
manufacturability.
"""

from __future__ import annotations

import math
from typing import Any

SCHEMA = "boardblocks/pcb-quality/v1"


def _dist(a: dict[str, Any], b: dict[str, Any]) -> float:
    try:
        return math.hypot(float(a["x"]) - float(b["x"]), float(a["y"]) - float(b["y"]))
    except Exception:
        return 1e9


def _angle_ok(value: Any) -> bool:
    try:
        a = float(value) % 360
        return min(abs(a), abs(a - 90), abs(a - 180), abs(a - 270), abs(a - 360)) <= 2
    except Exception:
        return False


def evaluate(
    positions: list[dict[str, Any]],
    *,
    board: dict[str, Any] | None = None,
    outline: dict[str, Any] | None = None,
    tracks: int = 0,
    vias: int = 0,
    teardrops: int = 0,
    pours: int = 0,
    drc_count: int = 0,
    routed_nets: int = 0,
    total_nets: int = 0,
) -> dict[str, Any]:
    board = board or {}
    outline = outline or {}
    geom = (outline.get("geometry") or {}) if isinstance(outline, dict) else {}
    # PCB positions are mil; the board-outline schema is mm.  Accept both and
    # pick the coordinate frame from the real board bounds, not from a fixed
    # 50x50 assumption.
    bx0 = float(board.get("x0") or 0.0)
    by0 = float(board.get("y0") or 0.0)
    bx1 = float(board.get("x1") or (bx0 + float(board.get("width") or 50)))
    by1 = float(board.get("y1") or (by0 + float(board.get("height") or 50)))
    w = abs(bx1 - bx0) or float(geom.get("width") or board.get("width") or 50)
    h = abs(by1 - by0) or float(geom.get("height") or board.get("height") or 50)
    mil_frame = w > 500 or h > 500
    holes = list(geom.get("holes") or [])
    if mil_frame and holes and all(float(hh.get("x", 0)) <= 200 for hh in holes):
        holes = [{**hh, "x": float(hh.get("x", 0)) * 39.37007874,
                  "y": float(hh.get("y", 0)) * 39.37007874,
                  "drill": float(hh.get("drill", 0)) * 39.37007874,
                  "pad": float(hh.get("pad", 0)) * 39.37007874} for hh in holes]
    pos = [p for p in positions if isinstance(p, dict) and p.get("designator")]
    by_ref = {str(p.get("designator")): p for p in pos}
    findings: list[dict[str, Any]] = []

    def add(key: str, label: str, score: int, max_score: int, detail: str) -> None:
        findings.append({"key": key, "label": label, "score": score, "max": max_score, "detail": detail})

    # 1. Connector edge access: every J* connector should have a pad/body close
    # to one board edge.  Use the real component origin as a conservative proxy.
    connectors = [p for p in pos if str(p.get("designator", "")).upper().startswith("J")]
    edge_ok = 0
    for p in connectors:
        x, y = float(p.get("x", 0)), float(p.get("y", 0))
        d = min(abs(x - bx0), abs(bx1 - x), abs(y - by0), abs(by1 - y))
        if d <= max(80.0, min(w, h) * 0.12):
            edge_ok += 1
    cscore = round(20 * (edge_ok / len(connectors))) if connectors else 12
    add("connector_edges", "接口靠边", cscore, 20,
        f"{edge_ok}/{len(connectors)} 个连接器距板边在可用范围内" if connectors else "未识别到连接器")

    # 2. Alignment: component rotations should be 0/90/180/270.  Mixed angles
    # are legal but look less deliberate, especially for passives.
    aligned = sum(1 for p in pos if _angle_ok(p.get("rotation", 0)))
    ascore = round(15 * aligned / len(pos)) if pos else 10
    add("alignment", "器件朝向整齐", ascore, 15, f"{aligned}/{len(pos)} 个器件在 90° 栅格上")

    # 3. Functional grouping: MCU near center, crystal near MCU, decoupling near
    # ICs.  This uses real coordinates, not the schematic image.
    mcu = next((p for p in pos if str(p.get("designator", "")).upper() in {"U1", "U2"} or str(p.get("designator", "")).upper().startswith("U")), None)
    center_ok = False
    if mcu:
        cx, cy = float(mcu.get("x", 0)), float(mcu.get("y", 0))
        center_ok = abs(cx - (bx0 + bx1) / 2) < w * 0.25 and abs(cy - (by0 + by1) / 2) < h * 0.25
    add("mcu_center", "主控居中", 10 if center_ok else 5, 10,
        "主控位于板中心区域" if center_ok else "主控偏离中心；可作为布局候选改进项")

    caps = [p for p in pos if str(p.get("designator", "")).upper().startswith("C")]
    near_caps = sum(1 for c in caps if mcu and _dist(c, mcu) < min(w, h) * 0.25)
    dscore = round(10 * near_caps / len(caps)) if caps else 6
    add("decoupling", "去耦/滤波靠近", dscore, 10,
        f"{near_caps}/{len(caps)} 个电容靠近主控区域（粗略代理）" if caps else "无电容位置数据")

    # 4. Test-point presentation: must be a row and not scattered.
    tps = [p for p in pos if str(p.get("designator", "")).upper().startswith("TP")]
    row_ok = False
    if len(tps) >= 3:
        ys = [float(p.get("y", 0)) for p in tps]
        row_ok = max(ys) - min(ys) < 60
    add("testpoint_row", "测试点成排", 10 if row_ok else 4, 10,
        "测试点排成一行" if row_ok else "测试点未形成整齐一排")

    # 5. Mechanical symmetry / mounting holes.
    sym = 0
    margin = 5 * 39.37007874 if mil_frame else 5
    if len(holes) >= 4:
        sym = 4 if all(abs(float(hh.get("x", 0)) - (bx0 + margin)) < 80 or abs(float(hh.get("x", 0)) - (bx1 - margin)) < 80 for hh in holes) else 2
    add("mounting_symmetry", "安装孔对称", 8 if sym >= 4 else 4 if sym else 2, 8,
        f"{len(holes)} 个安装孔" if holes else "板框没有安装孔")

    # 6. Routing discipline / copper.
    route_ratio = (routed_nets / total_nets) if total_nets else 1.0
    rscore = round(12 * route_ratio)
    add("routed_nets", "网络布通率", rscore, 12, f"{routed_nets}/{total_nets} 个网络已布")
    via_density = vias / max(1, tracks)
    vscore = 6 if 0.03 <= via_density <= 0.25 else 3
    add("via_discipline", "过孔密度", vscore, 6, f"{vias} via / {tracks} track，比例 {via_density:.2f}")
    tscore = 6 if teardrops > 0 else 0
    add("teardrops", "泪滴", tscore, 6, f"{teardrops} 个泪滴填充" if teardrops else "没有泪滴")
    pscore = 4 if pours >= 2 else 2 if pours else 0
    add("copper_pours", "铺铜", pscore, 4, f"{pours} 个覆铜边框")
    add("drc", "DRC", 6 if drc_count == 0 else 0, 6, f"{drc_count} 条违规")

    total = sum(f["score"] for f in findings)
    max_total = sum(f["max"] for f in findings) or 1
    pct = round(100 * total / max_total)
    grade = "A" if pct >= 85 and drc_count == 0 else "B" if pct >= 70 else "C" if pct >= 55 else "D"
    return {
        "schema": SCHEMA,
        "ok": drc_count == 0 and routed_nets == total_nets,
        "score": total,
        "max_score": max_total,
        "percent": pct,
        "grade": grade,
        "findings": findings,
        "summary": f"PCB quality {pct}/100 ({grade})；DRC {drc_count}；{routed_nets}/{total_nets} nets；teardrops {teardrops}",
    }
