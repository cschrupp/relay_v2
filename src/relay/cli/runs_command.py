"""`relay runs`: recent runs from the repository's run store, with totals.

Totals cover every run in the store, not only the listed ones. Cost and steering time
per accepted run divide everything spent (including rejected and failed runs) by the
number of accepted runs: what one accepted change really cost. One totals line per
configuration (routed or fixed, cascade on or off) separates the runs a measurement
phase compares; runs recorded before Relay kept the configuration show as `unknown`.
"""

import argparse
from decimal import Decimal
from pathlib import Path

from relay.drift.git import GitError
from relay.loop.present import cache_text
from relay.loop.record import store_path
from relay.store.runs import RunStore, StoredRun, StoreError

DEFAULT_LIMIT = 20
HEADER = f"{'run':>4}  {'issue':<6} {'outcome':<9} {'att':>3}  {'cost':>9}  {'steer':>7}  model"


def add_runs_arguments(runs: argparse.ArgumentParser) -> None:
    runs.add_argument("--repo", type=Path, default=Path("."), help="repository (default: .)")
    runs.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="runs to list")


def duration(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 60}m{whole % 60:02d}s"


def money(cost: Decimal | None) -> str:
    return "unknown" if cost is None else f"${cost:.4f}"


def run_line(run: StoredRun) -> str:
    issue = f"#{run.issue}" if run.issue is not None else "-"
    models = ", ".join(dict.fromkeys(f"{a.record.provider}/{a.record.model}" for a in run.attempts))
    read = sum(a.record.cache_read_tokens or 0 for a in run.attempts)
    written = sum(a.record.cache_write_tokens or 0 for a in run.attempts)
    cache = cache_text(read, written)
    return (
        f"{run.id:>4}  {issue:<6} {run.outcome or 'pending':<9} {run.attempt_count:>3}  "
        f"{money(run.cost_usd):>9}  {duration(run.steering_seconds):>7}  {models or '-'}"
        f"{f'  ({cache})' if cache else ''}"
    )


def summary(runs: list[StoredRun]) -> str:
    """`<n> accepted, total cost ...; per accepted run: ...` for a set of runs."""
    accepted = sum(1 for run in runs if run.outcome == "accepted")
    known = [run.cost_usd for run in runs if run.cost_usd is not None]
    cost = sum(known, Decimal(0))
    unknown = len(runs) - len(known)
    text = f"{accepted} accepted, total cost {money(cost)}"
    if unknown:
        text += f" ({unknown} with unknown cost, not included)"
    if accepted:
        steering = sum(run.steering_seconds for run in runs)
        text += (
            f"; per accepted run: {money(cost / accepted)}"
            f" and {duration(steering / accepted)} steering"
        )
    return text


def totals_line(runs: list[StoredRun]) -> str:
    return f"All {len(runs)} runs: {summary(runs)}"


def configuration_text(run: StoredRun) -> str:
    """The run's configuration; `unknown` for a run recorded before Relay kept it."""
    if run.model_source is None or run.cascade is None:
        return "unknown"
    return f"{run.model_source}, cascade {'on' if run.cascade else 'off'}"


def configuration_lines(runs: list[StoredRun]) -> list[str]:
    """One totals line per configuration, the runs from before Relay kept it under `unknown`.

    A store with nothing but `unknown` runs (all recorded before this change) prints no
    line: there is no known configuration to break down, only the overall totals.
    """
    groups: dict[str, list[StoredRun]] = {}
    for run in runs:
        groups.setdefault(configuration_text(run), []).append(run)
    if "unknown" in groups and len(groups) == 1:
        return []
    return [
        f"{label}: {len(group)} run{'s' if len(group) != 1 else ''}, {summary(group)}"
        for label, group in sorted(groups.items())
    ]


def format_runs(listed: list[StoredRun], every: list[StoredRun]) -> str:
    if not every:
        return "No runs recorded yet."
    lines = [HEADER, *(run_line(run) for run in listed), "", totals_line(every)]
    lines += configuration_lines(every)
    return "\n".join(lines)


def runs_command(args: argparse.Namespace) -> tuple[str, int]:
    if args.limit < 1:
        return "relay runs: --limit must be at least 1", 2
    try:
        path = store_path(args.repo)
    except GitError as error:
        return f"relay runs: {error}", 2
    if not path.exists():
        return f"No runs recorded yet.\nRun store: {path}", 0
    try:
        store = RunStore(path)
    except StoreError as error:
        return f"relay runs: {error}\nRun store: {path}", 2
    try:
        text = format_runs(store.runs(args.limit), store.runs())
    finally:
        store.close()
    return f"{text}\nRun store: {path}", 0
