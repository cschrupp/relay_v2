"""`relay run --dry-run`: print the plan a run would follow, and create nothing."""

from pathlib import Path

import pytest

from conftest import FixtureRepo
from relay.cli.main import main

BASE = {
    "src/pkg/__init__.py": "",
    "src/pkg/low/__init__.py": "x = 1\n",
    "tests/test_low.py": "def test_low():\n    pass\n",
}
MODELS = """
implementer:
  cheap: {provider: openrouter, model: m1, family: deepseek}
  strong: {provider: anthropic, model: m2, family: claude}
"""
PACKET = (
    'goal: add a helper to low\nbase_sha: "{base}"\n'
    'allowed_paths: ["src/pkg/**", "tests/**"]\n'
    "expected_lines: {{source: 20, tests: 20}}\n"
    'acceptance_commands: ["pytest"]\ntoken_budget: 1000\nrole: implementer\ntier: cheap\n'
    "issue: 8\n"
)


@pytest.fixture
def dry_repo(repo: FixtureRepo, tmp_path: Path) -> tuple[FixtureRepo, Path]:
    """A repository with a models file, and a packet pointing at its base commit."""
    (repo.path / ".relay").mkdir()
    (repo.path / ".relay" / "models.yaml").write_text(MODELS)
    packet = tmp_path / "packet.yaml"
    packet.write_text(PACKET.format(base=repo.commit(BASE, "base")))
    return repo, packet


def test_dry_run_prints_the_plan_and_creates_nothing(
    dry_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = dry_repo

    assert main(["run", str(packet), "--repo", str(repo.path), "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert f"Base: {repo.git('rev-parse', 'HEAD')}" in out
    assert "Branch: relay/8-add-a-helper-to-low" in out
    assert "Agent: implementer" in out
    assert "Starting model: openrouter/m1" in out
    assert "Escalation model: anthropic/m2" in out
    assert "Cascade: on" in out
    assert "Token budget: 1,000" in out
    assert "add a helper to low" in out
    assert repo.git("branch", "--list", "relay/*") == ""
    assert not (repo.path / ".git" / "relay-worktrees").exists()
    assert not (repo.path / ".git" / "relay" / "runs.sqlite").exists()


def test_dry_run_with_model_fixes_it_and_escalates_to_none(
    dry_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = dry_repo

    args = ["run", str(packet), "--repo", str(repo.path), "--dry-run", "--model", "p/m"]
    assert main(args) == 0

    out = capsys.readouterr().out
    assert "Starting model: p/m" in out
    assert "Escalation model: none" in out
    assert "Cascade: on" in out


def test_dry_run_with_no_cascade_turns_it_off(
    dry_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = dry_repo

    assert main(["run", str(packet), "--repo", str(repo.path), "--dry-run", "--no-cascade"]) == 0

    assert "Cascade: off" in capsys.readouterr().out


def test_dry_run_shows_the_committed_rules(
    dry_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = dry_repo
    base = repo.commit({".relay/rules.yaml": "rules:\n- text: annotate every test\n"}, "rules")
    packet.write_text(PACKET.format(base=base))

    assert main(["run", str(packet), "--repo", str(repo.path), "--dry-run"]) == 0

    assert "- annotate every test" in capsys.readouterr().out
