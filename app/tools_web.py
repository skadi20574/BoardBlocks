"""Real web search tool for the design agent.

The agent can look up datasheets, layout rules and part availability instead of
relying on model memory.  There is no fabricated fallback: when every endpoint
fails the tool returns a structured error with the attempted endpoints, and the
caller must say so.

Configuration (environment):
    BOARDBLOCKS_WEB_SEARCH=0|off|false   disable the tool
    BOARDBLOCKS_SEARCH_URL=<url>         JSON search endpoint (SearXNG style)
    BOARDBLOCKS_SEARCH_ENGINE=auto|bing|ddg
"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

BING_RSS_URL = "https://www.bing.com/search"
DDG_HTML_URL = "https://html.duckduckgo.com/html/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
MAX_QUERIES = 4
MAX_RESULTS = 10


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def enabled() -> bool:
    return str(os.environ.get("BOARDBLOCKS_WEB_SEARCH", "1")).strip().lower() not in {
        "0",
        "off",
        "false",
        "no",
        "disabled",
    }


def _configured_endpoint() -> str:
    return str(os.environ.get("BOARDBLOCKS_SEARCH_URL", "")).strip()


def _configured_engine() -> str:
    engine = str(os.environ.get("BOARDBLOCKS_SEARCH_ENGINE", "auto")).strip().lower()
    return engine if engine in {"auto", "bing", "ddg"} else "auto"


async def _fetch_text(url: str, params: dict[str, Any] | None = None) -> tuple[int, str]:
    """Fetch a URL. Tests monkeypatch this single seam."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True) as client:
        response = await client.get(url, params=params, headers=HEADERS)
        return int(response.status_code), response.text


