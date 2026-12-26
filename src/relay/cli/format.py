"""Human-readable rendering of drift reports and histories."""

from pathlib import Path

from relay.drift.history import DriftHistory
from relay.drift.hygiene import Hygiene
from relay.drift.report import DriftReport
from relay.drift.tidy import TidyAction
from relay.drift.tidyfiles import FileTidyPlan, KeptFile
from relay.drift.workspace import Workspace

SHOWN_FUNCTIONS = 10
SUBJECT_WIDTH = 60


def format_report(report: DriftReport) -> str:
    """Render a report as a short human-readable table."""
    lines = [f"{report.root} at {report.commit[:12]} ({report.date[:10]})", ""]
    lines.append(f"Import cycles between top-level packages: {len(report.cycles)}")
    lines += [f"  {len(cycle):>3} packages: {', '.join(cycle)}" for cycle in report.cycles]
    lines += ["", f"Functions over {report.budget} lines: {len(report.oversized)}"]
    for found in report.oversized[:SHOWN_FUNCTIONS]:
        lines.append(f"  {found.lines:>5}  {found.path}:{found.line}  {found.name}")
    if len(report.oversized) > SHOWN_FUNCTIONS:
        hidden = len(report.oversized) - SHOWN_FUNCTIONS
        lines.append(f"  ... and {hidden} more (--json lists all)")
    lines += [
        "",
        f"Source: {report.source_lines:,} lines in {report.source_files} files",
        f"Tests:  {report.test_lines:,} lines in {report.test_files} files",
        "Largest files:",
    ]
    lines += [f"  {size.lines:>6,}  {size.path}" for size in report.largest_files]
    if report.unparsable:
        lines += ["", f"Could not parse: {', '.join(report.unparsable)}"]
    if report.skipped_symlinks:
        lines += ["", f"Skipped symlinks: {', '.join(report.skipped_symlinks)}"]
    return "\n".join(lines)


def format_history(history: DriftHistory) -> str:
    """Render the first firing of each metric as a table, oldest first."""
    lines = [
        f"{history.root}: {history.commits} first-parent commits up to {history.rev}, "
        f"sampled every {history.every}, budget {history.budget} lines",
        "",
    ]
    for number, cycle in enumerate(history.final_cycles, start=1):
        lines.append(f"Final cycle {number}: {', '.join(cycle)}")
    width = max((len(firing.metric) for firing in history.firings), default=0)
    lines += ["", f"{'First fired':<{width}}  {'#':>5}  {'Date':<10}  {'Commit':<10}  Subject"]
    for firing in sorted(history.firings, key=lambda firing: (firing.position, firing.metric)):
        subject = firing.subject[:SUBJECT_WIDTH]
        lines.append(
            f"{firing.metric:<{width}}  {firing.position:>5}  {firing.date[:10]}  "
            f"{firing.commit[:10]}  {subject}"
        )
    if not history.firings:
        lines.append("Nothing fired.")
    lines += ["", f"# is the position on first-parent history (0 = first of {history.commits})."]
    lines.append("--json adds the sampled series of counts.")
    return "\n".join(lines)


