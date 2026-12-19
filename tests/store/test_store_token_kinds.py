import sqlite3
from importlib import resources
from pathlib import Path

from relay.store.runs import RunStore

CARD = (
    '{"base_sha": "' + "a" * 40 + '", "result_sha": "' + "b" * 40 + '",'
    ' "expected_lines": {"source": 1, "tests": 1}, "actual_lines": {"source": 1, "tests": 1},'
    ' "findings": []}'
)


def test_attempts_recorded_before_token_kinds_have_none_not_zero(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    db = sqlite3.connect(path)
    for name in ("001_initial", "002_decided_by", "003_runtime"):
        script = resources.files("relay.store").joinpath(f"migrations/{name}.sql")
        db.executescript(script.read_text("utf-8"))
    db.executescript(
        "PRAGMA user_version = 3;"
        "INSERT INTO packet_runs (id, goal, base_sha, branch, developer_name, developer_email,"
        f" started_at) VALUES (1, 'g', '{'a' * 40}', 'b', 'Dev', 'dev@example.com',"
        " '2026-11-02T06:00:00+00:00');"
        "INSERT INTO attempts (run_id, number, provider, model, role, tier, input_tokens,"
        " output_tokens, card, card_shown_at) VALUES (1, 1, 'p', 'm', 'implementer', 'cheap', 42,"
        f" 7, '{CARD}', '2026-11-02T06:00:00+00:00');"
    )
    db.close()

    store = RunStore(path)
    [attempt] = store.run(1).attempts
    store.close()

    record = attempt.record
    assert (record.input_tokens, record.output_tokens) == (42, 7)
    assert (record.reasoning_tokens, record.cache_read_tokens, record.cache_write_tokens) == (
        None,
        None,
        None,
    )
