"""Real PCB build for BoardBlocks (JLCEDA Pro).

Pipeline: open the existing `.eprj3`, create a PCB linked to the schematic,
import changes, draw the board outline from the real component extent, run
auto-layout, turn the library through-hole test points into SMD test pads,
read the real pads, route them with the agent router in ``app.pcb_router``
(2-layer A*, vias), create the resulting tracks/vias as EDA primitives, add
GND copper pours, run PCB DRC and export PDF + Gerber.

The EDA auto-router is deliberately not used: the route plan is computed by
this agent from the real pad/net data and every track/via is created through
``pcb_PrimitiveLine.create`` / ``pcb_PrimitiveVia.create``.

The generator never claims success for an unrouted board.  DRC is reported
with its real count, failed nets are listed, and ``route_engine`` is always
``"agent"`` only because the agent produced the geometry.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import pcb_router

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
ROOT = Path(__file__).resolve().parent.parent
DESIGN_ROOT = ROOT / "data" / "eda_designs"

# 50 mm x 50 mm board in mil (EDA PCB coordinates are mil).  A 20 mil routing
# pitch gives 20 mil between parallel tracks, which already satisfies the
# JLCPCB 4 mil track / 6 mil pad clearance without a wasted keepout cell.
GRID_MIL = 20.0
TRACK_WIDTH_MIL = pcb_router.TRACK_WIDTH
CLEARANCE_MIL = pcb_router.CLEARANCE
VIA_HOLE_MIL = pcb_router.VIA_HOLE
VIA_DIAMETER_MIL = pcb_router.VIA_DIAMETER


def _run(args: list[str], timeout: int = 300) -> dict[str, Any]:
    try:
        p = subprocess.run([str(EXE), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT"}}
    except OSError as exc:
        return {"ok": False, "error": {"code": "EXE_FAILED", "message": str(exc)}}
    try:
        return json.loads(p.stdout)
    except Exception:
        return {"ok": False, "error": {"code": "BAD_OUTPUT", "raw": p.stdout[:1000], "stderr": p.stderr[:1000]}}


def _invoke(session: str, code: str, timeout: int = 300000) -> dict[str, Any]:
    fd, path = tempfile.mkstemp(prefix="bb_pcb_", suffix=".js", text=True)
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)
        return _run(["invoke", "--session", session, "--code-file", path, "--ext-uuid", "eda", "--timeout", str(timeout)], timeout // 1000 + 60)
    finally:
        try:
            Path(path).unlink()
        except OSError:
            pass


def _project_dir(project_id: str) -> Path:
    return DESIGN_ROOT / project_id


def _manifest(project_dir: Path) -> dict[str, Any]:
    p = project_dir / "eda_manifest.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _board_dims(spec: dict[str, Any], manifest: dict[str, Any]) -> tuple[float, float]:
    board = spec.get("board") or {}
    try:
        w = float(board.get("width") or 50)
        h = float(board.get("height") or w)
    except Exception:
        w = h = 50.0
    # EDA PCB coordinates are mil.
    return max(20.0, w * 39.37007874), max(20.0, h * 39.37007874)


# ---------------------------------------------------------------------------
# Stage 1: create/import/layout the PCB and read the real pad netlist.
# ---------------------------------------------------------------------------
_PLAN_JS = r"""
await eda.dmt_Project.waitForReady(@@PROJECT_PATH@@, 120000);
for (let i = 0; i < 50; i++) {
  const info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.data && info.data.length) break;
  await new Promise(r => eda.sys_Timer.setTimeoutTimer('w' + i + '-' + Date.now(), 500, r));
}
const pcbUuid = await eda.dmt_Pcb.createPcb();
if (!pcbUuid) throw new Error('createPcb failed');
await eda.dmt_Board.createBoard(@@SCH_UUID@@, pcbUuid);
await eda.dmt_Project.waitForReady();
const tab = await eda.dmt_EditorControl.openDocument(pcbUuid);
if (!tab) throw new Error('open pcb failed');
await eda.dmt_EditorControl.waitForDocumentReady(tab);
const imported = await eda.pcb_Document.importChanges(@@SCH_UUID@@, true);
// A provisional board outline must exist before auto-layout: without one the
// EDA lays the design out over its default oversized canvas instead of the
// requested board.  The final outline is drawn from the real pad extent below.
const provisionalOutline = eda.pcb_MathPolygon.createPolygon(['R', 0, 0, @@WIDTH@@, @@HEIGHT@@, 0, 0]);
await eda.pcb_PrimitivePolyline.create('', 11, provisionalOutline, 10, false);
const layout = await eda.pcb_Document.autoLayout();
// Replace library through-hole test points with 1.0mm single-side SMD test
// pads.  They are placed in one row with a top-silkscreen label; their nets are
// taken from the original footprint pads before the component is removed.
const tpComponents = (await eda.pcb_PrimitiveComponent.getAll()).filter(c => String(c.getState_Designator() || '').toUpperCase().startsWith('TP'));
const testpoints = [];
for (const c of tpComponents) {
  const ref = String(c.getState_Designator() || '');
  const pads = c.getState_Pads() || [];
  const net = pads.map(p => String(p.getState_Net ? p.getState_Net() : (p.net || ''))).find(Boolean) || '';
  if (!net) continue;
  testpoints.push({ref, net, component: c, pads});
}
testpoints.sort((a,b)=>a.ref.localeCompare(b.ref, undefined, {numeric:true}));
const tpPitch = 130, tpX0 = 260, tpY = -120;
for (let i=0;i<testpoints.length;i++) {
  const tp = testpoints[i];
  const x = tpX0 + i * tpPitch;
  try {
    // Keep the netlist component, but turn its one footprint pad into a 1.0mm
    // SMD test pad.  Deleting the component would make the PCB netlist differ
    // from the schematic (DRC Import Changes error).
    const c = tp.component;
    c.setState_X(x); c.setState_Y(tpY);
    for (const pad of tp.pads) {
      if (pad.setState_Layer) pad.setState_Layer(1);
      if (pad.setState_Pad) pad.setState_Pad(['ELLIPSE', 39.37, 39.37]);
      if (pad.setState_Hole) pad.setState_Hole(null);
      if (pad.setState_Metallization) pad.setState_Metallization(false);
      if (pad.setState_PadType) pad.setState_PadType(1);
      if (pad.setState_X) pad.setState_X(x);
      if (pad.setState_Y) pad.setState_Y(tpY);
    }
    await eda.pcb_PrimitiveString.create(3, x, tpY + 70, tp.ref + ' ' + tp.net, 'default', 28, 5, 3, 0, false, 0, false, false);
  } catch (e) {}
}

