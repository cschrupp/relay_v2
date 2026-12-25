"""Nobody answers a session Relay runs: no questions, no permission prompts, no endless wait."""

from typing import Any

import pytest
from fake_opencode import IDLE, SESSION, STEP_START, FakeOpenCode
from test_runtime_opencode import SPEC

from relay.runtime.opencode import OpenCodeClient, SessionEvent

ASKED = {"id": "per_1", "sessionID": SESSION, "action": "read", "resources": [".env"]}
FORM = {"id": "frm_1", "sessionID": "ses_child", "title": "Questions"}


@pytest.fixture
def fake() -> FakeOpenCode:
    return FakeOpenCode()


def run(fake: FakeOpenCode, **options: float) -> list[SessionEvent]:
    client = OpenCodeClient("http://opencode.test", fake.transport(), **options)
    client.create_session(SPEC)
    return list(client.run(SESSION, "go"))


def message(status: str | None, text: str = "", id: str = "msg_1") -> dict[str, Any]:
    tool = [{"type": "tool", "name": "shell", "state": {"status": status}}] if status else []
    return {"id": id, "type": "assistant", "content": [*tool, {"type": "text", "text": text}]}


def errors(events: list[SessionEvent]) -> list[str]:
    return [e.data["error"]["data"]["message"] for e in events if e.type == "session.error"]


def test_a_session_is_created_without_the_question_and_subagent_tools(fake: FakeOpenCode) -> None:
    run(fake)

    [body] = fake.bodies("/api/session")
    assert body["permissions"] == [
        {"action": "question", "resource": "*", "effect": "deny"},
        {"action": "subagent", "resource": "*", "effect": "deny"},
    ]


def test_a_permission_request_is_refused_as_soon_as_it_is_raised(fake: FakeOpenCode) -> None:
    fake.permissions = [ASKED]
    fake.event_batches = [[STEP_START, ("permission.asked", ASKED), IDLE]]

    events = run(fake)

    [reply] = fake.bodies(f"/api/session/{SESSION}/permission/per_1/reply")
    assert reply["decision"] == "reject" and "final reply" in reply["message"]
    assert [e.data for e in events if e.type == "session.refused"] == [
        {"message": "permission: read .env"}
    ]


def test_a_subagents_form_is_cancelled(fake: FakeOpenCode) -> None:
    fake.forms = [FORM]
    fake.event_batches = [[STEP_START, ("form.created", {"sessionID": None, "form": FORM}), IDLE]]

    run(fake)

    assert "DELETE /api/session/ses_child/form/frm_1" in fake.paths()


def test_a_request_whose_event_was_lost_is_refused_at_the_next_check(fake: FakeOpenCode) -> None:
    fake.permissions = [ASKED]
    fake.event_batches = [[STEP_START], [IDLE]]
    fake.busy_checks = 1

    run(fake)

    assert fake.permissions == []


def test_a_silent_session_is_interrupted_with_the_reason(fake: FakeOpenCode) -> None:
    fake.event_batches = [[STEP_START]]
    fake.busy_checks = 10**6

    events = run(fake, quiet_seconds=0.06)

    assert errors(events) == ["no OpenCode events for 0.001 minutes; interrupted"]
    assert fake.interrupted == [SESSION]


def test_a_session_silent_from_the_start_ends_the_turn_too(fake: FakeOpenCode) -> None:
    fake.event_batches = []
    fake.busy_checks = 10**6

    assert len(errors(run(fake, quiet_seconds=0.0))) == 1


def test_a_long_tool_call_is_not_cut_off(fake: FakeOpenCode) -> None:
    fake.event_batches = [[STEP_START], [], [], [IDLE]]
    fake.busy_checks = 3
    fake.messages = [message("running")]

    events = run(fake, quiet_seconds=0.0)

    assert errors(events) == [] and fake.interrupted == []


def test_a_tool_call_that_never_ends_is_interrupted_at_its_own_limit(fake: FakeOpenCode) -> None:
    fake.event_batches = [[STEP_START]]
    fake.busy_checks = 10**6
    fake.messages = [message("running")]

    events = run(fake, quiet_seconds=0.0, tool_quiet_seconds=0.06)

    [error] = errors(events)
    assert error == "a tool call ran for 0.001 minutes without an OpenCode event; interrupted"


def test_other_sessions_events_do_not_hide_a_silence(fake: FakeOpenCode) -> None:
    """The stream carries every session, so on a busy server it never goes quiet."""
    other = ("session.step.started", {"sessionID": "ses_other"})
    fake.event_batches = [[STEP_START, other, other, other]]
    fake.busy_checks = 10**6

    events = run(fake, idle_check_seconds=0.0, quiet_seconds=0.0)

    assert len(errors(events)) == 1


def test_the_final_reply_ends_the_run_once(fake: FakeOpenCode) -> None:
    fake.messages = [message(None, "Which file?")]
    fake.event_batches = [[STEP_START, IDLE], [STEP_START, IDLE]]
    client = OpenCodeClient("http://opencode.test", fake.transport())
    client.create_session(SPEC)

    first, second = list(client.run(SESSION, "go")), list(client.run(SESSION, "again"))

    assert (first[-1].type, first[-1].data) == ("session.reply", {"text": "Which file?"})
    assert "session.reply" not in [e.type for e in second]


def test_interrupt_stops_running_subagents_before_their_parent(fake: FakeOpenCode) -> None:
    fake.children = ["ses_child"]
    client = OpenCodeClient("http://opencode.test", fake.transport())
    client.create_session(SPEC)

    assert client.interrupt(SESSION)

    assert fake.interrupted == ["ses_child", SESSION]
