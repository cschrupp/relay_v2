from pathlib import Path

from loop_fixture import SETTINGS, FakeAgent, FakePublisher, ScriptedConsole, git, packet, repo

from relay.loop.steer import run_packet
from relay.loop.workspace import (
    SCRATCH_DIRECTORY,
    commit_attempt,
    discard_packet,
    has_work,
    open_workspace,
    worktree_path,
)

__all__ = ["repo"]

BRANCH = "relay/8-add-a-helper-to-low"
EDITS = {
    "src/pkg/low/helper.py": "def helper():\n    return 1\n",
    f"{SCRATCH_DIRECTORY}/notes.txt": "temporary\n",
}


def test_accepted_packet_names_scratch_never_commits_it_and_removes_it(repo: Path) -> None:
    agent = FakeAgent(EDITS)

    run_packet(repo, packet(repo), SETTINGS, agent, FakePublisher(), ScriptedConsole("accept"))

    assert f"{SCRATCH_DIRECTORY}/" in agent.prompts[0]
    files = git(repo, "ls-tree", "-r", "--name-only", BRANCH).split()
    assert "src/pkg/low/helper.py" in files
    assert not [name for name in files if name.startswith(SCRATCH_DIRECTORY)]
    assert not worktree_path(repo, BRANCH).exists()


def test_rejected_packet_leaves_no_scratch(repo: Path) -> None:
    run_packet(
        repo, packet(repo), SETTINGS, FakeAgent(EDITS), FakePublisher(), ScriptedConsole("reject")
    )

    assert not (worktree_path(repo, BRANCH) / SCRATCH_DIRECTORY).exists()
    assert git(repo, "branch", "--list", BRANCH) == ""


def test_scratch_counts_as_no_work_and_cleanup_of_a_crashed_run_removes_it(repo: Path) -> None:
    workspace = open_workspace(repo, packet(repo))
    scratch = workspace.path / SCRATCH_DIRECTORY
    (scratch / "notes.txt").write_text("temporary\n")

    assert not has_work(workspace)
    assert commit_attempt(workspace, "attempt") == workspace.base_sha

    discard_packet(repo, workspace.branch)

    assert not scratch.exists()
