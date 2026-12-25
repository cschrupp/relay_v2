"""The steering loop: run one packet, show its drift card, apply the developer's decision.

attempt -> commit on the packet branch -> drift card + acceptance checks -> decision:
- `accept [reason]`  push the branch and open a pull request with the card; a card with
                     blocking findings or failed checks needs a reason, kept in the record;
- `redirect <text>`  resume the same session with the text and the card as feedback;
- `rule <spec>`      write a rule (see `relay.loop.rules`), then decide again;
- `reject`           drop the packet: worktree and branch are deleted.
With a `Cascade`, a failing attempt is retried or escalated before the developer
decides (see `relay.loop.cascade`). No attempt starts once the packet's token budget is
spent, and each session is interrupted when it goes over what is left of it.
The worktree is removed whenever the packet ends. If the loop is interrupted by an
error, the worktree and branch are left as they are for inspection.
With a `RunLog`, the run, every attempt and every decision are recorded as they happen
(see `relay.loop.record`). The developer's prompt is in `relay.loop.decide`.
"""

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from pathlib import Path

from relay.domain import (
    Accept,
    DriftCard,
    Redirect,
    Reject,
    RunRecord,
    WorkPacket,
)
from relay.domain.steer import Outcome
from relay.drift.card import build_card
from relay.loop.agent import Agent, TurnResult
from relay.loop.cascade import (
    AgentSettings,
    Cascade,
    CascadeState,
    Step,
    developer_decides,
    escalation_prompt,
    next_step,
    retry_prompt,
    retry_reason,
)
from relay.loop.checks import CheckResult, run_checks
from relay.loop.decide import Console, decide, unrecorded
from relay.loop.decide import parse_decision as parse_decision
from relay.loop.present import (
    Spend,
    format_card,
    format_reply,
    initial_prompt,
    pull_request_body,
    pull_request_title,
    redirect_prompt,
)
from relay.loop.publish import Publisher, PullRequestLookup, branch_pull_request
from relay.loop.record import RunLog, recover_pending
from relay.loop.rules import committed_rules
from relay.loop.spend import priced, spent_since, total_spend
from relay.loop.workspace import (
    Workspace,
    close_workspace,
    commit_attempt,
    has_work,
    open_workspace,
    protect,
    unprotect,
)
from relay.runtime.opencode import SessionSpec, Usage
from relay.store.runs import StoreError

OUTCOMES: dict[str, Outcome] = {
    "accept": "accepted",
    "redirect": "redirected",
    "reject": "rejected",
}


@dataclass
class PacketResult:
    base_sha: str
    branch: str
    records: list[RunRecord] = field(default_factory=lambda: [])
    cards: list[DriftCard] = field(default_factory=lambda: [])
    rules: list[str] = field(default_factory=lambda: [])
    pull_request: str | None = None
    title: str = ""


def attempt(
    workspace: Workspace,
    packet: WorkPacket,
    agent: Agent,
    session: str,
    prompt: str,
    title: str,
    number: int,
) -> tuple[DriftCard, list[CheckResult], TurnResult]:
    """One agent turn with tests and rules read-only, committed and measured."""
    protected = protect(workspace)
    try:
        turn = agent.turn(session, prompt)
    finally:
        unprotect(protected)
    head = commit_attempt(workspace, f"relay: {title} (attempt {number})")
    card = build_card(workspace.path, packet, head)
    return card, run_checks(workspace.path, packet.acceptance_commands), turn


def record_failure(log: RunLog | None) -> None:
    """Close the run as failed; the error that ended it is the one to report."""
    if log is None or log.run_id is None:
        return
    with contextlib.suppress(StoreError):
        log.finish("failed")


def run_packet(
    repo: Path,
    packet: WorkPacket,
    settings: AgentSettings,
    agent: Agent,
    publisher: Publisher,
    console: Console,
    issue_titles: Callable[[int], str | None] | None = None,
    log: RunLog | None = None,
    cascade: Cascade | None = None,
    find_pull_request: PullRequestLookup = branch_pull_request,
) -> PacketResult:
    """Run the packet until the developer accepts or rejects it.

    `issue_titles` looks up the packet's issue title for the commit and PR title. With
    `log`, runs a crash left pending are offered for cleanup first, then this run is
    recorded. `settings` is the model for the packet's tier; with `cascade`, failing
    attempts are retried and escalated before the developer decides.
    """
    if log is not None:
        recover_pending(repo, log, console.confirm, console.show, find_pull_request)
    issue_title = issue_titles(packet.issue) if issue_titles and packet.issue else None
    rules = committed_rules(repo, packet.base_sha)
    workspace = open_workspace(repo, packet)
    packet = packet.model_copy(update={"base_sha": workspace.base_sha})
    result = PacketResult(workspace.base_sha, workspace.branch)
    result.title = pull_request_title(packet, issue_title)
    console.show(f"Packet branch {workspace.branch} at {workspace.base_sha}")
    session = start_agent(workspace, packet, settings, agent, log)
    state = CascadeState(packet.tier)
    run = Steering(
        workspace, packet, settings, agent, session, publisher, console, result, log, cascade, state
    )
    run.rules = rules
    try:
        return steer(run)
    except Exception:
        record_failure(log)
        keep_or_remove(workspace, console)
        raise


