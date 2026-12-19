"""Edited tests and rule files go to the developer; they are never retried automatically.

Tasks 1 and 3 of the measurement phase: retrying on an edited-test finding pushed the agent
to bend the architecture (an importlib hack, an out-of-band migration) rather than make the
edit it needed, and some test edits are legitimate (a schema version bump).
"""

from pathlib import Path

from loop_fixture import Edits, FakeAgent, FakePublisher, ScriptedConsole, packet, repo

from relay.loop.steer import AgentSettings, Cascade, PacketResult, run_packet

__all__ = ["repo"]

HELPER = {"src/pkg/low/helper.py": "def helper():\n    return 1\n"}
DELETES_A_TEST: Edits = {**HELPER, "tests/test_low.py": None}
DELETES_A_RULE: Edits = {**HELPER, ".importlinter": None}
LAYER_VIOLATION: Edits = {"src/pkg/low/helper.py": "from pkg.high import y\n"}
CHEAP = AgentSettings("implementer", "openrouter", "cheap-model")
ESCALATING = Cascade(AgentSettings("implementer", "anthropic", "strong-model"))
NOTICE = "Relay: edited tests or rules need your judgment, not a retry; you decide."


def steer(repo: Path, agent: FakeAgent, console: ScriptedConsole) -> PacketResult:
    return run_packet(
        repo, packet(repo), CHEAP, agent, FakePublisher(), console, None, None, ESCALATING
    )


def test_an_edited_test_with_passing_checks_goes_to_the_developer(repo: Path) -> None:
    agent, console = FakeAgent(DELETES_A_TEST), ScriptedConsole("reject")

    result = steer(repo, agent, console)

    assert len(agent.prompts) == 1 and len(console.questions) == 1
    assert [r.outcome for r in result.records] == ["rejected"]
    assert NOTICE in console.text()


def test_an_edited_rule_with_passing_checks_goes_to_the_developer(repo: Path) -> None:
    agent, console = FakeAgent(DELETES_A_RULE), ScriptedConsole("reject")

    result = steer(repo, agent, console)

    assert len(agent.prompts) == 1 and len(console.questions) == 1
    assert [r.outcome for r in result.records] == ["rejected"]
    assert NOTICE in console.text()


def test_failed_checks_still_retry_even_when_a_test_was_edited(repo: Path) -> None:
    agent = FakeAgent({"tests/test_low.py": None}, HELPER)
    console = ScriptedConsole("accept the deleted test is obsolete")

    result = steer(repo, agent, console)

    assert [r.outcome for r in result.records] == ["redirected", "accepted"]
    assert "Relay: retry on openrouter/cheap-model: acceptance checks failed" in console.text()
    assert console.text().count(NOTICE) == 1  # the second card, checks passing, is the developer's


def test_other_blocking_findings_still_retry(repo: Path) -> None:
    agent, console = FakeAgent(LAYER_VIOLATION, HELPER), ScriptedConsole("accept")

    result = steer(repo, agent, console)

    assert [r.outcome for r in result.records] == ["redirected", "accepted"]
    assert "the drift card has blocking findings" in console.text()
    assert NOTICE not in console.text()
