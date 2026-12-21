"""The run's configuration: routed or fixed, and whether the cascade was on."""

import sqlite3
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from relay.domain import LineEstimate, WorkPacket
from relay.store.runs import SCHEMA_VERSION, Developer, RunStore

BASE = "d593b9aa4fabb37ccebfa9ccccdca4c16fc78844"
T0 = datetime(2026, 11, 2, 6, 0, tzinfo=UTC)
DEVELOPER = Developer("Dev", "dev@example.com")
PACKET = WorkPacket(
    goal="Add relay --version",
    base_sha=BASE,
    allowed_paths=("src/relay/cli/main.py",),
    expected_lines=LineEstimate(source=10, tests=15),
    acceptance_commands=("uv run pytest",),
    token_budget=200000,
    role="implementer",
    tier="cheap",
    issue=21,
)


def test_routed_fixed_and_cascade_are_stored(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.sqlite3")
    routed = store.start_run(PACKET, "a", DEVELOPER, T0, model_source="routed", cascade=True)
    fixed = store.start_run(PACKET, "b", DEVELOPER, T0, model_source="fixed", cascade=False)

    assert (store.run(routed).model_source, store.run(routed).cascade) == ("routed", True)
    assert (store.run(fixed).model_source, store.run(fixed).cascade) == ("fixed", False)
    store.close()


def test_a_run_without_a_configuration_stays_unknown(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "runs.sqlite3")
    run_id = store.start_run(PACKET, "b", DEVELOPER, T0)

    assert (store.run(run_id).model_source, store.run(run_id).cascade) == (None, None)
    store.close()


def test_a_version_2_store_migrates_with_an_unknown_configuration(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    db = sqlite3.connect(path)
    for name in ("001_initial", "002_decided_by"):
        script = resources.files("relay.store").joinpath(f"migrations/{name}.sql")
        db.executescript(script.read_text("utf-8"))
    db.executescript(
        "PRAGMA user_version = 2;"
        "INSERT INTO packet_runs (id, goal, base_sha, branch, developer_name, developer_email,"
        f" started_at) VALUES (1, 'g', '{'a' * 40}', 'b', 'Dev', 'dev@example.com',"
        " '2026-11-02T06:00:00+00:00');"
    )
    db.close()

    store = RunStore(path)
    [run] = store.runs()
    version = store.db.execute("PRAGMA user_version").fetchone()[0]
    store.close()

    assert version == SCHEMA_VERSION
    assert (run.model_source, run.cascade) == (None, None)


def test_a_store_already_at_the_current_version_gains_the_columns(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    db = sqlite3.connect(path)
    for name in ("001_initial", "002_decided_by", "003_runtime", "004_token_kinds"):
        script = resources.files("relay.store").joinpath(f"migrations/{name}.sql")
        db.executescript(script.read_text("utf-8"))
    db.executescript(
        "PRAGMA user_version = 4;"
        "INSERT INTO packet_runs (id, goal, base_sha, branch, developer_name, developer_email,"
        f" started_at) VALUES (1, 'g', '{'a' * 40}', 'b', 'Dev', 'dev@example.com',"
        " '2026-11-02T06:00:00+00:00');"
    )
    db.close()

    store = RunStore(path)
    columns = {row["name"] for row in store.db.execute("PRAGMA table_info(packet_runs)")}
    [run] = store.runs()
    store.close()

    assert {"model_source", "cascade"} <= columns
    assert (run.model_source, run.cascade) == (None, None)