def format_hygiene(hygiene: Hygiene) -> str:
    """Render the branch hygiene section."""
    default = hygiene.default_branch
    unknown = "unknown (no PR data from gh)"
    budget = "unknown" if hygiene.budget is None else str(hygiene.budget)
    without_pr = hygiene.without_open_pr
    prunable = sum(tree.prunable for tree in hygiene.worktrees)
    lines = [
        f"Branch hygiene (default branch {default})",
        f"  Branches besides {default}: {hygiene.branches} "
        f"({hygiene.local_branches} local refs, {hygiene.remote_branches} remote refs)",
        f"  Budget: {budget}; open PRs: "
        + (unknown if hygiene.open_pull_requests is None else str(hygiene.open_pull_requests)),
        f"  Merged but not deleted: {len(hygiene.merged)}",
        f"  Without an open PR: {unknown if without_pr is None else len(without_pr)}",
        f"  No commits in {hygiene.stale_days} days: {len(hygiene.stale)}",
        f"  Extra worktrees: {len(hygiene.worktrees)} ({prunable} prunable)",
    ]
    lines += [f"  Drift: {finding.message}" for finding in hygiene.findings]
    return "\n".join(lines)


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def format_workspace(workspace: Workspace, rev: str) -> str:
    """Render the workspace section; it always describes the working tree."""
    note = (
        f" (working tree as on disk, not {rev})" if rev != "HEAD" else " (working tree as on disk)"
    )
    untracked = sum(found.files for found in workspace.untracked)
    lines = [f"Workspace{note}", f"  Untracked files: {untracked}"]
    lines += [f"    {found.files:>6}  {found.folder}" for found in workspace.untracked]
    lines.append(f"  Stray environments: {len(workspace.environments)}")
    lines += [f"    {folder}" for folder in workspace.environments]
    lines.append(f"  Temp-pattern folders: {len(workspace.temp_folders)}")
    lines += [f"    {folder}" for folder in workspace.temp_folders]
    lines.append(f"  Largest ignored folders: {len(workspace.ignored)}")
    lines += [f"    {format_size(found.bytes):>10}  {found.folder}" for found in workspace.ignored]
    return "\n".join(lines)


def format_tidy(actions: list[TidyAction], prs_known: bool, applying: bool) -> list[str]:
    """Render the tidy plan, one line per ref."""
    verb = "Deleting" if applying else "Dry run:"
    lines = [f"{verb} {len(actions)} branch refs can go"]
    width = max((len(action.ref) for action in actions), default=0)
    for action in actions:
        archived = f"; archived as archive/{action.name} first" if action.archive else ""
        lines.append(f"  {action.ref:<{width}}  {action.reason}{archived}")
    if not prs_known:
        lines.append("PR state unknown (no PR data from gh): only merged branches are listed.")
    if not applying and actions:
        lines.append("Nothing was changed. Remote branches are as of the last fetch;")
        lines.append("--apply fetches first, then deletes only branches that have not moved.")
    return lines


def format_skipped(skipped: tuple[str, ...]) -> list[str]:
    """Render nested repositories, which are never archived or removed."""
    if not skipped:
        return []
    return ["Skipped (nested repository, never archived or removed):"] + [
        f"  {path}" for path in skipped
    ]


def format_tidy_files(plan: FileTidyPlan, include_ignored: bool) -> list[str]:
    """Render the file tidy plan: one line per folder, the total, then any skips."""
    lines: list[str] = []
    if plan.paths:
        kind = "untracked files (including ignored)" if include_ignored else "untracked files"
        lines.append(f"Dry run: {len(plan.paths)} {kind} can go")
        lines += [
            f"  {group.files:>6}  {format_size(group.bytes):>10}  {group.folder}"
            for group in plan.groups
        ]
        lines.append(f"Total: {len(plan.paths)} files, {format_size(plan.bytes)}")
        lines.append("Nothing was changed. --apply archives these files first, then removes them.")
    else:
        lines.append("Nothing to tidy.")
    return lines + format_skipped(plan.skipped)


def format_tidy_files_applied(
    plan: FileTidyPlan,
    repo: Path,
    archive: Path,
    removed: int,
    kept: tuple[KeptFile, ...],
) -> list[str]:
    """Render what apply archived and removed, what it kept, and how to restore."""
    lines = [
        f"Archived {len(plan.paths)} files ({format_size(plan.bytes)}) to {archive}",
        f"Removed {len(plan.paths) - len(kept)} files and {removed} empty folders.",
    ]
    lines += [f"Kept {found.path}: {found.reason}" for found in kept]
    lines += format_skipped(plan.skipped)
    lines.append(f"Restore with: tar -xzf {archive} -C {repo}")
    return lines