def _clean(value: str, limit: int = 400) -> str:
    text = html_lib.unescape(value or "")
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _normalize_url(raw: str) -> str:
    url = html_lib.unescape(raw or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    # DuckDuckGo wraps results as /l/?uddg=<encoded target>.
    parsed = urlparse(url)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            url = unquote(target[0])
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return url


def _results_from_items(items: list[dict[str, Any]], engine: str, limit: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        title = _clean(str(item.get("title") or ""), 200)
        url = _normalize_url(str(item.get("url") or item.get("link") or ""))
        snippet = _clean(str(item.get("snippet") or item.get("description") or item.get("content") or ""), 500)
        if not title or not url or url in seen:
            continue
        seen.add(url)
        results.append({"title": title, "url": url, "snippet": snippet, "engine": engine})
        if len(results) >= limit:
            break
    return results


def parse_bing_rss(xml_text: str, limit: int = 5) -> list[dict[str, str]]:
    """Parse Bing's key-free RSS result format."""
    try:
        root = ET.fromstring((xml_text or "").strip())
    except ET.ParseError:
        return []
    items: list[dict[str, Any]] = []
    for node in root.iter():
        if str(node.tag).split("}")[-1].lower() != "item":
            continue
        entry: dict[str, Any] = {}
        for child in list(node):
            key = str(child.tag).split("}")[-1].lower()
            if key in {"title", "link", "description"}:
                entry[key] = child.text or ""
        items.append(entry)
    return _results_from_items(items, "bing", limit)


def parse_ddg_html(html_text: str, limit: int = 5) -> list[dict[str, str]]:
    """Parse DuckDuckGo's no-JS HTML result page."""
    text = html_text or ""
    anchors = re.findall(
        r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        text,
        flags=re.I | re.S,
    )
    snippets = re.findall(
        r'<(?:a|div|span)[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
        text,
        flags=re.I | re.S,
    )
    items: list[dict[str, Any]] = []
    for index, (href, label) in enumerate(anchors):
        items.append(
            {
                "url": href,
                "title": label,
                "snippet": snippets[index] if index < len(snippets) else "",
            }
        )
    return _results_from_items(items, "duckduckgo", limit)


def parse_searx_json(body: str, limit: int = 5) -> list[dict[str, str]]:
    try:
        data = json.loads(body or "{}")
    except json.JSONDecodeError:
        return []
    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list):
        return []
    rows = [
        {
            "title": item.get("title"),
            "url": item.get("url"),
            "snippet": item.get("content") or item.get("snippet"),
        }
        for item in raw_results
        if isinstance(item, dict)
    ]
    return _results_from_items(rows, "custom", limit)


def _error_result(query: str, error: str, attempts: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "query": query,
        "engine": extra.pop("engine", ""),
        "results": [],
        "error": error,
        "attempts": attempts,
        "fetched_at": now_iso(),
        **extra,
    }


async def web_search(query: str, max_results: int = 5) -> dict[str, Any]:
    """Search the live web and return title/url/snippet rows.

    Engines are tried in order: configured JSON endpoint, Bing RSS, DuckDuckGo
    HTML.  Every failed attempt is recorded; no result is synthesized.
    """
    query = re.sub(r"\s+", " ", str(query or "")).strip()
    limit = max(1, min(MAX_RESULTS, int(max_results or 5)))
    if not query:
        return _error_result("", "EMPTY_QUERY", [])
    if not enabled():
        return _error_result(query, "WEB_SEARCH_DISABLED", [], detail="BOARDBLOCKS_WEB_SEARCH=0")

    attempts: list[dict[str, Any]] = []
    engines: list[str] = []
    custom = _configured_endpoint()
    selected = _configured_engine()
    if custom:
        engines.append("custom")
    if selected == "bing":
        engines.append("bing")
    elif selected == "ddg":
        engines.append("ddg")
    else:
        engines.extend(["bing", "ddg"])

    for engine in engines:
        try:
            if engine == "custom":
                status, body = await _fetch_text(custom, {"q": query, "format": "json"})
                if status >= 400:
                    attempts.append({"engine": "custom", "status": status, "error": "HTTP_ERROR"})
                    continue
                results = parse_searx_json(body, limit)
            elif engine == "bing":
                status, body = await _fetch_text(
                    BING_RSS_URL, {"q": query, "format": "rss", "count": limit}
                )
                if status >= 400:
                    attempts.append({"engine": "bing", "status": status, "error": "HTTP_ERROR"})
                    continue
                results = parse_bing_rss(body, limit)
            else:
                status, body = await _fetch_text(DDG_HTML_URL, {"q": query})
                if status >= 400:
                    attempts.append({"engine": "ddg", "status": status, "error": "HTTP_ERROR"})
                    continue
                results = parse_ddg_html(body, limit)
        except Exception as exc:  # noqa: BLE001 - surfaced, never hidden
            attempts.append({"engine": engine, "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
            continue
        attempts.append({"engine": engine, "status": status, "count": len(results)})
        if results:
            return {
                "ok": True,
                "query": query,
                "engine": engine,
                "results": results,
                "error": "",
                "attempts": attempts,
                "fetched_at": now_iso(),
            }

    return _error_result(
        query,
        "NO_RESULTS" if attempts and all("count" in item for item in attempts) else "SEARCH_UNAVAILABLE",
        attempts,
        detail="所有搜索端点都失败或没有结果；未伪造任何 URL。",
    )


async def search_many(queries: list[str], max_results: int = 5) -> dict[str, Any]:
    """Run up to ``MAX_QUERIES`` independent searches and merge the results."""
    cleaned: list[str] = []
    for raw in queries or []:
        query = re.sub(r"\s+", " ", str(raw or "")).strip()
        if query and query not in cleaned:
            cleaned.append(query)
    cleaned = cleaned[:MAX_QUERIES]
    if not cleaned:
        return {"ok": False, "queries": [], "results": [], "errors": ["EMPTY_QUERY"], "fetched_at": now_iso()}

    fetched = await asyncio.gather(
        *(web_search(query, max_results) for query in cleaned),
        return_exceptions=True,
    )
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    errors: list[str] = []
    per_query: list[dict[str, Any]] = []
    for query, item in zip(cleaned, fetched):
        if isinstance(item, BaseException):
            errors.append(f"{query}: {type(item).__name__}: {item}")
            continue
        per_query.append(
            {
                "query": query,
                "ok": bool(item.get("ok")),
                "engine": item.get("engine", ""),
                "error": item.get("error", ""),
                "count": len(item.get("results") or []),
            }
        )
        if not item.get("ok"):
            errors.append(f"{query}: {item.get('error') or 'SEARCH_FAILED'}")
            continue
        for row in item.get("results") or []:
            url = row.get("url") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            rows.append(row)
    return {
        "ok": bool(rows),
        "queries": per_query,
        "results": rows,
        "errors": errors,
        "error": "" if rows else (errors[0] if errors else "SEARCH_UNAVAILABLE"),
        "fetched_at": now_iso(),
    }


def evidence_block(results: list[dict[str, Any]], limit: int = 12, max_chars: int = 6000) -> str:
    """Render real search rows as prompt evidence with explicit URLs."""
    lines: list[str] = []
    used = 0
    for index, row in enumerate((results or [])[:limit], start=1):
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        snippet = str(row.get("snippet") or "").strip()
        if not url:
            continue
        line = f"[{index}] {title}\nURL: {url}\n{('摘要: ' + snippet) if snippet else ''}".strip()
        if used + len(line) > max_chars:
            break
        used += len(line)
        lines.append(line)
    return "\n\n".join(lines)
