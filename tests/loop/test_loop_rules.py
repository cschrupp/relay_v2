"""The developer's rules reach the agent, and a rule no check enforces says so."""

from pathlib import Path

import pytest
from loop_fixture import Edits, FakeAgent, FakePublisher, ScriptedConsole, git, packet, repo

from relay.domain import RulesError
from relay.loop.present import initial_prompt
from relay.loop.rules import NOT_ENFORCED
from relay.loop.steer import AgentSettings, Cascade, run_packet

__all__ = ["repo"]

FAILING: Edits = {}  # the acceptance check wants src/pkg/low/helper.py
CHEAP = AgentSettings("implementer", "openrouter", "cheap-model")
ESCALATING = Cascade(AgentSettings("implementer", "anthropic", "strong-model"))
RULES = "rules:\n- text: annotate every test\n- text: keep helpers small\n"
LISTED = (
    "Follow this project's rules, made by the developer:\n"
    "- annotate every test\n- keep helpers small\n"
)


def steer(repo: Path, agent: FakeAgent, *answers: str) -> ScriptedConsole:
    console = ScriptedConsole(*answers)
    run_packet(repo, packet(repo), CHEAP, agent, FakePublisher(), console, None, None, ESCALATING)
    return console


def write_rules(repo: Path, text: str, commit: bool = True) -> None:
    (repo / ".relay").mkdir()
    (repo / ".relay/rules.yaml").write_text(text)
    if commit:
        git(repo, "add", ".relay/rules.yaml")
        git(repo, "commit", "-q", "-m", "rules")


def test_committed_rules_are_in_the_first_and_the_escalation_prompt(repo: Path) -> None:
    write_rules(repo, RULES)
    agent = FakeAgent(FAILING, FAILING, FAILING)

    steer(repo, agent, "reject")

    first, retry, escalation = agent.prompts
    assert LISTED in first and LISTED in escalation
    assert LISTED not in retry  # the same session has them already


def test_uncommitted_rules_are_not_shown_to_the_agent(repo: Path) -> None:
    write_rules(repo, RULES, commit=False)
    agent = FakeAgent({"src/pkg/low/helper.py": "y = 2\n"})

    steer(repo, agent, "reject")

    assert agent.prompts == [initial_prompt(packet(repo))]


def test_without_rules_the_prompt_is_unchanged(repo: Path) -> None:
    assert initial_prompt(packet(repo)) == (
        "Add a helper to low\n\n"
        "Change only files matching:\n- src/pkg/**\n- tests/**\n\n"
        "Aim for about 20 net lines of source and 20 of tests.\n"
        "Do not edit existing tests or rule files (.importlinter, .relay/); they are read-only."
        " Do not add dependencies.\n"
        "Put temporary files in .relay-scratch/ at the root of the worktree; it is never"
        " committed.\n"
        "You run unattended: nobody can answer a question or approve a permission during the"
        " turn. If you cannot go on without an answer, stop and state the question in your final"
        ' reply, which must then start with a line "QUESTION: ..."; the developer reads it.\n\n'
        "The work is accepted when these pass:\n- `test -f src/pkg/low/helper.py`\n"
    )


def test_an_unreadable_rules_file_stops_the_run_before_it_starts(repo: Path) -> None:
    write_rules(repo, "rules: 3\n")

    with pytest.raises(RulesError):
        steer(repo, FakeAgent(FAILING))

    assert git(repo, "branch", "--list", "relay/*") == ""


@pytest.mark.parametrize(
    ("answers", "told"),
    [
        (("rule keep helpers small",), True),
        (("rule pkg.low must not import pkg.high", "n"), True),
        (("rule pkg.low must not import pkg.high", "y"), False),
    ],
)
def test_a_rule_without_a_check_says_so(repo: Path, answers: tuple[str, ...], told: bool) -> None:
    console = steer(repo, FakeAgent({"src/pkg/low/helper.py": "y = 2\n"}), *answers, "reject")

    assert (NOT_ENFORCED in console.shown) is told
