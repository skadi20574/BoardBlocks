"""Playwright end-to-end checks for the DSH-style workbench, settings and the
per-project storage directory UI.

These tests launch a real uvicorn server with an isolated temporary data root
(``BOARDBLOCKS_DATA_DIR`` / ``BOARDBLOCKS_CONFIG_DIR``), so they never read or
write the user's real BoardBlocks projects or API keys.  The bundled Playwright
Chromium is not installed in this environment; the system Microsoft Edge channel
is used when available and the test skips (does not fail) when no browser exists.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SHOTS = REPO / "work" / "ui-verify" / "dsh-ui-storage"
BASE: dict[str, str] = {}

playwright = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
sync_playwright = playwright.sync_playwright


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api(path: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        f"{BASE['url']}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _wait_health(url: str, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=5) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.4)
    raise RuntimeError("BoardBlocks test server did not become healthy")


@pytest.fixture(scope="module")
def browser_session(tmp_path_factory):
    root = tmp_path_factory.mktemp("ui-server")
    data_dir = root / "data"
    config_dir = root / "config"
    data_dir.mkdir()
    config_dir.mkdir()
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "BOARDBLOCKS_DATA_DIR": str(data_dir),
        "BOARDBLOCKS_CONFIG_DIR": str(config_dir),
        "PYTHONPATH": str(REPO),
    }
    log = root / "server.log"
    with log.open("w", encoding="utf-8") as log_file:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(REPO),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_health(url)
            BASE["url"] = url
            BASE["data_dir"] = str(data_dir)
            BASE["root"] = str(root)
            with sync_playwright() as pw:
                browser = _launch(pw)
                context = browser.new_context(viewport={"width": 1600, "height": 1000}, locale="zh-CN")
                page = context.new_page()
                errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(f"{msg.type}: {msg.text}")
                    if msg.type == "error"
                    else None,
                )
                yield page, errors, console_errors
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
            try:
                SHOTS.mkdir(parents=True, exist_ok=True)
                (SHOTS / "server.log").write_text(
                    log.read_text(encoding="utf-8", errors="replace")[-20000:],
                    encoding="utf-8",
                )
            except OSError:
                pass
        if server.returncode not in (0, 1, None):
            tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"BoardBlocks test server crashed:\n{tail}")


def _launch(pw):
    last: Exception | None = None
    for kwargs in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
        try:
            return pw.chromium.launch(headless=True, **kwargs)
        except Exception as exc:  # noqa: BLE001 - report the first real reason
            last = exc
    pytest.skip(f"no Playwright Chromium/Edge browser available: {last}")


def _goto_workbench(page) -> None:
    page.goto(BASE["url"], wait_until="domcontentloaded")
    page.wait_for_selector("#reasoningSwitch button", timeout=45000)
    # init() auto-selects the most recent project after its /api promises
    # resolve; wait for the explicit readiness marker so tests never race it.
    page.wait_for_selector("html[data-app-ready='1']", timeout=45000)


def _write_rich_project() -> str:
    """Create a project file directly in the isolated data dir with markdown.

    It is written as a file (not via the API) so the server's in-process project
    cache cannot hide the assistant message; the temporary root keeps it fully
    isolated from real projects.
    """
    demo_file = Path(BASE["data_dir"]) / "projects" / "prj_demo_esp32s3.json"
    deadline = time.time() + 10
    while not demo_file.exists() and time.time() < deadline:
        time.sleep(0.2)
    project = json.loads(demo_file.read_text(encoding="utf-8"))
    project_id = "prj_uitest_rich"
    project["id"] = project_id
    project["name"] = "UI 排版验证板"
    project["messages"] = [
        {"role": "user", "content": "把电源和测试点讲清楚", "at": "2026-01-01T00:00:00"},
        {
            "role": "assistant",
            "provider": "demo",
            "agent": {"id": "main", "name": "BoardBlocks", "role": "main"},
            "at": "2026-01-01T00:00:01",
            "content": (
                "## 设计概览\n\n"
                "这块板以 **ESP32-S3** 为核心，电源从 USB-C 5V 进入。\n\n"
                "### 电源链路\n\n"
                "- USB-C 5V 输入，经保险丝与 TVS\n"
                "- 3.3V LDO 给 MCU 与传感器\n\n"
                "> 测试点默认开启：原理图 TP 位号、BOM TP 行、PCB 1 mm 单焊盘顶层 SMD。\n\n"
                "```python\n"
                "rails = [\"5V\", \"3V3\"]\n"
                "print(\", \".join(rails))\n"
                "```\n\n"
                "| 网络 | 电压 |\n| --- | --- |\n| VBUS | 5.0 V |\n| 3V3 | 3.3 V |\n\n"
                "### 结论\n\n"
                "已生成 2 页原理图，等待确认后进入 PCB。"
            ),
        },
        {
            "role": "assistant",
            "provider": "lceda-pro",
            "agent": {"id": "eda", "name": "嘉立创 EDA", "role": "tool"},
            "at": "2026-01-01T00:00:02",
            "content": "已放置 4 个符号并导出 2 页原理图 SVG，ERC 0 error。",
        },
    ]
    target = Path(BASE["data_dir"]) / "projects" / f"{project_id}.json"
    target.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    return project_id


def test_workbench_reasoning_notifications_and_settings(browser_session) -> None:
    page, errors, console_errors = browser_session
    SHOTS.mkdir(parents=True, exist_ok=True)
    _goto_workbench(page)

    # --- no page errors on the real workbench -------------------------------
    assert errors == [], f"pageerror: {errors}"
    assert console_errors == [], f"console errors: {console_errors}"

    # --- reasoning depth is switchable from the composer status bar --------
    assert page.locator("#settingsModal #reasoningSelect").count() == 0
    assert page.locator("#reasoningSwitch button").count() == 4
    assert page.locator("#reasoningSwitch button.active").inner_text().strip() == "Max"
    with page.expect_response(lambda r: "/api/settings/reasoning" in r.url and r.request.method == "POST") as info:
        page.locator('#reasoningSwitch button[data-effort="low"]').click()
    assert info.value.status == 200
    page.wait_for_timeout(250)
    assert page.locator("#reasoningSwitch button.active").inner_text().strip() == "Low"
    settings_now = _api("/api/settings")
    assert settings_now["reasoning_effort"] == "low"
    page.locator('#reasoningSwitch button[data-effort="max"]').click()
    page.wait_for_timeout(200)
    page.screenshot(path=str(SHOTS / "01-workbench-chat.png"), full_page=False)

    # --- rich assistant typography (heading / body / code / quote) --------
    project_id = _write_rich_project()
    page.evaluate("(id) => window.selectProject(id)", project_id)
    page.wait_for_selector(".msg.assistant .bubble.md h3", timeout=20000)
    hierarchy = page.evaluate(
        """() => {
            const bubble = document.querySelector('.msg.assistant .bubble.md');
            const size = (sel) => {
                const el = bubble.querySelector(sel);
                return el ? parseFloat(getComputedStyle(el).fontSize) : 0;
            };
            return {
              hasHeading: !!bubble.querySelector('h3'),
              hasParagraph: !!bubble.querySelector('p'),
              hasCode: !!bubble.querySelector('pre.md-code code'),
              hasQuote: !!bubble.querySelector('blockquote'),
              heading: size('h3'),
              body: size('p'),
              code: size('pre.md-code code'),
              quote: size('blockquote'),
              bubble: parseFloat(getComputedStyle(bubble).fontSize),
            };
        }"""
    )
    assert hierarchy["hasHeading"] and hierarchy["hasParagraph"]
    assert hierarchy["hasCode"] and hierarchy["hasQuote"]
    assert hierarchy["heading"] > hierarchy["body"] > hierarchy["code"], hierarchy
    page.locator(".chat-log").evaluate("(el) => { el.scrollTop = 0; }")
    page.screenshot(path=str(SHOTS / "02-chat-typography.png"))

    # --- tool calls and subagents are collapsed by default; the latest tool /
    #     subagent stays visible as a quiet one-line bar ---------------------
    assert page.locator("#agentStrip").is_visible()
    assert page.locator("#agentRows").is_hidden()
    assert "已放置" in page.locator("#agentGroupLatest").inner_text()
    assert "嘉立创 EDA" in (page.locator("#agentGroupToggle").get_attribute("title") or "")
    page.click("#agentGroupToggle")
    page.wait_for_timeout(150)
    assert page.locator("#agentRows").is_visible()
    assert page.locator(".agent-group-item").count() >= 1
    page.click("#agentGroupToggle")
    page.wait_for_timeout(120)
    assert page.locator("#agentRows").is_hidden()

    page.evaluate(
        """() => {
            window.recordToolTrace({detail: '正在放置符号 U1', agent: {id: 'eda', name: '嘉立创 EDA'}, stage_title: '原理图'});
            window.recordToolTrace({detail: '正在运行 ERC 检查', agent: {id: 'eda', name: '嘉立创 EDA'}, stage_title: '原理图'});
        }"""
    )
    page.wait_for_timeout(150)
    assert page.locator("#toolTrace").is_visible()
    assert page.locator("#toolTraceRows").is_hidden()
    assert "正在运行 ERC 检查" in page.locator("#toolTraceLatest").inner_text()
    assert page.locator("#toolTraceMeta").inner_text() == "×2"
    page.screenshot(path=str(SHOTS / "02b-tools-collapsed.png"))
    page.click("#toolTraceToggle")
    page.wait_for_timeout(150)
    assert page.locator("#toolTraceRows").is_visible()
    assert page.locator(".tool-trace-row").count() == 2
    page.screenshot(path=str(SHOTS / "02b2-tools-expanded.png"))
    page.click("#toolTraceToggle")
    page.wait_for_timeout(120)
    assert page.locator("#toolTraceRows").is_hidden()

    # --- streaming chat still works end to end (SSE tokens -> markdown) -----
    with page.expect_response(lambda r: r.url.endswith("/message/stream") and r.request.method == "POST") as stream_response:
        page.fill("#messageInput", "解释一下这块板的电源")
        page.click("#sendBtn")
    assert stream_response.value.status == 200
    page.wait_for_function(
        "() => !document.querySelector('#sendBtn').disabled && !document.querySelector('#streamAssistantBubble')",
        timeout=30000,
    )
    bubbles = page.locator(".msg.assistant .bubble.md")
    assert bubbles.count() >= 2
    assert len(page.locator(".chat-log").inner_text().strip()) > 20
    page.screenshot(path=str(SHOTS / "02c-streaming.png"))

    # --- same-type notifications merge instead of stacking -----------------
    page.evaluate("() => { window.toast('同一提示：索引已刷新', 'info'); window.toast('同一提示：索引已刷新', 'info'); window.toast('同一提示：索引已刷新', 'info'); }")
    page.wait_for_timeout(250)
    counters = page.locator(".notice-card .notice-count")
    assert counters.count() >= 1, "no merged notification counter rendered"
    merged_text = counters.first.inner_text()
    assert merged_text.strip() == "×3", merged_text
    notice_cards = page.locator(".notice-card").count()
    assert notice_cards <= 5, f"notice stack grew to {notice_cards} cards"
    # The top strip must never cover the topbar action buttons.
    stack_box = page.locator("#noticeStack").bounding_box() or {}
    actions_box = page.locator("#projectSettingsBtn").bounding_box() or {}
    assert stack_box.get("height", 0) <= 26, stack_box
    assert actions_box.get("y", 0) >= stack_box.get("height", 0), (stack_box, actions_box)
    # Opening the merged detail shows a floating card below the topbar, not a
    # full-width bar over the primary actions.
    page.locator("[data-notice-detail]").first.click()
    page.wait_for_timeout(220)
    detail = page.locator("#noticeDetail")
    assert detail.is_visible()
    detail_box = detail.bounding_box() or {}
    assert detail_box.get("y", 0) >= 74, detail_box
    assert detail_box.get("width", 9999) < 700, detail_box
    send_box = page.locator("#sendBtn").bounding_box() or {}
    assert (detail_box.get("y", 0) + detail_box.get("height", 0)) < send_box.get("y", 10000), (detail_box, send_box)
    page.screenshot(path=str(SHOTS / "03-notifications-merged.png"))
    page.locator("#noticeDetailClose").click()
    page.wait_for_timeout(150)

    # --- settings modal: design rules, reasoning removed -------------------
    page.click("#settingsBtn")
    page.wait_for_selector("#settingsModal:not([hidden])")
    assert page.locator("#settingsModal #reasoningSelect").count() == 0
    assert page.locator("#settingsModal .switch-row").count() == 4
    assert page.locator("#designTestPoints").is_checked()
    page.evaluate("() => document.querySelector('#designSixLayers').click()")
    with page.expect_response(lambda r: "/api/settings/design" in r.url and r.request.method == "POST") as design_info:
        page.click("#saveSettingsBtn")
    assert design_info.value.status == 200
    page.wait_for_timeout(300)
    design = _api("/api/settings")["design"]
    assert design["allow_six_layers"] is True
    assert design["allow_test_points"] is True
    page.click("#settingsBtn")
    page.wait_for_selector("#settingsModal:not([hidden])")
    assert page.locator("#designSixLayers").is_checked()
    page.screenshot(path=str(SHOTS / "04-settings-design-rules.png"))
    page.click('#settingsModal [data-close="settingsModal"]')
    page.wait_for_timeout(150)

    # --- theme toggle still works (dark <-> light) -------------------------
    page.click("#themeToggle")
    page.wait_for_timeout(250)
    assert page.evaluate("() => document.documentElement.dataset.theme") == "light"
    page.screenshot(path=str(SHOTS / "05-light-theme.png"))
    page.click("#themeToggle")
    page.wait_for_timeout(200)
    assert page.evaluate("() => document.documentElement.dataset.theme") == "dark"

    assert errors == [], f"pageerror after interactions: {errors}"
    assert console_errors == [], f"console errors after interactions: {console_errors}"


def test_project_storage_path_ui(browser_session) -> None:
    page, errors, console_errors = browser_session
    SHOTS.mkdir(parents=True, exist_ok=True)
    _goto_workbench(page)

    # Restore global defaults so this test does not depend on the previous
    # test's design-rule changes.
    _api(
        "/api/settings/design",
        method="POST",
        payload={
            "allow_six_layers": False,
            "allow_blind_buried_vias": False,
            "allow_stamp_holes_panelization": False,
            "allow_test_points": True,
        },
    )
    # The new-project dialog exposes the optional storage directory field.
    page.click("#newProjectBtn")
    page.wait_for_selector("#projectModal:not([hidden])")
    assert page.locator("#newStorageDir").count() == 1
    assert page.locator("#newStorageDir").is_visible()
    page.click('#projectModal [data-close="projectModal"]')
    page.wait_for_timeout(120)

    created = _api(
        "/api/projects",
        method="POST",
        payload={"name": "UI 存储路径项目", "mode": "beginner", "description": "ESP32-S3 最小系统板"},
    )
    project_id = created["id"]
    assert created["project_storage"]["custom"] is False
    page.evaluate("(id) => window.selectProject(id)", project_id)
    page.wait_for_function(
        "(name) => document.querySelector('#projectCurrentName').textContent === name",
        arg="UI 存储路径项目",
        timeout=20000,
    )

    target = Path(BASE["root"]) / "user_boards" / "ui-project"
    page.click("#projectSettingsBtn")
    page.wait_for_selector("#projectSettingsModal:not([hidden])")
    page.fill("#projectStoragePath", "relative/not-allowed")
    page.click("#saveProjectSettingsBtn")
    # Wait for the rejected request to finish and the save button to be usable
    # again before the next click: a fixed timeout is flaky on a loaded machine.
    page.wait_for_selector("#projectStorageError:not([hidden])", timeout=20000)
    assert "NOT_ABSOLUTE" in page.locator("#projectStorageError").inner_text()
    page.wait_for_function("() => !document.querySelector('#saveProjectSettingsBtn').disabled", timeout=20000)
    page.screenshot(path=str(SHOTS / "06-project-storage-invalid.png"))
    # The 422 was the expected response to an illegal path; Chromium logs every
    # failed fetch as a console error, so drop that one entry before the final
    # "no console errors" assertion.
    console_errors.clear()

    page.fill("#projectStoragePath", str(target))
    assert page.locator("#projectStorageMigrate").is_checked()
    page.wait_for_function("() => !document.querySelector('#saveProjectSettingsBtn').disabled", timeout=20000)
    with page.expect_response(lambda r: f"/api/projects/{project_id}/storage" in r.url) as storage_info:
        page.click("#saveProjectSettingsBtn")
    assert storage_info.value.status == 200, storage_info.value.text()
    page.wait_for_timeout(500)
    assert not page.locator("#projectSettingsModal").is_visible()
    stored = _api(f"/api/projects/{project_id}")
    storage = stored["project_storage"]
    assert storage["custom"] is True
    assert Path(storage["dir"]) == target.resolve()
    assert (target / "project.json").is_file()
    assert (target / "uploads").is_dir()
    assert (target / "eda").is_dir()
    assert (target / "eda").resolve() == Path(stored["project_storage"]["eda_dir"]).resolve()
    assert stored["pcb_options"]["allow_test_points"] is True

    page.click("#projectSettingsBtn")
    page.wait_for_selector("#projectSettingsModal:not([hidden])")
    assert page.input_value("#projectStoragePath") == str(target.resolve())
    paths_text = page.locator("#projectStoragePaths").inner_text()
    assert "project.json" in paths_text
    assert "上传文件" in paths_text
    page.screenshot(path=str(SHOTS / "07-project-storage-paths.png"))
    page.click('#projectSettingsModal [data-close="projectSettingsModal"]')

    # Per-project design rules roundtrip through the same modal.
    page.click("#projectSettingsBtn")
    page.wait_for_selector("#projectSettingsModal:not([hidden])")
    page.evaluate("() => document.querySelector('#projectAllowSixLayers').click()")
    page.evaluate("() => document.querySelector('#projectAllowTestPoints').click()")
    with page.expect_response(lambda r: f"/api/projects/{project_id}/pcb-options" in r.url) as options_info:
        page.click("#saveProjectSettingsBtn")
    assert options_info.value.status == 200
    page.wait_for_selector("#projectSettingsModal", state="hidden", timeout=20000)
    refreshed = _api(f"/api/projects/{project_id}")
    assert refreshed["pcb_options"]["allow_six_layers"] is True
    assert refreshed["pcb_options"]["allow_test_points"] is False

    assert errors == [], f"pageerror: {errors}"
    assert console_errors == [], f"console errors: {console_errors}"
