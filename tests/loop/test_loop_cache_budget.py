"""Cache tokens: shown on the card, recorded in the store, and bounded by a cost budget."""

from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from loop_fixture import Edits, FakeAgent, FakePublisher, ScriptedConsole, packet, repo

from relay.cli.main import main
from relay.domain import PacketError, load_work_packet
from relay.loop.agent import OpenCodeAgent, TurnResult
from relay.loop.record import RunLog, store_path
from relay.loop.steer import AgentSettings, Cascade, PacketResult, run_packet
from relay.runtime.opencode import SessionEvent
from relay.runtime.session import SessionSpec
from relay.runtime.usage import Usage
from relay.store.runs import Developer, RunStore

__all__ = ["repo"]

PASSING: Edits = {"src/pkg/low/helper.py": "def helper():\n    return 1\n"}
CHEAP = AgentSettings("implementer", "openrouter", "cheap-model")
ESCALATING = Cascade(AgentSettings("implementer", "anthropic", "strong-model"))
DEVELOPER = Developer("Dev", "dev@example.com")


class CacheHeavyAgent(FakeAgent):
    """One session per start; each turn counts 42 input tokens, reads 61,000 and writes 9,000
    cache tokens."""

    def __init__(self, *turns: Edits, cost: Decimal | None = None) -> None:
        super().__init__(*turns)
        self.cost = cost
        self.specs: list[SessionSpec] = []
        self.turns_in: Counter[str] = Counter()

    def start(self, spec: SessionSpec) -> str:
        super().start(spec)
        self.specs.append(spec)
        return f"ses_{len(self.specs)}"

    def turn(self, session: str, prompt: str) -> TurnResult:
        self.turns_in[session] += 1
        return super().turn(session, prompt)

    def usage(self, session: str) -> Usage:
        done = self.turns_in[session]
        cost = self.cost * done if self.cost is not None else None
        source = "runtime" if cost is not None else None
        return Usage(42 * done, 3000 * done, 200 * done, 61_000 * done, 9_000 * done, cost, source)


def steer(
    repo: Path, agent: CacheHeavyAgent, console: ScriptedConsole, **changes: object
) -> PacketResult:
    return run_packet(
        repo,
        packet(repo, **changes),
        CHEAP,
        agent,
        FakePublisher(),
        console,
        None,
        None,
        ESCALATING,
    )


def test_the_card_shows_cache_tokens_and_the_store_keeps_every_kind(repo: Path) -> None:
    console = ScriptedConsole("accept")
    log = RunLog(RunStore(store_path(repo)), DEVELOPER)

    run_packet(
        repo, packet(repo), CHEAP, CacheHeavyAgent(PASSING), FakePublisher(), console, None, log
    )
    log.store.close()

    card = "42 tokens in, 3,000 out, cache 61,000 read / 9,000 written, cost not reported"
    assert card in console.text()
    store = RunStore(store_path(repo))
    [run] = store.runs()
    store.close()
    record = run.attempts[0].record
    assert (record.input_tokens, record.output_tokens, record.reasoning_tokens) == (42, 3000, 200)
    assert (record.cache_read_tokens, record.cache_write_tokens) == (61_000, 9_000)


