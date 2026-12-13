"""Real PCB build for BoardBlocks (JLCEDA Pro).

Pipeline: open the existing `.eprj3`, create a PCB linked to the schematic,
import changes, draw the board outline, run auto-layout, run the ultra-fast
autorouter with net classes, add GND copper pours (autorouter ground stitching
provides the via array), run PCB DRC and export PDF + Gerber.

The generator never claims success for an unrouted board.  A DRC count > 0 is
returned as a warning/error so the UI can show the real state.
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

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
ROOT = Path(__file__).resolve().parent.parent
DESIGN_ROOT = ROOT / "data" / "eda_designs"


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


def build(project_id: str, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate a real PCB and export its manufacturing files."""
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

    js = r"""
await eda.dmt_Project.waitForReady(PROJECT_PATH, 120000);
for (let i=0;i<50;i++) {
  const info = await eda.dmt_Project.getCurrentProjectInfo();
  if (info && info.data && info.data.length) break;
  await new Promise(r=>eda.sys_Timer.setTimeoutTimer('w'+i+'-'+Date.now(),500,r));
}
const pcbUuid = await eda.dmt_Pcb.createPcb();
if (!pcbUuid) throw new Error('createPcb failed');
await eda.dmt_Board.createBoard(SCH_UUID, pcbUuid);
await eda.dmt_Project.waitForReady();
const tab = await eda.dmt_EditorControl.openDocument(pcbUuid);
if (!tab) throw new Error('open pcb failed');
await eda.dmt_EditorControl.waitForDocumentReady(tab);
const imported = await eda.pcb_Document.importChanges(SCH_UUID, true);
const outline = eda.pcb_MathPolygon.createPolygon(['R', 0, 0, WIDTH, HEIGHT, 0, 0]);
await eda.pcb_PrimitivePolyline.create('', 11, outline, 10, false);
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
await eda.pcb_Document.save();
const nets = await eda.pcb_Net.getAllNetsName();
const classes = (nets || []).map((n, i) => ({name: 'N' + i, nets: [n], width: 10, priority: 0}));
const job = await eda.pcb_Document.startAutoRouting({
  optimization: 2,
  existingPrimitiveMode: 0,
  engineConfig: {
    layers: [{id:1,dir:'V'},{id:2,dir:'H'}],
    rules: {clearance: 8, width: 10, via: {d: 24, h: 12}, holeToHole: 0.6},
    classes,
    ground: {stitch: {fill: {pitch: 160}, net: 'GND'}},
  },
});
let jobStatus = null;
for (let i=0;i<180;i++) {
  await new Promise(r=>eda.sys_Timer.setTimeoutTimer('j'+i+'-'+Date.now(),1000,r));
  jobStatus = await eda.pcb_Document.getAutoJobStatus(job.jobId);
  if (jobStatus && ['completed','failed','cancelled'].includes(jobStatus.state)) break;
}
await eda.pcb_Document.save();
// Teardrops before copper pours: small solid copper fills at track/pad
// junctions, same net and same layer as the track.  This is the copper
// transition that prevents a hairline track-to-pad joint.
let teardrops = 0;
try {
  const pads = [];
  for (const c of (await eda.pcb_PrimitiveComponent.getAll()) || []) {
    let plist = [];
    try { plist = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId()); } catch (e) { plist = c.getState_Pads() || []; }
    for (const p of (plist || [])) {
      const px = Number(p.getState_X ? p.getState_X() : p.x);
      const py = Number(p.getState_Y ? p.getState_Y() : p.y);
      const pn = String(p.getState_Net ? p.getState_Net() : (p.net || ''));
      if (Number.isFinite(px) && Number.isFinite(py) && pn) pads.push({x:px,y:py,net:pn});
    }
  }
  const seen = new Set();
  for (const l of (await eda.pcb_PrimitiveLine.getAll()) || []) {
    if (teardrops >= 80) break;
    const net = String(l.getState_Net() || '');
    if (!net) continue;
    for (const [x,y] of [[l.getState_StartX(),l.getState_StartY()],[l.getState_EndX(),l.getState_EndY()]]) {
      const hit = pads.find(p => p.net === net && Math.abs(p.x-x) < 8 && Math.abs(p.y-y) < 8);
      if (!hit) continue;
      const key = net + '|' + Math.round(x) + '|' + Math.round(y);
      if (seen.has(key)) continue;
      seen.add(key);
      const poly = eda.pcb_MathPolygon.createPolygon(['R', x-18, y-18, 36, 36, 0, 0]);
      await eda.pcb_PrimitiveFill.create(Number(l.getState_Layer()) || 1, poly, net, 0, 4, false);
      teardrops += 1;
    }
  }
} catch (e) {}
const routeDrc = await eda.pcb_Drc.checkDetailed();
const top = eda.pcb_MathPolygon.createPolygon(['R', 0, 0, WIDTH, HEIGHT, 0, 0]);
const bottom = eda.pcb_MathPolygon.createPolygon(['R', 0, 0, WIDTH, HEIGHT, 0, 0]);
await eda.pcb_PrimitivePour.create('GND', 1, top, 'solid', false, 'GND_TOP', 0, 10, false);
await eda.pcb_PrimitivePour.create('GND', 2, bottom, 'solid', false, 'GND_BOTTOM', 1, 10, false);
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
await eda.pcb_Document.save();
let finalDrc = await eda.pcb_Drc.checkDetailed();
// Remove a GND stitching via only when DRC reports a hole-to-hole spacing
// violation and a matching via is demonstrably near the reported point.
// Signal vias are left untouched; the remaining track/slot warning is reported.
try {
  for (const v of (finalDrc && finalDrc.violations) || []) {
    if (v.errorType !== 'Other Spacing') continue;
    const p = v.position || {};
    const vias = await eda.pcb_PrimitiveVia.getAll();
    const hit = (vias || []).find((x) => x.getState_Net() === 'GND'
      && Math.abs(Number(x.getState_X()) - Number(p.x)) < 80
      && Math.abs(Number(x.getState_Y()) - Number(p.y)) < 80);
    if (hit) await eda.pcb_PrimitiveVia.delete([hit.getState_PrimitiveId()]);
  }
  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  await eda.pcb_Document.save();
  finalDrc = await eda.pcb_Drc.checkDetailed();
} catch (e) {}
const comps = await eda.pcb_PrimitiveComponent.getAll();
const tracks = await eda.pcb_PrimitiveLine.getAll();
const vias = await eda.pcb_PrimitiveVia.getAll();
const pours = await eda.pcb_PrimitivePour.getAll();
const positions = (comps || []).map(c => ({
  designator: c.getState_Designator(),
  x: c.getState_X(), y: c.getState_Y(), rotation: c.getState_Rotation(),
}));
let preview = null;
try {
  // Fit the board before the screenshot; otherwise the default canvas zoom
  // makes a 50x50mm board a tiny dot in a huge empty sheet.
  await eda.pcb_Document.zoomToBoardOutline();
  await new Promise(r => eda.sys_Timer.setTimeoutTimer('zoom' + Date.now(), 700, r));
  const image = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();
  if (image) {
    const savedPng = await eda.sys_FileSystem.saveFileToFileSystem(EXPORT_DIR, image, 'boardblocks_pcb.png');
    if (savedPng) preview = 'boardblocks_pcb.png';
  }
} catch (e) { preview = null; }
let pdf = null, gerber = null;
try { pdf = await eda.pcb_ManufactureData.getPdfFile('BOARDBLOCKS_PCB'); } catch (e) { pdf = {error: String(e)}; }
try { gerber = await eda.pcb_ManufactureData.getGerberFile('BOARDBLOCKS_GERBER'); } catch (e) { gerber = {error: String(e)}; }
let saved = {};
try {
  if (pdf && !pdf.error) saved.pdf = await eda.sys_FileSystem.saveFileToFileSystem(EXPORT_DIR, pdf, 'boardblocks_pcb.pdf');
  if (gerber && !gerber.error) saved.gerber = await eda.sys_FileSystem.saveFileToFileSystem(EXPORT_DIR, gerber, 'boardblocks_gerber.zip');
} catch (e) { saved.error = String(e); }
return {
  pcb_uuid: pcbUuid, imported, layout, route_job: job.jobId, route_status: jobStatus,
  route_drc: routeDrc, final_drc: finalDrc,
  components: (comps || []).length, tracks: (tracks || []).length,
  vias: (vias || []).length, pours: (pours || []).length, teardrops,
  positions, preview,
  pdf: pdf ? {name: pdf.name, size: pdf.size, type: pdf.type, error: pdf.error} : null,
  gerber: gerber ? {name: gerber.name, size: gerber.size, type: gerber.type, error: gerber.error} : null,
  saved,
};
"""
    js = (
        js.replace("PROJECT_PATH", json.dumps(project_path))
        .replace("SCH_UUID", json.dumps(sch_uuid))
        .replace("WIDTH", f"{width_mil:.4f}")
        .replace("HEIGHT", f"{height_mil:.4f}")
        .replace("EXPORT_DIR", json.dumps(str(export_dir).replace("\\", "/") + "/"))
    )
    opened = _run(["open", "--path", project_path, "--headless", "true"], 120)
    session = (opened.get("value") or {}).get("sessionId") if opened.get("ok") else None
    if not session:
        return {"ok": False, "error": "PCB_OPEN_FAILED", "detail": opened.get("error")}
    try:
        result = _invoke(session, js, 600000)
    finally:
        _run(["session", "close", "--session", session, "--destroy"], 60)
    if not result.get("ok"):
        return {"ok": False, "error": "PCB_BUILD_FAILED", "detail": result.get("error"), "eda": result}
    value = result.get("value") or {}
    drc = value.get("final_drc") or {}
    violations = drc.get("violations") or []
    count = int(drc.get("totalCount") or 0)
    pdf_path = export_dir / "boardblocks_pcb.pdf"
    gerber_path = export_dir / "boardblocks_gerber.zip"
    preview_path = export_dir / "boardblocks_pcb.png"
    route_done = str((value.get("route_status") or {}).get("state") or "") == "completed"
    return {
        # A PCB is buildable when routing completed and the manufacturing files
        # exist.  DRC is reported separately instead of being silently treated
        # as zero: a clean DRC has drc_ok=true, a warning keeps the real count.
        "ok": route_done and bool(value.get("saved", {}).get("pdf")) and bool(value.get("saved", {}).get("gerber")),
        "drc_ok": count == 0,
        "drc_count": count,
        "drc": drc,
        "components": value.get("components", 0),
        "tracks": value.get("tracks", 0),
        "vias": value.get("vias", 0),
        "pours": value.get("pours", 0),
        "teardrops": value.get("teardrops", 0),
        "route_status": value.get("route_status"),
        "pdf": str(pdf_path) if pdf_path.is_file() else "",
        "gerber": str(gerber_path) if gerber_path.is_file() else "",
        "preview": str(preview_path) if preview_path.is_file() else "",
        "route_done": route_done,
        "project_path": project_path,
        "pcb_uuid": value.get("pcb_uuid"),
        "positions": value.get("positions") or [],
        "warning": "" if count == 0 else f"PCB DRC 仍有 {count} 条违规（真实结果，未隐藏）",
    }
