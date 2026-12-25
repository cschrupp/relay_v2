"""Drive one OpenCode agent session over OpenCode 2.6's HTTP API (docs/decisions/0004).

Endpoints, all under `/api` and all behind HTTP basic auth (user `opencode`, password
`OPENCODE_SERVER_PASSWORD`): `GET /info` (version), `GET /location` and `GET /agent`,
`POST /session`, `POST /session/{id}/prompt`, `GET /event`, `GET /session/active`,
`POST /session/{id}/interrupt` and `GET /session/{id}` (tokens and cost). Its model
registry includes the providers you signed in to (OpenRouter), unlike OpenCode 1.18's
v2 API.

Each session names its OpenCode agent (the role) and its provider and model when it is
created. A turn subscribes to the event stream, admits the prompt, yields the session's
events and ends when the execution does. If the stream goes quiet, `GET /session/active`
decides whether to keep waiting. Usage is the session's cumulative tokens and the cost
OpenCode reports.

The loop sees events in a small vocabulary of Relay's own (`message.part.updated` with a
step or tool part, `session.error`, `session.idle`); `translate` is the only place that
knows OpenCode's event names.
"""

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import quote

import httpx

from relay.runtime.sse import parse_sse

DEFAULT_IDLE_CHECK_SECONDS = 30.0
DEFAULT_AGENT_WAIT_SECONDS = 15.0
AGENT_POLL_SECONDS = 0.25
REQUEST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
SUPPORTED_SERIES = (2, 6)
SUPPORTED = f"{SUPPORTED_SERIES[0]}.{SUPPORTED_SERIES[1]}.x"
DEFAULT_USERNAME = "opencode"
FINISHED = frozenset(
    {"session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"}
)

CostSource = Literal["runtime"]


class OpenCodeError(RuntimeError):
    """OpenCode was unreachable, refused a request, or answered in an unexpected shape."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class SessionSpec:
    """`token_budget` caps the session's input, output and reasoning tokens, `cost_budget`
    its cost in US$ (the only cap that counts cache reads and writes); the caller enforces both.
    """

    directory: Path
    agent: str
    provider: str
    model: str
    token_budget: int | None = None
    cost_budget: Decimal | None = None


@dataclass(frozen=True)
class SessionEvent:
    type: str
    data: dict[str, Any]


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal | None
    cost_source: CostSource | None

    @property
    def tokens(self) -> int:
        """Tokens counted against a budget: input, output and reasoning."""
        return self.input_tokens + self.output_tokens + self.reasoning_tokens


def as_object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def as_count(value: object) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def decode(text: str) -> tuple[str, dict[str, Any]] | None:
    """Decode one `{type, data}` frame; anything else is skipped."""
    try:
        payload = as_object(json.loads(text))
    except json.JSONDecodeError:
        return None
    kind = payload.get("type")
    if not isinstance(kind, str):
        return None
    return kind, as_object(payload.get("data"))


def failure(data: dict[str, Any]) -> SessionEvent:
    """A `session.error` from a failed step or execution: its structured error's message."""
    error = as_object(data.get("error"))
    message = {"data": {"message": error.get("message")}, "name": error.get("type")}
    return SessionEvent("session.error", {"error": message})


def translate(
    kind: str, data: dict[str, Any], tools: dict[str, dict[str, Any]]
) -> list[SessionEvent]:
    """Relay's events for one OpenCode event. `tools` remembers each call's name and input."""
    call_id = str(data.get("id"))
    if kind == "session.step.started":
        return [SessionEvent("message.part.updated", {"part": {"type": "step-start"}})]
    if kind == "session.step.ended":
        return [SessionEvent("message.part.updated", {"part": {"type": "step-finish"}})]
    if kind == "session.tool.input.started":
        tools[call_id] = {"tool": data.get("name"), "input": {}}
    elif kind == "session.tool.called":
        tools.setdefault(call_id, {})["input"] = as_object(data.get("input"))
    elif kind in ("session.tool.success", "session.tool.failed"):
        call = tools.pop(call_id, {})
        status = "completed" if kind == "session.tool.success" else "error"
        state = {"status": status, "input": call.get("input", {})}
        part = {"type": "tool", "tool": call.get("tool"), "callID": call_id, "state": state}
        return [SessionEvent("message.part.updated", {"part": part})]
    elif kind == "session.step.failed":
        return [failure(data)]
    elif kind == "session.execution.failed":
        return [failure(data), SessionEvent("session.idle", {})]
    elif kind in FINISHED:
        return [SessionEvent("session.idle", {})]
    return []


def error_message(event: SessionEvent) -> str:
    """The readable message of a `session.error` event."""
    error = as_object(event.data.get("error"))
    message = as_object(error.get("data")).get("message") or error.get("name")
    return str(message or "unknown error")


