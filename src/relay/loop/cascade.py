"""The cascade: what Relay does on its own when an attempt is not good enough.

An attempt is not good enough when an acceptance check fails or the card has a blocking
finding; warnings never are, they always go to the developer. Blocking findings about
edited tests or rule files (`HANDS_OFF`) go to the developer too, not to an automatic
retry: some edits are legitimate (a schema version bump), and a retry pushes the agent to
bend the architecture to avoid them. So does an attempt whose final reply has a line
"QUESTION: ...": only the developer can answer it. Otherwise, without asking:
1. retry once on the same model, with the card as feedback;
2. if that fails too, escalate once from the cheap tier to the strong one, in a new
   session on the same branch.
After that, or when the packet's token budget is spent, the card goes to the developer.
Each step is recorded as a decision made by Relay. Without a cascade (`--no-cascade`),
every card goes to the developer.
"""

import re
from dataclasses import dataclass
from typing import Literal

from relay.domain import DriftCard, Tier, TokenPrice, WorkPacket
from relay.loop.checks import CheckResult
from relay.loop.present import UNATTENDED, initial_prompt

Step = Literal["retry", "escalate"]
HANDS_OFF = frozenset({"edited_test", "edited_rule"})
# The marker the prompts ask for (bold allowed); question marks alone never count.
QUESTION = re.compile(r"^\s*(\*\*)?QUESTION:", re.MULTILINE)


@dataclass(frozen=True)
class AgentSettings:
    agent: str
    provider: str
    model: str
    price: TokenPrice | None = None

    @property
    def name(self) -> str:
        return f"{self.provider}/{self.model}"


@dataclass(frozen=True)
class Cascade:
    """`strong` is where a cheap attempt escalates to; None means no escalation."""

    strong: AgentSettings | None = None


@dataclass
class CascadeState:
    tier: Tier
    retried: bool = False
    escalated: bool = False


def retry_reason(card: DriftCard, checks: list[CheckResult]) -> str | None:
    """Why Relay may retry on its own: failed checks, or blocking findings that are not
    about edited tests or rules (`HANDS_OFF`); else None, and the developer decides."""
    if not all(check.passed for check in checks):
        return "acceptance checks failed"
    if any(f.severity == "blocking" and f.kind not in HANDS_OFF for f in card.findings):
        return "the drift card has blocking findings"
    return None


def developer_decides(retry: str | None, reply: str) -> str | None:
    """Why a failing attempt goes to the developer rather than the cascade; else None."""
    if QUESTION.search(reply):
        return "the agent asked a question; you decide."
    if retry is None:
        return "edited tests or rules need your judgment, not a retry; you decide."
    return None


def next_step(cascade: Cascade, state: CascadeState) -> Step | None:
    """The automatic step for a failing attempt within budget, if one is left."""
    if not state.retried:
        return "retry"
    if not state.escalated and state.tier == "cheap" and cascade.strong is not None:
        return "escalate"
    return None


def retry_prompt(why: str, card_text: str) -> str:
    return (
        f"Your last attempt is not done: {why}.\n\n"
        f"Drift card of your last attempt:\n{card_text}\n\n"
        f"Fix it. Continue the same task on the same branch. {UNATTENDED}"
    )


def escalation_prompt(
    packet: WorkPacket, why: str, card_text: str, rules: tuple[str, ...] = ()
) -> str:
    return (
        f"{initial_prompt(packet, rules)}\n"
        f"A cheaper model already worked on this branch and stopped short: {why}.\n"
        f"Drift card of its last attempt:\n{card_text}\n\n"
        "Start from the branch as it is; keep what is right and fix the rest."
    )
