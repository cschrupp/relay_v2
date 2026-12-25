"""What an attempt may write, and what Relay says it changed."""

import subprocess
from pathlib import Path

from loop_fixture import (
    SETTINGS,
    Edits,
    FakeAgent,
    FakePublisher,
    ScriptedConsole,
    git,
    packet,
    repo,
)

from relay.loop.agent import TurnResult
from relay.loop.steer import PacketResult, run_packet
from relay.loop.workspace import changed_files, open_workspace, snapshot

__all__ = ["repo"]

HELPER: Edits = {"src/pkg/low/helper.py": "y = 1\n"}


def run(repo: Path, agent: FakeAgent, console: ScriptedConsole) -> PacketResult:
    return run_packet(repo, packet(repo), SETTINGS, agent, FakePublisher(), console)


def test_a_later_attempt_can_edit_a_test_the_agent_added(repo: Path) -> None:
    agent = FakeAgent(
        {**HELPER, "tests/test_helper.py": "def test_helper():\n    pass\n"},
        {"tests/test_helper.py": "def test_helper():\n    assert True\n"},
    )

    result = run(repo, agent, ScriptedConsole("redirect assert something", "reject"))

    assert agent.blocked_writes == []
    assert [f.kind for f in result.cards[1].findings] == []


def test_the_bases_tests_and_rules_stay_read_only_in_a_later_attempt(repo: Path) -> None:
    edits: Edits = {"tests/test_low.py": "", ".importlinter": ""}
    agent = FakeAgent(HELPER, edits)

    run(repo, agent, ScriptedConsole("redirect again", "reject"))

    assert agent.blocked_writes == ["tests/test_low.py", ".importlinter"]


class ShellAgent(FakeAgent):
    """Runs one shell command per turn: git sees its writes, no edit tool does."""

    def __init__(self, *commands: str) -> None:
        super().__init__(*[{} for _ in commands])
        self.commands = list(commands)

    def turn(self, session: str, prompt: str) -> TurnResult:
        assert self.spec is not None
        subprocess.run(self.commands.pop(0), shell=True, cwd=self.spec.directory, check=True)
        return super().turn(session, prompt)


def test_editing_a_base_test_past_the_protection_is_still_blocking(repo: Path) -> None:
    edit = "chmod u+w tests/test_low.py && echo 'def test_low(): assert 1' > tests/test_low.py"

    result = run(repo, ShellAgent(edit), ScriptedConsole("reject"))

    [finding] = [f for f in result.cards[0].findings if f.kind == "edited_test"]
    assert (finding.severity, finding.message) == ("blocking", "existing test edited")
    assert finding.path == "tests/test_low.py"


def test_files_written_through_the_shell_are_listed_per_turn(repo: Path) -> None:
    first = "echo 'y = 1' > src/pkg/low/helper.py && rm README.md && echo x > .relay-scratch/n"
    agent = ShellAgent(first, "echo 'y = 2' > src/pkg/low/helper.py", "true")
    console = ScriptedConsole("redirect more", "redirect more", "reject")

    run(repo, agent, console)

    assert [text for text in console.shown if "Files changed" in text] == [
        "  Files changed: README.md, src/pkg/low/helper.py",
        "  Files changed: src/pkg/low/helper.py",
        "  Files changed: none",
    ]


def test_changes_made_before_the_turn_are_not_the_turns(repo: Path) -> None:
    workspace = open_workspace(repo, packet(repo))
    (workspace.path / "README.md").write_text("the developer's edit\n")
    before = snapshot(workspace)
    (workspace.path / "new.py").write_text("z = 1\n")
    git(workspace.path, "add", "-A")
    git(workspace.path, "commit", "-q", "-m", "the agent commits by itself")

    assert changed_files(workspace, before, snapshot(workspace)) == ["new.py"]
