"""The agent the loop drives: one session per model, one turn per prompt.

A session's token and cost budgets are enforced from the session's own totals
(`GET /api/session/{id}`) after every finished step, never by adding up step events: the
event stream has no replay, so a dropped connection would lose steps (docs/decisions/0004).
If a turn is broken off here (Ctrl+C, a lost server), its session is interrupted first, so
that nothing keeps editing and spending unseen.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from relay.loop.progress import Progress
from relay.runtime.events import SessionEvent, as_object, error_message
from relay.runtime.opencode import OpenCodeClient, OpenCodeError, SessionSpec, Usage


@dataclass(frozen=True)
class TurnResult:
    """How a turn ended: `failure` is why it failed or was cut off, `reply` the agent's
    last message."""

    failure: str | None = None
    reply: str = ""


class Agent(Protocol):
    def start(self, spec: SessionSpec) -> str: ...

    def turn(self, session: str, prompt: str) -> TurnResult: ...

    def usage(self, session: str) -> Usage: ...


FILE_TOOLS = frozenset({"edit", "write", "multiedit", "patch"})


def turn_summary(tools: Counter[str], files: list[str]) -> str:
    """One line per turn: tool calls by name and the files edited or written."""
    calls = ", ".join(f"{name} {count}" for name, count in tools.most_common())
    total = sum(tools.values())
    used = f"{total} tool call{'s' if total != 1 else ''} ({calls})" if tools else "no tool calls"
    return f"  Agent: {used}; files edited: {', '.join(files) or 'none'}"


@dataclass
class TurnLog:
    """What a turn has done so far."""

    tools: Counter[str] = field(default_factory=lambda: Counter[str]())
    files: list[str] = field(default_factory=lambda: [])
    last_file: str | None = None
    seen: set[str] = field(default_factory=lambda: set[str]())
    failure: str | None = None
    exceeded: str | None = None
    reply: str = ""


class OpenCodeAgent:
    """The `Agent` backed by an OpenCode server; summarizes each turn in one line."""

    def __init__(
        self,
        client: OpenCodeClient,
        show: Callable[[str], None],
        progress: Progress | None = None,
    ) -> None:
        self.client = client
        self.output = show
        self.progress = progress
        self.directory: Path | None = None
        self.specs: dict[str, SessionSpec] = {}
        self.unpriced: set[str] = set()

    def show(self, text: str) -> None:
        if self.progress is not None:
            self.progress.clear()
        self.output(text)

    def start(self, spec: SessionSpec) -> str:
        self.client.check_health()
        self.directory = spec.directory
        session = self.client.create_session(spec)
        self.specs[session] = spec
        return session

    def over_budget(self, session: str) -> str | None:
        """Interrupt the session when its totals are over a budget, and say so."""
        spec = self.specs[session]
        usage = self.client.usage(session)
        exceeded = None
        if spec.token_budget is not None and usage.tokens > spec.token_budget:
            exceeded = f"token budget exceeded: {usage.tokens:,} of {spec.token_budget:,} tokens"
        elif spec.cost_budget is not None:
            cost = usage.cost_usd
            if cost is None:
                self.warn_unpriced(session)
            elif cost > spec.cost_budget:
                exceeded = f"cost budget exceeded: ${cost:.4f} of ${spec.cost_budget:.4f}"
        if exceeded is None:
            return None
        self.client.interrupt(session)
        return f"{exceeded}; interrupted"

    def warn_unpriced(self, session: str) -> None:
        """Say once that a cost budget cannot be enforced: OpenCode reports no cost."""
        if session not in self.unpriced:
            self.unpriced.add(session)
            self.show("  cost budget not enforced: OpenCode reports no cost for this model")

    def relative(self, path: str) -> str:
        if self.directory is not None and Path(path).is_relative_to(self.directory):
            return str(Path(path).relative_to(self.directory))
        return path

    def turn(self, session: str, prompt: str) -> TurnResult:
        log = TurnLog()
        progress = self.progress
        if progress is not None:
            progress.start()
            self.client.on_alive = lambda: progress.update(sum(log.tools.values()), log.last_file)
        try:
            for event in self.client.run(session, prompt):
                self.note(session, event, log)
        except BaseException:
            self.break_off(session)
            raise
        self.show(turn_summary(log.tools, log.files))
        return TurnResult(log.exceeded or log.failure, log.reply)

    def note(self, session: str, event: SessionEvent, log: TurnLog) -> None:
        part = as_object(event.data.get("part"))
        if part.get("type") == "tool":
            self.note_tool(part, log)
        elif part.get("type") == "step-finish" and log.exceeded is None:
            log.exceeded = self.over_budget(session)
            if log.exceeded is not None:
                self.show(f"  {log.exceeded}")
        elif event.type == "session.error" and log.exceeded is None:
            log.failure = error_message(event)
            self.show(f"  error: {log.failure}")
        elif event.type == "session.refused":
            self.show(f"  refused, nobody can answer: {event.data['message']}")
        elif event.type == "session.reply":
            log.reply = str(event.data["text"])

    def note_tool(self, part: dict[str, Any], log: TurnLog) -> None:
        """Count a finished tool call once, and the file it edited or wrote."""
        state = as_object(part.get("state"))
        if state.get("status") not in {"completed", "error"} or part.get("callID") in log.seen:
            return
        log.seen.add(str(part.get("callID")))
        tool = str(part.get("tool"))
        log.tools[tool] += 1
        call = as_object(state.get("input"))
        path = call.get("filePath") or call.get("path")
        if tool in FILE_TOOLS and isinstance(path, str):
            log.last_file = self.relative(path)
            if log.last_file not in log.files:
                log.files.append(log.last_file)

    def break_off(self, session: str) -> None:
        """Interrupt the session of a turn that stops being watched, and say how it went."""
        try:
            stopped = self.client.interrupt(session)
        except OpenCodeError as error:
            self.show(f"  could not interrupt session {session}: {error}")
            self.show("  It may still be editing and spending: stop it in OpenCode.")
            return
        if stopped:
            self.show(f"  interrupted OpenCode session {session}")

    def usage(self, session: str) -> Usage:
        return self.client.usage(session)