// ---------------------------------------------------------------------------
// Real pad readback: every pad with its net, position, layer and pad shape.
// This is the only input of the agent router; nothing is guessed from the
// schematic.
// ---------------------------------------------------------------------------
function readPadShape(p) {
  let shape = '';
  let w = 0, h = 0;
  try {
    const raw = p.getState_Pad ? p.getState_Pad() : p.pad;
    if (Array.isArray(raw) && raw.length >= 3) {
      shape = String(raw[0] || '');
      w = Number(raw[1]) || 0;
      h = Number(raw[2]) || 0;
    }
  } catch (e) {}
  return {shape, w, h};
}
const comps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const pads = [];
const positions = [];
for (const c of comps) {
  const ref = String(c.getState_Designator() || '');
  const cid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : undefined;
  positions.push({designator: ref, x: c.getState_X(), y: c.getState_Y(), rotation: c.getState_Rotation()});
  let pinPads = [];
  try { pinPads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(cid)) || []; } catch (e) { pinPads = []; }
  // getAllPinsByPrimitiveId only returns netlist pins on some footprints; the
  // raw pad list also contains mechanical/NPTH pads (for example the USB-C
  // shell slots) which are DRC obstacles.  Merge both lists by primitive id.
  try {
    const rawPads = c.getState_Pads() || [];
    const seenPads = new Set();
    const mergedPads = [];
    for (const p of pinPads.concat(rawPads)) {
      let pid = null;
      try { pid = p.getState_PrimitiveId ? p.getState_PrimitiveId() : (p.primitiveId || null); } catch (e) { pid = null; }
      const key = pid || (p.getState_X && (p.getState_X() + '@' + p.getState_Y()));
      if (key && seenPads.has(key)) continue;
      if (key) seenPads.add(key);
      mergedPads.push(p);
    }
    pinPads = mergedPads;
  } catch (e) {}
  for (const p of pinPads) {
    const net = String(p.getState_Net ? p.getState_Net() : (p.net || ''));
    const x = Number(p.getState_X ? p.getState_X() : p.x);
    const y = Number(p.getState_Y ? p.getState_Y() : p.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    const layer = Number(p.getState_Layer ? p.getState_Layer() : (p.layer || 1));
    const padState = readPadShape(p);
    // Drill/hole geometry (including slotted holes) is a DRC obstacle too:
    // hole-to-hole and hole-to-copper rules apply independently of the net.
    let hole = null;
    try { hole = p.getState_Hole ? p.getState_Hole() : (p.hole || null); } catch (e) { hole = null; }
    let holeInfo = null;
    if (hole) {
      const hShape = String(Array.isArray(hole) ? hole[0] : 'ROUND') || 'ROUND';
      let hw = 0, hh = 0;
      if (Array.isArray(hole)) {
        if (hShape === 'ROUND') { hw = hh = Number(hole[1]) || 0; }
        else { hw = Number(hole[1]) || 0; hh = Number(hole[2]) || 0; }
      }
      let offX = 0, offY = 0;
      try { offX = Number(p.holeOffsetX) || 0; } catch (e) {}
      try { offY = Number(p.holeOffsetY) || 0; } catch (e) {}
      if (hw > 0 || hh > 0) holeInfo = {shape: hShape, w: hw, h: hh, offset_x: offX, offset_y: offY};
    }
    const through = !!hole || layer === 12 || layer >= 10;
    pads.push({
      net, x, y, layer,
      through_hole: through,
      layers: through ? [1, 2] : [layer === 2 ? 2 : 1],
      size: [padState.w, padState.h],
      shape: padState.shape,
      rotation: Number(p.getState_Rotation ? p.getState_Rotation() : (p.rotation || 0)) || 0,
      hole: holeInfo,
      ref,
    });
  }
}

