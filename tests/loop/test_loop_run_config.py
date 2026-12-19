"""`relay run` records its configuration; `relay runs` groups totals by it."""

from pathlib import Path

import pytest
from loop_fixture import FakeAgent, FakePublisher, ScriptedConsole, packet, repo

from relay.cli.main import main
from relay.loop.record import RunLog, store_path
from relay.loop.steer import AgentSettings, run_packet
from relay.store.runs import Developer, ModelSource, RunStore

__all__ = ["repo"]

PASSING = {"src/pkg/low/helper.py": "def helper():\n    return 1\n"}
SETTINGS = AgentSettings("implementer", "anthropic", "claude-sonnet-5-5")
DEVELOPER = Developer("Dev", "dev@example.com")


def logged_run(repo: Path, source: ModelSource, cascade: bool, issue: int) -> None:
    log = RunLog(RunStore(store_path(repo)), DEVELOPER, model_source=source, cascade=cascade)
    try:
        run_packet(
            repo,
            packet(repo, issue=issue),
            SETTINGS,
            FakeAgent(PASSING),
            FakePublisher(),
            ScriptedConsole("accept"),
            log=log,
        )
    finally:
        log.store.close()


def test_run_configuration_is_recorded_and_totalled(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    logged_run(repo, "routed", True, 8)
    logged_run(repo, "fixed", False, 9)

    store = RunStore(store_path(repo))
    fixed, routed = store.runs()
    store.close()

    assert (routed.model_source, routed.cascade) == ("routed", True)
    assert (fixed.model_source, fixed.cascade) == ("fixed", False)

    assert main(["runs", "--repo", str(repo)]) == 0

    out = capsys.readouterr().out
    assert "routed, cascade on: 1 run, 1 accepted" in out
    assert "fixed, cascade off: 1 run, 1 accepted" in out
