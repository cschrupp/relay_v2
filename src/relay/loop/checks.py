"""Run a packet's acceptance commands in its worktree.

A check must judge the files as committed, so tool caches the agent left behind are
switched off: ruff's cache is keyed by each file, not by what the file's imports resolve
to, so moving `conftest.py` left an old "clean" verdict on a file that now fails.
A check that cannot run is a FAIL, never a PASS.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_SECONDS = 30 * 60
TAIL_LINES = 15
CLEAN_ENVIRONMENT = {"RUFF_NO_CACHE": "true"}


@dataclass(frozen=True)
class CheckResult:
    command: str
    exit_code: int
    tail: str

    @property
    def passed(self) -> bool:
        return self.exit_code == 0


def run_checks(directory: Path, commands: tuple[str, ...]) -> list[CheckResult]:
    """Run every command through the shell, in order, keeping the end of its output."""
    results: list[CheckResult] = []
    for command in commands:
        try:
            done = subprocess.run(
                command,
                shell=True,
                cwd=directory,
                env={**os.environ, **CLEAN_ENVIRONMENT},
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SECONDS,
            )
            code, output = done.returncode, done.stdout + done.stderr
        except subprocess.TimeoutExpired:
            code, output = -1, f"timed out after {TIMEOUT_SECONDS} s"
        except OSError as error:
            code, output = -1, f"could not run: {error}"
        tail = "\n".join(output.strip().splitlines()[-TAIL_LINES:])
        results.append(CheckResult(command, code, tail))
    return results
