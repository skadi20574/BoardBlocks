from __future__ import annotations

import json

import pytest

from app import providers, streaming, store


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in (text or "").split("\n\n"):
        event_type = ""
        data: dict = {}
        for line in block.splitlines():
            if line.startswith("event: "):
                event_type = line[len("event: ") :].strip()
            elif line.startswith("data: "):
                try:
                    data = json.loads(line[len("data: ") :])
                except json.JSONDecodeError:
                    data = {}
        if event_type and data:
            events.append((event_type, data))
    return events


def _demo(monkeypatch) -> None:
    monkeypatch.setattr(providers, "_CONFIG", providers.ProviderConfig(provider="demo"))


@pytest.fixture
def api(client, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FOLDERS_FILE", tmp_path / "folders.json")
    return client


def _create(api) -> dict:
    return api.post(
        "/api/projects",
        json={"name": "流式项目", "mode": "beginner", "description": "ESP32-S3 最小系统"},
    ).json()


def test_broker_sequence_history_and_replay() -> None:
    broker = streaming.EventBroker()
    first = broker.publish("prj", {"type": "status", "stage": "intake"})
    second = broker.publish("prj", {"type": "token", "text": "你好"})
    assert first["seq"] == 1
    assert second["seq"] == 2
    history = broker.history("prj", 0)
    assert [item["seq"] for item in history] == [1, 2]
    replay = broker.subscribe("prj", since=1)
    assert replay.get_nowait()["seq"] == 2
    broker.unsubscribe("prj", replay)


def test_encode_is_single_data_line() -> None:
    frame = streaming.encode({"type": "token", "seq": 3, "text": "第一行\n第二行"})
    assert frame.startswith("event: token\nid: 3\n")
    assert frame.count("data: ") == 1
    assert frame.endswith("\n\n")


def test_events_endpoint_replays_and_terminates(api) -> None:
    project = _create(api)
    streaming.broker.reset()
    streaming.publish_status(project["id"], stage="intake", status="running", detail="开始")
    streaming.publish_done(project["id"], project)
    response = api.get(f"/api/projects/{project['id']}/events?since=0")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(response.text)
    assert [kind for kind, _ in events] == ["status", "done"]
    assert events[0][1]["stage"] == "intake"
    assert events[-1][1]["type"] == "done"


def test_message_stream_emits_status_token_artifact_done(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api)

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        streaming.publish_status(
            project_id, stage="schematic", stage_title="原理图", status="running", detail="正在生成"
        )
        streaming.publish_token(project_id, "正在", agent={"id": "plan", "name": "规划 Agent", "role": "subagent"}, model="demo")
        streaming.publish_token(project_id, "规划", agent={"id": "plan", "name": "规划 Agent", "role": "subagent"}, model="demo")
        streaming.publish_artifact(project_id, "intake", {"id": "requirements", "name": "requirements.json", "kind": "json"})
        live = store.get_project(project_id)
        live["running"] = False
        live["status"] = "done"
        store.save_project(live)
        streaming.publish_done(project_id, live)

    monkeypatch.setattr("app.main._run_project", fake_run)
    with api.stream("POST", f"/api/projects/{project['id']}/message/stream", json={"text": "智能浇花系统，STC89C52 LQFP，电容式土壤湿度，5V 1A 水泵，Type-C，CH340C"}) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        body = "".join(response.iter_text())
    events = _parse_sse(body)
    kinds = [kind for kind, _ in events]
    assert "status" in kinds
    assert "token" in kinds
    assert "artifact" in kinds
    assert "message" in kinds
    assert kinds[-1] == "done"
    assert "".join(data["text"] for kind, data in events if kind == "token") == "正在规划"
    done = events[-1][1]
    assert done["type"] == "done"
    assert done["project"]["running"] is False


def test_chat_stream_uses_provider_tokens(api, monkeypatch) -> None:
    monkeypatch.setattr(
        providers,
        "_CONFIG",
        providers.ProviderConfig(provider="deepseek", model="deepseek-chat", api_key="sk-test"),
    )
    project = _create(api)

    async def fake_stream(messages, project_data, system_prompt=None):
        yield {"type": "token", "text": "CH340C "}
        yield {"type": "token", "text": "驱动成熟。"}
        yield {
            "type": "meta",
            "meta": {"tokens": 8, "model": "deepseek-chat", "streaming": True},
            "label": "deepseek:deepseek-chat",
        }

    monkeypatch.setattr(providers, "stream_chat", fake_stream)
    with api.stream("POST", f"/api/projects/{project['id']}/message/stream", json={"text": "为什么选 CH340C？"}) as response:
        body = "".join(response.iter_text())
    events = _parse_sse(body)
    tokens = [data["text"] for kind, data in events if kind == "token"]
    assert "".join(tokens) == "CH340C 驱动成熟。"
    message = next(data["message"] for kind, data in events if kind == "message" and data["message"]["role"] == "assistant")
    assert message["content"] == "CH340C 驱动成熟。"
    assert message["provider"] == "deepseek:deepseek-chat"
    assert events[-1][0] == "done"
    saved = store.get_project(project["id"])
    assert saved["messages"][-1]["content"] == "CH340C 驱动成熟。"
    assert saved["stats"]["tokens"] == 8


def test_run_endpoint_publishes_live_status(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api)

    async def fake_run(project_id: str, until_stage: str | None = None) -> None:
        streaming.publish_status(project_id, stage="intake", status="running", detail="正在规划")
        live = store.get_project(project_id)
        live["running"] = False
        live["status"] = "done"
        store.save_project(live)
        streaming.publish_done(project_id, live)

    monkeypatch.setattr("app.main._run_project", fake_run)
    response = api.post(f"/api/projects/{project['id']}/run", json={"rerun": True, "until": "schematic"})
    assert response.status_code == 200
    events_response = api.get(f"/api/projects/{project['id']}/events?since=0")
    events = _parse_sse(events_response.text)
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "status"
    assert kinds[-1] == "done"

    # /api/projects carries the same run state the SSE events conveyed.
    detail = api.get(f"/api/projects/{project['id']}").json()
    assert detail["running"] is False
    assert detail["status"] == "done"


def test_demo_chat_stream_is_labeled_demo(api, monkeypatch) -> None:
    _demo(monkeypatch)
    project = _create(api)
    with api.stream("POST", f"/api/projects/{project['id']}/message/stream", json={"text": "你好"}) as response:
        body = "".join(response.iter_text())
    events = _parse_sse(body)
    message = [data["message"] for kind, data in events if kind == "message"][-1]
    assert message["provider"] == "demo"
    assert "Demo" in message["content"] or "演示" in message["content"]
    joined = json.dumps(events, ensure_ascii=False)
    assert "local control" not in joined.lower()