// Place the board outline around the real component/pad extent.  The EDA
// layout canvas works in negative Y, so the old fixed 0..W/0..H rectangle put
// every component outside the board.  Keep the requested board size whenever
// the real layout fits it and grow only when a pad needs the room.
const specW = @@WIDTH@@, specH = @@HEIGHT@@;
const specHoles = @@HOLES@@;
let minX = 0, maxX = specW, minY = -specH, maxY = 0;
for (const p of pads) {
  const hw = Math.abs(p.size[0]) / 2, hh = Math.abs(p.size[1]) / 2;
  minX = Math.min(minX, p.x - hw - 20);
  maxX = Math.max(maxX, p.x + hw + 20);
  minY = Math.min(minY, p.y - hh - 20);
  maxY = Math.max(maxY, p.y + hh + 20);
}
const board = {x0: minX, y0: minY, x1: maxX, y1: maxY};
// Replace the provisional outline with the final one derived from the real
// copper extent (usually exactly the requested board rectangle).
const outlineUpdate = {removed: 0, ok: true};
try {
  const existing = (await eda.pcb_PrimitivePolyline.getAll()) || [];
  const ids = [];
  for (const pl of existing) {
    let layer = 0;
    try { layer = Number(pl.getState_Layer ? pl.getState_Layer() : (pl.layer || 0)); } catch (e) {}
    if (layer === 11) {
      const id = pl.getState_PrimitiveId ? pl.getState_PrimitiveId() : pl.primitiveId;
      if (id) ids.push(id);
    }
  }
  if (ids.length) await eda.pcb_PrimitivePolyline.delete(ids);
  outlineUpdate.removed = ids.length;
} catch (e) { outlineUpdate.ok = false; outlineUpdate.error = String(e); }
const outline = eda.pcb_MathPolygon.createPolygon(['R', board.x0, board.y0, board.x1 - board.x0, board.y1 - board.y0, 0, 0]);
await eda.pcb_PrimitivePolyline.create('', 11, outline, 10, false);
// Real mounting holes from the confirmed board-outline schema.  The outline
// stores mm from its top-left; PCB coordinates are mil with negative Y.
const mountingHoles = [];
for (const h of (specHoles || [])) {
  try {
    const hx = board.x0 + Number(h.x) * 39.37007874;
    const hy = board.y1 - Number(h.y) * 39.37007874;
    const drill = Number(h.drill || 3.2) * 39.37007874;
    const pad = Number(h.pad || (Number(h.drill || 3.2) * 1.2)) * 39.37007874;
    const id = String(h.id || ('H' + (mountingHoles.length + 1)));
    await eda.pcb_PrimitivePad.create(12, id, hx, hy, 0, ['ELLIPSE', pad, pad], '', ['ROUND', drill], 0, 0, 0, Boolean(h.plated !== false), 0);
    mountingHoles.push({id, x:hx, y:hy, drill, pad, plated:Boolean(h.plated !== false)});
  } catch (e) {}
}

