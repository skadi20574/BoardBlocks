from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

EXE = Path(r"C:\Program Files\lceda-pro\lceda-pro.exe")
SCRATCH = Path(__file__).resolve().parent.parent / "fixtures" / "eda_scratch" / "blink.eprj3"
CACHE = Path(__file__).resolve().parent.parent / "data" / "eda_library_cache.json"
CACHE_TTL = 24 * 3600


def _run(args: list[str], timeout: int | None = None) -> dict[str, Any]:
    try:
        p = subprocess.run(
            [str(EXE), *args],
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


def _invoke(session: str, code: str, timeout: int = 35_000) -> dict[str, Any]:
    fd, path = tempfile.mkstemp(prefix="lib_", suffix=".js", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(code)
        return _run(
            ["invoke", "--session", session, "--code-file", path, "--ext-uuid", "eda", "--timeout", str(timeout)]
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _open() -> tuple[str | None, dict[str, Any]]:
    data = _run(["open", "--path", str(SCRATCH).replace("\\", "/"), "--headless", "true"], timeout=60)
    sid = (data.get("value") or {}).get("sessionId") if data.get("ok") else None
    return sid, data


def _close(sid: str) -> None:
    _run(["session", "close", "--session", sid, "--destroy"], timeout=20)


def _load_cache() -> dict[str, Any]:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(data: dict[str, Any]) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _query_js(mpn: str, lcsc: str, deep: bool = False) -> str:
    return f"""
await eda.dmt_Project.waitForReady({json.dumps(str(SCRATCH).replace(chr(92), '/'))}, 120000);
let info=null;
for(let i=0;i<30;i++){{
  info=await eda.dmt_Project.getCurrentProjectInfo();
  if(info&&info.data&&info.data.length)break;
  await new Promise(r=>eda.sys_Timer.setTimeoutTimer('lq'+i+'-'+Date.now(),500,r));
}}
const sys=await eda.lib_LibrariesList.getSystemLibraryUuid();
let rows=[];
const lcsc={json.dumps(lcsc)};
const mpn={json.dumps(mpn)};
if(lcsc && lcsc.startsWith('C')) {{
  rows=await eda.lib_Device.getByLcscIds(lcsc, sys, true);
}} else {{
  const pages={3 if deep else 1};
  const per={50 if deep else 8};
  const seen=new Set();
  for(let p=1;p<=pages;p++){{
    const part=await eda.lib_Device.search(mpn, sys, undefined, undefined, per, p);
    for(const r of (part||[])){{
      const k=(r.uuid||r.name)+'|'+(r.supplierId||'');
      if(seen.has(k)) continue;
      seen.add(k); rows.push(r);
    }}
  }}
}}
return (rows||[]).slice(0,{160 if deep else 8}).map(x=>({{
  name:x.name||'', supplierId:x.supplierId||'', manufacturer:x.manufacturer||'',
  package:x.footprintName||'', description:x.description||'',
  datasheet:(x.otherProperty&&x.otherProperty['Datasheet'])||''
}}));
"""


def _family(mpn: str) -> str:
    # AT89C51 -> AT89, DS1302+ -> DS1302, LCD1602A -> LCD1602
    m = re.match(r"([A-Z]+\d{2,})", (mpn or "").upper())
    return m.group(1) if m else (mpn or "").upper()[:6]


def _terms(mpn: str, lcsc: str) -> list[str]:
    if lcsc:
        return [lcsc]
    out: list[str] = []
    for term in (mpn, _family(mpn), (mpn or "").split("-")[0]):
        text = (term or "").strip()
        if text and text not in out:
            out.append(text)
    m = re.search(r"\d{3,}", mpn or "")
    if m and m.group(0) not in out:
        out.append(m.group(0))
    return out[:4]


def _normalize(rows: list[dict[str, Any]], mpn: str, lcsc: str, package: str = "") -> dict[str, Any]:
    target = (mpn or "").lower()
    family = _family(mpn)
    base = (mpn or "").split("-")[0].lower()
    target_pkg = (package or "").upper().replace("PDIP", "DIP")
    numeric = re.search(r"\d{3,}", mpn or "")
    exact = []
    alternatives = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        name = str(row.get("name") or "")
        sid = str(row.get("supplierId") or "")
        package = str(row.get("package") or "")
        desc = str(row.get("description") or "")
        key = (sid, name)
        if key in seen:
            continue
        if (lcsc and sid.upper() == lcsc.upper()) or (target and target in name.lower()):
            seen.add(key)
            exact.append(row)
        elif family and family in name.upper():
            seen.add(key)
            alternatives.append(row)
        elif (
            base
            and len(base) >= 5
            and base in name.lower()
            and (
                not target_pkg
                or target_pkg.split("_")[0] in package.upper().replace("PDIP", "DIP")
            )
        ):
            # Same package + 8051-family token; this catches AT89C51RC / STC89C51RC
            # without forcing a specific replacement model.
            seen.add(key)
            alternatives.append(row)
        elif (
            numeric
            and numeric.group(0) in name
            and (
                "MODULE" in package.upper()
                or "LCD" in desc.upper()
                or "显示" in desc
                or "字符" in desc
            )
        ):
            # e.g. LCD1602A -> LCM1602K-NSW-BBW / MODULE-TH_LCM1602K
            seen.add(key)
            alternatives.append(row)
    if alternatives:
        def rank(row: dict[str, Any]) -> tuple[int, int, int]:
            text = str(row.get("name") or "").lower()
            pkg = str(row.get("package") or "").upper().replace("PDIP", "DIP")
            same_pkg = bool(target_pkg and target_pkg.split("_")[0] in pkg)
            return (0 if base and base in text else 1, 0 if same_pkg else 1, len(text))
        alternatives.sort(key=rank)
    if exact:
        return {"status": "found", "match": exact[0], "alternatives": alternatives[:8]}
    if alternatives:
        return {"status": "alternative", "match": None, "alternatives": alternatives[:8]}
    return {"status": "missing", "match": None, "alternatives": []}


def check_parts(parts: list[dict[str, Any]]) -> dict[str, Any]:
    started = time.time()
    cache = _load_cache()
    results: list[dict[str, Any]] = []
    sid: str | None = None
    try:
        sid, opened = _open()
        if not sid:
            return {
                "ok": False,
                "error": "EDA_OPEN_FAILED",
                "detail": opened.get("error"),
                "results": [],
                "summary": {"checked": 0, "found": 0, "alternative": 0, "missing": 0},
                "duration_s": 0,
            }
        for part in parts[:6]:
            mpn = str(part.get("mpn") or part.get("name") or "").strip()
            lcsc = str(part.get("lcsc") or "").strip()
            if not mpn and not lcsc:
                continue
            all_rows: list[dict[str, Any]] = []
            result: dict[str, Any] | None = None
            errors: list[str] = []
            deep = any(
                x in ((str(part.get("category") or "") + " " + mpn).lower())
                for x in ("mcu", "主控", "单片机", "microcontroller")
            )
            for term in _terms(mpn, lcsc):
                key = f"{mpn}|{lcsc}|{term}|{int(deep)}"
                cached = cache.get(key)
                if cached and time.time() - cached.get("at", 0) < CACHE_TTL:
                    term_result = cached.get("result")
                else:
                    data = _invoke(sid, _query_js(term, lcsc, deep))
                    if not data.get("ok"):
                        errors.append((data.get("error") or {}).get("code", "QUERY_FAILED"))
                        continue
                    term_result = _normalize(data.get("value") or [], mpn, lcsc, str(part.get("package") or ""))
                    cache[key] = {"at": time.time(), "result": term_result}
                    _save_cache(cache)
                if term_result.get("status") == "found":
                    result = term_result
                    break
                if term_result.get("alternatives"):
                    all_rows.extend(term_result["alternatives"])
            if result is None:
                if all_rows:
                    result = _normalize(all_rows, mpn, lcsc, str(part.get("package") or ""))
                else:
                    result = {
                        "status": "error" if errors and not mpn else "missing",
                        "match": None,
                        "alternatives": [],
                        "error": errors[0] if errors else "",
                    }
            results.append(
                {
                    "ref": part.get("ref", ""),
                    "mpn": mpn,
                    "lcsc": lcsc,
                    "status": result["status"],
                    "match": result.get("match"),
                    "alternatives": result.get("alternatives", []),
                    "error": result.get("error", ""),
                }
            )
    finally:
        if sid:
            _close(sid)
    summary = {
        "checked": len(results),
        "found": sum(1 for r in results if r["status"] == "found"),
        "alternative": sum(1 for r in results if r["status"] == "alternative"),
        "missing": sum(1 for r in results if r["status"] == "missing"),
        "error": sum(1 for r in results if r["status"] == "error"),
    }
    action = "proceed"
    if any(r["status"] in {"missing", "error"} for r in results):
        action = "ask_user"
    elif any(r["status"] == "alternative" for r in results):
        action = "propose_alternative"
    return {
        "ok": True,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": "lceda-pro / system library",
        "results": results,
        "summary": summary,
        "action": action,
        "duration_s": round(time.time() - started, 1),
        "note": "库核对是离线系统库结果；替代料必须人工确认后再改 BOM。",
    }
