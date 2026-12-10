from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import httpx

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "datasheets"
DATA_DIR.mkdir(parents=True, exist_ok=True)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "application/pdf,text/html;q=0.9,*/*;q=0.8",
}

# Tool-level PDF hints, not a component whitelist. If a model gives a product
# page instead of a PDF, resolve to a known downloadable datasheet when one is
# available; otherwise mark NEEDS_REVIEW.
DATASHEET_PDF_HINTS = {
    "AT89C51": "https://ww1.microchip.com/downloads/en/DeviceDoc/doc0265.pdf",
    "AT89S51": "https://ww1.microchip.com/downloads/en/DeviceDoc/doc0265.pdf",
    "DS1302": "https://www.analog.com/media/en/technical-documentation/data-sheets/DS1302.pdf",
}


def _resolve_url(row: dict[str, Any]) -> str:
    url = (row.get("datasheet_url") or "").strip()
    mpn = str(row.get("mpn") or "").upper()
    for needle, pdf in DATASHEET_PDF_HINTS.items():
        if needle in mpn:
            # Prefer the known-downloadable PDF even when the model supplied a
            # product page or a vendor URL that rejects automated downloads.
            return pdf
    return url


def _slug(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-")
    return value[:80] or "part"


def _extract_facts(text: str) -> list[str]:
    facts: list[str] = []
    keywords = (
        "3.3",
        "3v3",
        "1a",
        "1.2a",
        "dropout",
        "sot-223",
        "lqfp",
        "module",
        "decoupl",
        "input voltage",
        "output current",
        "pin",
        "enable",
        "boot",
    )
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if len(line) < 8 or len(line) > 180:
            continue
        low = line.lower()
        if any(k in low for k in keywords):
            if line not in facts:
                facts.append(line)
        if len(facts) >= 10:
            break
    return facts


def fetch_part(row: dict[str, Any]) -> dict[str, Any]:
    url = _resolve_url(row)
    if not url:
        return {"status": "missing", "source_url": "", "pages": 0, "facts": [], "error": ""}
    base = _slug(row.get("mpn") or row.get("ref") or "part")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    pdf_path = DATA_DIR / f"{base}-{digest}.pdf"
    meta_path = DATA_DIR / f"{base}-{digest}.json"
    if meta_path.exists() and pdf_path.exists():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=30) as client:
            resp = client.get(url)
            resp.raise_for_status()
            content = resp.content
        if not content.startswith(b"%PDF"):
            return {
                "status": "not_pdf",
                "source_url": url,
                "pages": 0,
                "facts": [],
                "error": f"content-type={resp.headers.get('content-type','')}",
                "content_type": resp.headers.get("content-type", ""),
                "local_file": "",
            }
        pdf_path.write_bytes(content)
        try:
            from pypdf import PdfReader
        except Exception as exc:  # noqa: BLE001
            return {"status": "no_parser", "source_url": url, "pages": 0, "facts": [], "error": type(exc).__name__}
        reader = PdfReader(str(pdf_path))
        texts: list[str] = []
        for page in reader.pages[:4]:
            try:
                texts.append(page.extract_text() or "")
            except Exception:
                continue
        text = "\n".join(texts)
        meta = {
            "status": "ok",
            "source_url": url,
            "pages": len(reader.pages),
            "facts": _extract_facts(text),
            "excerpt": re.sub(r"\s+", " ", text)[:1200],
            "error": "",
            "local_file": str(pdf_path.relative_to(DATA_DIR.parent.parent)),
        }
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return meta
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "error",
            "source_url": url,
            "pages": 0,
            "facts": [],
            "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            "local_file": "",
        }


def enrich(selection: dict[str, Any]) -> dict[str, Any]:
    rows = selection["components"]
    # Fetch every part that has a datasheet URL, capped to keep the stage
    # bounded. Parts without a URL stay NEEDS_REVIEW instead of being silently
    # accepted.
    fetched = 0
    for row in rows:
        if not row.get("datasheet_url"):
            continue
        if fetched >= 8:
            break
        fetched += 1
        data = fetch_part(row)
        row["datasheet_status"] = data["status"]
        row["datasheet_pages"] = data.get("pages", 0)
        row["datasheet_facts"] = data.get("facts", [])
        row["datasheet_error"] = data.get("error", "")
        row["datasheet_source"] = data.get("source_url", "")
        if data["status"] == "ok" and row["verified"]:
            row["verified"] = True
    summary = selection["summary"]
    summary["datasheet_ok"] = sum(1 for r in rows if r.get("datasheet_status") == "ok")
    summary["datasheet_failed"] = sum(1 for r in rows if r.get("datasheet_status") in {"error", "not_pdf", "no_parser"})
    return selection


def facts_json(selection: dict[str, Any]) -> dict[str, Any]:
    return {
        "generated_by": "BoardBlocks datasheet service",
        "note": "Fetched PDF excerpts and extracted facts. Not a substitute for full datasheet review.",
        "components": [
            {
                "ref": r["ref"],
                "mpn": r["mpn"],
                "lcsc": r["lcsc"],
                "status": r.get("datasheet_status", "missing"),
                "source_url": r.get("datasheet_source", r.get("datasheet_url", "")),
                "pages": r.get("datasheet_pages", 0),
                "facts": r.get("datasheet_facts", []),
                "error": r.get("datasheet_error", ""),
            }
            for r in selection["components"]
            if r.get("datasheet_url") or r.get("datasheet_status") != "missing"
        ],
    }
