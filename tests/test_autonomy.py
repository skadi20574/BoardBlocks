from __future__ import annotations

import asyncio
import time

import pytest

from app import agent, providers, store

SAMPLE = "智能浇花系统，STC89C52 LQFP，电容式土壤湿度，5V 1A 水泵，Type-C，CH340C"


@pytest.fixture
def api(client, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FOLDERS_FILE", tmp_path / "folders.json")
    return client


def _demo(monkeypatch) -> None:
    monkeypatch.setattr(providers, "_CONFIG", providers.ProviderConfig(provider="demo"))


def _real(monkeypatch) -> None:
    monkeypatch.setattr(
        providers,
        "_CONFIG",
        providers.ProviderConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            api_key="sk-test-not-used",
        ),
    )


def _create(api, description: str = "一个还没细化的开发板") -> dict:
    response = api.post(
        "/api/projects",
        json={"name": "未命名开发板", "mode": "beginner", "description": description},
    )
    assert response.status_code == 200
    return response.json()


def _wait_stopped(project_id: str, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        live = store.get_project(project_id)
        if live and not live.get("running"):
            return live
        time.sleep(0.02)
    raise AssertionError("background run did not settle")


def test_classify_design_description_as_run() -> None:
    intent = agent.classify_intent(SAMPLE, {"artifacts": {}})
    assert intent["action"] == "run"
    assert intent["design_score"] >= 2
    assert intent["autonomy"] == "auto"
    assert intent["reason"] in {"design_description", "draft_project_request"}


def test_classify_question_and_greeting_as_chat() -> None:
    project = {"artifacts": {"intake": [{"id": "requirements"}]}}
    question = agent.classify_intent("为什么选 CH340C，而不是 CP2102？", project)
    assert question["action"] == "chat"
    assert question["reason"] == "question"
    greeting = agent.classify_intent("你好", project)
    assert greeting["action"] == "chat"


def test_classify_user_granted_autonomy() -> None:
    project = {"artifacts": {"intake": [{"id": "requirements"}]}}
    intent = agent.classify_intent("你自己决定，实现功能就好，别问具体选型", project)
    assert intent["action"] == "run"
    assert intent["auto_decided"] is True
    assert intent["autonomy"] == "auto"


def test_classify_design_change_as_run() -> None:
    project = {"artifacts": {"intake": [{"id": "requirements"}]}}
    intent = agent.classify_intent("再加一个蜂鸣器报警", project)
    assert intent["action"] == "run"
    assert intent["reason"] == "design_change"


def test_apply_plan_records_assumptions_and_hard_and_soft_questions() -> None:
    spec = {
        "mcu": {},
        "io": [],
        "power": {"input": "USB-C 5V", "rails": []},
        "board": {"width": 50.0, "height": 50.0, "layers": 2},
    }
    data = {
        "mcu": {"part": "STC89C52RC", "manufacturer": "STC", "package": "LQFP-44", "supply": "5V"},
        "components": [
            {"ref": "U1", "mpn": "STC89C52RC", "package": "LQFP-44", "category": "MCU"},
            {"ref": "U2", "mpn": "CH340C", "package": "SOP-16", "category": "USB-UART"},
        ],
        "nets": [
            {"name": "5V", "pins": ["U1.VCC", "U2.VCC"]},
            {"name": "GND", "pins": ["U1.GND", "U2.GND"]},
            {"name": "TXD", "pins": ["U1.P3.1", "U2.TXD"]},
        ],
        "assumptions": [{"decision": "USB-UART 用 CH340C", "reason": "5V 系统常用", "risk": "需核对驱动"}],
        "blocking_questions": [
            {"question": "水泵 1A 是否由 USB-C 供电？", "why_blocking": "可能超过连接器/线缆能力", "severity": "hard"},
            {"question": "阻容用 0603 还是 0805？", "why_blocking": "封装偏好", "severity": "soft", "default": "0603"},
        ],
        "autonomy": "auto",
    }
    spec, accepted = agent.apply_plan(spec, data)
    decisions = [item["decision"] for item in spec["assumptions"]]
    assert "USB-UART 用 CH340C" in decisions
    assert "0603" in decisions
    assert len(spec["blocking_questions"]) == 1
    assert spec["blocking_questions"][0]["severity"] == "hard"
    assert "USB-C" in spec["blocking_questions"][0]["question"]
    assert spec["review_status"] == "NEEDS_REVIEW"
    assert {row["ref"] for row in spec["selection_review"]} == {"U1", "U2"}
    assert spec["autonomy"] == "auto"
    assert any(item.startswith("assumptions=") for item in accepted)


def test_message_triggers_run_and_never_claims_local_control(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api)
    calls: list[tuple[str, str | None]] = []

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        live = store.get_project(project_id)
        calls.append((project_id, until_stage))
        live["running"] = False
        live["status"] = "done"
        live["current_stage"] = until_stage or "schematic"
        store.save_project(live)

    monkeypatch.setattr("app.main._run_project", fake_run)
    response = api.post(f"/api/projects/{project['id']}/message", json={"text": SAMPLE})
    assert response.status_code == 200
    body = response.json()
    assert body["started"] is True
    assert body["intent"]["action"] == "run"
    assert body["provider_label"] == "demo"

    live = _wait_stopped(project["id"])
    assert calls and calls[0] == (project["id"], "schematic")
    # The design description was merged into the existing project instead of
    # creating a new project or wiping requirements.
    assert "智能浇花系统" in live["description"]
    assert live["id"] == project["id"]
    messages = live["messages"]
    assert any(m["role"] == "user" and m["content"] == SAMPLE for m in messages)
    ack = next(m for m in messages if m.get("kind") == "ack")
    assert ack["provider"] == "demo"
    assert "Demo 模式" in ack["content"]
    joined = "\n".join(str(m.get("content") or "") for m in messages)
    assert "local control" not in joined.lower()
    assert "本地控制指令" not in joined
    assert "不消耗模型 token" not in joined


def test_message_uses_real_provider_label_when_configured(api, monkeypatch) -> None:
    _real(monkeypatch)
    project = _create(api)
    assert project["demo"] is False
    assert project["demo_mode"] is False

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        live = store.get_project(project_id)
        live["running"] = False
        live["status"] = "done"
        store.save_project(live)

    monkeypatch.setattr("app.main._run_project", fake_run)
    response = api.post(f"/api/projects/{project['id']}/message", json={"text": "开始生成方案"})
    body = response.json()
    assert body["started"] is True
    assert body["demo_mode"] is False
    # No canned "收到/我会先..." acknowledgement.  The first visible content
    # must be the model's own streamed answer; in this mocked run there is no
    # model reply, so there must be no synthetic ack message at all.
    acks = [m for m in store.get_project(project["id"])["messages"] if m.get("kind") == "ack"]
    assert acks == []


def test_message_reuses_existing_project_artifacts(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api, description="旧需求：ESP32-S3 环境监测")
    live = store.get_project(project["id"])
    live["artifacts"] = {"intake": [{"id": "requirements", "name": "requirements.json"}]}
    live["messages"] = [{"role": "assistant", "content": "旧消息", "at": "2026-01-01T00:00:00+08:00"}]
    store.save_project(live)

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        captured["artifacts"] = store.get_project(project_id)["artifacts"]
        captured["messages"] = list(store.get_project(project_id)["messages"])
        final = store.get_project(project_id)
        final["running"] = False
        final["status"] = "done"
        store.save_project(final)

    captured: dict = {}
    monkeypatch.setattr("app.main._run_project", fake_run)
    api.post(f"/api/projects/{project['id']}/message", json={"text": SAMPLE})
    _wait_stopped(project["id"])
    assert captured["artifacts"] == {"intake": [{"id": "requirements", "name": "requirements.json"}]}
    assert any(m.get("content") == "旧消息" for m in captured["messages"])


def test_design_change_message_merges_new_requirement(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api, description="ESP32-S3 最小系统")

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        live = store.get_project(project_id)
        live["running"] = False
        live["status"] = "done"
        store.save_project(live)

    monkeypatch.setattr("app.main._run_project", fake_run)
    response = api.post(f"/api/projects/{project['id']}/message", json={"text": "再加一个蜂鸣器报警"})
    assert response.json()["started"] is True
    live = _wait_stopped(project["id"])
    assert "蜂鸣器" in live["description"]


def test_chat_message_calls_real_provider_not_demo(api, monkeypatch) -> None:
    _real(monkeypatch)
    project = _create(api)
    calls: list[list[dict[str, str]]] = []

    async def fake_chat(messages, project_data, system_prompt=None):
        calls.append(messages)
        return "CH340C 便宜且驱动成熟；CP2102 也可以，但默认用 CH340C。", "deepseek:deepseek-chat", {
            "tokens": 12,
            "tok_per_s": 3.0,
            "cache_hit": None,
            "model": "deepseek-chat",
            "streaming": False,
        }

    monkeypatch.setattr(providers, "chat", fake_chat)
    response = api.post(f"/api/projects/{project['id']}/message", json={"text": "为什么选 CH340C？"})
    body = response.json()
    assert body["started"] is False
    assert calls, "real provider chat must be called"
    assistant = [m for m in body["messages"] if m["role"] == "assistant"][-1]
    assert assistant["provider"] == "deepseek:deepseek-chat"
    assert assistant["content"].startswith("CH340C")


def test_plan_uses_real_web_search_evidence(monkeypatch) -> None:
    _real(monkeypatch)
    calls: list[str] = []
    first = {
        "mcu": {"part": "STC89C52RC", "package": "LQFP-44", "supply": "5V"},
        "components": [{"ref": "U1", "mpn": "STC89C52RC", "package": "LQFP-44", "category": "MCU"}],
        "nets": [{"name": "5V", "pins": ["U1.VCC", "U1.VCC2"]}],
        "web_queries": ["STC89C52RC datasheet pdf"],
    }
    refined = {
        **first,
        "mcu": {**first["mcu"], "datasheet_url": "https://example.com/stc89c52.pdf"},
        "web_queries": [],
    }

    async def fake_complete(system_prompt, user_prompt, on_token=None):
        calls.append(user_prompt)
        return (refined if len(calls) > 1 else first), "deepseek:deepseek-chat", {
            "tokens": 10,
            "model": "deepseek-chat",
            # The primary call is streamed, the evidence-refinement call is not.
            "streaming": len(calls) == 1,
        }

    async def fake_search(queries, max_results=5):
        return {
            "ok": True,
            "queries": [{"query": queries[0], "ok": True, "engine": "bing", "count": 1}],
            "results": [
                {
                    "title": "STC89C52RC datasheet",
                    "url": "https://example.com/stc89c52.pdf",
                    "snippet": "LQFP-44 5V 8051",
                    "engine": "bing",
                }
            ],
            "errors": [],
            "fetched_at": "2026-01-01T00:00:00+08:00",
        }

    monkeypatch.setattr(providers, "complete_json", fake_complete)
    monkeypatch.setattr(agent.tools_web, "search_many", fake_search)
    data, meta = asyncio.run(agent.plan({"description": SAMPLE, "spec": {}}))
    assert len(calls) == 2
    assert "https://example.com/stc89c52.pdf" in calls[1]
    assert data["mcu"]["datasheet_url"] == "https://example.com/stc89c52.pdf"
    assert meta["web_search"]["ok"] is True
    assert meta["web_refined"] is True
    assert meta["streaming"] is True
    assert meta["web_refined_streaming"] is False


def test_plan_survives_web_search_failure(monkeypatch) -> None:
    _real(monkeypatch)
    first = {
        "mcu": {"part": "STC89C52RC", "package": "LQFP-44", "supply": "5V"},
        "web_queries": ["STC89C52RC datasheet pdf"],
    }

    async def fake_complete(system_prompt, user_prompt, on_token=None):
        return first, "deepseek:deepseek-chat", {"model": "deepseek-chat"}

    async def failing_search(queries, max_results=5):
        return {
            "ok": False,
            "queries": [],
            "results": [],
            "errors": ["NO_RESULTS"],
            "error": "SEARCH_UNAVAILABLE",
            "fetched_at": "2026-01-01T00:00:00+08:00",
        }

    monkeypatch.setattr(providers, "complete_json", fake_complete)
    monkeypatch.setattr(agent.tools_web, "search_many", failing_search)
    data, meta = asyncio.run(agent.plan({"description": SAMPLE, "spec": {}}))
    assert data["mcu"]["part"] == "STC89C52RC"
    assert meta["web_search"]["ok"] is False
    assert meta["web_search"]["error"] == "SEARCH_UNAVAILABLE"
    assert "web_refined" not in meta
