"""Server-Sent Events for real agent progress.

The backend is the only source of truth for what the agent is doing.  A run is
started in a background task and publishes genuine events here (stage changes,
model tokens, completed messages, produced artifacts, terminal state); the SSE
endpoints are thin readers and never invent progress.

Event contract (``event:`` name, JSON ``data:``)::

    status    {stage, stage_title, status, detail, agent, running, at}
    token     {text, agent, model}
    message   {message, stage?}
    artifact  {stage, artifact:{id,name,kind,note}}
    done      {project:{id,status,running,current_stage}, stats}
    error     {message, error, stage?}

Every event also carries a monotonically increasing ``seq`` and an ``at``
timestamp.  Reconnecting clients can ask for ``?since=<seq>``.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, AsyncIterator

EVENT_TYPES = ("status", "token", "message", "artifact", "done", "error")
TERMINAL_EVENTS = ("done", "error")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def encode(event: dict[str, Any]) -> str:
    """Encode one event as an SSE frame.

    ``json.dumps`` escapes newlines inside strings, so a frame is always a
    single ``data:`` line even for Markdown model output.
    """
    etype = str(event.get("type") or "status")
    seq = event.get("seq")
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    head = f"event: {etype}\n"
    if isinstance(seq, int) and seq > 0:
        head += f"id: {seq}\n"
    return head + f"data: {data}\n\n"


class EventBroker:
    """In-process pub/sub with a small replay buffer per project.

    Publishing happens on the application event loop (the run task and model
    stream are async).  Subscribers get their own unbounded queue so a slow SSE
    client never blocks the agent; the history buffer is bounded and only used
    for reconnect replay.
    """

    def __init__(self, history_limit: int = 500) -> None:
        self._history_limit = max(16, int(history_limit))
        self._history: dict[str, deque[dict[str, Any]]] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._seq: dict[str, int] = {}
        self._lock = threading.RLock()

    # -- sequence / history -------------------------------------------------

    def last_seq(self, project_id: str) -> int:
        with self._lock:
            return int(self._seq.get(project_id) or 0)

    def history(self, project_id: str, since: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            buffer = self._history.get(project_id)
            if not buffer:
                return []
            return [dict(item) for item in buffer if int(item.get("seq") or 0) > int(since or 0)]

    def reset(self, project_id: str | None = None) -> None:
        """Drop history (tests and explicit project reset).  Live queues stay."""
        with self._lock:
            if project_id is None:
                self._history.clear()
                self._seq.clear()
            else:
                self._history.pop(project_id, None)
                self._seq.pop(project_id, None)

    # -- publish ------------------------------------------------------------

    def publish(self, project_id: str, event: dict[str, Any]) -> dict[str, Any]:
        if not project_id:
            return {}
        payload = dict(event)
        etype = str(payload.get("type") or "status")
        if etype not in EVENT_TYPES:
            etype = "status"
        payload["type"] = etype
        payload.setdefault("at", now_iso())
        with self._lock:
            seq = int(self._seq.get(project_id) or 0) + 1
            self._seq[project_id] = seq
            payload["seq"] = seq
            buffer = self._history.setdefault(project_id, deque(maxlen=self._history_limit))
            buffer.append(payload)
            queues = list(self._subscribers.get(project_id) or ())
        for queue in queues:
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:  # pragma: no cover - unbounded queues
                pass
        return payload

    # -- subscribe ----------------------------------------------------------

    def subscribe(self, project_id: str, *, since: int | None = None) -> asyncio.Queue[dict[str, Any]]:
        """Create a subscriber.

        ``since=None`` starts at the next published event (used by
        ``message/stream`` so a previous run's tail is never replayed).
        ``since=<seq>`` first replays buffered events after that seq.
        """
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        with self._lock:
            current = int(self._seq.get(project_id) or 0)
            replay = self.history(project_id, since) if since is not None else []
            if since is not None and int(since) >= current:
                replay = []
            self._subscribers.setdefault(project_id, set()).add(queue)
        for item in replay:
            queue.put_nowait(item)
        return queue

    def unsubscribe(self, project_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            subscribers = self._subscribers.get(project_id)
            if subscribers is None:
                return
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(project_id, None)

    def subscriber_count(self, project_id: str) -> int:
        with self._lock:
            return len(self._subscribers.get(project_id) or ())

    # -- SSE generator ------------------------------------------------------

    async def sse(self, project_id: str, queue: asyncio.Queue[dict[str, Any]]) -> AsyncIterator[str]:
        """Yield encoded frames until a terminal event or task cancellation."""
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield encode(event)
                if event.get("type") in TERMINAL_EVENTS:
                    return
        finally:
            self.unsubscribe(project_id, queue)


broker = EventBroker()


def publish_status(
    project_id: str,
    *,
    stage: str,
    status: str,
    detail: str = "",
    stage_title: str = "",
    agent: dict[str, Any] | None = None,
    running: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": "status",
        "stage": stage,
        "stage_title": stage_title,
        "status": status,
        "detail": detail,
    }
    if agent:
        event["agent"] = dict(agent)
    if running is not None:
        event["running"] = bool(running)
    if extra:
        event.update(extra)
    return broker.publish(project_id, event)


def publish_message(project_id: str, message: dict[str, Any], *, stage: str = "") -> dict[str, Any]:
    event: dict[str, Any] = {"type": "message", "message": dict(message)}
    if stage:
        event["stage"] = stage
    return broker.publish(project_id, event)


def publish_token(
    project_id: str,
    text: str,
    *,
    agent: dict[str, Any] | None = None,
    model: str = "",
    stage: str = "",
) -> None:
    if not text:
        return
    event: dict[str, Any] = {"type": "token", "text": text, "model": model}
    if agent:
        event["agent"] = dict(agent)
    if stage:
        event["stage"] = stage
    broker.publish(project_id, event)


def publish_artifact(project_id: str, stage: str, artifact: dict[str, Any]) -> dict[str, Any]:
    return broker.publish(
        project_id,
        {
            "type": "artifact",
            "stage": stage,
            "artifact": {
                "id": artifact.get("id", ""),
                "name": artifact.get("name", ""),
                "kind": artifact.get("kind", ""),
                "note": artifact.get("note", ""),
            },
        },
    )


def publish_done(project_id: str, project: dict[str, Any] | None = None) -> dict[str, Any]:
    live = project or {}
    summary = {
        "id": live.get("id", project_id),
        "status": live.get("status", ""),
        "running": bool(live.get("running")),
        "current_stage": live.get("current_stage", ""),
        "name": live.get("name", ""),
    }
    return broker.publish(
        project_id,
        {"type": "done", "project": summary, "stats": dict(live.get("stats") or {})},
    )


def publish_error(project_id: str, message: str, *, error: str = "", stage: str = "") -> dict[str, Any]:
    event: dict[str, Any] = {"type": "error", "message": message, "error": error or message}
    if stage:
        event["stage"] = stage
    return broker.publish(project_id, event)
