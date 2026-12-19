# 0004 — Drive OpenCode 2.6 through its `/api` HTTP API

**Date:** 19 December 2026
**Status:** Accepted. Supersedes the endpoint list in 0002.

## Context

0002 predicted that the session API Relay used (`/session`, `/event`, `/global/health`)
might be removed. OpenCode 2.6.4 removed it. Its server now answers those paths with
the web app's HTML, so `relay run` failed with a JSON decode error. 2.6.4 serves one
API under `/api` (its own description is at `GET /api/openapi.json`), and the 1.18
problem of two model registries is gone: `GET /api/model` lists the OpenRouter models
the developer signed in to, and a session created with one of them runs.

## Decision

`relay.runtime.opencode` drives these endpoints and no others:

| Need | Endpoint |
| --- | --- |
| Version and health | `GET /api/info` |
| Agents | `GET /api/location`, then `GET /api/agent` (a directory lists no agents until resolved, and the list can stay empty for a moment after: Relay polls it) |
| Session with agent, provider, model | `POST /api/session` |
| Prompt | `POST /api/session/{id}/prompt` |
| Events | `GET /api/event` |
| Busy or idle | `GET /api/session/active` |
| Abort | `POST /api/session/{id}/interrupt` |
| Tokens and cost | `GET /api/session/{id}` (`cost` is OpenCode's, source "runtime") |

The server requires HTTP basic auth: user `opencode`, password from
`OPENCODE_SERVER_PASSWORD` (the variable the server reads too).

Relay supports OpenCode **2.6.x** only. `relay run` reads `GET /api/info` before it
starts and stops with the running version and the supported series if they differ, and
with "this does not look like a supported OpenCode server" and the URL if the answer is
not JSON. Widening the range is a deliberate change made after running against the new
version. The OpenCode version is stored on every run (`packet_runs.runtime`, for example
"opencode 2.6.4").

OpenCode's events are translated inside the adapter to the three kinds the loop reads:
step and tool parts, `session.error`, and `session.idle` (an execution that succeeded,
failed or was interrupted). The loop does not know OpenCode's event names.

## Consequences

- A turn ends at `session.execution.*`; OpenCode's events carry sequence numbers, but
  the stream takes no resume point, so as in 0002 a dropped stream is reconnected and
  `GET /api/session/active` decides whether the turn is still running. Token budgets
  still use the session's totals, never summed events.
- Unknown models and agents are accepted when a session is created. An unknown model
  fails the turn (`session.execution.failed`), which Relay reports with checks to run;
  an unknown agent is checked before creating the session.
- `/api` is marked experimental in OpenCode's description. If it changes again, the
  version check fails first and says so; the adapter is the only module to change.