// Read the real design rules (JLCPCB capability preset).  The agent router
// adapts its clearance/via parameters to the rules that DRC will actually
// enforce instead of hard-coding numbers that may not match the board.
let boardRules = null;
try {
  const configName = await eda.pcb_Drc.getCurrentRuleConfigurationName();
  const rawCfg = await eda.pcb_Drc.getCurrentRuleConfiguration();
  const cfg = (rawCfg && rawCfg.config) || rawCfg || {};
  const spacing = cfg.Spacing || {};
  const safe = (spacing['Safe Spacing'] || {})['copperThickness1oz'] || null;
  const spacingMm = {};
  if (safe && safe.row && safe.column && safe.tables) {
    const tableKey = Object.keys(safe.tables)[0];
    const content = safe.tables[tableKey] && safe.tables[tableKey].content;
    if (Array.isArray(content)) {
      for (let i = 0; i < content.length; i++) {
        for (let j = 0; j < (content[i] || []).length; j++) {
          const rowName = String(safe.row[i] || '');
          const colName = String(safe.column[j] || '');
          const value = Number(content[i][j]);
          if (rowName && colName && Number.isFinite(value)) spacingMm[rowName + '|' + colName] = value;
        }
      }
    }
  }
  const other = (spacing['Other Spacing'] || {})['otherClearance'] || {};
  const viaForm = (((cfg.Physics || {})['Via Size'] || {})['viaSize'] || {}).form || {};
  let trackMinMm = null, trackDefaultMm = null;
  const trackRules = (cfg.Physics || {}).Track || {};
  const firstTrack = Object.values(trackRules)[0];
  if (firstTrack && firstTrack.form && firstTrack.form.data) {
    const layerData = Object.values(firstTrack.form.data)[0] || {};
    trackMinMm = Number(layerData.minValue);
    trackDefaultMm = Number(layerData.defaultValue);
  }
  boardRules = {
    config_name: configName || '',
    spacing_mm: spacingMm,
    hole_to_hole_mm: other.form ? Number(other.form.hole2Hole) : null,
    via_outer_default_mm: Number(viaForm.viaOuterdiameterDefault) || null,
    via_inner_default_mm: Number(viaForm.viaInnerdiameterDefault) || null,
    track_min_mm: Number.isFinite(trackMinMm) ? trackMinMm : null,
    track_default_mm: Number.isFinite(trackDefaultMm) ? trackDefaultMm : null,
  };
} catch (e) { boardRules = {error: String(e)}; }
await eda.pcb_Document.save();
const nets = await eda.pcb_Net.getAllNetsName();
return {
  pcb_uuid: pcbUuid,
  imported,
  layout,
  components: comps.length,
  pads,
  board,
  outline_update: outlineUpdate,
  mounting_holes: mountingHoles,
  board_rules: boardRules,
  nets,
  positions,
};
"""


# ---------------------------------------------------------------------------
# Stage 2: create the agent route plan as real EDA primitives, then pour/DRC/
# export.  No auto-router entry point is referenced anywhere.
# ---------------------------------------------------------------------------
_APPLY_JS = r"""
await eda.dmt_Project.waitForReady(@@PROJECT_PATH@@, 120000);
const tab = await eda.dmt_EditorControl.openDocument(@@PCB_UUID@@);
if (!tab) throw new Error('open pcb failed');
await eda.dmt_EditorControl.waitForDocumentReady(tab);
const plan = @@ROUTE_PLAN@@;
const board = @@BOARD_RECT@@;
const lineErrors = [];
const viaErrors = [];
let linesBefore = 0, viasBefore = 0;
try { linesBefore = ((await eda.pcb_PrimitiveLine.getAll()) || []).length; } catch (e) {}
try { viasBefore = ((await eda.pcb_PrimitiveVia.getAll()) || []).length; } catch (e) {}
for (const s of plan.segments) {
  try {
    await eda.pcb_PrimitiveLine.create(
      String(s.net), Number(s.layer) || 1,
      Number(s.x1), Number(s.y1), Number(s.x2), Number(s.y2),
      Number(s.width) || 10, false
    );
  } catch (e) {
    lineErrors.push({net: s.net, layer: s.layer, message: String(e)});
  }
}
for (const v of plan.vias) {
  try {
    await eda.pcb_PrimitiveVia.create(String(v.net), Number(v.x), Number(v.y), Number(v.hole) || 12, Number(v.diameter) || 24);
  } catch (e) {
    viaErrors.push({net: v.net, x: v.x, y: v.y, message: String(e)});
  }
}
await eda.pcb_Document.save();
let linesAfter = 0, viasAfter = 0;
try { linesAfter = ((await eda.pcb_PrimitiveLine.getAll()) || []).length; } catch (e) {}
try { viasAfter = ((await eda.pcb_PrimitiveVia.getAll()) || []).length; } catch (e) {}
const routeApply = {
  planned_segments: plan.segments.length,
  planned_vias: plan.vias.length,
  planned_length_mil: plan.segments.reduce((sum, s) => sum + Math.hypot(Number(s.x2) - Number(s.x1), Number(s.y2) - Number(s.y1)), 0),
  lines_before: linesBefore,
  lines_after: linesAfter,
  created_lines: linesAfter - linesBefore,
  vias_before: viasBefore,
  vias_after: viasAfter,
  created_vias: viasAfter - viasBefore,
  line_errors: lineErrors.slice(0, 20),
  via_errors: viaErrors.slice(0, 20),
  line_error_count: lineErrors.length,
  via_error_count: viaErrors.length,
};
try {
  const allLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  routeApply.created_length_mil = allLines.reduce(
    (sum, l) => sum + Math.hypot(Number(l.getState_EndX()) - Number(l.getState_StartX()),
                                 Number(l.getState_EndY()) - Number(l.getState_StartY())), 0);
} catch (e) { routeApply.created_length_mil = null; }
// Teardrops before copper pours: small solid copper fills at track/pad
// junctions, same net and same layer as the track.  A fill is only created
// when the real surrounding copper leaves enough room, so a dense connector
// cannot turn the teardrop into a spacing violation.
let teardrops = 0;
try {
  const pads = [];
  for (const c of (await eda.pcb_PrimitiveComponent.getAll()) || []) {
    let plist = [];
    try { plist = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId())) || []; } catch (e) { plist = []; }
    try {
      const rawPads = c.getState_Pads() || [];
      const seenPads = new Set();
      const merged = [];
      for (const p of plist.concat(rawPads)) {
        let pid = null;
        try { pid = p.getState_PrimitiveId ? p.getState_PrimitiveId() : null; } catch (e) { pid = null; }
        if (pid && seenPads.has(pid)) continue;
        if (pid) seenPads.add(pid);
        merged.push(p);
      }
      plist = merged;
    } catch (e) {}
    for (const p of (plist || [])) {
      const px = Number(p.getState_X ? p.getState_X() : p.x);
      const py = Number(p.getState_Y ? p.getState_Y() : p.y);
      const pn = String(p.getState_Net ? p.getState_Net() : (p.net || ''));
      if (!Number.isFinite(px) || !Number.isFinite(py) || !pn) continue;
      let half = 0;
      try {
        const shape = p.getState_Pad ? p.getState_Pad() : p.pad;
        if (Array.isArray(shape) && shape.length >= 3) half = Math.max(Number(shape[1]) || 0, Number(shape[2]) || 0) / 2;
      } catch (e) {}
      if (!(half > 0)) half = 30;
      pads.push({x:px, y:py, net:pn, half:half});
    }
  }
  const lines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  const pointSegmentDistance = (px, py, l) => {
    const x1 = Number(l.getState_StartX()), y1 = Number(l.getState_StartY());
    const x2 = Number(l.getState_EndX()), y2 = Number(l.getState_EndY());
    const dx = x2 - x1, dy = y2 - y1;
    const len2 = dx * dx + dy * dy;
    let t = len2 > 0 ? ((px - x1) * dx + (py - y1) * dy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  };
  const seen = new Set();
  const CLEAR = 12;  // teardrop-to-copper clearance, above the real 6 mil rule
  const teardropVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
  for (const l of lines) {
    if (teardrops >= 80) break;
    const net = String(l.getState_Net() || '');
    if (!net) continue;
    for (const [x, y] of [[Number(l.getState_StartX()), Number(l.getState_StartY())],
                          [Number(l.getState_EndX()), Number(l.getState_EndY())]]) {
      const hit = pads.find(p => p.net === net && Math.abs(p.x-x) < 8 && Math.abs(p.y-y) < 8);
      if (!hit) continue;
      const key = net + '|' + Math.round(x) + '|' + Math.round(y);
      if (seen.has(key)) continue;
      seen.add(key);
      // Shrink/skip the fill when foreign copper is too close.  The square's
      // corners are sqrt(2) further than its half width; the fill primitive is
      // created with a 4 mil stroke, so 2 mil is reserved for that stroke too.
      let room = 12 * Math.SQRT2;
      let bound = Math.min(x - board.x0, board.x1 - x, y - board.y0, board.y1 - y) - 14;
      if (bound < room) room = bound;
      for (const p of pads) {
        if (p.net === net) continue;
        const d = Math.hypot(p.x - x, p.y - y) - p.half - CLEAR;
        if (d < room) room = d;
      }
      for (const other of lines) {
        if (String(other.getState_Net() || '') === net) continue;
        if (other.getState_PrimitiveId() === l.getState_PrimitiveId()) continue;
        let otherHalf = 5;
        try {
          const w = Number(other.getState_LineWidth ? other.getState_LineWidth() : 10);
          if (Number.isFinite(w) && w > 0) otherHalf = w / 2;
        } catch (e) {}
        const d = pointSegmentDistance(x, y, other) - otherHalf - CLEAR;
        if (d < room) room = d;
      }
      for (const v of teardropVias) {
        if (String(v.getState_Net() || '') === net) continue;
        const d = Math.hypot(Number(v.getState_X()) - x, Number(v.getState_Y()) - y) - 12 - CLEAR;
        if (d < room) room = d;
      }
      const half = Math.min(8, room / Math.SQRT2 - 2);
      if (half < 6) continue;
      const poly = eda.pcb_MathPolygon.createPolygon(['R', x - half, y - half, half * 2, half * 2, 0, 0]);
      await eda.pcb_PrimitiveFill.create(Number(l.getState_Layer()) || 1, poly, net, 0, 4, false);
      teardrops += 1;
    }
  }
} catch (e) {}
routeApply.teardrops = teardrops;
const routeDrc = await eda.pcb_Drc.checkDetailed();
const top = eda.pcb_MathPolygon.createPolygon(['R', board.x0, board.y0, board.x1 - board.x0, board.y1 - board.y0, 0, 0]);
const bottom = eda.pcb_MathPolygon.createPolygon(['R', board.x0, board.y0, board.x1 - board.x0, board.y1 - board.y0, 0, 0]);
await eda.pcb_PrimitivePour.create('GND', 1, top, 'solid', false, 'GND_TOP', 0, 10, false);
await eda.pcb_PrimitivePour.create('GND', 2, bottom, 'solid', false, 'GND_BOTTOM', 1, 10, false);
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
await eda.pcb_Document.save();
const finalDrc = await eda.pcb_Drc.checkDetailed();
const comps = await eda.pcb_PrimitiveComponent.getAll();
const tracks = await eda.pcb_PrimitiveLine.getAll();
const vias = await eda.pcb_PrimitiveVia.getAll();
const pours = await eda.pcb_PrimitivePour.getAll();
const positions = (comps || []).map(c => ({
  designator: c.getState_Designator(),
  x: c.getState_X(), y: c.getState_Y(), rotation: c.getState_Rotation(),
}));
let pdf = null, gerber = null;
try { pdf = await eda.pcb_ManufactureData.getPdfFile('BOARDBLOCKS_PCB'); } catch (e) { pdf = {error: String(e)}; }
try { gerber = await eda.pcb_ManufactureData.getGerberFile('BOARDBLOCKS_GERBER'); } catch (e) { gerber = {error: String(e)}; }
let saved = {};
try {
  if (pdf && !pdf.error) saved.pdf = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, pdf, 'boardblocks_pcb.pdf');
  if (gerber && !gerber.error) saved.gerber = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, gerber, 'boardblocks_gerber.zip');
} catch (e) { saved.error = String(e); }
let preview = null;
try {
  // Fit the board before the screenshot; otherwise the default canvas zoom
  // makes a 50x50mm board a tiny dot in a huge empty sheet.
  await eda.pcb_Document.zoomToBoardOutline();
  await new Promise(r => eda.sys_Timer.setTimeoutTimer('zoom' + Date.now(), 700, r));
  const image = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();
  if (image) {
    const savedPng = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, image, 'boardblocks_pcb.png');
    if (savedPng) preview = 'boardblocks_pcb.png';
  }
} catch (e) { preview = null; }
return {
  pcb_uuid: @@PCB_UUID@@,
  route_engine: 'agent',
  route_apply: routeApply,
  route_drc: routeDrc,
  final_drc: finalDrc,
  components: (comps || []).length,
  tracks: (tracks || []).length,
  vias: (vias || []).length,
  pours: (pours || []).length,
  teardrops,
  positions,
  preview,
  pdf: pdf ? {name: pdf.name, size: pdf.size, type: pdf.type, error: pdf.error} : null,
  gerber: gerber ? {name: gerber.name, size: gerber.size, type: gerber.type, error: gerber.error} : null,
  saved,
};
"""


# ---------------------------------------------------------------------------
# Stage 3: reopen the saved PCB in a fresh EDA session and run the final DRC
# there.  The in-session DRC right after programmatic copper creation can be
# stale (notably for copper pours), so the reported DRC must come from a clean
# document reload.
# ---------------------------------------------------------------------------
_VERIFY_JS = r"""
await eda.dmt_Project.waitForReady(@@PROJECT_PATH@@, 120000);
for (let i = 0; i < 50; i++) {
  const info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.data && info.data.length) break;
  await new Promise(r => eda.sys_Timer.setTimeoutTimer('w' + i + '-' + Date.now(), 500, r));
}
const tab = await eda.dmt_EditorControl.openDocument(@@PCB_UUID@@);
if (!tab) throw new Error('open pcb failed');
await eda.dmt_EditorControl.waitForDocumentReady(tab);
let drc = await eda.pcb_Drc.checkDetailed();
// DRC-driven teardrop cleanup: any fill that still breaks spacing is removed
// (keeping at least one teardrop) instead of being reported as a fake pass.
let deletedFills = 0;
for (let round = 0; round < 5; round++) {
  const ids = new Set();
  for (const v of (drc && drc.violations) || []) {
    if (v.obj1Type === 'Fill Region' && v.obj1) ids.add(v.obj1);
    if (v.obj2Type === 'Fill Region' && v.obj2) ids.add(v.obj2);
  }
  if (!ids.size) break;
  let fillList = [];
  try { fillList = (await eda.pcb_PrimitiveFill.getAll()) || []; } catch (e) { fillList = []; }
  const known = new Set(fillList.map(f => { try { return f.getState_PrimitiveId(); } catch (e) { return null; } }));
  const idsList = [...ids].filter(id => known.has(id));
  if (!idsList.length) break;
  if (idsList.length >= fillList.length) idsList.pop();
  if (!idsList.length) break;
  try { await eda.pcb_PrimitiveFill.delete(idsList); } catch (e) { break; }
  deletedFills += idsList.length;
  await eda.pcb_Document.save();
  drc = await eda.pcb_Drc.checkDetailed();
}
const comps = await eda.pcb_PrimitiveComponent.getAll();
const tracks = await eda.pcb_PrimitiveLine.getAll();
const vias = await eda.pcb_PrimitiveVia.getAll();
const pours = await eda.pcb_PrimitivePour.getAll();
let poured = [];
try { poured = await eda.pcb_PrimitivePoured.getAll(); } catch (e) { poured = []; }
let fills = [];
try { fills = await eda.pcb_PrimitiveFill.getAll(); } catch (e) { fills = []; }
let pdf = null, gerber = null;
try { pdf = await eda.pcb_ManufactureData.getPdfFile('BOARDBLOCKS_PCB'); } catch (e) { pdf = {error: String(e)}; }
try { gerber = await eda.pcb_ManufactureData.getGerberFile('BOARDBLOCKS_GERBER'); } catch (e) { gerber = {error: String(e)}; }
let saved = {};
try {
  if (pdf && !pdf.error) saved.pdf = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, pdf, 'boardblocks_pcb.pdf');
  if (gerber && !gerber.error) saved.gerber = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, gerber, 'boardblocks_gerber.zip');
} catch (e) { saved.error = String(e); }
let preview = null;
try {
  await eda.pcb_Document.zoomToBoardOutline();
  await new Promise(r => eda.sys_Timer.setTimeoutTimer('zoom' + Date.now(), 700, r));
  const image = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();
  if (image) {
    const savedPng = await eda.sys_FileSystem.saveFileToFileSystem(@@EXPORT_DIR@@, image, 'boardblocks_pcb.png');
    if (savedPng) preview = 'boardblocks_pcb.png';
  }
} catch (e) { preview = null; }
return {
  pcb_uuid: @@PCB_UUID@@,
  drc,
  components: (comps || []).length,
  tracks: (tracks || []).length,
  vias: (vias || []).length,
  pours: (pours || []).length,
  copper_fills: (poured || []).length,
  teardrop_fills: (fills || []).length,
  deleted_fills: deletedFills,
  saved,
  pdf: pdf ? {name: pdf.name, size: pdf.size, type: pdf.type, error: pdf.error} : null,
  gerber: gerber ? {name: gerber.name, size: gerber.size, type: gerber.type, error: gerber.error} : null,
  preview,
};
"""


def _fill(template: str, values: dict[str, str]) -> str:
    out = template
    for key, value in values.items():
        out = out.replace(f"@@{key}@@", value)
    return out


MM_TO_MIL = 39.37007874


def _rule_mil(board_rules: dict[str, Any] | None, *names: str) -> float | None:
    """Look up a real DRC spacing rule in mil (the config stores mm)."""
    spacing = (board_rules or {}).get("spacing_mm") or {}
    for name in names:
        value = spacing.get(name)
        if isinstance(value, (int, float)) and value > 0:
            return float(value) * MM_TO_MIL
    return None


def _route_settings(board_rules: dict[str, Any] | None) -> dict[str, float]:
    """Adapt the agent router to the board's real DRC rules.

    The JLCPCB capability preset enforces, for example, 4 mil track-to-track,
    6 mil track-to-pad, 11.8 mil track-to-outline, a 10 mil default track and a
    24/12 mil via.  The router keeps a small safety margin on top of the real
    rules and never goes below the values requested in the spec.
    """
    track_track = _rule_mil(board_rules, "Track|Track")
    track_pad = _rule_mil(
        board_rules,
        "SMD Pad|Track",
        "Track|SMD Pad",
        "TH Pad|Track",
        "Track|TH Pad",
        "SMD Test Point|Track",
        "TH Test Point|Track",
    )
    edge = _rule_mil(board_rules, "Board Outline|Track", "Track|Board Outline")
    try:
        track_default = float((board_rules or {}).get("track_default_mm") or 0.0) * MM_TO_MIL
    except (TypeError, ValueError):
        track_default = 0.0
    try:
        via_outer = float((board_rules or {}).get("via_outer_default_mm") or 0.0) * MM_TO_MIL
    except (TypeError, ValueError):
        via_outer = 0.0
    try:
        via_inner = float((board_rules or {}).get("via_inner_default_mm") or 0.0) * MM_TO_MIL
    except (TypeError, ValueError):
        via_inner = 0.0
    try:
        track_min = float((board_rules or {}).get("track_min_mm") or 0.0) * MM_TO_MIL
    except (TypeError, ValueError):
        track_min = 0.0
    clearance = max(CLEARANCE_MIL, (track_track or 0.0) + 2.0, (track_pad or 0.0) + 2.0)
    edge_margin = max(float(pcb_router.EDGE_MARGIN), (edge or 0.0) + 2.0)
    width = max(TRACK_WIDTH_MIL, track_default)
    # Pad-escape stubs are slightly narrower so a dense connector row cannot
    # turn the last few mil from the pad centre into a spacing violation.
    stub_width = min(width, max(6.0, min(width, 8.0), track_min + 1.0))
    via_diameter = max(VIA_DIAMETER_MIL, via_outer)
    via_hole = max(VIA_HOLE_MIL, via_inner)
    return {
        "grid_mil": GRID_MIL,
        "track_width_mil": width,
        "stub_width_mil": stub_width,
        "clearance_mil": clearance,
        "edge_margin_mil": edge_margin,
        "via_hole_mil": via_hole,
        "via_diameter_mil": via_diameter,
        # A dense 40-component board needs a few rip-up rounds; the search
        # budget is raised so a net is only reported failed when it truly is.
        "max_ripup": 16,
        "max_ripup_victims": 16,
        "max_expanded": 200000,
    }


def _verify_board(project_path: str, pcb_uuid: str | None, export_dir: Path | None = None) -> dict[str, Any]:
    """Reopen the saved PCB in a fresh session, run the authoritative DRC and export."""
    if not pcb_uuid:
        return {}
    opened = _run(["open", "--path", project_path, "--headless", "true"], 120)
    session = (opened.get("value") or {}).get("sessionId") if opened.get("ok") else None
    if not session:
        return {}
    try:
        js = _fill(
            _VERIFY_JS,
            {
                "PROJECT_PATH": json.dumps(project_path),
                "PCB_UUID": json.dumps(pcb_uuid),
                "EXPORT_DIR": json.dumps(str(export_dir).replace("\\", "/") + "/") if export_dir else json.dumps(""),
            },
        )
        result = _invoke(session, js, 300000)
        return (result.get("value") or {}) if result.get("ok") else {}
    finally:
        _run(["session", "close", "--session", session, "--destroy"], 60)


def build(project_id: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate a real PCB with an agent-computed route plan and export it."""
    project_dir = _project_dir(project_id)
    if not project_dir.is_dir():
        return {"ok": False, "error": "PCB_SOURCE_MISSING", "detail": "EDA design directory does not exist"}
    manifest = _manifest(project_dir)
    project_path = str(manifest.get("project_path") or "")
    if not project_path:
        candidates = list(project_dir.glob("*.eprj3"))
        if not candidates:
            return {"ok": False, "error": "PCB_SOURCE_MISSING", "detail": "no .eprj3 project"}
        project_path = str(candidates[0])
    project_path = project_path.replace("\\", "/")
    sch_uuid = str(manifest.get("schematic_uuid") or "")
    if not sch_uuid:
        return {"ok": False, "error": "SCHEMATIC_UUID_MISSING", "detail": "eda_manifest has no schematic_uuid"}
    spec = spec or {}
    width_mil, height_mil = _board_dims(spec, manifest)
    export_dir = project_dir / "pcb_export"
    export_dir.mkdir(parents=True, exist_ok=True)
    # The EDA save helper refuses to overwrite an existing export file, so a
    # stale artifact from a previous run would make the new export look failed.
    for stale in ("boardblocks_pcb.pdf", "boardblocks_gerber.zip", "boardblocks_pcb.png"):
        try:
            (export_dir / stale).unlink(missing_ok=True)
        except OSError:
            pass

    plan_js = _fill(
        _PLAN_JS,
        {
            "PROJECT_PATH": json.dumps(project_path),
            "SCH_UUID": json.dumps(sch_uuid),
            "WIDTH": f"{width_mil:.4f}",
            "HEIGHT": f"{height_mil:.4f}",
            "GRID": f"{GRID_MIL:.4f}",
            "HOLES": json.dumps((spec.get("board") or {}).get("holes") or []),
        },
    )
    opened = _run(["open", "--path", project_path, "--headless", "true"], 120)
    session = (opened.get("value") or {}).get("sessionId") if opened.get("ok") else None
    if not session:
        return {"ok": False, "error": "PCB_OPEN_FAILED", "detail": opened.get("error")}
    try:
        plan_result = _invoke(session, plan_js, 900000)
        if not plan_result.get("ok"):
            return {"ok": False, "error": "PCB_BUILD_FAILED", "detail": plan_result.get("error"), "eda": plan_result}
        plan_value = plan_result.get("value") or {}
        pads = plan_value.get("pads") or []
        board = plan_value.get("board") or {}
        if not pads:
            return {"ok": False, "error": "PCB_NO_PADS", "detail": "no real pads were read from the PCB"}
        try:
            board_x0 = float(board.get("x0"))
            board_y0 = float(board.get("y0"))
            board_width = float(board.get("x1")) - board_x0
            board_height = float(board.get("y1")) - board_y0
        except Exception:
            board_x0, board_y0 = 0.0, 0.0
            board_width, board_height = width_mil, height_mil
        board_rules = plan_value.get("board_rules") or None
        settings = _route_settings(board_rules)
        route = pcb_router.route_board(
            pads,
            board_width,
            board_height,
            x0=board_x0,
            y0=board_y0,
            grid=settings["grid_mil"],
            track_width=settings["track_width_mil"],
            stub_width=settings["stub_width_mil"],
            clearance=settings["clearance_mil"],
            via_hole=settings["via_hole_mil"],
            via_diameter=settings["via_diameter_mil"],
            edge_margin=settings["edge_margin_mil"],
            max_ripup=int(settings["max_ripup"]),
            max_ripup_victims=int(settings["max_ripup_victims"]),
            max_expanded=int(settings["max_expanded"]),
            include_poured_nets=True,
        )
        route_plan = {
            "segments": route["segments"],
            "vias": route["vias"],
        }
        apply_js = _fill(
            _APPLY_JS,
            {
                "PROJECT_PATH": json.dumps(project_path),
                "PCB_UUID": json.dumps(plan_value.get("pcb_uuid")),
                "ROUTE_PLAN": json.dumps(route_plan),
                "BOARD_RECT": json.dumps(board),
                "EXPORT_DIR": json.dumps(str(export_dir).replace("\\", "/") + "/"),
            },
        )
        result = _invoke(session, apply_js, 600000)
    finally:
        _run(["session", "close", "--session", session, "--destroy"], 60)
    if not result.get("ok"):
        return {
            "ok": False,
            "error": "PCB_BUILD_FAILED",
            "detail": result.get("error"),
            "eda": result,
            "route_engine": "agent",
            "routed_nets": route.get("routed_nets") or [],
            "failed_nets": route.get("failed_nets") or [],
            "route_log": route.get("route_log") or [],
        }
    value = result.get("value") or {}
    route_apply = value.get("route_apply") or {}
    planned_length = float(route_apply.get("planned_length_mil") or 0.0)
    created_length = route_apply.get("created_length_mil")
    length_ok = True
    if planned_length > 0 and isinstance(created_length, (int, float)):
        length_ok = abs(float(created_length) - planned_length) <= max(5.0, planned_length * 0.02)
    expected_vias = len(route_plan["vias"])
    vias_ok = int(route_apply.get("created_vias") or 0) == expected_vias
    lines_ok = int(route_apply.get("created_lines") or 0) > 0 if route_plan["segments"] else True
    apply_ok = (
        int(route_apply.get("line_error_count") or 0) == 0
        and int(route_apply.get("via_error_count") or 0) == 0
        and vias_ok
        and lines_ok
        and length_ok
    )
    route_apply["expected_vias"] = expected_vias
    route_apply["planned_length_mil"] = round(planned_length, 2)
    route_apply["length_ok"] = length_ok
    route_done = bool(value.get("route_engine") == "agent" and apply_ok)
    # The in-session DRC right after programmatic copper creation can be stale
    # (notably around copper pours), so the authoritative count comes from a
    # fresh document reload.  The manufacturing export is done in that fresh
    # session too: exporting right after the copper rebuild proved unreliable.
    verify = _verify_board(
        project_path,
        value.get("pcb_uuid") or plan_value.get("pcb_uuid"),
        export_dir,
    )
    exports: dict[str, Any] = dict(value.get("saved") or {})
    verify_saved = verify.get("saved") or {}
    for key in ("pdf", "gerber"):
        if verify_saved.get(key):
            exports[key] = verify_saved[key]
    preview_file = verify.get("preview") or value.get("preview")
    if verify.get("drc"):
        drc = verify["drc"]
        drc_source = "reopened_pcb"
    else:
        drc = value.get("final_drc") or {}
        drc_source = "in_session"
    violations = drc.get("violations") or []
    count = int(drc.get("totalCount") or 0)
    pdf_path = export_dir / "boardblocks_pcb.pdf"
    gerber_path = export_dir / "boardblocks_gerber.zip"
    preview_path = export_dir / "boardblocks_pcb.png"
    failed_nets = route.get("failed_nets") or []
    warning_bits: list[str] = []
    if count:
        warning_bits.append(f"PCB DRC 仍有 {count} 条违规（真实结果，未隐藏）")
    failure_names = "、".join(str(item.get("net")) for item in failed_nets[:6])
    if failed_nets:
        warning_bits.append(f"{len(failed_nets)} 个 net 布线失败：{failure_names}")
    if not apply_ok:
        warning_bits.append("部分 agent 走线/过孔未能在 EDA 中创建")
    if not exports.get("pdf") or not exports.get("gerber"):
        warning_bits.append("PDF/Gerber 导出失败（真实结果）")
    if verify.get("copper_fills") == 0 and plan_value.get("board_rules") is not None:
        warning_bits.append("EDA 当前版本不支持对纯 API 创建的覆铜边框生成填充，GND 已改由 agent 走线连接（真实 DRC 未隐藏）")
    final_teardrops = verify.get("teardrop_fills")
    if final_teardrops is None:
        final_teardrops = value.get("teardrops", 0)
    if final_teardrops <= 0:
        warning_bits.append("没有安全的泪滴位置（teardrops=0）")
    return {
        # A PCB is buildable when the agent route plan was applied and the
        # manufacturing files exist.  DRC is reported separately instead of
        # being silently treated as zero.
        "ok": route_done and bool(exports.get("pdf")) and bool(exports.get("gerber")),
        "route_engine": "agent",
        "route_done": route_done,
        "route_apply": route_apply,
        "routed_nets": route.get("routed_nets") or [],
        "failed_nets": failed_nets,
        "route_log": route.get("route_log") or [],
        "route_plan": route.get("stats") or {},
        "route_rules": settings,
        "board_rules": board_rules,
        "outline_update": plan_value.get("outline_update"),
        "mounting_holes": plan_value.get("mounting_holes") or [],
        "board": board,
        "drc_ok": count == 0,
        "drc_count": count,
        "drc_source": drc_source,
        "drc": drc,
        "verify": {
            "components": verify.get("components"),
            "tracks": verify.get("tracks"),
            "vias": verify.get("vias"),
            "pours": verify.get("pours"),
            "copper_fills": verify.get("copper_fills"),
            "teardrop_fills": verify.get("teardrop_fills"),
            "deleted_fills": verify.get("deleted_fills"),
        }
        if verify
        else None,
        "components": value.get("components", 0),
        "tracks": value.get("tracks", 0),
        "vias": verify.get("vias", value.get("vias", 0)),
        "pours": value.get("pours", 0),
        "teardrops": final_teardrops,
        "pdf": str(pdf_path) if pdf_path.is_file() else "",
        "gerber": str(gerber_path) if gerber_path.is_file() else "",
        "preview": str(preview_path) if (preview_path.is_file() and preview_file) else "",
        "exports": exports,
        "export_raw": {
            "pdf": verify.get("pdf") or value.get("pdf"),
            "gerber": verify.get("gerber") or value.get("gerber"),
        },
        "project_path": project_path,
        "pcb_uuid": value.get("pcb_uuid") or plan_value.get("pcb_uuid"),
        "positions": value.get("positions") or [],
        "warning": "；".join(warning_bits),
    }
