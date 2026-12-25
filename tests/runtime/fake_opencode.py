"""A scripted OpenCode 2.6 API server for httpx.MockTransport, in the wire format seen live."""

import json
from typing import Any

import httpx

SESSION = "ses_1"
PASSWORD = "secret"


def frame(kind: str, data: dict[str, Any] | None = None) -> str:
    payload = {"id": "evt_1", "type": kind, "data": {"sessionID": SESSION, **(data or {})}}
    return f"data: {json.dumps(payload)}\n\n"


STEP_START = ("session.step.started", {})
STEP_END = ("session.step.ended", {})
IDLE = ("session.execution.succeeded", {})


class FakeOpenCode:
    def __init__(self) -> None:
        self.version = "2.6.4"
        self.agents = ["build", "implementer", "reviewer"]
        self.event_batches: list[list[tuple[str, dict[str, Any]]]] = [[STEP_START, IDLE]]
        self.busy_checks = 0
        self.requests: list[httpx.Request] = []
        self.session: dict[str, Any] = {
            "cost": 0.0123,
            "tokens": {
                "input": 1200,
                "output": 300,
                "reasoning": 40,
                "cache": {"read": 900, "write": 10},
            },
        }
        self.override_session: dict[str, Any] = {}
        self.status_overrides: dict[str, int] = {}
        self.html_paths: set[str] = set()
        self.resolved = False
        self.empty_agent_lists = 0
        self.builtin_only_lists = 0
        self.permissions: list[dict[str, Any]] = []
        self.forms: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.children: list[str] = []
        self.interrupted: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def bodies(self, path: str) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests if r.url.path == path and r.content]

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.html_paths:
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html></html>")
        if path in self.status_overrides:
            return httpx.Response(self.status_overrides[path], json={"message": "refused"})
        if (answer := self.unattended(request.method, path)) is not None:
            return answer
        routes = {
            "/api/info": lambda: httpx.Response(200, json={"version": self.version, "pid": 1}),
            "/api/location": self.resolve,
            "/api/agent": self.agent_list,
            "/api/session": lambda: self.create(request),
            "/api/event": self.stream,
            f"/api/session/{SESSION}/prompt": lambda: httpx.Response(200, json={"data": {}}),
            "/api/session/active": self.active,
            f"/api/session/{SESSION}": lambda: httpx.Response(
                200, json={"data": {"id": SESSION, **self.session}}
            ),
        }
        return routes[path]() if path in routes else httpx.Response(404, json={"message": "no"})

    def unattended(self, method: str, path: str) -> httpx.Response | None:
        """What waits for an answer, the replies to it, messages, subagents and interrupts."""
        lists = {
            "/api/permission/request": self.permissions,
            "/api/form": self.forms,
            f"/api/session/{SESSION}/message": self.messages[-1:],
            "/api/session": [{"id": child} for child in self.children],
        }
        if method == "GET" and path in lists:
            return httpx.Response(200, json={"data": lists[path]})
        if path.endswith("/interrupt"):
            self.interrupted.append(path.split("/")[3])
            return httpx.Response(200, json={"interrupted": True})
        if "/permission/" in path or "/form/" in path:
            waiting = self.permissions if "/permission/" in path else self.forms
            waiting[:] = [row for row in waiting if f"/{row['id']}" not in path]
            return httpx.Response(204)
        return None

    def agent_list(self) -> httpx.Response:
        """Empty until the directory is resolved and `empty_agent_lists` answers have passed."""
        loading = not self.resolved or self.empty_agent_lists > 0
        self.empty_agent_lists = max(0, self.empty_agent_lists - 1)
        builtin_only = self.builtin_only_lists > 0
        self.builtin_only_lists = max(0, self.builtin_only_lists - 1)
        names = ["build"] if builtin_only else self.agents
        rows = [] if loading else [{"id": a, "name": a} for a in names]
        return httpx.Response(200, json={"data": rows})

    def resolve(self) -> httpx.Response:
        """OpenCode lists no agents for a directory until the directory is resolved."""
        self.resolved = True
        return httpx.Response(200, json={"directory": "/work/repo"})

    def create(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        session = {
            "id": SESSION,
            "location": body["location"],
            "agent": body["agent"],
            "model": body["model"],
            **self.override_session,
        }
        return httpx.Response(200, json={"data": session})

    def stream(self) -> httpx.Response:
        batch = self.event_batches.pop(0) if self.event_batches else []
        body = "".join(frame(kind, data) for kind, data in batch)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    def active(self) -> httpx.Response:
        busy = self.busy_checks > 0
        self.busy_checks -= 1
        running = [*self.children, SESSION] if busy else self.children
        return httpx.Response(200, json={"data": {s: {"type": "running"} for s in running}})