def is_step_start(event: SessionEvent) -> bool:
    part = as_object(event.data.get("part"))
    return event.type == "message.part.updated" and part.get("type") == "step-start"


def usage_from(session: dict[str, Any]) -> Usage:
    """Token usage and the cost OpenCode reports for a session (source "runtime")."""
    tokens = as_object(session.get("tokens"))
    cache = as_object(tokens.get("cache"))
    cost = session.get("cost")
    reported = isinstance(cost, int | float) and not isinstance(cost, bool) and cost >= 0
    return Usage(
        input_tokens=as_count(tokens.get("input")),
        output_tokens=as_count(tokens.get("output")),
        reasoning_tokens=as_count(tokens.get("reasoning")),
        cache_read_tokens=as_count(cache.get("read")),
        cache_write_tokens=as_count(cache.get("write")),
        cost_usd=Decimal(str(cost)) if reported else None,
        cost_source="runtime" if reported else None,
    )


def no_step_error(spec: SessionSpec, error: str | None) -> OpenCodeError:
    """Explain a turn in which OpenCode never started a model step, with what to check."""
    model = f"{spec.provider}/{spec.model}"
    reason = f": {error}" if error else ""
    return OpenCodeError(
        f"OpenCode went idle without running a step with {model}{reason}\n"
        "Check:\n"
        f'  1. opencode run --model {model} "reply with ok"   (does the model answer?)\n'
        "  2. restart the server with `opencode serve --print-logs` and read its error\n"
        f"  3. `opencode models {spec.provider}` lists {spec.model}"
    )


