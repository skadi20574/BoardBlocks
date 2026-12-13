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
import math
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import pcb_power, pcb_router, settings_store

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
ROOT = Path(__file__).resolve().parent.parent
DESIGN_ROOT = ROOT / "data" / "eda_designs"
PROJECTS_ROOT = ROOT / "data" / "projects"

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


# ---------------------------------------------------------------------------
# Stage 0: PCB manufacturing options.
#
# Layer count, blind/buried vias, stamp holes/panelization and test points are
# user/project settings, not generator guesses.  They are read (in order) from
# ``spec["pcb_options"]``, ``spec["settings"]``, ``spec["pcb"]``, the top level
# of the spec, the project JSON (``pcb_options`` / ``pcb_layers``) and finally
# the global design settings.  When a requested capability is not allowed the
# generator falls back instead of pretending: 2 copper layers, through-hole
# vias only, no stamp holes.
# ---------------------------------------------------------------------------
_FLAG_KEYS = (
    "allow_six_layers",
    "allow_blind_buried_vias",
    "allow_stamp_holes_panelization",
    "allow_test_points",
)


def _coerce_flag(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "allow", "allowed"}:
            return True
        if text in {"0", "false", "no", "off", "deny", "denied"}:
            return False
    return default


def _project_record(project_id: str) -> dict[str, Any]:
    path = PROJECTS_ROOT / f"{project_id}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _pcb_settings(spec: dict[str, Any] | None, project_id: str = "") -> dict[str, Any]:
    """Resolve the PCB manufacturing options actually used by this build."""
    spec = spec or {}
    project = _project_record(project_id) if project_id else {}
    design_defaults = settings_store.load_design_settings()

    option_sources: list[tuple[str, dict[str, Any]]] = []
    for key, label in (("pcb_options", "spec.pcb_options"), ("settings", "spec.settings"), ("pcb", "spec.pcb")):
        value = spec.get(key)
        if isinstance(value, dict):
            option_sources.append((label, value))
    if isinstance(project.get("pcb_options"), dict):
        option_sources.append(("project.pcb_options", project["pcb_options"]))

    flags: dict[str, bool] = {}
    sources: dict[str, str] = {}
    for flag in _FLAG_KEYS:
        value = None
        source = ""
        for label, options in option_sources:
            if flag in options and options.get(flag) is not None:
                value = options[flag]
                source = label
                break
        if value is None and flag in spec and spec.get(flag) is not None:
            value = spec.get(flag)
            source = "spec (top level)"
        if value is None:
            value = design_defaults.get(flag)
            source = "全局 settings.design"
        flags[flag] = _coerce_flag(value, bool(design_defaults.get(flag)))
        sources[flag] = source

    board = spec.get("board") if isinstance(spec.get("board"), dict) else {}
    requested_raw = board.get("layers")
    if requested_raw is None:
        for _label, options in option_sources:
            if options.get("layers") is not None:
                requested_raw = options.get("layers")
                break
    if requested_raw is None:
        requested_raw = project.get("pcb_layers") or 2
    raw_text = str(requested_raw).strip()
    requested = pcb_power.normalize_layer_count(requested_raw)
    fallback_notes: list[str] = []
    if raw_text not in {"2", "4", "6", "8"}:
        fallback_notes.append(f"层数设置 {requested_raw!r} 不受支持，回退 2 层")
        requested = 2
    else:
        requested = int(raw_text)
    if requested >= 6 and not flags["allow_six_layers"]:
        fallback_notes.append(f"请求 {requested} 层但设置禁止 6 层以上，按 2 层生成")
        requested = 2
    return {
        "layers_requested": requested,
        "layers_setting_raw": requested_raw,
        "allow_six_layers": flags["allow_six_layers"],
        "allow_blind_buried_vias": flags["allow_blind_buried_vias"],
        "allow_stamp_holes_panelization": flags["allow_stamp_holes_panelization"],
        "allow_test_points": flags["allow_test_points"],
        "sources": sources,
        "fallback_notes": fallback_notes,
        "blind_buried_policy": (
            "设置为允许，但当前 EDA DRC 没有盲埋孔规则定义，生成器只用通孔（真实回退）"
            if flags["allow_blind_buried_vias"]
            else "设置不允许盲埋孔：只使用通孔（through via）"
        ),
        "stamp_holes_policy": (
            "设置为允许，但单板生成器不拼板/不生成邮票孔（如实报告，未伪造）"
            if flags["allow_stamp_holes_panelization"]
            else "设置不允许邮票孔/拼板：不生成邮票孔"
        ),
    }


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
// The bottom copper layer is always layer 2 in this EDA stackup; inner layers
// are 15.. (Inner1..).  The generator reads the active count back instead of
// assuming the requested stackup took effect.
const REQUESTED_LAYERS = @@LAYERS@@;
let layerSetResult = null;
try { layerSetResult = await eda.pcb_Layer.setTheNumberOfCopperLayers(REQUESTED_LAYERS); }
catch (e) { layerSetResult = 'ERR ' + String(e); }
await new Promise(r => eda.sys_Timer.setTimeoutTimer('layers' + Date.now(), 600, r));
let activeCopperLayers = [];
try {
  const allLayers = (await eda.pcb_Layer.getAllLayers()) || [];
  for (const l of allLayers) {
    const id = Number(l.id);
    const isCopper = (id === 1 || id === 2 || (id >= 15 && id <= 46));
    if (!isCopper) continue;
    if (String(l.type) !== 'SIGNAL') continue;
    if (Number(l.layerStatus) === 1) activeCopperLayers.push(id);
  }
  activeCopperLayers.sort((a, b) => a - b);
} catch (e) { activeCopperLayers = []; }
// A provisional board outline must exist before auto-layout: without one the
// EDA lays the design out over its default oversized canvas instead of the
// requested board.  The final outline is drawn from the real pad extent below.
const provisionalOutline = eda.pcb_MathPolygon.createPolygon(['R', 0, 0, @@WIDTH@@, @@HEIGHT@@, 0, 0]);
await eda.pcb_PrimitivePolyline.create('', 11, provisionalOutline, 10, false);
const layout = await eda.pcb_Document.autoLayout();
// Test points (setting ``allow_test_points``, default true).  Scheme B: the
// netlist component (schematic TP symbol / BOM TP row) stays, but its footprint
// pad becomes a real single-pad 1.0 mm round SMD pad on the top copper layer:
// no drill, no metallization, placed in one row with a top-silkscreen
// "TPn NET" label.  The pad is read back afterwards and the report says what
// the EDA really stored instead of assuming the conversion worked.
const ALLOW_TEST_POINTS = @@ALLOW_TEST_POINTS@@;
const TP_PAD_MIL = 39.37;  // 1.0 mm
const tpComponents = (await eda.pcb_PrimitiveComponent.getAll()).filter(c => String(c.getState_Designator() || '').toUpperCase().startsWith('TP'));
const testpoints = [];
for (const c of tpComponents) {
  let pads = [];
  try { pads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId())) || []; } catch (e) { pads = []; }
  if (!pads.length) pads = c.getState_Pads() || [];
  const net = pads.map(p => String(p.getState_Net ? p.getState_Net() : (p.net || ''))).find(Boolean) || '';
  let footprint = '';
  try { const fp = c.getState_Footprint ? c.getState_Footprint() : null; footprint = fp && fp.name ? String(fp.name) : ''; } catch (e) {}
  testpoints.push({ref: String(c.getState_Designator() || ''), net, component: c, pads, footprint});
}
testpoints.sort((a,b)=>a.ref.localeCompare(b.ref, undefined, {numeric:true}));
const testpointReport = {allowed: Boolean(ALLOW_TEST_POINTS), total: testpoints.length, converted: 0, silk_created: 0, deleted: 0, netlist_side_effect: false, deferred_until_schematic: false, items: [], errors: []};
const tpPitch = 130, tpX0 = 260, tpY = -120;
if (ALLOW_TEST_POINTS) {
  for (let i=0;i<testpoints.length;i++) {
    const tp = testpoints[i];
    const x = tpX0 + i * tpPitch;
    try {
      const c = tp.component;
      // Position/pad edits must go through modify(): setState_* on these
      // wrappers is not persisted back to the canvas in this EDA version.
      const compId = c.getState_PrimitiveId ? c.getState_PrimitiveId() : null;
      if (compId) await eda.pcb_PrimitiveComponent.modify(compId, {x: x, y: tpY, rotation: 0});
      for (const pad of tp.pads) {
        // Footprint pads are edited through the primitive's async editor:
        // toAsync() -> setState_* -> done().  PCB_PrimitivePad.modify only
        // works on free pads, not on pads owned by a footprint.
        const editor = pad.toAsync ? pad.toAsync() : pad;
        if (editor.setState_Layer) editor.setState_Layer(1);
        if (editor.setState_Pad) editor.setState_Pad(['ELLIPSE', TP_PAD_MIL, TP_PAD_MIL]);
        if (editor.setState_Hole) editor.setState_Hole(null);
        if (editor.setState_Metallization) editor.setState_Metallization(false);
        if (editor.setState_X) editor.setState_X(x);
        if (editor.setState_Y) editor.setState_Y(tpY);
        if (editor.done) await editor.done();
      }
      testpointReport.converted += 1;
      let silkOk = false;
      try {
        await eda.pcb_PrimitiveString.create(3, x, tpY + 70, tp.ref + ' ' + tp.net, 'default', 28, 5, 3, 0, false, 0, false, false);
        silkOk = true;
        testpointReport.silk_created += 1;
      } catch (e) { testpointReport.errors.push({ref: tp.ref, silk: String(e)}); }
    } catch (e) { testpointReport.errors.push({ref: tp.ref, pad: String(e)}); }
  }
  // Real readback of the converted pads (layer / 1mm size / hole / silk).
  const after = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  for (const c of after) {
    const ref = String(c.getState_Designator() || '');
    if (!ref.toUpperCase().startsWith('TP')) continue;
    let pads = [];
    try { pads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId())) || []; } catch (e) {}
    // Keep the netlist pin wrappers for the readback: getState_Pads() entries are
    // plain canvas data without getState_* accessors in this EDA version.
    const readPads = pads.map(p => {
      const read = (getter, field, fallback) => {
        try { if (typeof p[getter] === 'function') return p[getter](); } catch (e) {}
        if (field in p) return p[field];
        return fallback;
      };
      let padArr = read('getState_Pad', 'pad', null);
      let hole = read('getState_Hole', 'hole', null);
      let padType = read('getState_PadType', 'padType', null);
      let metal = read('getState_Metallization', 'metallization', null);
      let layer = read('getState_Layer', 'layer', null);
      return {layer: layer === null ? null : Number(layer), pad: padArr, hole, padType, metallization: metal};
    });
    const item = testpoints.find(t => t.ref === ref);
    let footprint = item ? item.footprint : '';
    try { const fp = c.getState_Footprint ? c.getState_Footprint() : null; footprint = fp && fp.name ? String(fp.name) : footprint; } catch (e) {}
    testpointReport.items.push({ref, net: item ? item.net : '', x: c.getState_X(), y: c.getState_Y(), footprint, pads: readPads,
      smd_1mm_top: readPads.length > 0 && readPads.every(p => p.layer === 1 && !p.hole &&
        Array.isArray(p.pad) && String(p.pad[0]) === 'ELLIPSE' && Math.abs(Number(p.pad[1]) - TP_PAD_MIL) < 0.6 && Math.abs(Number(p.pad[2]) - TP_PAD_MIL) < 0.6)});
  }
} else {
  // Setting disabled.  Deleting the TP components here would make the PCB
  // netlist differ from the schematic (the schematic generator still creates
  // the TP symbols/BOM rows), so the PCB stage must not fake the removal.
  // Record the deferral honestly; the schematic side owns dropping them first.
  testpointReport.deferred_until_schematic = true;
  testpointReport.items = testpoints.map(tp => ({ref: tp.ref, net: tp.net, deferred: true}));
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
      // Bottom copper is layer 2 for every stackup; inner layers are planes and
      // are not used as routed signal layers by the agent router.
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
  layers_requested: REQUESTED_LAYERS,
  layers_set_result: layerSetResult,
  active_copper_layers: activeCopperLayers,
  testpoints: testpointReport,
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
const powerFills = @@POWER_FILLS@@;
const gndStitch = @@GND_STITCH@@;
const pourPlan = @@POURS@@;
const lineErrors = [];
const viaErrors = [];
const fillErrors = [];
const stitchErrors = [];
const pourErrors = [];
function countOf(list) { try { return (list || []).length; } catch (e) { return 0; } }
let linesBefore = countOf(await eda.pcb_PrimitiveLine.getAll().catch(() => []));
let viasBefore = countOf(await eda.pcb_PrimitiveVia.getAll().catch(() => []));
let fillsBefore = countOf(await eda.pcb_PrimitiveFill.getAll().catch(() => []));
let poursBefore = countOf(await eda.pcb_PrimitivePour.getAll().catch(() => []));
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
    await eda.pcb_PrimitiveVia.create(
      String(v.net), Number(v.x), Number(v.y), Number(v.hole) || 12, Number(v.diameter) || 24,
      Number(v.via_type) || 0, null
    );
  } catch (e) {
    viaErrors.push({net: v.net, x: v.x, y: v.y, message: String(e)});
  }
}
// Local shaped fills for high-current pads (pad-shaped, DRC-clearance checked
// in Python before they reach the EDA).
let powerFillCreated = 0;
for (const f of powerFills) {
  try {
    const polygon = eda.pcb_MathPolygon.createPolygon(f.polygon);
    if (!polygon) throw new Error('invalid polygon');
    await eda.pcb_PrimitiveFill.create(Number(f.layer) || 1, polygon, String(f.net), 0, Number(f.line_width) || 2, false);
    powerFillCreated += 1;
  } catch (e) {
    fillErrors.push({net: f.net, layer: f.layer, ref: f.ref, message: String(e)});
  }
}
// GND stitching / island vias: via + a short same-net stitch track to the pad.
let gndViasCreated = 0;
let gndTracksCreated = 0;
for (const v of gndStitch) {
  try {
    await eda.pcb_PrimitiveVia.create(
      String(v.net), Number(v.x), Number(v.y), Number(v.hole) || 12, Number(v.diameter) || 24,
      Number(v.via_type) || 2, null
    );
    gndViasCreated += 1;
  } catch (e) {
    stitchErrors.push({net: v.net, x: v.x, y: v.y, message: String(e)});
    continue;
  }
  if (v.track) {
    try {
      await eda.pcb_PrimitiveLine.create(
        String(v.track.net), Number(v.track.layer) || 1,
        Number(v.track.x1), Number(v.track.y1), Number(v.track.x2), Number(v.track.y2),
        Number(v.track.width) || 10, false
      );
      gndTracksCreated += 1;
    } catch (e) {
      stitchErrors.push({net: v.net, track: String(e)});
    }
  }
}
// Teardrops before copper pours: small solid copper fills at track/pad
// junctions, same net and same layer as the track.  A fill is only created when
// the real surrounding copper (including the new power fills) leaves room.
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
  const pointRectDistance = (px, py, f) => {
    const dx = Math.max(Math.abs(px - Number(f.x)) - Number(f.width) / 2, 0);
    const dy = Math.max(Math.abs(py - Number(f.y)) - Number(f.height) / 2, 0);
    return Math.hypot(dx, dy);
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
      for (const pf of powerFills) {
        if (String(pf.net) === net) continue;
        const d = pointRectDistance(x, y, pf) - CLEAR;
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
// GND copper pours: outer top/bottom plus one GND plane per inner layer for a
// real multi-layer stackup.  ``preserveSilos=true`` keeps isolated islands so
// the generator can stitch them with GND vias instead of silently dropping
// copper (the previous preserveSilos=false setup produced no fills at all).
const pourBorders = [];
for (let i = 0; i < pourPlan.length; i++) {
  const spec = pourPlan[i];
  try {
    const poly = eda.pcb_MathPolygon.createPolygon(['R', board.x0, board.y0, board.x1 - board.x0, board.y1 - board.y0, 0, 0]);
    await eda.pcb_PrimitivePour.create(
      String(spec.net || 'GND'), Number(spec.layer) || 1, poly, 'solid', true,
      String(spec.name || ('GND_' + spec.layer)), i, 10, false
    );
    pourBorders.push({net: String(spec.net || 'GND'), layer: Number(spec.layer), name: String(spec.name || ''), inner: Boolean(spec.inner)});
  } catch (e) {
    pourErrors.push({layer: spec.layer, name: spec.name, message: String(e)});
  }
}
let pouredGroups = [];
try { pouredGroups = (await eda.pcb_PrimitivePour.rebuildAllCopperRegions()) || []; } catch (e) { pourErrors.push({rebuild: String(e)}); }
await eda.pcb_Document.save();
function fillBBox(f) {
  let src = null;
  try { src = f.path.getSource(); } catch (e) { src = null; }
  if (!Array.isArray(src)) return null;
  const nums = src.filter(v => typeof v === 'number');
  const xs = [], ys = [];
  for (let i = 0; i + 1 < nums.length; i += 2) { xs.push(nums[i]); ys.push(nums[i + 1]); }
  if (!xs.length) return null;
  return {minX: Math.min(...xs), maxX: Math.max(...xs), minY: Math.min(...ys), maxY: Math.max(...ys)};
}
const pouredDetail = [];
let fillReadbackOk = 0;
for (const p of pouredGroups.slice(0, 24)) {
  const fills = (p.getState_PourFills && p.getState_PourFills()) || [];
  const entry = {pourId: p.getState_PourPrimitiveId ? p.getState_PourPrimitiveId() : null,
                 layer: p.getState_Layer ? p.getState_Layer() : null, fills: fills.length, boxes: []};
  if (fills.length) fillReadbackOk += 1;
  for (const f of fills.slice(0, 3)) { const box = fillBBox(f); if (box) entry.boxes.push(box); }
  pouredDetail.push(entry);
}
let allPoured = [];
try { allPoured = (await eda.pcb_PrimitivePoured.getAll()) || []; } catch (e) { allPoured = []; }
const poursAfter = (await eda.pcb_PrimitivePour.getAll()) || [];
const linesAfter = countOf(await eda.pcb_PrimitiveLine.getAll().catch(() => []));
const viasAfter = countOf(await eda.pcb_PrimitiveVia.getAll().catch(() => []));
const fillsAfter = countOf(await eda.pcb_PrimitiveFill.getAll().catch(() => []));
const routeApply = {
  planned_segments: plan.segments.length,
  planned_vias: plan.vias.length,
  planned_power_fills: powerFills.length,
  planned_gnd_stitch: gndStitch.length,
  planned_pours: pourPlan.length,
  created_power_fills: powerFillCreated,
  created_gnd_vias: gndViasCreated,
  created_gnd_tracks: gndTracksCreated,
  fill_errors: fillErrors.slice(0, 20),
  fill_error_count: fillErrors.length,
  stitch_errors: stitchErrors.slice(0, 20),
  stitch_error_count: stitchErrors.length,
  pour_errors: pourErrors.slice(0, 20),
  pour_error_count: pourErrors.length,
  lines_before: linesBefore,
  lines_after: linesAfter,
  created_lines: linesAfter - linesBefore,
  vias_before: viasBefore,
  vias_after: viasAfter,
  created_vias: viasAfter - viasBefore,
  fills_before: fillsBefore,
  fills_after: fillsAfter,
  created_fills: fillsAfter - fillsBefore,
  line_error_count: lineErrors.length,
  via_error_count: viaErrors.length,
  line_errors: lineErrors.slice(0, 20),
  via_errors: viaErrors.slice(0, 20),
  teardrops,
  pour_borders_created: pourBorders.length,
  pour_borders: pourBorders,
  poured_groups: pouredGroups.length,
  poured_on_canvas: allPoured.length,
  pours_on_canvas: poursAfter.length,
  poured_detail: pouredDetail,
  pour_fill_readback_groups: fillReadbackOk,
  planned_length_mil: plan.segments.reduce((sum, s) => sum + Math.hypot(Number(s.x2) - Number(s.x1), Number(s.y2) - Number(s.y1)), 0),
};
try {
  const allLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  routeApply.created_length_mil = allLines.reduce(
    (sum, l) => sum + Math.hypot(Number(l.getState_EndX()) - Number(l.getState_StartX()),
                                 Number(l.getState_EndY()) - Number(l.getState_StartY())), 0);
} catch (e) { routeApply.created_length_mil = null; }
const compsAfter = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const positions = compsAfter.map(c => ({
  designator: c.getState_Designator(), x: c.getState_X(), y: c.getState_Y(), rotation: c.getState_Rotation(),
}));
const drc1 = await eda.pcb_Drc.checkDetailed();
const drcViolations = ((drc1 && drc1.violations) || []).map(v => ({
  ruleName: v.ruleName, errorType: v.errorType, obj1Type: v.obj1Type, obj2Type: v.obj2Type,
  obj1: v.obj1, obj2: v.obj2, layerIds: v.layerIds, position: v.position,
}));
return {
  pcb_uuid: @@PCB_UUID@@,
  route_engine: 'agent',
  route_apply: routeApply,
  drc_stage1: {total: drc1 && drc1.totalCount, state: drc1 && drc1.state, violations: drcViolations.slice(0, 400)},
  positions,
  components: compsAfter.length,
  pours: poursAfter.length,
  passthrough: {board: board, pours: pourPlan},
};
"""


# ---------------------------------------------------------------------------
# Stage 3: reopen the saved PCB in a fresh EDA session and run the final DRC
# there.  The in-session DRC right after programmatic copper creation can be
# stale (notably for copper pours), so the reported DRC must come from a clean
# document reload.
# ---------------------------------------------------------------------------
_STITCH_JS = r"""
await eda.dmt_Project.waitForReady(@@PROJECT_PATH@@, 120000);
const tab = await eda.dmt_EditorControl.openDocument(@@PCB_UUID@@);
if (!tab) throw new Error('open pcb failed');
await eda.dmt_EditorControl.waitForDocumentReady(tab);
const stitch = @@STITCH_VIAS@@;
const errors = [];
let vias = 0, tracks = 0;
for (const v of stitch) {
  try {
    await eda.pcb_PrimitiveVia.create(
      String(v.net), Number(v.x), Number(v.y), Number(v.hole) || 12, Number(v.diameter) || 24,
      Number(v.via_type) || 2, null
    );
    vias += 1;
  } catch (e) { errors.push({net: v.net, x: v.x, y: v.y, message: String(e)}); continue; }
  if (v.track) {
    try {
      await eda.pcb_PrimitiveLine.create(
        String(v.track.net), Number(v.track.layer) || 1,
        Number(v.track.x1), Number(v.track.y1), Number(v.track.x2), Number(v.track.y2),
        Number(v.track.width) || 10, false
      );
      tracks += 1;
    } catch (e) { errors.push({net: v.net, track: String(e)}); }
  }
}
let pouredGroups = [];
try { pouredGroups = (await eda.pcb_PrimitivePour.rebuildAllCopperRegions()) || []; } catch (e) { errors.push({rebuild: String(e)}); }
await eda.pcb_Document.save();
const drc = await eda.pcb_Drc.checkDetailed();
const violations = ((drc && drc.violations) || []).map(v => ({
  ruleName: v.ruleName, errorType: v.errorType, obj1Type: v.obj1Type, obj2Type: v.obj2Type,
  obj1: v.obj1, obj2: v.obj2, layerIds: v.layerIds, position: v.position,
}));
return {
  created_vias: vias,
  created_tracks: tracks,
  errors: errors.slice(0, 20),
  error_count: errors.length,
  poured_groups: pouredGroups.length,
  drc: {total: drc && drc.totalCount, state: drc && drc.state, violations: violations.slice(0, 400)},
};
"""


# ---------------------------------------------------------------------------
# Stage 3: reopen the saved PCB in a fresh EDA session, rebuild the copper
# regions (fills are not guaranteed to be present before a rebuild), then run
# the authoritative DRC and export.  The in-session DRC right after programmatic
# copper creation can be stale, so the reported DRC must come from this clean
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
// Copper pours must be rebuilt before DRC in a reopened document: the poured
// fill objects are regenerated by this call, and without it the DRC would see
// a board with bare pour borders.
let pouredGroups = 0;
let pourRebuildError = '';
try { pouredGroups = ((await eda.pcb_PrimitivePour.rebuildAllCopperRegions()) || []).length; }
catch (e) { pourRebuildError = String(e); }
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
function fillBBox(f) {
  let src = null;
  try { src = f.path.getSource(); } catch (e) { src = null; }
  if (!Array.isArray(src)) return null;
  const nums = src.filter(v => typeof v === 'number');
  const xs = [], ys = [];
  for (let i = 0; i + 1 < nums.length; i += 2) { xs.push(nums[i]); ys.push(nums[i + 1]); }
  if (!xs.length) return null;
  return {minX: Math.min(...xs), maxX: Math.max(...xs), minY: Math.min(...ys), maxY: Math.max(...ys)};
}
const pourBorders = (pours || []).map(p => {
  let layer = null, name = '', net = '', silos = null, method = '';
  try { layer = p.getState_Layer ? p.getState_Layer() : null; } catch (e) {}
  try { name = String(p.getState_PourName ? p.getState_PourName() : ''); } catch (e) {}
  try { net = String(p.getState_Net ? p.getState_Net() : ''); } catch (e) {}
  try { silos = p.getState_PreserveSilos ? p.getState_PreserveSilos() : null; } catch (e) {}
  try { method = String(p.getState_PourFillMethod ? p.getState_PourFillMethod() : ''); } catch (e) {}
  return {layer, name, net, preserve_silos: silos, method};
});
const pouredGroupsDetail = (poured || []).map(p => {
  const pf = (p.getState_PourFills && p.getState_PourFills()) || [];
  return {layer: p.getState_Layer ? p.getState_Layer() : null, fills: pf.length,
          boxes: pf.slice(0, 3).map(fillBBox).filter(Boolean),
          pourId: p.getState_PourPrimitiveId ? p.getState_PourPrimitiveId() : null};
});
// Read back which copper layers the saved document really has.
let activeCopperLayers = [];
try {
  const allLayers = (await eda.pcb_Layer.getAllLayers()) || [];
  for (const l of allLayers) {
    const id = Number(l.id);
    const isCopper = (id === 1 || id === 2 || (id >= 15 && id <= 46));
    if (!isCopper || String(l.type) !== 'SIGNAL') continue;
    if (Number(l.layerStatus) === 1) activeCopperLayers.push(id);
  }
  activeCopperLayers.sort((a, b) => a - b);
} catch (e) { activeCopperLayers = []; }
// Read back the test points: 1 mm top SMD pad, no drill, one-pad footprint, silk.
const testpoints = [];
try {
  const all = (comps || []);
  for (const c of all) {
    const ref = String(c.getState_Designator() || '');
    if (!ref.toUpperCase().startsWith('TP')) continue;
    let pads = [];
    try { pads = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId())) || []; } catch (e) {}
    // Keep the netlist pin wrappers for the readback: getState_Pads() entries are
    // plain canvas data without getState_* accessors in this EDA version.
    let footprint = '';
    try { const fp = c.getState_Footprint ? c.getState_Footprint() : null; footprint = fp && fp.name ? String(fp.name) : ''; } catch (e) {}
    const readPads = pads.map(p => {
      let padArr = null, hole = null, layer = null;
      try { padArr = p.getState_Pad ? p.getState_Pad() : null; } catch (e) {}
      try { hole = p.getState_Hole ? p.getState_Hole() : null; } catch (e) {}
      try { layer = p.getState_Layer ? Number(p.getState_Layer()) : null; } catch (e) {}
      return {layer, pad: padArr, hole};
    });
    let silk = false;
    try {
      const strs = (await eda.pcb_PrimitiveString.getAll()) || [];
      silk = strs.some(s => String(s.getState_Text ? s.getState_Text() : '').startsWith(ref + ' '));
    } catch (e) {}
    testpoints.push({ref, x: c.getState_X(), y: c.getState_Y(), footprint, pads: readPads, silk,
      smd_1mm_top: readPads.length > 0 && readPads.every(p => p.layer === 1 && !p.hole &&
        Array.isArray(p.pad) && String(p.pad[0]) === 'ELLIPSE' &&
        Math.abs(Number(p.pad[1]) - 39.37) < 0.6 && Math.abs(Number(p.pad[2]) - 39.37) < 0.6)});
  }
} catch (e) {}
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
  pour_rebuild: {groups: pouredGroups, error: pourRebuildError},
  pour_borders: pourBorders,
  poured_groups: pouredGroupsDetail,
  active_copper_layers: activeCopperLayers,
  components: (comps || []).length,
  tracks: (tracks || []).length,
  vias: (vias || []).length,
  pours: (pours || []).length,
  copper_fills: (poured || []).length,
  teardrop_fills: (fills || []).length,
  deleted_fills: deletedFills,
  testpoints,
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


def _stitch_board(project_path: str, pcb_uuid: str | None, stitch_vias: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply the DRC-driven GND stitch vias in a fresh session and re-run DRC."""
    if not pcb_uuid or not stitch_vias:
        return {}
    opened = _run(["open", "--path", project_path, "--headless", "true"], 120)
    session = (opened.get("value") or {}).get("sessionId") if opened.get("ok") else None
    if not session:
        return {}
    try:
        js = _fill(
            _STITCH_JS,
            {
                "PROJECT_PATH": json.dumps(project_path),
                "PCB_UUID": json.dumps(pcb_uuid),
                "STITCH_VIAS": json.dumps(stitch_vias),
            },
        )
        result = _invoke(session, js, 300000)
        return (result.get("value") or {}) if result.get("ok") else {}
    finally:
        _run(["session", "close", "--session", session, "--destroy"], 60)


def _pour_fill_coverage(poured_detail: list[dict[str, Any]] | None, board: dict[str, Any] | None) -> dict[str, Any]:
    """How much of the board the read-back pour fill polygons actually cover.

    The EDA API exposes only partial sub-polygons of a poured region, so this is
    a *lower bound* coverage check used to detect "the pour did not really fill"
    honestly instead of reporting the border as if it were copper.
    """
    board = board or {}
    try:
        board_area = abs(float(board.get("x1")) - float(board.get("x0"))) * abs(
            float(board.get("y1")) - float(board.get("y0"))
        )
    except (TypeError, ValueError):
        return {"available": False, "reason": "board rect unknown"}
    if board_area <= 0:
        return {"available": False, "reason": "board rect unknown"}
    covered = 0.0
    layers = set()
    for group in poured_detail or []:
        layers.add(group.get("layer"))
        for box in group.get("boxes") or []:
            try:
                covered += abs(float(box["maxX"]) - float(box["minX"])) * abs(
                    float(box["maxY"]) - float(box["minY"])
                )
            except (KeyError, TypeError, ValueError):
                continue
    ratio = max(0.0, min(1.0, covered / board_area))
    return {
        "available": True,
        "board_area_mil2": round(board_area, 1),
        "readback_fill_area_mil2": round(covered, 1),
        "coverage_ratio": round(ratio, 4),
        "layers_with_readback": sorted(layer for layer in layers if layer is not None),
        "note": "只统计 API 能回读到的铺铜填充多边形（近似下界），用于判断铺铜是否真的填充",
        "verdict": "filled" if ratio >= 0.2 else "incomplete_or_unreadable",
    }


def _count_violation_type(violations: list[dict[str, Any]] | None, name: str) -> int:
    return sum(1 for item in (violations or []) if str(item.get("errorType") or "") == name)


def build(project_id: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate a real PCB with an agent route plan, GND pour and power copper.

    Pipeline: create/link PCB -> read real pads -> agent A* route with **GND
    skipped** (GND is solved by copper pours) -> local high-current fills + via
    arrays -> GND pours (outer layers + inner GND planes for a real multi-layer
    stackup) -> GND stitching/island vias -> reopen + rebuild pours -> DRC ->
    export.  Nothing is claimed that the EDA did not actually create.
    """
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
    options = _pcb_settings(spec, project_id)
    layers_requested = int(options["layers_requested"])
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
            "LAYERS": str(layers_requested),
            "ALLOW_TEST_POINTS": "true" if options["allow_test_points"] else "false",
        },
    )
    opened = _run(["open", "--path", project_path, "--headless", "true"], 120)
    session = (opened.get("value") or {}).get("sessionId") if opened.get("ok") else None
    if not session:
        return {"ok": False, "error": "PCB_OPEN_FAILED", "detail": opened.get("error")}

    route: dict[str, Any] = {}
    route_plan: dict[str, Any] = {"segments": [], "vias": []}
    power_plan: dict[str, Any] = {}
    gnd_stitch_plan: dict[str, Any] = {}
    power_fills_plan: dict[str, Any] = {}
    via_arrays_plan: dict[str, Any] = {}
    pour_plan: list[dict[str, Any]] = []
    settings: dict[str, Any] = {}
    stack: dict[str, Any] = {}
    plan_value: dict[str, Any] = {}
    field = None
    apply_ok = False
    apply_problems: list[str] = []
    stitch_plan: dict[str, Any] = {}
    stitch_result: dict[str, Any] = {}
    result: dict[str, Any] = {}
    value: dict[str, Any] = {}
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
        board_rect = {
            "x0": board_x0,
            "y0": board_y0,
            "x1": board_x0 + board_width,
            "y1": board_y0 + board_height,
        }
        # The EDA is the source of truth for the stackup: read back which copper
        # layers are really active.  A requested 4/6-layer board that the EDA
        # still reports as 2-layer falls back to 2 layers instead of pretending.
        active_layers = plan_value.get("active_copper_layers") or [1, 2]
        stack = pcb_power.plan_stackup(layers_requested, active_layers)
        board_rules = plan_value.get("board_rules") or None
        settings = _route_settings(board_rules)
        power_plan = pcb_power.identify_power_nets(pads, spec)
        def _route(widths: dict[str, float]) -> dict[str, Any]:
            return pcb_router.route_board(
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
                include_poured_nets=False,  # GND is solved by copper pours
                net_widths=widths,
                copper_layers=(1, 2),
            )

        # Wide high-current tracks inflate the router keepouts; on a dense board
        # that can cost routability.  Route with the wide nets first and fall
        # back to the plain width if it actually loses nets -- and report which
        # one was used instead of silently pretending the wide tracks fitted.
        wide_widths = power_plan.get("widths") or {}
        route = _route(wide_widths)
        wide_track_fallback = False
        if wide_widths and len(route.get("failed_nets") or []) > 0:
            plain_route = _route({})
            if len(plain_route.get("failed_nets") or []) < len(route.get("failed_nets") or []):
                route = plain_route
                wide_track_fallback = True
                power_plan["wide_track_fallback"] = True
                power_plan["wide_track_note"] = "宽线导致布通率下降，已回退到普通线宽（真实结果）"
            else:
                power_plan["wide_track_note"] = "宽线未造成额外布线失败"
        else:
            power_plan["wide_track_fallback"] = False
            power_plan["wide_track_note"] = "宽线未造成额外布线失败"
        router_pads = pcb_router.normalize_pads(pads, layers=(1, 2))
        field = pcb_power.CopperField(
            router_pads,
            route["segments"],
            route["vias"],
            board_rect,
            clearance=settings["clearance_mil"],
            via_hole=settings["via_hole_mil"],
            via_diameter=settings["via_diameter_mil"],
            edge_margin=settings["edge_margin_mil"],
        )
        power_fills_plan = pcb_power.plan_power_fills(
            router_pads,
            power_plan.get("net_names") or [],
            field,
            fill_line_width=2.0,
            max_fills=60,
        )
        via_arrays_plan = pcb_power.plan_power_via_arrays(
            route["vias"],
            power_plan.get("net_names") or [],
            {entry["net"]: entry["current_a"] for entry in (power_plan.get("nets") or [])},
            field,
            via_hole=settings["via_hole_mil"],
            via_diameter=settings["via_diameter_mil"],
            layer_count=stack["effective_layers"],
        )
        arrayed_anchors = {
            (str(entry["net"]), round(float(entry["anchor"][0]), 2), round(float(entry["anchor"][1]), 2))
            for entry in (via_arrays_plan.get("arrays") or [])
        }
        plan_vias: list[dict[str, Any]] = [
            dict(via)
            for via in (route["vias"] or [])
            if (str(via["net"]), round(float(via["x"]), 2), round(float(via["y"]), 2)) not in arrayed_anchors
        ]
        for entry in via_arrays_plan.get("arrays") or []:
            for via in entry["vias"]:
                plan_vias.append(dict(via))
        for via in plan_vias:
            via.setdefault("via_type", 0)
        gnd_stitch_plan = pcb_power.plan_gnd_stitch_vias(
            router_pads,
            field,
            via_hole=settings["via_hole_mil"],
            via_diameter=settings["via_diameter_mil"],
            track_width=settings["track_width_mil"],
            max_total=80,
        )
        pour_plan = [
            {"net": "GND", "layer": 1, "name": "GND_TOP"},
            {"net": "GND", "layer": 2, "name": "GND_BOTTOM"},
        ]
        for index, layer in enumerate(stack.get("gnd_plane_layers") or []):
            pour_plan.append(
                {"net": "GND", "layer": int(layer), "name": f"GND_PLANE_{int(layer)}", "inner": True}
            )
        route_plan = {"segments": route["segments"], "vias": plan_vias}
        apply_js = _fill(
            _APPLY_JS,
            {
                "PROJECT_PATH": json.dumps(project_path),
                "PCB_UUID": json.dumps(plan_value.get("pcb_uuid")),
                "ROUTE_PLAN": json.dumps(route_plan),
                "POWER_FILLS": json.dumps(power_fills_plan.get("fills") or []),
                "GND_STITCH": json.dumps(gnd_stitch_plan.get("vias") or []),
                "POURS": json.dumps(pour_plan),
                "BOARD_RECT": json.dumps(board),
                "EXPORT_DIR": json.dumps(str(export_dir).replace("\\", "/") + "/"),
            },
        )
        result = _invoke(session, apply_js, 900000)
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
                "gnd_plan": {"gnd_skipped": route.get("gnd_skipped"), "policy": route.get("poured_net_policy")},
            }
        value = result.get("value") or {}
        route_apply = value.get("route_apply") or {}
        planned_length = float(route_apply.get("planned_length_mil") or 0.0)
        stitch_length = sum(
            math.hypot(float(item["track"]["x2"]) - float(item["track"]["x1"]),
                       float(item["track"]["y2"]) - float(item["track"]["y1"]))
            for item in (gnd_stitch_plan.get("vias") or [])
            if item.get("track")
        )
        created_length = route_apply.get("created_length_mil")
        length_ok = True
        if isinstance(created_length, (int, float)):
            expected_length = planned_length + stitch_length
            length_ok = abs(float(created_length) - expected_length) <= max(10.0, expected_length * 0.03)
        expected_vias = len(plan_vias) + len(gnd_stitch_plan.get("vias") or [])
        expected_lines = len(route_plan["segments"]) + sum(
            1 for item in (gnd_stitch_plan.get("vias") or []) if item.get("track")
        )
        vias_ok = int(route_apply.get("created_vias") or 0) == expected_vias
        lines_ok = int(route_apply.get("created_lines") or 0) == expected_lines if expected_lines else True
        apply_ok = (
            int(route_apply.get("line_error_count") or 0) == 0
            and int(route_apply.get("via_error_count") or 0) == 0
            and vias_ok
            and lines_ok
            and length_ok
            and int(route_apply.get("pour_error_count") or 0) == 0
        )
        if not vias_ok:
            apply_problems.append(f"过孔数量不符（计划 {expected_vias}，实际 {route_apply.get('created_vias')}）")
        if not lines_ok:
            apply_problems.append(f"走线数量不符（计划 {expected_lines}，实际 {route_apply.get('created_lines')}）")
        if not length_ok:
            apply_problems.append("走线总长与计划不符")
        route_apply["expected_vias"] = expected_vias
        route_apply["expected_lines"] = expected_lines
        route_apply["planned_length_mil"] = round(planned_length + stitch_length, 2)
        route_apply["length_ok"] = length_ok
        route_done = bool(value.get("route_engine") == "agent" and apply_ok)
        # DRC-driven GND stitching: whatever the DRC still reports as an
        # unconnected GND pad / floating pour island gets a stitching via (and a
        # short same-net track for a pad) when a safe location exists.
        drc_stage1 = value.get("drc_stage1") or {}
        violations1 = drc_stage1.get("violations") or []
        stitch_plan = pcb_power.plan_stitch_for_unconnected(
            [item for item in violations1 if str(item.get("errorType") or "") == "No Connection"],
            router_pads,
            field,
            via_hole=settings["via_hole_mil"],
            via_diameter=settings["via_diameter_mil"],
            track_width=settings["track_width_mil"],
            max_total=40,
        )
        if stitch_plan.get("vias"):
            stitch_result = _stitch_board(project_path, value.get("pcb_uuid") or plan_value.get("pcb_uuid"),
                                          stitch_plan["vias"])
    finally:
        _run(["session", "close", "--session", session, "--destroy"], 60)

    route_done = bool(route and value.get("route_engine") == "agent" and apply_ok)
    # The in-session DRC right after programmatic copper creation can be stale,
    # so the authoritative count comes from a clean document reload where the
    # copper regions are rebuilt first.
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
        drc = value.get("drc_stage1") or {}
        drc_source = "in_session"
    violations = drc.get("violations") or []
    count = int(drc.get("totalCount", drc.get("total", 0)) or 0)
    no_connection = _count_violation_type(violations, "No Connection")
    drc_stage1_total = int((value.get("drc_stage1") or {}).get("total") or 0)
    drc_stage1_unconnected = _count_violation_type((value.get("drc_stage1") or {}).get("violations"), "No Connection")
    drc_stitch = stitch_result.get("drc") or {}
    drc_stitch_total = int(drc_stitch.get("totalCount", drc_stitch.get("total", 0)) or 0) if drc_stitch else None
    drc_stitch_unconnected = _count_violation_type(drc_stitch.get("violations"), "No Connection") if drc_stitch else None
    pdf_path = export_dir / "boardblocks_pcb.pdf"
    gerber_path = export_dir / "boardblocks_gerber.zip"
    preview_path = export_dir / "boardblocks_pcb.png"
    failed_nets = route.get("failed_nets") or []
    route_apply = value.get("route_apply") or route_apply
    final_pours = verify.get("pour_borders") or []
    pours_detail = verify.get("poured_groups") or []
    pour_fill_groups = int(verify.get("copper_fills") or 0)
    active_layers_final = verify.get("active_copper_layers") or stack.get("active_layers") or [1, 2]
    final_stack = pcb_power.plan_stackup(layers_requested, active_layers_final)
    # --- report assembly -------------------------------------------------
    warning_bits: list[str] = []
    if count:
        warning_bits.append(f"PCB DRC 仍有 {count} 条违规（真实结果，未隐藏）")
    if no_connection:
        warning_bits.append(
            f"DRC 仍报告 {no_connection} 个未连接对象（GND 孤岛/焊盘未能全部由铺铜+缝合过孔连通，真实结果）"
        )
    failure_names = "、".join(str(item.get("net")) for item in failed_nets[:6])
    if failed_nets:
        warning_bits.append(f"{len(failed_nets)} 个 net 布线失败：{failure_names}")
    if not apply_ok:
        warning_bits.append("部分 agent 走线/过孔/铺铜未能在 EDA 中按计划创建：" + "；".join(apply_problems[:4]))
    if not exports.get("pdf") or not exports.get("gerber"):
        warning_bits.append("PDF/Gerber 导出失败（真实结果）")
    gnd_coverage = _pour_fill_coverage(pours_detail, board)
    if not final_pours or pour_fill_groups == 0:
        warning_bits.append("GND 铺铜边框/填充未能生成（真实结果，未伪造）")
    elif gnd_coverage.get("verdict") != "filled":
        warning_bits.append(
            "GND 铺铜填充回读覆盖不足（真实结果：rebuildAllCopperRegions 只回读到部分填充区域），"
            "GND 连通性以 DRC No Connection 为准"
        )
    if final_stack.get("fell_back"):
        warning_bits.append(
            f"请求 {layers_requested} 层但 EDA 实际仅 {final_stack['effective_layers']} 层可用，已回退（真实结果）"
        )
    if options.get("fallback_notes"):
        warning_bits.extend(options["fallback_notes"])
    if options.get("allow_blind_buried_vias"):
        warning_bits.append("盲埋孔：设置为允许，但当前 EDA 无盲埋孔规则定义，实际只用通孔（真实回退）")
    if options.get("allow_stamp_holes_panelization"):
        warning_bits.append("邮票孔/拼板：设置为允许，但单板生成器未拼板/未生成邮票孔（如实报告）")
    fill_errors = int(route_apply.get("fill_error_count") or 0)
    if fill_errors:
        warning_bits.append(f"{fill_errors} 个局部大电流铺铜未能创建（真实结果）")
    island_planned = len(stitch_plan.get("vias") or [])
    island_created = int(stitch_result.get("created_vias") or 0)
    if island_planned and island_created == 0:
        warning_bits.append(
            f"{island_planned} 个 GND 孤岛/焊盘缝合过孔已规划但未能在 EDA 中创建（真实结果，未伪造）"
        )
    array_skipped = via_arrays_plan.get("skipped") or []
    if array_skipped:
        warning_bits.append(f"{len(array_skipped)} 个大电流换层位置放不下密集过孔阵列（未用单孔冒充）")
    tp_final = verify.get("testpoints") or []
    tp_plan = plan_value.get("testpoints") or {}
    if options["allow_test_points"]:
        bad_tp = [tp for tp in tp_final if not tp.get("smd_1mm_top")]
        if bad_tp:
            warning_bits.append(f"{len(bad_tp)} 个测试点回读不是顶层 1mm 无孔 SMD 焊盘（真实结果）")
        no_silk = [tp for tp in tp_final if not tp.get("silk")]
        if no_silk:
            warning_bits.append(f"{len(no_silk)} 个测试点缺少丝印（真实结果）")
    else:
        if tp_plan.get("deferred_until_schematic"):
            warning_bits.append(
                "测试点设置关闭，但原理图/BOM 侧尚未同步门控：为避免 PCB 与原理图网表不一致，"
                "本次未删除 TP 元件/焊盘（deferred_until_schematic，如实记录）"
            )
    final_teardrops = verify.get("teardrop_fills")
    if final_teardrops is None:
        final_teardrops = value.get("teardrops", 0)
    if final_teardrops <= 0:
        warning_bits.append("没有安全的泪滴位置（teardrops=0）")
    gnd_plan = {
        "gnd_skipped": bool(route.get("gnd_skipped")),
        "policy": route.get("poured_net_policy") or "",
        "poured_nets": route.get("poured_nets") or [],
        "pour_plan": pour_plan,
        "pour_borders": final_pours,
        "poured_fill_groups": pour_fill_groups,
        "poured_fill_geometry_readback": bool(pours_detail),
        "poured_fill_detail": pours_detail,
        "gnd_stitch_planned": len(gnd_stitch_plan.get("vias") or []),
        "gnd_stitch_created": int(route_apply.get("created_gnd_vias") or 0),
        "gnd_stitch_tracks_created": int(route_apply.get("created_gnd_tracks") or 0),
        "island_stitch_planned": len(stitch_plan.get("vias") or []),
        "island_stitch_created": int(stitch_result.get("created_vias") or 0),
        "island_stitch_unmatched": (stitch_plan.get("unmatched") or [])[:10],
        "unconnected_after_apply": drc_stage1_unconnected,
        "unconnected_after_island_stitch": drc_stitch_unconnected,
        "unconnected_after_reload": no_connection,
        "pour_fill_coverage": _pour_fill_coverage(pours_detail, board),
        "fill_readback_note": (
            "铺铜填充由 rebuildAllCopperRegions 真实重建（填充存在），但 IPCB_PrimitivePoured 只回读部分子多边形，"
            "孤岛几何改用 DRC No Connection 报告驱动，不伪造几何"
        ),
    }
    power_report = {
        "nets": power_plan.get("nets") or [],
        "source": power_plan.get("source") or "",
        "estimate_note": power_plan.get("estimate_note") or "",
        "wide_tracks_mil": power_plan.get("widths") or {},
        "local_fills_planned": len(power_fills_plan.get("fills") or []),
        "local_fills_created": int(route_apply.get("created_power_fills") or 0),
        "local_fills_skipped": power_fills_plan.get("skipped") or [],
        "local_fills": power_fills_plan.get("fills") or [],
        "via_arrays": [
            {
                "net": entry.get("net"),
                "current_a": entry.get("current_a"),
                "estimated_vias": entry.get("estimated_count"),
                "created_vias": len(entry.get("vias") or []),
                "anchor": entry.get("anchor"),
                "estimate": entry.get("estimate"),
            }
            for entry in (via_arrays_plan.get("arrays") or [])
        ],
        "via_arrays_skipped": via_arrays_plan.get("skipped") or [],
        "fill_note": power_fills_plan.get("note") or "",
        "via_note": via_arrays_plan.get("note") or "",
        "wide_track_fallback": bool(power_plan.get("wide_track_fallback")),
        "wide_track_note": power_plan.get("wide_track_note") or "",
    }
    settings_report = {
        **{key: options[key] for key in (
            "layers_requested", "layers_setting_raw", "allow_six_layers", "allow_blind_buried_vias",
            "allow_stamp_holes_panelization", "allow_test_points",
        )},
        "sources": options.get("sources") or {},
        "fallback_notes": options.get("fallback_notes") or [],
        "blind_buried_policy": options.get("blind_buried_policy") or "",
        "stamp_holes_policy": options.get("stamp_holes_policy") or "",
        "layer_set_result": plan_value.get("layers_set_result"),
        "active_copper_layers_request_stage": plan_value.get("active_copper_layers") or [],
        "active_copper_layers_final": active_layers_final,
        "stack": final_stack,
    }
    testpoint_report = {
        "allowed": bool(options["allow_test_points"]),
        "plan_stage": tp_plan,
        "final": tp_final,
        "count": len(tp_final),
        "smd_1mm_top": sum(1 for tp in tp_final if tp.get("smd_1mm_top")),
        "silk": sum(1 for tp in tp_final if tp.get("silk")),
        "scheme": "B: netlist TP component + single 1.0mm top SMD round pad, no drill, one row, TPn+net silk",
        "dependency_note": (
            "PCB 侧把 TP 封装焊盘改成真正的 1mm 顶层 SMD 单焊盘并回读验证；"
            "器件绑定的库封装仍是原理图阶段选定的封装，若要换成库里的 SMD 测试点 footprint，"
            "需在 eda_schematic/agent 选型阶段改（超出本次 PCB 生成器写权限）"
        ),
    }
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
        "pcb_settings": settings_report,
        "gnd_plan": gnd_plan,
        "power_plan": power_report,
        "testpoints": testpoint_report,
        "outline_update": plan_value.get("outline_update"),
        "mounting_holes": plan_value.get("mounting_holes") or [],
        "board": board,
        "drc_ok": count == 0,
        "drc_count": count,
        "drc_no_connection": no_connection,
        "drc_source": drc_source,
        "drc_stages": {
            "after_apply": drc_stage1_total,
            "after_apply_unconnected": drc_stage1_unconnected,
            "after_island_stitch": drc_stitch_total,
            "after_island_stitch_unconnected": drc_stitch_unconnected,
            "final_reload": count,
            "final_unconnected": no_connection,
            "island_stitch_created": int(stitch_result.get("created_vias") or 0),
        },
        "drc": drc,
        "verify": {
            "components": verify.get("components"),
            "tracks": verify.get("tracks"),
            "vias": verify.get("vias"),
            "pours": verify.get("pours"),
            "copper_fills": verify.get("copper_fills"),
            "teardrop_fills": verify.get("teardrop_fills"),
            "deleted_fills": verify.get("deleted_fills"),
            "pour_rebuild": verify.get("pour_rebuild"),
            "active_copper_layers": active_layers_final,
        }
        if verify
        else None,
        "components": value.get("components", 0),
        "tracks": verify.get("tracks", value.get("tracks", 0)),
        "vias": verify.get("vias", value.get("vias", 0)),
        "pours": value.get("pours", len(final_pours)),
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