def start_agent(
    workspace: Workspace,
    packet: WorkPacket,
    settings: AgentSettings,
    agent: Agent,
    log: RunLog | None,
) -> str:
    """Record the run and start the agent's session; if either fails, leave nothing behind."""
    spec = SessionSpec(
        workspace.path,
        settings.agent,
        settings.provider,
        settings.model,
        packet.token_budget,
        packet.cost_budget_usd,
    )
    try:
        if log is not None:
            log.start(packet, workspace.branch)
        return agent.start(spec)
    except Exception:
        close_workspace(workspace, keep_branch=False)
        record_failure(log)
        raise


def keep_or_remove(workspace: Workspace, console: Console) -> None:
    """After an error: remove a workspace that holds no work, else say where the work is."""
    if not has_work(workspace):
        close_workspace(workspace, keep_branch=False)
        console.show(f"Stopped before any change; removed {workspace.branch} and its worktree.")
        return
    console.show(
        f"Stopped. Kept for inspection: branch {workspace.branch}, worktree {workspace.path}.\n"
        f"Remove with: git worktree remove --force {workspace.path} && "
        f"git branch -D {workspace.branch}"
    )


@dataclass
class Steering:
    """One packet being steered: what is fixed, and where the cascade stands."""

    workspace: Workspace
    packet: WorkPacket
    settings: AgentSettings
    agent: Agent
    session: str
    publisher: Publisher
    console: Console
    result: PacketResult
    log: RunLog | None = None
    cascade: Cascade | None = None
    state: CascadeState = field(default_factory=lambda: CascadeState("cheap"))
    spent_before: int = 0
    cost_before: Decimal = Decimal(0)
    before: Usage | None = None
    rules: tuple[str, ...] = ()

    def tokens(self, shown: Shown) -> int:
        """Tokens spent on the packet so far, over every session."""
        return self.spent_before + shown.usage.tokens

    def cost(self, shown: Shown) -> Decimal:
        """US$ spent on the packet so far, over every session (unreported costs count 0)."""
        return self.cost_before + (shown.usage.cost_usd or Decimal(0))

    def budget_spent(self, shown: Shown) -> tuple[str, str] | None:
        """What ran out as (name, "(a of b)"); None while the token and cost budgets last."""
        if self.tokens(shown) >= self.packet.token_budget:
            return "token budget", f"({self.tokens(shown):,} of {self.packet.token_budget:,})"
        limit = self.packet.cost_budget_usd
        if limit is not None and self.cost(shown) >= limit:
            return "cost budget", f"(${self.cost(shown):.4f} of ${limit:.4f})"
        return None

    def budget_left(self, shown: Shown) -> bool:
        return self.budget_spent(shown) is None


@dataclass(frozen=True)
class Shown:
    """One attempt as the developer saw it."""

    card: DriftCard
    card_text: str
    failing: str | None
    record: RunRecord
    usage: Usage
    retry: str | None = None
    reply: str = ""

    @property
    def needs_reason(self) -> bool:
        return self.failing is not None


def failing_reason(card: DriftCard, checks: list[CheckResult]) -> str | None:
    """Why an attempt is not good enough: failed checks or blocking findings; else None."""
    if not all(check.passed for check in checks):
        return "acceptance checks failed"
    if card.blocking:
        return "the drift card has blocking findings"
    return None


def show_attempt(run: Steering, number: int, prompt: str) -> Shown:
    """Run one attempt, show its card with what it cost, and record it."""
    card, checks, turn = attempt(
        run.workspace, run.packet, run.agent, run.session, prompt, run.result.title, number
    )
    usage = run.agent.usage(run.session)
    spent = spent_since(usage, run.before)
    run.before = usage
    cost, source = priced(run.settings, spent)
    spend = Spend(
        run.settings.name,
        spent.input_tokens,
        spent.output_tokens,
        cost,
        source,
        spent.cache_read_tokens,
        spent.cache_write_tokens,
    )
    card_text = format_card(card, checks, turn.failure, spend)
    run.console.show(card_text + format_reply(turn.reply))
    run.result.cards.append(card)
    record = RunRecord(
        provider=run.settings.provider,
        model=run.settings.model,
        role=run.packet.role,
        tier=run.state.tier,
        input_tokens=spent.input_tokens,
        output_tokens=spent.output_tokens,
        reasoning_tokens=spent.reasoning_tokens,
        cache_read_tokens=spent.cache_read_tokens,
        cache_write_tokens=spent.cache_write_tokens,
        cost_usd=cost,
        cost_source=source,
    )
    if run.log is not None:
        run.log.attempt(number, record, card)
    failing = failing_reason(card, checks)
    retry = retry_reason(card, checks)
    return Shown(card, card_text, failing, record, usage, retry, turn.reply)


