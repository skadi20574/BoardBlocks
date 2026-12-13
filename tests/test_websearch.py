from __future__ import annotations

import asyncio
import json

from app import tools_web

BING_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
  <item>
    <title>STC89C52RC Datasheet (PDF)</title>
    <link>https://example.com/stc89c52rc.pdf</link>
    <description>STC89C52RC 8051 MCU, LQFP-44, 5V supply.</description>
  </item>
  <item>
    <title>STC89C52RC product page</title>
    <link>https://example.com/stc89c52rc</link>
    <description>Official product overview.</description>
  </item>
</channel></rss>
"""

DDG_HTML = """
<html><body>
<div class="result results_links">
  <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fddr-routing.pdf">DDR routing rules</a>
  <div class="result__snippet">Length matching and impedance rules for DDR3/DDR4.</div>
</div>
</body></html>
"""


def test_parse_bing_rss() -> None:
    rows = tools_web.parse_bing_rss(BING_RSS, limit=5)
    assert [row["url"] for row in rows] == [
        "https://example.com/stc89c52rc.pdf",
        "https://example.com/stc89c52rc",
    ]
    assert rows[0]["engine"] == "bing"
    assert "LQFP-44" in rows[0]["snippet"]


def test_parse_ddg_html_unwraps_redirect() -> None:
    rows = tools_web.parse_ddg_html(DDG_HTML, limit=5)
    assert rows[0]["url"] == "https://example.org/ddr-routing.pdf"
    assert rows[0]["title"] == "DDR routing rules"
    assert "impedance" in rows[0]["snippet"]


def test_parse_searx_json() -> None:
    rows = tools_web.parse_searx_json(
        json.dumps({"results": [{"title": "AO3400 datasheet", "url": "https://example.net/ao3400.pdf", "content": "N-MOS"}]})
    )
    assert rows[0]["url"] == "https://example.net/ao3400.pdf"
    assert rows[0]["engine"] == "custom"


def test_web_search_returns_real_url(monkeypatch) -> None:
    async def fake_fetch(url, params=None):
        return 200, BING_RSS

    monkeypatch.setattr(tools_web, "_fetch_text", fake_fetch)
    result = asyncio.run(tools_web.web_search("STC89C52RC datasheet", 3))
    assert result["ok"] is True
    assert result["engine"] == "bing"
    assert result["results"][0]["url"] == "https://example.com/stc89c52rc.pdf"
    assert result["attempts"][0]["count"] == 2


def test_web_search_failure_is_structured_not_fabricated(monkeypatch) -> None:
    async def failing_fetch(url, params=None):
        return 503, "service unavailable"

    monkeypatch.setattr(tools_web, "_fetch_text", failing_fetch)
    result = asyncio.run(tools_web.web_search("some query", 3))
    assert result["ok"] is False
    assert result["results"] == []
    assert result["error"] == "SEARCH_UNAVAILABLE"
    assert {item["engine"] for item in result["attempts"]} == {"bing", "ddg"}


def test_web_search_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setenv("BOARDBLOCKS_WEB_SEARCH", "0")
    result = asyncio.run(tools_web.web_search("anything"))
    assert result["ok"] is False
    assert result["error"] == "WEB_SEARCH_DISABLED"


def test_web_search_custom_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("BOARDBLOCKS_SEARCH_URL", "https://search.local/search")

    async def fake_fetch(url, params=None):
        assert url == "https://search.local/search"
        assert params["q"] == "PCF8591 datasheet"
        return 200, json.dumps(
            {"results": [{"title": "PCF8591", "url": "https://example.com/pcf8591.pdf", "content": "8-bit ADC/DAC"}]}
        )

    monkeypatch.setattr(tools_web, "_fetch_text", fake_fetch)
    result = asyncio.run(tools_web.web_search("PCF8591 datasheet"))
    assert result["ok"] is True
    assert result["engine"] == "custom"
    assert result["results"][0]["url"] == "https://example.com/pcf8591.pdf"


def test_search_many_dedupes_and_reports_errors(monkeypatch) -> None:
    async def fake_search(query, max_results=5):
        if query == "bad":
            return {"ok": False, "query": query, "results": [], "error": "SEARCH_UNAVAILABLE", "attempts": []}
        return {
            "ok": True,
            "query": query,
            "engine": "bing",
            "results": [
                {"title": "shared", "url": "https://example.com/shared", "snippet": "x", "engine": "bing"},
                {"title": query, "url": f"https://example.com/{query}", "snippet": "y", "engine": "bing"},
            ],
            "attempts": [],
        }

    monkeypatch.setattr(tools_web, "web_search", fake_search)
    result = asyncio.run(tools_web.search_many(["one", "two", "bad"]))
    urls = [row["url"] for row in result["results"]]
    assert urls.count("https://example.com/shared") == 1
    assert "https://example.com/one" in urls
    assert "https://example.com/two" in urls
    assert any("bad" in error for error in result["errors"])


def test_evidence_block_keeps_urls() -> None:
    block = tools_web.evidence_block(
        [{"title": "Datasheet", "url": "https://example.com/a.pdf", "snippet": "5V"}]
    )
    assert "https://example.com/a.pdf" in block
    assert "Datasheet" in block
