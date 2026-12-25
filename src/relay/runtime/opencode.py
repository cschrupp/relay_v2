"""Drive one OpenCode agent session over OpenCode 2.6's HTTP API (docs/decisions/0004).

Endpoints, all under `/api` and all behind HTTP basic auth (user `opencode`, password
`OPENCODE_SERVER_PASSWORD`): `GET /info` (version), `GET /location` and `GET /agent`,
`GET` and `POST /session`, `POST /session/{id}/prompt`, `GET /event`,
`GET /session/active`, `POST /session/{id}/interrupt`, `GET /session/{id}` (tokens and
cost), `GET /session/{id}/message` (the last message), and to refuse what waits for an
answer `GET /permission/request`, `POST /session/{id}/permission/{id}/reply`, `GET /form`
and `DELETE /session/{id}/form/{id}`.

Each session names its OpenCode agent (the role) and its provider and model when it is
created. A turn subscribes to the event stream, admits the prompt, yields the session's
events and ends when the execution does. If the stream goes quiet, `GET /session/active`
decides whether to keep waiting. Usage is the session's cumulative tokens and the cost
OpenCode reports.

Nobody can answer a session Relay runs (docs/decisions/0006): it is created without the
question and subagent tools (a subagent outlives its parent's turn), and any permission
request or form raised in its directory is refused. A turn whose session is silent for
`QUIET_SECONDS` is interrupted, unless OpenCode says a tool call is running: a silent
tool gets `TOOL_QUIET_SECONDS`.

The loop sees events in Relay's own vocabulary (`relay.runtime.events`).
"""

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx

from relay.runtime.events import (
    REQUESTS,
    SessionEvent,
    as_list,
    as_object,
    decode,
    error_message,
    is_step_start,
    message_text,
    runs_a_tool,
    translate,
    turn_error,
)
from relay.runtime.http import SUPPORTED, SUPPORTED_SERIES, OpenCodeApi, OpenCodeError
from relay.runtime.sse import parse_sse

DEFAULT_IDLE_CHECK_SECONDS = 30.0
DEFAULT_AGENT_WAIT_SECONDS = 15.0
AGENT_POLL_SECONDS = 0.25
QUIET_SECONDS = 600.0
TOOL_QUIET_SECONDS = 3600.0
# On top of the agent's own rules, whatever the project's agent file says; subagents inherit it.
UNATTENDED = [
    {"action": tool, "resource": "*", "effect": "deny"} for tool in ("question", "subagent")
]
REFUSAL = (
    "Relay runs this session unattended, so nobody can answer. Work without it, or stop and"
    ' state your question in your final reply, on a first line "QUESTION: ...".'
)

CostSource = Literal["runtime"]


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


def as_count(value: object) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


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


@dataclass
class Silence:
    """How long a turn's session has sent no event, and when Relay last checked on it."""

    since: float
    checked: float

    def reset(self) -> None:
        self.since = self.checked = time.monotonic()

    def seconds(self) -> float:
        return time.monotonic() - self.since


