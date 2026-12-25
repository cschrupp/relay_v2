"""OpenCode 2.6's events in Relay's own small vocabulary.

- `message.part.updated`  a step started or finished, or a tool call finished;
- `session.error`         a step, an execution or the turn failed;
- `session.idle`          the execution ended;
- `session.refused`       Relay refused a question or permission request (`message`);
- `session.reply`         the agent's last message of the turn (`text`).
The adapter (`relay.runtime.opencode`) makes the last two; `translate` the others, and it is
the only place that knows OpenCode's names for them.
"""

import json
from dataclasses import dataclass
from typing import Any, cast

FINISHED = frozenset(
    {"session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"}
)
# Something in a session waits for an answer; both are listed per directory.
REQUESTS = frozenset({"permission.asked", "form.created"})


@dataclass(frozen=True)
class SessionEvent:
    type: str
    data: dict[str, Any]


def as_object(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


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


def turn_error(message: str) -> SessionEvent:
    return SessionEvent("session.error", {"error": {"data": {"message": message}}})


def message_text(message: dict[str, Any]) -> str:
    """The text an assistant message holds, without its reasoning and tool calls."""
    parts = [as_object(part) for part in as_list(message.get("content"))]
    return "\n".join(str(p.get("text")) for p in parts if p.get("type") == "text").strip()


def runs_a_tool(message: dict[str, Any]) -> bool:
    """Whether a tool call of this assistant message is still running."""
    states = [as_object(as_object(p).get("state")) for p in as_list(message.get("content"))]
    return any(state.get("status") == "running" for state in states)
