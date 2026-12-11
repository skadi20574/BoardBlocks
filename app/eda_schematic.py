from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

EXE = r"C:\Program Files\lceda-pro\lceda-pro.exe"
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "eda_scratch"
DESIGN_ROOT = Path(__file__).resolve().parent.parent / "data" / "eda_designs"


def _run(args: list[str], timeout: int | None = None) -> dict[str, Any]:
    try:
        p = subprocess.run(
            [EXE, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT"}}
    try:
        return json.loads((p.stdout or "").strip())
    except Exception:
        return {"ok": False, "error": {"code": "BAD_OUTPUT", "raw": (p.stdout or "")[:300]}}


def _invoke(sid: str, code: str, timeout: int = 120_000) -> dict[str, Any]:
    fd, path = tempfile.mkstemp(prefix="eda_sch_", suffix=".js", text=True)
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(code)
        return _run(
            ["invoke", "--session", sid, "--code-file", path, "--ext-uuid", "eda", "--timeout", str(timeout)]
        )
    finally:
        try:
            import os

            os.unlink(path)
        except OSError:
            pass


def _js(spec: dict[str, Any], project_path: str) -> str:
    mcu = (spec.get("mcu") or {}).get("part") or "AT89C51"
    # Search terms are intentionally broad: the library may name an equivalent
    # 8051 part STC89C51RC / AT89S52 rather than the exact requested MPN.
    return f"""
const projectPath = {json.dumps(project_path)};
const design = {json.dumps(spec.get("design", {}), ensure_ascii=False)};
let boardUuid=null;
await eda.dmt_Project.waitForReady(projectPath, 120000);
let info=null; for(let i=0;i<40;i++){{info=await eda.dmt_Project.getCurrentProjectInfo(); if(info&&info.data&&info.data.length)break; await new Promise(r=>eda.sys_Timer.setTimeoutTimer('eda'+i+'-'+Date.now(),500,r));}}
if(!info||!info.data||!info.data.length) throw new Error('no boards');
boardUuid=info.data[0].uuid;
const schUuid=await eda.dmt_Schematic.createSchematic();
if(!schUuid) throw new Error('no schematic');
await eda.dmt_Project.waitForReady(schUuid,120000);
const schInfo=await eda.dmt_Schematic.getSchematicInfo(schUuid);
const pageUuid=(schInfo.page&&schInfo.page[0]&&schInfo.page[0].uuid) || (await eda.dmt_Schematic.createSchematicPage(schUuid));
if(!pageUuid) throw new Error('no page');
const tab=await eda.dmt_EditorControl.openDocument(pageUuid);
await eda.dmt_EditorControl.waitForDocumentReady(tab);
await eda.sch_Document.waitForAllDocsConsistent({{timeoutMs:60000}});
const sys=await eda.lib_LibrariesList.getSystemLibraryUuid();
const placements=[
  {{ref:'U1', queries:{json.dumps([mcu, 'STC89C51', 'AT89S52', 'AT89C51'])}, x:300, y:430}},
  {{ref:'U2', queries:['DS1302','DS1302+'], x:700, y:300}},
  {{ref:'U3', queries:['LCM1602K','LCM1602','1602','LCD1602'], x:700, y:570}}
];
const comps=[];
for(const p of placements){{
  let hit=null;
  for(const q of p.queries){{
    const rows=await eda.lib_Device.search(q, sys, undefined, undefined, 10, 1);
    if(!rows||!rows.length) continue;
    // Prefer 40-pin DIP for the MCU; prefer a real 1602 module for the display.
    if(p.ref==='U3'){{
      hit=rows.find(r=>/LCM1602|LCD1602/i.test(r.name||'') && /MODULE/i.test(r.footprintName||'')) ||
          rows.find(r=>/LCM1602|LCD1602/i.test(r.name||''));
    }} else {{
      hit=rows.find(r=>p.ref==='U1' && /DIP-40|PDIP-40/i.test(r.footprintName||'')) || rows[0];
    }}
    if(hit) break;
  }}
  if(!hit){{comps.push({{ref:p.ref,error:'no library match',queries:p.queries}}); continue;}}
  const c=await eda.sch_PrimitiveComponent.create(hit,p.x,p.y,undefined,0,false,true,true);
  const pins=await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId());
  comps.push({{ref:p.ref,id:c.getState_PrimitiveId(),match:hit.name,supplierId:hit.supplierId,package:hit.footprintName,pins:(pins||[]).map(x=>({{n:x.pinNumber,name:x.pinName,x:x.x,y:x.y}}))}});
  for(const pin of (pins||[])){{
    const n=(pin.pinName||'').toUpperCase();
    if(n.includes('VCC')||n.includes('VDD')||n==='VIN'){{
      try{{await eda.sch_PrimitiveComponent.createNetFlag('Power','5V',pin.x,pin.y);}}catch(e){{}}
    }}
    if(n.includes('GND')||n.includes('VSS')){{
      try{{await eda.sch_PrimitiveComponent.createNetFlag('Ground','GND',pin.x,pin.y);}}catch(e){{}}
    }}
  }}
}}
// Name the EDA document, add module labels, and connect the key buses.
try{{ if(boardUuid) await eda.dmt_Project.modifyProjectFriendlyName(boardUuid, 'AT89C51 Calendar / EDA draft'); }}catch(e){{}}
try{{ await eda.dmt_Schematic.modifySchematicName(schUuid, 'AT89C51 Calendar / EDA draft'); }}catch(e){{}}
try{{ await eda.dmt_Schematic.modifySchematicPageName(pageUuid, 'AT89C51 / EDA draft'); }}catch(e){{}}
try{{ await eda.dmt_Schematic.modifySchematicPageTitleBlock(true, {{Company:{{showTitle:true,showValue:true,value:'BoardBlocks'}}}}); }}catch(e){{}}
const byRef={{}}; for(const c of comps) byRef[c.ref]=c;
const pin=(ref,needle)=>{{const c=byRef[ref]; if(!c||!c.pins)return null; return c.pins.find(p=>String(p.name||'').toUpperCase().includes(needle.toUpperCase()))||null;}};
let wires=0;
const wire=async (a,b,net,lane)=>{{ if(!a||!b)return; try{{ const mid=410+lane*22; await eda.sch_PrimitiveWire.create([[a.x,a.y,mid,a.y],[mid,a.y,mid,b.y],[mid,b.y,b.x,b.y]],net); wires++; }}catch(e){{}} }};
await wire(pin('U1','P3.5'),pin('U2','SCLK'),'DS1302_SCLK',1);
await wire(pin('U1','P3.6'),pin('U2','IO'),'DS1302_IO',2);
await wire(pin('U1','P3.7'),pin('U2','CE'),'DS1302_CE',3);
await wire(pin('U1','P2.2'),pin('U3','RS'),'LCD_RS',4);
await wire(pin('U1','P2.3'),pin('U3','E'),'LCD_E',5);
await wire(pin('U1','P0.4'),pin('U3','DB4'),'LCD_D4',6);
await wire(pin('U1','P0.5'),pin('U3','DB5'),'LCD_D5',7);
await wire(pin('U1','P0.6'),pin('U3','DB6'),'LCD_D6',8);
await wire(pin('U1','P0.7'),pin('U3','DB7'),'LCD_D7',9);
for(const [x,y,label] of [[60,430,'8051 MCU'],[820,300,'DS1302 RTC'],[820,570,'LCM1602 LCD']]){{
  try{{ await eda.sch_PrimitiveText.create(x,y,label,0,'#333333','Arial',18,true,false,false,1); }}catch(e){{}}
}}
await eda.sch_Document.save();
const svg=await eda.sch_ManufactureData.getSvgFile('eda_schematic');
let svgText=null;
if(svg){{ try{{svgText=await svg.text();}}catch(e){{svgText=null;}} }}
let drc=null;
try{{drc=await eda.sch_Drc.check(true,false,true);}}catch(e){{drc={{error:String(e)}};}}

// Second sheet: peripheral / minimum-system parts. These are placed from the
// model BOM; the page is deliberately a component sheet, not yet fully wired.
const p2=await eda.dmt_Schematic.createSchematicPage(schUuid);
let page2Count=0;
let svg2Text=null;
let drc2=null;
let ports2=0;
const netByPin={{}};
for(const n of (design.nets||[])){{ for(const p of (n.pins||[])) netByPin[p]=n.name; }}
if(p2){{
  const tab2=await eda.dmt_EditorControl.openDocument(p2);
  await eda.dmt_EditorControl.waitForDocumentReady(tab2);
  await eda.sch_Document.waitForAllDocsConsistent({{timeoutMs:60000}});
  const pdefs=[
    ['Y1','HC-49S'],['C3','30pF 0603'],['C4','30pF 0603'],['C5','10uF 0805'],
    ['R1','C21190'],['SW1','6x6'],['Q1','S8050'],['D1','LED 3mm'],
    ['D2','SMAJ5.0A'],['F1','fuse 500mA'],['J1','USB-C 16P'],['J2','2x5 2.54mm']
  ];
  const p2pos={{Y1:[100,620],C3:[100,540],C4:[200,540],C5:[350,540],R1:[350,620],SW1:[470,620],Q1:[100,430],D1:[220,430],D2:[350,430],F1:[650,620],J1:[770,620],J2:[700,430]}};
  let pi=0;
  for(const [ref,q] of pdefs){{
    let rows=[];
    try{{ rows=await eda.lib_Device.search(q, sys, undefined, undefined, 5, 1); }}catch(e){{}}
    if(!rows||!rows.length) continue;
    const pos=p2pos[ref] || [100+(pi%3)*340, 100+Math.floor(pi/3)*120];
    const x=pos[0], y=pos[1];
    try{{
      const c=await eda.sch_PrimitiveComponent.create(rows[0],x,y,undefined,0,false,true,true);
      const pins=await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId());
      for(const pin of (pins||[])){{
        const n=(pin.pinName||'').toUpperCase();
        const netName=netByPin[ref+'.'+pin.pinNumber] || netByPin[ref+'.'+pin.pinName];
        if(n.includes('VCC')||n.includes('VDD')){{ try{{await eda.sch_PrimitiveComponent.createNetFlag('Power','5V',pin.x,pin.y);}}catch(e){{}} }}
        if(n.includes('GND')||n.includes('VSS')){{ try{{await eda.sch_PrimitiveComponent.createNetFlag('Ground','GND',pin.x,pin.y);}}catch(e){{}} }}
        if(netName && ['5V','GND','RST','XTAL1','XTAL2','KEY1','KEY2','KEY3','KEY4','BUZZ','BUZZ_B','LED','LED_A','DS1302_X1','DS1302_X2','DS1302_VCC1'].includes(netName)){{
          try{{await eda.sch_PrimitiveComponent.createNetPort('BI',netName,pin.x,pin.y); ports2++;}}catch(e){{}}
        }}
      }}
      try{{await eda.sch_PrimitiveText.create(x,y-45,ref,0,'#333333','Arial',18,true,false,false,1);}}catch(e){{}}
      page2Count++; pi++;
    }}catch(e){{}}
  }}
  for(const [label,x,y] of [['CLOCK',60,700],['RESET',310,700],['BUZZER / LED',60,500],['POWER INPUT',620,700],['ISP / DEBUG',650,500]]){{
    try{{await eda.sch_PrimitiveText.create(x,y,label,0,'#333333','Arial',20,true,false,false,1);}}catch(e){{}}
  }}
  try{{await eda.sch_Document.save();}}catch(e){{}}
  try{{const s2=await eda.sch_ManufactureData.getSvgFile('eda_schematic_p2'); if(s2) svg2Text=await s2.text();}}catch(e){{}}
  try{{drc2=await eda.sch_Drc.check(true,false,true);}}catch(e){{drc2={{error:String(e)}};}}
}}
return {{schUuid,pageUuid,comps,wires,svg:{{name:svg&&svg.name,size:svg&&svg.size,text:svgText}},drc,page2Count,ports2,svg2:svg2Text,drc2}};
"""


def build(project_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id or ""):
        return {"ok": False, "error": "invalid project id"}
    dst = DESIGN_ROOT / project_id
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURE, dst)
    project = dst / "blink.eprj3"
    opened = _run(["open", "--path", str(project).replace("\\", "/"), "--headless", "true"], timeout=60)
    if not opened.get("ok"):
        return {"ok": False, "error": "EDA_OPEN_FAILED", "detail": opened.get("error")}
    sid = opened["value"]["sessionId"]
    try:
        data = _invoke(sid, _js(spec, str(project).replace("\\", "/")))
    finally:
        _run(["session", "close", "--session", sid, "--destroy"], timeout=20)
    if not data.get("ok"):
        return {"ok": False, "error": "EDA_SCHEMATIC_FAILED", "detail": data.get("error")}
    value = data.get("value") or {}
    svg_text = (value.get("svg") or {}).get("text")
    if not svg_text:
        return {"ok": False, "error": "EDA_SVG_EXPORT_FAILED", "components": value.get("comps")}
    svg_path = dst / "eda_schematic.svg"
    svg_path.write_text(svg_text, encoding="utf-8")
    (dst / "eda_erc.json").write_text(json.dumps(value.get("drc"), ensure_ascii=False, indent=2), encoding="utf-8")
    svg2 = value.get("svg2")
    if svg2:
        (dst / "eda_schematic_p2.svg").write_text(svg2, encoding="utf-8")
    return {
        "ok": True,
        "svg": svg_text,
        "svg2": svg2,
        "svg_path": str(svg_path),
        "project_path": str(project),
        "components": value.get("comps", []),
        "page2_count": value.get("page2Count", 0),
        "ports2": value.get("ports2", 0),
        "wires": value.get("wires", 0),
        "erc": value.get("drc"),
        "erc2": value.get("drc2"),
        "note": "Real lceda-pro schematic draft; library alternatives may be used when exact MPN is unavailable.",
    }