class OpenCodeClient:
    """One OpenCode server. Not thread-safe; use one client per run."""

    def __init__(
        self,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        idle_check_seconds: float = DEFAULT_IDLE_CHECK_SECONDS,
        password: str | None = None,
        agent_wait_seconds: float = DEFAULT_AGENT_WAIT_SECONDS,
        quiet_seconds: float = QUIET_SECONDS,
        tool_quiet_seconds: float = TOOL_QUIET_SECONDS,
    ) -> None:
        self.api = OpenCodeApi(base_url, transport, password)
        self.idle_check_seconds = idle_check_seconds
        self.agent_wait_seconds = agent_wait_seconds
        self.quiet_seconds = quiet_seconds
        self.tool_quiet_seconds = tool_quiet_seconds
        self.sessions: dict[str, SessionSpec] = {}
        self.replied: dict[str, object] = {}
        self.on_alive: Callable[[], None] = lambda: None

    def close(self) -> None:
        self.api.http.close()

    def check_health(self) -> str:
        """Check this is a supported OpenCode and return its version, e.g. "2.6.4"."""
        version = as_object(self.api.request("GET", "/info")).get("version")
        found = re.match(r"(\d+)\.(\d+)\.", version) if isinstance(version, str) else None
        if found is None:
            raise OpenCodeError(
                f"this does not look like a supported OpenCode server: {self.api.http.base_url}"
                f"/api/info has no version (Relay supports OpenCode {SUPPORTED})"
            )
        if (int(found[1]), int(found[2])) != SUPPORTED_SERIES:
            raise OpenCodeError(
                f"OpenCode {version} is running at {self.api.http.base_url}; Relay supports"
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
        self.api.request("GET", "/location", query)
        deadline = time.monotonic() + self.agent_wait_seconds
        while True:
            names = [str(row.get("id")) for row in self.api.rows("/agent", query)]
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
            "permissions": UNATTENDED,
        }
        session = as_object(as_object(self.api.request("POST", "/session", body=body)).get("data"))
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
        self.api.request("POST", f"/session/{quote(session, safe='')}/prompt", body={"text": text})

    def is_busy(self, session: str) -> bool:
        self.spec_for(session)
        active = as_object(as_object(self.api.request("GET", "/session/active")).get("data"))
        return session in active

    def refuse_requests(self, directory: Path) -> Iterator[SessionEvent]:
        """Refuse every permission request and form waiting in the directory.

        Listed by directory, not session, so a subagent's requests are found too; the
        directory is a packet's worktree, where only Relay's sessions run.
        """
        query = {"location[directory]": str(directory)}
        for row in self.api.rows("/permission/request", query):
            path = f"/session/{quote(str(row.get('sessionID')), safe='')}/permission"
            body = {"decision": "reject", "message": REFUSAL}
            self.api.request(
                "POST", f"{path}/{quote(str(row.get('id')), safe='')}/reply", body=body
            )
            wanted = " ".join([str(row.get("action")), *map(str, as_list(row.get("resources")))])
            yield SessionEvent("session.refused", {"message": f"permission: {wanted}"})
        for row in self.api.rows("/form", query):
            path = f"/session/{quote(str(row.get('sessionID')), safe='')}/form"
            form = quote(str(row.get("id")), safe="")
            self.api.request("DELETE", f"{path}/{form}", {"message": REFUSAL})
            yield SessionEvent("session.refused", {"message": f"question: {row.get('title')}"})

    def stream(
        self,
        session: str,
        prompt: str | None,
        tools: dict[str, dict[str, Any]],
        silence: Silence,
    ) -> Iterator[SessionEvent]:
        """The session's events from one connection; sends the prompt once subscribed.

        Ends when the execution does, or after `idle_check_seconds` without an event of this
        session (other sessions share the stream, so a read timeout alone is not enough).
        """
        directory = self.spec_for(session).directory
        timeout = httpx.Timeout(10.0, read=self.idle_check_seconds)
        try:
            with self.api.http.stream("GET", "/api/event", timeout=timeout) as response:
                if response.status_code != 200:
                    raise OpenCodeError(f"GET /event returned {response.status_code}")
                if prompt is not None:
                    self.prompt(session, prompt)
                for frame in parse_sse(response.iter_lines()):
                    kind, data = decode(frame.data) or ("", {})
                    if kind in REQUESTS:
                        yield from self.refuse_requests(directory)
                    if data.get("sessionID") != session:
                        if time.monotonic() - silence.checked >= self.idle_check_seconds:
                            return
                        continue
                    silence.reset()
                    events = translate(kind, data, tools)
                    yield from events
                    self.on_alive()
                    if any(event.type == "session.idle" for event in events):
                        return
        except httpx.ReadTimeout:
            return
        except httpx.HTTPError as error:
            raise OpenCodeError(f"GET /event failed: {error}") from error

    def last_message(self, session: str) -> dict[str, Any]:
        """The session's newest assistant message, {} when there is none."""
        query = {"type": "assistant", "order": "desc", "limit": "1"}
        rows = self.api.rows(f"/session/{quote(session, safe='')}/message", query)
        return rows[0] if rows else {}

    def stuck(self, session: str, silence: Silence) -> str | None:
        """Why the turn must end: its session has been silent too long; else None.

        A tool sends nothing while it runs, so OpenCode's own record of the call decides
        which limit counts, not the events seen (the stream can lose some).
        """
        if silence.seconds() < self.quiet_seconds:
            return None
        if not runs_a_tool(self.last_message(session)):
            return f"no OpenCode events for {self.quiet_seconds / 60:g} minutes; interrupted"
        if silence.seconds() < self.tool_quiet_seconds:
            return None
        minutes = f"{self.tool_quiet_seconds / 60:g} minutes"
        return f"a tool call ran for {minutes} without an OpenCode event; interrupted"

    def reply(self, session: str) -> Iterator[SessionEvent]:
        """The agent's last message as an event, unless an earlier turn already had it."""
        message = self.last_message(session)
        text = message_text(message)
        if text and message.get("id") != self.replied.get(session):
            self.replied[session] = message.get("id")
            yield SessionEvent("session.reply", {"text": text})

    def run(self, session: str, prompt: str) -> Iterator[SessionEvent]:
        """Admit a prompt and yield the session's events until it is idle again."""
        pending: str | None = prompt
        stepped, error, idle = False, None, False
        tools: dict[str, dict[str, Any]] = {}
        silence = Silence(time.monotonic(), time.monotonic())
        while True:
            for event in self.stream(session, pending, tools, silence):
                stepped = stepped or is_step_start(event)
                if event.type == "session.error":
                    error = error_message(event)
                idle = event.type == "session.idle"
                yield event
            pending = None
            silence.checked = time.monotonic()
            if idle or not self.is_busy(session):
                break
            yield from self.refuse_requests(self.spec_for(session).directory)
            stuck = self.stuck(session, silence)
            if stuck is not None:
                self.interrupt(session)
                yield turn_error(stuck)
                stepped = True
                break
            self.on_alive()
        if not stepped:
            raise no_step_error(self.spec_for(session), error)
        yield from self.reply(session)

    def interrupt(self, session: str) -> bool:
        """Interrupt the session's running turn and its subagents'; False when all were idle.

        Subagents run in the background and wake their parent when they end, so they go
        first.
        """
        self.spec_for(session)
        active = as_object(as_object(self.api.request("GET", "/session/active")).get("data"))
        children = [str(row.get("id")) for row in self.api.rows("/session", {"parentID": session})]
        stopped = False
        for running in [child for child in children if child in active] + [session]:
            path = f"/session/{quote(running, safe='')}/interrupt"
            answer = as_object(self.api.request("POST", path))
            stopped = answer.get("interrupted") is True or stopped
        return stopped

    def usage(self, session: str) -> Usage:
        self.spec_for(session)
        payload = self.api.request("GET", f"/session/{quote(session, safe='')}")
        return usage_from(as_object(as_object(payload).get("data")))