class OpenCodeClient:
    """One OpenCode server. Not thread-safe; use one client per run."""

    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        idle_check_seconds: float = DEFAULT_IDLE_CHECK_SECONDS,
        password: str | None = None,
        agent_wait_seconds: float = DEFAULT_AGENT_WAIT_SECONDS,
    ) -> None:
        auth = httpx.BasicAuth(DEFAULT_USERNAME, password) if password is not None else None
        self.http = httpx.Client(
            base_url=base_url, transport=transport, timeout=REQUEST_TIMEOUT, auth=auth
        )
        self.idle_check_seconds = idle_check_seconds
        self.agent_wait_seconds = agent_wait_seconds
        self.sessions: dict[str, SessionSpec] = {}

    def close(self) -> None:
        self.http.close()

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        body: object = None,
    ) -> object:
        """Send one request under `/api` and return the decoded JSON answer."""
        try:
            response = self.http.request(method, f"/api{path}", params=query, json=body)
        except httpx.HTTPError as error:
            raise OpenCodeError(f"{method} {path} failed: {error}") from error
        if response.status_code == 401:
            raise OpenCodeError(
                f"OpenCode at {self.http.base_url} needs a password, or refused the one given: set"
                " OPENCODE_SERVER_PASSWORD to the one the server printed or was started with",
                401,
            )
        try:
            payload: object = response.json()
        except ValueError as error:
            raise OpenCodeError(
                f"this does not look like a supported OpenCode server: {method} {response.url}"
                f" answered {response.status_code} without JSON"
                f" (Relay supports OpenCode {SUPPORTED})"
            ) from error
        if response.status_code != 200:
            message = f"{method} {path} returned {response.status_code}: {str(payload)[:200]}"
            raise OpenCodeError(message, response.status_code)
        return payload

    def check_health(self) -> str:
        """Check this is a supported OpenCode and return its version, e.g. "2.6.4"."""
        version = as_object(self.request("GET", "/info")).get("version")
        found = re.match(r"(\d+)\.(\d+)\.", version) if isinstance(version, str) else None
        if found is None:
            raise OpenCodeError(
                f"this does not look like a supported OpenCode server: {self.http.base_url}"
                f"/api/info has no version (Relay supports OpenCode {SUPPORTED})"
            )
        if (int(found[1]), int(found[2])) != SUPPORTED_SERIES:
            raise OpenCodeError(
                f"OpenCode {version} is running at {self.http.base_url}; Relay supports"
                f" OpenCode {SUPPORTED}"
            )
        return str(version)

    def agents(self, directory: Path, wanted: str | None = None) -> list[str]:
        """Agents OpenCode knows for a directory, including the project's own.

        The server loads a directory lazily: until `GET /location` has resolved it,
        `GET /agent` answers an empty list, and the built-in agents load before the
        project's `.opencode/agents/`. So the list is polled until the `wanted` agent
        appears (any agent, if none is named), for `agent_wait_seconds`.
        """
        query = {"location[directory]": str(directory)}
        self.request("GET", "/location", query)
        deadline = time.monotonic() + self.agent_wait_seconds
        while True:
            rows = as_object(self.request("GET", "/agent", query)).get("data")
            listed = cast(list[object], rows) if isinstance(rows, list) else []
            names = [str(as_object(row).get("id")) for row in listed]
            if names if wanted is None else wanted in names:
                return names
            if time.monotonic() >= deadline:
                raise OpenCodeError(self.missing_agent(directory, wanted, names))
            time.sleep(AGENT_POLL_SECONDS)

    def missing_agent(self, directory: Path, wanted: str | None, names: list[str]) -> str:
        waited = f"within {self.agent_wait_seconds:g} s"
        if not names:
            return (
                f"OpenCode listed no agents for {directory} {waited}"
                + (f" (waiting for {wanted!r})" if wanted else "")
                + "; its location may not have loaded. Try again, or read the server's log"
                " (`opencode serve --print-logs`)"
            )
        return (
            f"OpenCode has no agent {wanted!r} here {waited} (listed: {', '.join(sorted(names))});"
            " check the name and `.opencode/agents/`"
        )

    def create_session(self, spec: SessionSpec) -> str:
        """Create a session with the spec's agent, provider and model; return its id.

        OpenCode accepts unknown agent names silently, so the agent is awaited first.
        """
        self.agents(spec.directory, spec.agent)
        body = {
            "agent": spec.agent,
            "model": {"id": spec.model, "providerID": spec.provider},
            "location": {"directory": str(spec.directory)},
        }
        session = as_object(as_object(self.request("POST", "/session", body=body)).get("data"))
        model = as_object(session.get("model"))
        confirmed = (
            as_object(session.get("location")).get("directory") == str(spec.directory)
            and session.get("agent") == spec.agent
            and (model.get("providerID"), model.get("id")) == (spec.provider, spec.model)
        )
        session_id = session.get("id")
        if not isinstance(session_id, str) or not confirmed:
            raise OpenCodeError(f"OpenCode did not confirm the requested session: {session}")
        self.sessions[session_id] = spec
        return session_id

    def spec_for(self, session: str) -> SessionSpec:
        if session not in self.sessions:
            raise OpenCodeError(f"session {session} was not created by this client")
        return self.sessions[session]

    def prompt(self, session: str, text: str) -> None:
        self.spec_for(session)
        self.request("POST", f"/session/{quote(session, safe='')}/prompt", body={"text": text})

    def is_busy(self, session: str) -> bool:
        self.spec_for(session)
        active = as_object(as_object(self.request("GET", "/session/active")).get("data"))
        return session in active

    def stream(
        self, session: str, prompt: str | None, tools: dict[str, dict[str, Any]]
    ) -> Iterator[SessionEvent]:
        """The session's events from one connection; sends the prompt once subscribed."""
        self.spec_for(session)
        timeout = httpx.Timeout(10.0, read=self.idle_check_seconds)
        try:
            with self.http.stream("GET", "/api/event", timeout=timeout) as response:
                if response.status_code != 200:
                    raise OpenCodeError(f"GET /event returned {response.status_code}")
                if prompt is not None:
                    self.prompt(session, prompt)
                for frame in parse_sse(response.iter_lines()):
                    decoded = decode(frame.data)
                    if decoded is None or decoded[1].get("sessionID") != session:
                        continue
                    events = translate(decoded[0], decoded[1], tools)
                    yield from events
                    if any(event.type == "session.idle" for event in events):
                        return
        except httpx.ReadTimeout:
            return
        except httpx.HTTPError as error:
            raise OpenCodeError(f"GET /event failed: {error}") from error

    def run(self, session: str, prompt: str) -> Iterator[SessionEvent]:
        """Admit a prompt and yield the session's events until it is idle again."""
        pending: str | None = prompt
        stepped, error, idle = False, None, False
        tools: dict[str, dict[str, Any]] = {}
        while not idle:
            for event in self.stream(session, pending, tools):
                stepped = stepped or is_step_start(event)
                if event.type == "session.error":
                    error = error_message(event)
                idle = event.type == "session.idle"
                yield event
            pending = None
            idle = idle or not self.is_busy(session)
        if not stepped:
            raise no_step_error(self.spec_for(session), error)

    def interrupt(self, session: str) -> None:
        """Interrupt the session's running turn; a no-op when it is idle."""
        self.spec_for(session)
        self.request("POST", f"/session/{quote(session, safe='')}/interrupt")

    def usage(self, session: str) -> Usage:
        self.spec_for(session)
        payload = self.request("GET", f"/session/{quote(session, safe='')}")
        return usage_from(as_object(as_object(payload).get("data")))