def test_relay_runs_lists_the_cache_tokens(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    log = RunLog(RunStore(store_path(repo)), DEVELOPER)
    agent = CacheHeavyAgent(PASSING)
    run_packet(
        repo, packet(repo), CHEAP, agent, FakePublisher(), ScriptedConsole("accept"), None, log
    )
    log.store.close()

    assert main(["runs", "--repo", str(repo)]) == 0

    assert "(cache 61,000 read / 9,000 written)" in capsys.readouterr().out


def test_a_spent_cost_budget_stops_the_cascade_though_tokens_are_far_under(repo: Path) -> None:
    agent = CacheHeavyAgent({}, {}, cost=Decimal("0.46"))
    console = ScriptedConsole("redirect try harder", "reject")

    result = steer(repo, agent, console, cost_budget_usd="0.60")

    assert [r.outcome for r in result.records] == ["redirected", "rejected"]
    assert "Relay: cost budget spent ($0.9200 of $0.6000); you decide." in console.text()
    assert "The packet's cost budget is spent: accept, rule or reject." in console.text()
    assert len(agent.specs) == 1


def test_escalation_gets_what_is_left_of_the_cost_budget(repo: Path) -> None:
    agent = CacheHeavyAgent({}, {}, PASSING, cost=Decimal("0.46"))

    steer(repo, agent, ScriptedConsole("accept"), cost_budget_usd="2.00")

    assert [s.cost_budget for s in agent.specs] == [Decimal("2.00"), Decimal("1.08")]


def test_without_a_cost_budget_nothing_changes(repo: Path) -> None:
    agent = CacheHeavyAgent({}, {}, PASSING, cost=Decimal("5"))

    steer(repo, agent, ScriptedConsole("accept"))

    assert [s.cost_budget for s in agent.specs] == [None, None]


class CostClient:
    """Three steps; after each the session's cache-heavy totals grow by 62 tokens and $0.20."""

    def __init__(self, cost: Decimal | None) -> None:
        self.cost = cost
        self.steps = 0
        self.interrupted = 0

    def check_health(self) -> str:
        return "2.6.4"

    def create_session(self, spec: SessionSpec) -> str:
        return "ses_1"

    def run(self, session: str, prompt: str) -> Iterator[SessionEvent]:
        for _ in range(3):
            if self.interrupted:
                return
            self.steps += 1
            yield SessionEvent("message.part.updated", {"part": {"type": "step-finish"}})
        yield SessionEvent("session.idle", {})

    def usage(self, session: str) -> Usage:
        cost = self.cost * self.steps if self.cost is not None else None
        return Usage(14 * self.steps, 48 * self.steps, 0, 50_000 * self.steps, 0, cost, "runtime")

    def interrupt(self, session: str) -> None:
        self.interrupted += 1


def agent_with(client: CostClient, shown: list[str]) -> OpenCodeAgent:
    return OpenCodeAgent(client, shown.append)  # type: ignore[arg-type]


def test_the_agent_interrupts_a_cache_heavy_session_over_its_cost_budget() -> None:
    client, shown = CostClient(Decimal("0.20")), []
    agent = agent_with(client, shown)
    spec = SessionSpec(Path("/w"), "implementer", "p", "m", 300_000, Decimal("0.30"))

    turn = agent.turn(agent.start(spec), "go")

    assert (client.steps, client.interrupted) == (2, 1)
    assert turn.failure == "cost budget exceeded: $0.4000 of $0.3000; interrupted"


def test_without_a_cost_budget_the_same_session_runs_to_the_end() -> None:
    client = CostClient(Decimal("0.20"))
    agent = agent_with(client, [])

    turn = agent.turn(agent.start(SessionSpec(Path("/w"), "implementer", "p", "m", 300_000)), "go")

    assert (client.steps, client.interrupted, turn.failure) == (3, 0, None)


def test_a_cost_budget_that_cannot_be_checked_says_so_once() -> None:
    client, shown = CostClient(None), []
    agent = agent_with(client, shown)
    spec = SessionSpec(Path("/w"), "implementer", "p", "m", 300_000, Decimal("0.30"))

    turn = agent.turn(agent.start(spec), "go")

    assert (client.steps, client.interrupted, turn.failure) == (3, 0, None)
    warning = "  cost budget not enforced: OpenCode reports no cost for this model"
    assert shown.count(warning) == 1


def test_packet_cost_budget_is_optional_and_positive(tmp_path: Path) -> None:
    base = (Path(__file__).parents[1] / "domain" / "packet.yaml").read_text()
    path = tmp_path / "packet.yaml"
    path.write_text(base)
    assert load_work_packet(path).cost_budget_usd is None
    path.write_text(base + "cost_budget_usd: 0.5\n")
    assert load_work_packet(path).cost_budget_usd == Decimal("0.5")
    path.write_text(base + "cost_budget_usd: 0\n")
    with pytest.raises(PacketError, match="cost_budget_usd"):
        load_work_packet(path)
