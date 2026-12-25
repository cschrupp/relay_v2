"""Duplicated code: a block added by the change that repeats elsewhere in the result.

A block is `BLOCK_LINES` consecutive significant lines (neither blank nor a comment),
compared after stripping indentation, so blank lines, comments and re-indenting do not
hide a copy. Only blocks made entirely of added lines are looked at, so a duplicate
the base already had is never reported. Each duplicated run is reported once, with
both locations; the other copy may be in the change or anywhere else in the result.
"""

import re
from pathlib import Path

from relay.domain import DriftFinding
from relay.drift.git import Change, list_files, read_files, run_git

BLOCK_LINES = 6
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)

Significant = list[tuple[int, str]]
Place = tuple[str, int]


def significant_lines(text: str) -> Significant:
    """(line number, stripped text) of every line that is neither blank nor a comment."""
    stripped = ((number, line.strip()) for number, line in enumerate(text.split("\n"), start=1))
    return [(number, line) for number, line in stripped if line and not line.startswith("#")]


def added_line_numbers(repo: Path, base: str, result: str, path: str) -> set[int]:
    """Line numbers in the result's copy of path that the change added."""
    patch = run_git(repo, "diff", "-U0", "--no-renames", base, result, "--", path)
    numbers: set[int] = set()
    for start, count in HUNK.findall(patch.decode("utf-8", errors="replace")):
        first = int(start)
        numbers.update(range(first, first + (int(count) if count else 1)))
    return numbers


def block_at(lines: Significant, index: int) -> tuple[str, ...]:
    return tuple(text for _, text in lines[index : index + BLOCK_LINES])


def block_index(files: dict[str, Significant]) -> dict[tuple[str, ...], list[Place]]:
    """Every block in the files, by its text, with where it starts (file, line index)."""
    index: dict[tuple[str, ...], list[Place]] = {}
    for path in sorted(files):
        for start in range(len(files[path]) - BLOCK_LINES + 1):
            index.setdefault(block_at(files[path], start), []).append((path, start))
    return index


def added_matches(files: dict[str, Significant], added: dict[str, set[int]]) -> dict[Place, Place]:
    """For each block of added lines that repeats elsewhere, one other place it appears."""
    index = block_index(files)
    matches: dict[Place, Place] = {}
    for path, numbers in sorted(added.items()):
        for start in range(len(files[path]) - BLOCK_LINES + 1):
            if not all(number in numbers for number, _ in files[path][start : start + BLOCK_LINES]):
                continue
            for other, other_start in index[block_at(files[path], start)]:
                if other != path or abs(other_start - start) >= BLOCK_LINES:
                    matches[(path, start)] = (other, other_start)
                    break
    return matches


def run_length(matches: dict[Place, Place], here: Place) -> int:
    """How many consecutive blocks from here match consecutive blocks of the same copy."""
    (path, start), (other, other_start) = here, matches[here]
    length = 1
    while matches.get((path, start + length)) == (other, other_start + length):
        length += 1
    return length


def run_starts(matches: dict[Place, Place]) -> list[Place]:
    """The first block of each duplicated run, with a run seen from both copies once."""
    starts: list[Place] = []
    seen: set[frozenset[Place]] = set()
    for here in sorted(matches):
        path, start = here
        other, other_start = matches[here]
        if matches.get((path, start - 1)) == (other, other_start - 1):
            continue
        pair = frozenset((here, matches[here]))
        if pair not in seen:
            seen.add(pair)
            starts.append(here)
    return starts


def duplication_findings(
    repo: Path, base: str, result: str, changes: list[Change]
) -> list[DriftFinding]:
    """Warn once for each run of added lines that repeats elsewhere in the result."""
    added = {
        change.path: added_line_numbers(repo, base, result, change.path)
        for change in changes
        if change.path.endswith(".py") and change.status in ("A", "M")
    }
    added = {path: numbers for path, numbers in added.items() if numbers}
    if not added:
        return []
    paths = [path for path in list_files(repo, result).files if path.endswith(".py")]
    texts = read_files(repo, result, paths)
    files = {path: significant_lines(text) for path, text in texts.items()}
    matches = added_matches(files, added)
    findings: list[DriftFinding] = []
    for here in run_starts(matches):
        (path, start), (other, other_start) = here, matches[here]
        lines = run_length(matches, here) + BLOCK_LINES - 1
        line, other_line = files[path][start][0], files[other][other_start][0]
        message = f"{lines} duplicated lines at {path}:{line} and {other}:{other_line}"
        findings.append(DriftFinding(kind="duplication", message=message, path=path, line=line))
    return findings
