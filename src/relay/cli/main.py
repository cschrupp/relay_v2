"""The `relay` command."""

import argparse
import importlib.metadata
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from relay.cli.card_command import add_card_arguments, card_command
from relay.cli.format import (
    format_history,
    format_hygiene,
    format_report,
    format_tidy,
    format_tidy_files,
    format_tidy_files_applied,
    format_workspace,
)
from relay.cli.run_command import add_run_arguments, run_command
from relay.cli.runs_command import add_runs_arguments, runs_command
from relay.domain import PacketError, RulesError, parse_rules
from relay.domain.rules import RULES_PATH
from relay.drift.git import GitError, read_optional, resolve_commit
from relay.drift.history import DEFAULT_EVERY, build_history
from relay.drift.hygiene import DEFAULT_STALE_DAYS, build_hygiene, pull_requests
from relay.drift.report import DEFAULT_BUDGET, DriftError, DriftReport, build_report
from relay.drift.tidy import apply_action, plan_tidy, refresh_remotes
from relay.drift.tidyfiles import TidyError, apply_files, plan_files
from relay.drift.workspace import build_workspace


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def add_measure_arguments(parser: argparse.ArgumentParser, rev_help: str) -> None:
    parser.add_argument("repo", type=Path, help="path to a git repository")
    parser.add_argument("--rev", default="HEAD", help=rev_help)
    parser.add_argument("--root", help="package directory to measure, e.g. src/pkg")
    parser.add_argument("--budget", type=positive_int, default=DEFAULT_BUDGET)
    parser.add_argument("--json", action="store_true", help="print JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="relay", description="Steer coding agents against drift.")
    parser.add_argument(
        "--version",
        action="version",
        version=f"relay {importlib.metadata.version('relay')}",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    drift = commands.add_parser("drift", help="measure structural drift")
    drift_commands = drift.add_subparsers(dest="drift_command", required=True)
    report = drift_commands.add_parser("report", help="drift metrics at one commit")
    add_measure_arguments(report, "commit to measure (default: HEAD)")
    add_stale_days(report)
    history = drift_commands.add_parser("history", help="when each drift metric first fired")
    add_measure_arguments(history, "last commit of the history (default: HEAD)")
    history.add_argument(
        "--every", type=positive_int, default=DEFAULT_EVERY, help="sample every Nth commit"
    )
    card = drift_commands.add_parser("card", help="one commit's drift card against a packet")
    add_card_arguments(card)
    tidy = commands.add_parser("tidy", help="list branches or untracked files that can go")
    tidy.add_argument("repo", type=Path, help="path to a git repository")
    tidy.add_argument("--apply", action="store_true", help="archive and delete them")
    tidy.add_argument("--files", action="store_true", help="tidy untracked files, not branches")
    tidy.add_argument(
        "--include-ignored", action="store_true", help="with --files, add ignored files"
    )
    add_stale_days(tidy)
    add_run_arguments(commands.add_parser("run", help="run one work packet and steer it"))
    add_runs_arguments(commands.add_parser("runs", help="recent runs, their cost and steering"))
    return parser


def add_stale_days(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--stale-days",
        type=positive_int,
        default=DEFAULT_STALE_DAYS,
        help="branches with no commits for this many days are stale",
    )


def try_report(args: argparse.Namespace) -> tuple[DriftReport | None, str | None]:
    """The structural report, or None and why it was skipped; a given --root never skips."""
    try:
        return build_report(args.repo, args.rev, args.root, args.budget), None
    except DriftError as error:
        if args.root is not None:
            raise
        return None, str(error)


def run_report(args: argparse.Namespace) -> str:
    report, skipped = try_report(args)
    commit = report.commit if report else resolve_commit(args.repo, args.rev)
    rules = parse_rules(read_optional(args.repo, commit, RULES_PATH))
    prs = pull_requests(args.repo)
    hygiene = build_hygiene(args.repo, rules, prs, datetime.now(UTC), args.stale_days)
    workspace = build_workspace(args.repo)
    if args.json:
        structure = asdict(report) if report else {"structure_skipped": skipped}
        return json.dumps(
            {**structure, "hygiene": asdict(hygiene), "workspace": asdict(workspace)}, indent=2
        )
    top = format_report(report) if report else f"Structure skipped: {skipped}"
    sections = [top, format_hygiene(hygiene), format_workspace(workspace, args.rev)]
    return "\n\n".join(sections)


def run_tidy_files(args: argparse.Namespace) -> tuple[str, int]:
    plan = plan_files(args.repo, args.include_ignored)
    if not args.apply or not plan.paths:
        return "\n".join(format_tidy_files(plan, args.include_ignored)), 0
    archive, kept, removed = apply_files(args.repo, plan, datetime.now(UTC).date())
    lines = format_tidy_files_applied(plan, args.repo, archive, removed, kept)
    return "\n".join(lines), 2 if kept else 0


def run_tidy(args: argparse.Namespace) -> tuple[str, int]:
    if args.files:
        return run_tidy_files(args)
    if args.apply:
        refresh_remotes(args.repo)
    prs = pull_requests(args.repo)
    actions = plan_tidy(args.repo, prs, datetime.now(UTC), args.stale_days)
    lines = format_tidy(actions, prs is not None, args.apply)
    if not args.apply:
        return "\n".join(lines), 0
    for action in actions:
        try:
            lines.append(f"  {apply_action(args.repo, action)}")
        except GitError as error:
            lines.append(f"Stopped at {action.ref}; the lines above were done. Error: {error}")
            return "\n".join(lines), 2
    return "\n".join(lines), 0


def run(args: argparse.Namespace) -> tuple[str, int]:
    """Run the parsed command and return its output text and exit code."""
    if args.command == "tidy":
        return run_tidy(args)
    if args.command == "run":
        return run_command(args)
    if args.command == "runs":
        return runs_command(args)
    if args.drift_command == "card":
        return card_command(args)
    if args.drift_command == "history":
        history = build_history(args.repo, args.rev, args.root, args.budget, args.every)
        return (json.dumps(asdict(history), indent=2) if args.json else format_history(history)), 0
    return run_report(args), 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        output, code = run(args)
    except (GitError, DriftError, TidyError, RulesError, PacketError) as error:
        print(f"relay: {error}", file=sys.stderr)
        return 2
    print(output)
    return code


if __name__ == "__main__":
    sys.exit(main())
