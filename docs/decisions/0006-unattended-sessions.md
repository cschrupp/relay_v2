# 0006 — Sessions Relay runs are unattended

**Date:** 25 December 2026
**Status:** Accepted. Extends the endpoint list in 0004.

## Context

In measurement task 4 the agent called OpenCode's question tool. Relay cannot show
questions, so the session stayed "running" and `relay run` waited over 20 minutes.
A permission rule with the effect `ask` blocks in the same way (OpenCode's default asks
before reading `.env` files).

## Decision

**Questions and subagents are off per session.** Relay creates each session with
`permissions` that deny the actions `question` and `subagent` on every resource. OpenCode
applies these on top of the agent's rules, so it holds for any project's agent files. The
model is not offered the tools at all. Subagents are off because OpenCode 2.6 runs them in
the background: one can still be editing after its parent's turn has ended, while Relay
commits and checks the work.

**A question stops the cascade.** Prompts tell the agent to start its final reply with a
line `QUESTION: ...` when it needs an answer. A failing attempt with that line is neither
retried nor escalated; it goes to the developer. Only the marker counts, never a guess from
question marks.

**Permission requests are refused, not configured away.** Rules match last-wins, so turning
an agent's `ask` into `deny` from outside would also undo the `allow` rules after it, and
copying the agent's full rules into the session would widen its subagents' rights. Relay
instead refuses any request or form in the worktree when its event arrives, and again at
each idle check in case the event was lost. The refusal's message reaches the model, which
carries on. The final reply is shown under the card, not in the pull request.

**A silent turn ends.** After `QUIET_SECONDS` (10 minutes) without an event of the session,
Relay interrupts it and the card says so. OpenCode sends nothing while a tool runs, so
Relay first asks for the session's last message: if a tool call in it is `running`, the
limit is `TOOL_QUIET_SECONDS` (60 minutes) instead. This reads OpenCode's state, not the
events seen, because the stream can lose some.

**Leaving a turn interrupts it.** On Ctrl+C or an error during a turn, Relay interrupts the
session's running subagents, then the session. With subagents denied, stopping them is a
safety net.

Added endpoints: `GET /api/permission/request`,
`POST /api/session/{id}/permission/{id}/reply`, `GET /api/form`,
`DELETE /api/session/{id}/form/{id}`, `GET /api/session/{id}/message`, and
`GET /api/session?parentID=`.

## Consequences

- An agent that needs an `ask` permission is refused. Give it `allow` in the agent file if
  the work needs it.
- A tool call silent for over an hour is cut off.
- Requests are refused by directory: do not run your own OpenCode session in a packet's
  worktree while Relay is working there.
