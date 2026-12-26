"""The loop's agent against the fake server: Ctrl+C, the final reply, progress."""

import io
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fake_opencode import IDLE, SESSION, STEP_START, FakeOpenCode

from relay.loop.agent import OpenCodeAgent
from relay.loop.progress import Progress
from relay.runtime.opencode import OpenCodeClient
from relay.runtime.session import SessionSpec

SPEC = SessionSpec(Path("/work/repo"), "implementer", "p", "m")


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def agent_for(
    handle: Callable[[httpx.Request], httpx.Response],
    shown: list[str],
    progress: Progress | None = None,
) -> OpenCodeAgent:
    client = OpenCodeClient("http://opencode.test", httpx.MockTransport(handle))
    agent = OpenCodeAgent(client, shown.append, progress)
    agent.start(SPEC)
    return agent


def interrupting(fake: FakeOpenCode) -> Callable[[httpx.Request], httpx.Response]:
    """The developer presses Ctrl+C while Relay waits for the first event."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/event":
            raise KeyboardInterrupt
        return fake.handle(request)

    return handle


def test_ctrl_c_interrupts_the_session_before_leaving() -> None:
    fake, shown = FakeOpenCode(), list[str]()

    with pytest.raises(KeyboardInterrupt):
        agent_for(interrupting(fake), shown).turn(SESSION, "go")

    assert fake.interrupted == [SESSION]
    assert shown == [f"  interrupted OpenCode session {SESSION}"]


def test_ctrl_c_says_when_the_session_could_not_be_interrupted() -> None:
    fake, shown = FakeOpenCode(), list[str]()
    fake.status_overrides[f"/api/session/{SESSION}/interrupt"] = 500

    with pytest.raises(KeyboardInterrupt):
        agent_for(interrupting(fake), shown).turn(SESSION, "go")

    assert "could not interrupt" in shown[0] and "still be editing" in shown[1]


def test_a_turn_returns_the_agents_reply() -> None:
    fake = FakeOpenCode()
    fake.messages = [{"id": "m", "content": [{"type": "text", "text": "Which file?"}]}]

    assert agent_for(fake.handle, []).turn(SESSION, "go").reply == "Which file?"


def test_a_turn_reports_its_tool_calls_and_last_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("relay.loop.progress.LIVE_SECONDS", 0.0)
    fake, stream = FakeOpenCode(), Terminal()
    fake.event_batches = [
        [
            STEP_START,
            ("session.tool.input.started", {"id": "c", "name": "edit"}),
            ("session.tool.called", {"id": "c", "input": {"path": "/work/repo/src/a.py"}}),
            ("session.tool.success", {"id": "c"}),
            IDLE,
        ]
    ]

    agent_for(fake.handle, [], Progress(stream)).turn(SESSION, "go")

    assert "0m00s, 1 tool call, last file: src/a.py" in stream.getvalue()
