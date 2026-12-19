"""`relay run`'s configuration, and the per-configuration totals in `relay runs`."""

from datetime import UTC, datetime

from relay.cli.run_command import run_configuration
from relay.cli.runs_command import configuration_lines
from relay.loop.cascade import Cascade
from relay.store.runs import Developer, ModelSource, RunOutcome, StoredRun

BASE = "d593b9aa4fabb37ccebfa9ccccdca4c16fc78844"
T0 = datetime(2026, 11, 2, 6, 0, tzinfo=UTC)
DEVELOPER = Developer("Dev", "dev@example.com")


def configured(
    run_id: int, outcome: RunOutcome | None, source: ModelSource | None, cascade: bool | None
) -> StoredRun:
    return StoredRun(
        id=run_id,
        issue=None,
        goal="g",
        base_sha=BASE,
        branch="b",
        developer=DEVELOPER,
        started_at=T0,
        finished_at=T0,
        outcome=outcome,
        pull_request=None,
        attempts=(),
        model_source=source,
        cascade=cascade,
    )


def test_run_configuration_reads_the_model_source_and_cascade() -> None:
    assert run_configuration(None, Cascade()) == ("routed", True)
    assert run_configuration(None, None) == ("routed", False)
    assert run_configuration(("openrouter", "m"), None) == ("fixed", False)
    assert run_configuration(("openrouter", "m"), Cascade()) == ("fixed", True)


def test_configuration_lines_group_runs_and_keep_unknown_ones_apart() -> None:
    runs = [
        configured(1, "accepted", "routed", True),
        configured(2, "rejected", "routed", True),
        configured(3, None, None, None),
    ]

    assert configuration_lines(runs) == [
        "routed, cascade on: 2 runs, 1 accepted, total cost $0.0000;"
        " per accepted run: $0.0000 and 0m00s steering",
        "unknown: 1 run, 0 accepted, total cost $0.0000",
    ]


def test_a_store_of_only_unknown_runs_has_no_configuration_line() -> None:
    assert configuration_lines([configured(1, "accepted", None, None)]) == []