def automatic_step(run: Steering, shown: Shown) -> Step | None:
    """The cascade's step for this attempt, or None when the developer decides."""
    if run.cascade is None or shown.failing is None:
        return None
    handed_over = developer_decides(shown.retry, shown.reply)
    if handed_over is not None:
        run.console.show(f"Relay: {handed_over}")
        return None
    step = next_step(run.cascade, run.state)
    spent = run.budget_spent(shown)
    if step is not None and spent is not None:
        run.console.show(f"Relay: {spent[0]} spent {spent[1]}; you decide.")
        return None
    return step


def take_step(run: Steering, number: int, shown: Shown, step: Step) -> str:
    """Record Relay's decision, prepare the model for the next attempt; return its prompt."""
    why = shown.retry or shown.failing or "not good enough"
    strong = run.cascade.strong if run.cascade is not None else None
    if step == "escalate" and strong is not None:
        text = f"escalate to {strong.name}: {why}"
    else:
        text = f"retry on {run.settings.name}: {why}"
    decision = Redirect(text=text)
    if run.log is not None:
        run.log.decision(number, decision, by="relay")
    run.result.records.append(shown.record.model_copy(update={"outcome": "redirected"}))
    run.console.show(f"Relay: {text}")
    if step == "retry" or strong is None:
        run.state.retried = True
        return retry_prompt(why, shown.card_text)
    run.spent_before += shown.usage.tokens
    run.cost_before = run.cost(shown)
    run.state.tier, run.state.escalated, run.settings, run.before = "strong", True, strong, None
    left = run.packet.token_budget - run.spent_before
    cost_left = None
    if run.packet.cost_budget_usd is not None:
        cost_left = max(run.packet.cost_budget_usd - run.cost_before, Decimal(0))
    spec = SessionSpec(
        run.workspace.path, strong.agent, strong.provider, strong.model, left, cost_left
    )
    run.session = run.agent.start(spec)
    return escalation_prompt(run.packet, why, shown.card_text, run.rules)


def ask_decision(run: Steering, number: int, shown: Shown) -> Accept | Redirect | Reject:
    """The developer's decision on a shown attempt, recorded with its outcome."""
    noted = partial(run.log.decision, number) if run.log is not None else unrecorded
    repo, left = run.workspace.repo, run.budget_left(shown)
    spent = run.budget_spent(shown)
    name = spent[0] if spent is not None else "token budget"
    decision = decide(repo, run.console, shown.needs_reason, run.result.rules, noted, left, name)
    reason = decision.reason if isinstance(decision, Accept) else None
    update = {"outcome": OUTCOMES[decision.kind], "accept_reason": reason}
    run.result.records.append(shown.record.model_copy(update=update))
    return decision


def conclude(run: Steering, decision: Accept | Reject, shown: Shown, number: int) -> None:
    """Publish an accepted packet, record the outcome and remove the worktree."""
    if isinstance(decision, Accept):
        total = total_spend(run.result.records)
        body = pull_request_body(
            run.packet, run.workspace.base_sha, shown.card_text, decision.reason, total, number
        )
        run.result.pull_request = run.publisher.publish(run.workspace, run.result.title, body)
        run.console.show(f"Pull request: {run.result.pull_request}")
    if run.log is not None:
        outcome = "accepted" if isinstance(decision, Accept) else "rejected"
        run.log.finish(outcome, run.result.pull_request)
    close_workspace(run.workspace, keep_branch=isinstance(decision, Accept))


def steer(run: Steering) -> PacketResult:
    """Attempt and show the card; let the cascade or the developer decide; repeat."""
    prompt = initial_prompt(run.packet, run.rules)
    while True:
        number = len(run.result.cards) + 1
        shown = show_attempt(run, number, prompt)
        step = automatic_step(run, shown)
        if step is not None:
            prompt = take_step(run, number, shown, step)
            continue
        decision = ask_decision(run, number, shown)
        if isinstance(decision, Redirect):
            prompt = redirect_prompt(decision.text, shown.card_text)
            continue
        conclude(run, decision, shown, number)
        return run.result
