from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fake_opencode import IDLE, PASSWORD, SESSION, STEP_END, STEP_START, FakeOpenCode

from relay.runtime.opencode import OpenCodeClient, OpenCodeError, error_message, translate
from relay.runtime.session import SessionSpec
from relay.runtime.usage import Usage

SPEC = SessionSpec(Path("/work/repo"), "implementer", "openrouter", "deepseek/deepseek-v4.1-flash")


@pytest.fixture
def fake() -> FakeOpenCode:
    return FakeOpenCode()


def client_for(fake: FakeOpenCode) -> OpenCodeClient:
    return OpenCodeClient("http://opencode.test", fake.transport(), idle_check_seconds=0.1)


def started(fake: FakeOpenCode) -> OpenCodeClient:
    client = client_for(fake)
    client.create_session(SPEC)
    return client


def test_health_returns_the_supported_version(fake: FakeOpenCode) -> None:
    assert client_for(fake).check_health() == "2.6.4"
    assert fake.paths() == ["GET /api/info"]


@pytest.mark.parametrize("version", ["1.18.23", "2.5.9", "2.7.0", "3.0.0"])
def test_unsupported_version_says_which_is_running_and_which_are_supported(
    fake: FakeOpenCode, version: str
) -> None:
    fake.version = version

    with pytest.raises(OpenCodeError) as error:
        client_for(fake).check_health()

    message = str(error.value)
    assert f"OpenCode {version} is running at http://opencode.test" in message
    assert "supports OpenCode 2.6.x" in message


def test_html_answer_is_not_a_supported_opencode_server(fake: FakeOpenCode) -> None:
    fake.html_paths = {"/api/info"}

    with pytest.raises(OpenCodeError) as error:
        client_for(fake).check_health()

    message = str(error.value)
    assert "this does not look like a supported OpenCode server" in message
    assert "http://opencode.test/api/info" in message


def test_info_without_a_version_is_not_a_supported_opencode_server(fake: FakeOpenCode) -> None:
    fake.version = ""

    with pytest.raises(OpenCodeError, match="does not look like a supported OpenCode server"):
        client_for(fake).check_health()


def test_password_is_sent_as_basic_auth_and_a_refusal_names_the_variable(
    fake: FakeOpenCode,
) -> None:
    client = OpenCodeClient("http://opencode.test", fake.transport(), password=PASSWORD)
    client.check_health()
    assert fake.requests[0].headers["authorization"].startswith("Basic ")

    fake.status_overrides["/api/info"] = 401
    with pytest.raises(OpenCodeError, match="OPENCODE_SERVER_PASSWORD") as error:
        client.check_health()
    assert error.value.status == 401


def test_unreachable_server_is_an_opencode_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = OpenCodeClient("http://opencode.test", httpx.MockTransport(refuse))

    with pytest.raises(OpenCodeError, match="connection refused"):
        client.check_health()


def test_each_session_names_its_own_agent_provider_and_model(fake: FakeOpenCode) -> None:
    client = client_for(fake)
    reviewer = SessionSpec(Path("/work/repo"), "reviewer", "openai", "gpt-6")

    assert client.create_session(SPEC) == SESSION
    assert client.create_session(reviewer) == SESSION

    location = {"directory": "/work/repo"}
    denied = ("question", "subagent")
    permissions = [{"action": tool, "resource": "*", "effect": "deny"} for tool in denied]
    assert fake.bodies("/api/session") == [
        {
            "agent": "implementer",
            "model": {"id": "deepseek/deepseek-v4.1-flash", "providerID": "openrouter"},
            "location": location,
            "permissions": permissions,
        },
        {
            "agent": "reviewer",
            "model": {"id": "gpt-6", "providerID": "openai"},
            "location": location,
            "permissions": permissions,
        },
    ]
    agent_queries = {
        r.url.params["location[directory]"] for r in fake.requests if "agent" in r.url.path
    }
    assert agent_queries == {"/work/repo"}


def test_the_directory_is_resolved_before_its_agents_are_listed(fake: FakeOpenCode) -> None:
    assert client_for(fake).agents(Path("/work/repo")) == ["build", "implementer", "reviewer"]
    assert fake.paths() == ["GET /api/location", "GET /api/agent"]


