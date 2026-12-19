import shlex
import subprocess
import sys
from pathlib import Path

from relay.loop.checks import run_checks

RUFF = f"{shlex.quote(sys.executable)} -m ruff check ."


def ruff_project(root: Path) -> None:
    (root / "pyproject.toml").write_text(
        '[tool.ruff]\nsrc = ["tests"]\n[tool.ruff.lint]\nselect = ["I"]\n'
    )
    (root / "tests").mkdir()
    (root / "tests/test_a.py").write_text("import pytest\nfrom conftest import fixture\n")


def test_a_cache_left_by_the_agent_cannot_turn_a_failing_check_into_a_pass(tmp_path: Path) -> None:
    """Moving `conftest.py` into `src` makes `from conftest import` first-party, so the
    import block needs a blank line. ruff's cache is keyed by file, so it still said
    "clean" for the unchanged importer: the card showed PASS while a fresh checkout failed.
    """
    ruff_project(tmp_path)
    agent_run = subprocess.run(RUFF.split(), cwd=tmp_path, capture_output=True, check=False)
    assert agent_run.returncode == 0
    (tmp_path / "tests/conftest.py").write_text("fixture = 1\n")

    [result] = run_checks(tmp_path, (RUFF,))

    assert not result.passed
    assert "I001" in result.tail


def test_a_passing_check_passes(tmp_path: Path) -> None:
    ruff_project(tmp_path)

    [result] = run_checks(tmp_path, (RUFF,))

    assert result.passed


def test_a_check_that_cannot_run_fails_instead_of_passing(tmp_path: Path) -> None:
    [missing_command, missing_directory] = [
        run_checks(tmp_path, ("relay-no-such-command",))[0],
        run_checks(tmp_path / "gone", ("true",))[0],
    ]

    assert not missing_command.passed
    assert not missing_directory.passed
    assert "could not run" in missing_directory.tail
