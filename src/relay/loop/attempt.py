"""One attempt at a packet: the agent's turn, its commit, the drift card and the checks."""

from typing import NamedTuple

from relay.domain import DriftCard, WorkPacket
from relay.drift.card import build_card
from relay.loop.agent import Agent, TurnResult
from relay.loop.checks import CheckResult, run_checks
from relay.loop.workspace import (
    Workspace,
    changed_files,
    commit_attempt,
    protect,
    snapshot,
    unprotect,
)


class Attempt(NamedTuple):
    card: DriftCard
    checks: list[CheckResult]
    turn: TurnResult
    files: list[str]


def attempt(
    workspace: Workspace,
    packet: WorkPacket,
    agent: Agent,
    session: str,
    prompt: str,
    title: str,
    number: int,
) -> Attempt:
    """One agent turn with the base's tests and rules read-only, committed and measured.

    `files` is what the turn changed according to git, however the agent wrote it.
    """
    before = snapshot(workspace)
    protected = protect(workspace)
    try:
        turn = agent.turn(session, prompt)
    finally:
        unprotect(protected)
    files = changed_files(workspace, before, snapshot(workspace))
    head = commit_attempt(workspace, f"relay: {title} (attempt {number})")
    card = build_card(workspace.path, packet, head)
    return Attempt(card, run_checks(workspace.path, packet.acceptance_commands), turn, files)