def test_agents_are_polled_until_the_directory_has_loaded(
    fake: FakeOpenCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task 2's first run: 'no agent implementer here (available: none)'; a retry worked."""
    monkeypatch.setattr("relay.runtime.opencode.AGENT_POLL_SECONDS", 0.001)
    fake.empty_agent_lists = 3

    assert client_for(fake).create_session(SPEC) == SESSION

    assert fake.paths().count("GET /api/agent") == 4
    assert fake.paths().count("GET /api/location") == 1


def test_a_directory_that_never_loads_is_a_clear_error(
    fake: FakeOpenCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("relay.runtime.opencode.AGENT_POLL_SECONDS", 0.001)
    fake.empty_agent_lists = 10**6
    client = OpenCodeClient("http://opencode.test", fake.transport(), agent_wait_seconds=0.05)

    with pytest.raises(OpenCodeError, match="listed no agents for /work/repo within 0.05 s"):
        client.create_session(SPEC)

    assert fake.bodies("/api/session") == []


def test_the_requested_agent_is_awaited_not_just_any_agent(
    fake: FakeOpenCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Built-ins load before `.opencode/agents/`: a list with `build` alone is not ready."""
    monkeypatch.setattr("relay.runtime.opencode.AGENT_POLL_SECONDS", 0.001)
    fake.builtin_only_lists = 3

    assert client_for(fake).create_session(SPEC) == SESSION

    assert fake.paths().count("GET /api/agent") == 4


def test_a_project_agent_that_never_appears_is_named_with_what_was_listed(
    fake: FakeOpenCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("relay.runtime.opencode.AGENT_POLL_SECONDS", 0.001)
    fake.builtin_only_lists = 10**6
    client = OpenCodeClient("http://opencode.test", fake.transport(), agent_wait_seconds=0.05)

    with pytest.raises(OpenCodeError, match=r"no agent 'implementer' here within 0.05 s.*build"):
        client.create_session(SPEC)

    assert fake.bodies("/api/session") == []


def test_unknown_agent_is_rejected_before_creating_a_session(
    fake: FakeOpenCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("relay.runtime.opencode.AGENT_POLL_SECONDS", 0.001)
    client = OpenCodeClient("http://opencode.test", fake.transport(), agent_wait_seconds=0.05)
    with pytest.raises(OpenCodeError, match="no agent 'implementr'.*implementer"):
        client.create_session(SessionSpec(Path("/work/repo"), "implementr", "p", "m"))

    assert fake.bodies("/api/session") == []


@pytest.mark.parametrize(
    "override",
    [
        {"model": {"id": "other-model", "providerID": "openrouter"}},
        {"location": {"directory": "/elsewhere"}},
        {"agent": "build"},
        {"id": None},
    ],
)
def test_session_that_does_not_match_the_request_is_rejected(
    fake: FakeOpenCode, override: dict[str, object]
) -> None:
    fake.override_session = override

    with pytest.raises(OpenCodeError, match="did not confirm"):
        client_for(fake).create_session(SPEC)


def test_refused_request_carries_the_status(fake: FakeOpenCode) -> None:
    fake.status_overrides["/api/session"] = 401

    with pytest.raises(OpenCodeError) as error:
        client_for(fake).create_session(SPEC)

    assert error.value.status == 401


def test_prompt_is_sent_after_subscribing_to_a_session_made_with_agent_and_model(
    fake: FakeOpenCode,
) -> None:
    list(started(fake).run(SESSION, "Add drift history"))

    paths = fake.paths()
    assert paths.index("GET /api/event") < paths.index(f"POST /api/session/{SESSION}/prompt")
    assert fake.bodies(f"/api/session/{SESSION}/prompt") == [{"text": "Add drift history"}]
    [created] = fake.bodies("/api/session")
    assert (created["agent"], created["model"]["providerID"]) == ("implementer", "openrouter")


def test_run_streams_every_event_until_the_session_is_idle(fake: FakeOpenCode) -> None:
    named = ("session.tool.input.started", {"id": "call_1", "name": "edit"})
    called = ("session.tool.called", {"id": "call_1", "input": {"path": "a.py"}})
    done = ("session.tool.success", {"id": "call_1"})
    other = ("session.step.started", {"sessionID": "ses_other"})
    fake.event_batches = [
        [STEP_START, named, called, done, other, IDLE, ("session.usage.updated", {})]
    ]

    events = list(started(fake).run(SESSION, "go"))

    assert [e.type for e in events] == [
        "message.part.updated",
        "message.part.updated",
        "session.idle",
    ]
    assert events[1].data["part"] == {
        "type": "tool",
        "tool": "edit",
        "callID": "call_1",
        "state": {"status": "completed", "input": {"path": "a.py"}},
    }


def test_dropped_stream_reconnects_while_busy(fake: FakeOpenCode) -> None:
    fake.event_batches = [[STEP_START], [IDLE]]
    fake.busy_checks = 1

    events = list(started(fake).run(SESSION, "go"))

    assert [e.type for e in events] == ["message.part.updated", "session.idle"]
    assert fake.paths().count("GET /api/event") == 2
    assert len(fake.bodies(f"/api/session/{SESSION}/prompt")) == 1


def test_missed_idle_is_found_through_the_session_status(fake: FakeOpenCode) -> None:
    fake.event_batches = [[STEP_START]]

    events = list(started(fake).run(SESSION, "go"))

    assert [e.type for e in events] == ["message.part.updated"]


def test_error_after_a_step_ends_the_run_with_the_error_event(fake: FakeOpenCode) -> None:
    error = ("session.step.failed", {"error": {"type": "provider", "message": "HTTP 400"}})
    fake.event_batches = [[STEP_START, error, IDLE]]

    events = list(started(fake).run(SESSION, "go"))

    assert [e.type for e in events][-2:] == ["session.error", "session.idle"]
    assert error_message(events[-2]) == "HTTP 400"


def test_session_idle_without_any_step_is_an_error_with_checks(fake: FakeOpenCode) -> None:
    error = (
        "session.execution.failed",
        {"error": {"type": "provider.no-route", "message": "Model unavailable"}},
    )
    fake.event_batches = [[error]]

    with pytest.raises(OpenCodeError) as raised:
        list(started(fake).run(SESSION, "go"))

    message = str(raised.value)
    assert (
        "without running a step with openrouter/deepseek/deepseek-v4.1-flash: Model unavailable"
        in message
    )
    assert 'opencode run --model openrouter/deepseek/deepseek-v4.1-flash "reply with ok"' in message
    assert "opencode serve --print-logs" in message
    assert "`opencode models openrouter` lists deepseek/deepseek-v4.1-flash" in message


def test_quiet_stream_while_busy_keeps_waiting(fake: FakeOpenCode) -> None:
    def timeout_once(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/event" and fake.paths().count("GET /api/event") == 0:
            fake.requests.append(request)
            raise httpx.ReadTimeout("quiet", request=request)
        return fake.handle(request)

    fake.busy_checks = 1
    client = OpenCodeClient("http://opencode.test", httpx.MockTransport(timeout_once))
    client.create_session(SPEC)

    assert [e.type for e in client.run(SESSION, "go")] == ["message.part.updated", "session.idle"]


def test_runs_need_a_session_from_this_client(fake: FakeOpenCode) -> None:
    with pytest.raises(OpenCodeError, match="not created by this client"):
        list(client_for(fake).run("ses_unknown", "go"))


def test_interrupt(fake: FakeOpenCode) -> None:
    started(fake).interrupt(SESSION)

    assert fake.paths()[-1] == f"POST /api/session/{SESSION}/interrupt"


def test_interrupt_of_unknown_session_fails(fake: FakeOpenCode) -> None:
    fake.status_overrides[f"/api/session/{SESSION}/interrupt"] = 404

    with pytest.raises(OpenCodeError):
        started(fake).interrupt(SESSION)


def test_usage_records_reported_cost_with_its_source(fake: FakeOpenCode) -> None:
    assert started(fake).usage(SESSION) == Usage(
        input_tokens=1200,
        output_tokens=300,
        reasoning_tokens=40,
        cache_read_tokens=900,
        cache_write_tokens=10,
        cost_usd=Decimal("0.0123"),
        cost_source="runtime",
    )


def test_usage_without_reported_cost_has_no_source(fake: FakeOpenCode) -> None:
    fake.session = {"tokens": {"input": 5}}

    usage = started(fake).usage(SESSION)

    assert (usage.input_tokens, usage.output_tokens) == (5, 0)
    assert (usage.cost_usd, usage.cost_source) == (None, None)


def test_execution_ends_translate_to_idle_and_failures_to_an_error_first() -> None:
    tools: dict[str, dict[str, object]] = {}

    assert [e.type for e in translate("session.execution.interrupted", {}, tools)] == [
        "session.idle"
    ]
    failed = translate("session.execution.failed", {"error": {"message": "boom"}}, tools)
    assert [e.type for e in failed] == ["session.error", "session.idle"]
    assert error_message(failed[0]) == "boom"
    assert translate("session.text.delta", {}, tools) == []


def test_a_failed_tool_call_is_reported_as_an_error_with_its_name() -> None:
    tools: dict[str, dict[str, object]] = {}
    translate("session.tool.input.started", {"id": "c", "name": "bash"}, tools)

    [event] = translate("session.tool.failed", {"id": "c"}, tools)

    assert event.data["part"]["tool"] == "bash"
    assert event.data["part"]["state"]["status"] == "error"
    assert tools == {}


def test_step_end_is_a_step_finish() -> None:
    [event] = translate(STEP_END[0], {}, {})

    assert event.data == {"part": {"type": "step-finish"}}
