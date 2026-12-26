"""What the developer and the agent read: the card, the prompts, the pull request body."""

import re
from dataclasses import dataclass
from decimal import Decimal

from relay.domain import DriftCard, WorkPacket
from relay.loop.checks import CheckResult
from relay.loop.workspace import SCRATCH_DIRECTORY

TITLE_LENGTH = 70
REPLY_START, REPLY_END = 500, 1000
UNATTENDED = (
    "You run unattended: nobody can answer a question or approve a permission during the "
    "turn. If you cannot go on without an answer, stop and state the question in your final "
    'reply, which must then start with a line "QUESTION: ..."; the developer reads it.'
)
CLAUSE_END = re.compile(r":\s|\.\s|;\s|\n|\.$")


@dataclass(frozen=True)
class Spend:
    """What the agent used: one attempt's share, or a packet's total."""

    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    cost_source: str | None
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def text(self) -> str:
        cost = "cost not reported"
        if self.cost_usd is not None:
            cost = f"${self.cost_usd:.4f} ({self.cost_source})"
        tokens = f"{self.input_tokens:,} tokens in, {self.output_tokens:,} out"
        cache = cache_text(self.cache_read_tokens, self.cache_write_tokens)
        parts = [self.model, tokens, *([cache] if cache else []), cost]
        return ", ".join(parts)


def cache_text(read: int | None, written: int | None) -> str:
    """The cache tokens used, like "cache 61,000 read / 9,000 written"; "" when there were none.

    Input tokens exclude cached ones, so without this a cache-heavy turn looks tiny.
    """
    if not read and not written:
        return ""
    return f"cache {read or 0:,} read / {written or 0:,} written"


def format_card(
    card: DriftCard, checks: list[CheckResult], failure: str | None, spend: Spend | None = None
) -> str:
    """The drift card with the agent's spend and the acceptance results, as plain text."""
    expected, actual = card.expected_lines, card.actual_lines
    lines = [
        f"Drift card {card.base_sha[:12]}..{card.result_sha[:12]}",
        f"  Net lines: source {actual.source:+} (expected {expected.source}), "
        f"tests {actual.tests:+} (expected {expected.tests})",
    ]
    if spend is not None:
        lines.append(f"  Agent: {spend.text()}")
    if failure:
        lines.append(f"  Agent failed: {failure}")
    for finding in card.findings:
        where = (
            f" [{finding.path}{f':{finding.line}' if finding.line else ''}]" if finding.path else ""
        )
        lines.append(f"  {finding.severity.upper():<8} {finding.kind}: {finding.message}{where}")
    if not card.findings:
        lines.append("  No drift findings.")
    for check in checks:
        lines.append(f"  {'PASS' if check.passed else 'FAIL'}     {check.command}")
        if not check.passed and check.tail:
            lines += [f"           {line}" for line in check.tail.splitlines()]
    return "\n".join(lines)


def format_reply(reply: str) -> str:
    """The agent's last message to show under the card; "" when there is none.

    A long one keeps its start and, since questions come last, more of its end.
    """
    if not reply:
        return ""
    if len(reply) > REPLY_START + REPLY_END:
        cut = len(reply) - REPLY_START - REPLY_END
        reply = f"{reply[:REPLY_START]}\n[... {cut:,} characters ...]\n{reply[-REPLY_END:]}"
    return "\n".join(["", "  Agent's last message:", *(f"    {x}" for x in reply.splitlines())])


def initial_prompt(packet: WorkPacket, rules: tuple[str, ...] = ()) -> str:
    """The first prompt of a session; `rules` are the project's rules at the packet's base."""
    paths = "\n".join(f"- {path}" for path in packet.allowed_paths)
    commands = "\n".join(f"- `{command}`" for command in packet.acceptance_commands)
    listed = "".join(f"- {' '.join(rule.split())}\n" for rule in rules)
    ruled = f"Follow this project's rules, made by the developer:\n{listed}\n" if rules else ""
    return (
        f"{packet.goal}\n\n"
        f"Change only files matching:\n{paths}\n\n"
        f"Aim for about {packet.expected_lines.source} net lines of source and "
        f"{packet.expected_lines.tests} of tests.\n"
        "Do not edit existing tests or rule files (.importlinter, .relay/); they are "
        "read-only. Do not add dependencies.\n"
        f"Put temporary files in {SCRATCH_DIRECTORY}/ at the root of the worktree; it is "
        "never committed.\n"
        f"{UNATTENDED}\n\n"
        f"{ruled}"
        f"The work is accepted when these pass:\n{commands}\n"
    )


def redirect_prompt(text: str, card_text: str) -> str:
    return (
        f"The developer redirects: {text}\n\n"
        f"Drift card of your last attempt:\n{card_text}\n\n"
        f"Continue the same task on the same branch. {UNATTENDED}"
    )


def shorten(text: str, limit: int = TITLE_LENGTH) -> str:
    """At most `limit` characters, cut at a word boundary."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit + 1].rfind(" ")
    return text[:cut] if cut > 0 else text[:limit]


def pull_request_title(packet: WorkPacket, issue_title: str | None) -> str:
    """The issue's title when there is one, else the goal's first clause; under 70 chars."""
    if issue_title:
        return shorten(issue_title)
    return shorten(CLAUSE_END.split(packet.goal.strip(), maxsplit=1)[0])


def pull_request_body(
    packet: WorkPacket,
    base_sha: str,
    card_text: str,
    reason: str | None,
    total: Spend | None = None,
    attempts: int = 1,
    needs_reason: bool = False,
) -> str:
    """`needs_reason`: the accepted card had blocking findings or failed checks."""
    issue = f"Closes #{packet.issue}\n\n" if packet.issue else ""
    spent = f"Agent: {total.text()} over {attempts} attempt(s)\n\n" if total else ""
    label = "Accepted with blocking findings or failed checks" if needs_reason else "Accepted"
    accepted = f"\n\n{label}: {reason}" if reason else ""
    return (
        f"{issue}{packet.goal}\n\nBase: `{base_sha}`\n\n{spent}```\n{card_text}\n```"
        f"{accepted}\n\nOpened by `relay run`."
    )
