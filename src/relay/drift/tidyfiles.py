"""List untracked files and remove them, archiving before anything goes.

`relay tidy --files` lists untracked (and, with `--include-ignored`, also ignored)
files grouped by top-level folder with counts and sizes, and removes them on
`--apply`. Removal is safe: every listed file's size and mtime are recorded, it is
written to `<git common dir>/relay/archive/<date>.tar.gz` (never overwriting an
existing archive), the archive is read back, and only then are the files removed
along with any directory they leave empty. A file that changed since it was
archived, or that cannot be read or removed, is kept and reported instead. Tracked
files, `.git` and the root `.venv` are never listed; a path git reports as a
directory (an untracked nested repository) is only skipped. The dry run reads the
disk and changes nothing.
"""

import contextlib
import os
import tarfile
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from relay.drift.git import run_git
from relay.drift.workspace import ROOT_FOLDER, git_paths

NEVER_TIDIED = frozenset({".git", ".venv"})


class TidyError(ValueError):
    """The files cannot be archived or removed as asked."""


@dataclass(frozen=True)
class FileGroup:
    folder: str
    files: int
    bytes: int


@dataclass(frozen=True)
class FileTidyPlan:
    paths: tuple[str, ...]
    groups: tuple[FileGroup, ...]
    bytes: int
    skipped: tuple[str, ...]


@dataclass(frozen=True)
class Fingerprint:
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class KeptFile:
    path: str
    reason: str


def fingerprint(path: Path) -> Fingerprint | None:
    """A file's size and mtime in nanoseconds, or None when it cannot be read."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return Fingerprint(info.st_size, info.st_mtime_ns)


def listed_paths(repo: Path, include_ignored: bool) -> tuple[list[str], list[str]]:
    """Plain files that can go, and directory paths (nested repositories) to skip.

    Tracked paths never appear; `.git` and the root `.venv` are dropped even when
    ignored files are included.
    """
    paths = set(git_paths(repo))
    if include_ignored:
        paths |= set(git_paths(repo, "--ignored"))
    kept = sorted(path for path in paths if path.split("/", 1)[0] not in NEVER_TIDIED)
    return [path for path in kept if not path.endswith("/")], [
        path for path in kept if path.endswith("/")
    ]


def file_groups(repo: Path, paths: list[str]) -> tuple[FileGroup, ...]:
    """Count and size of the listed files per top-level folder, biggest total first."""
    files: Counter[str] = Counter()
    sizes: Counter[str] = Counter()
    for path in paths:
        folder = path.split("/", 1)[0] if "/" in path else ROOT_FOLDER
        files[folder] += 1
        with contextlib.suppress(OSError):
            sizes[folder] += os.lstat(repo / path).st_size
    ordered = sorted(files, key=lambda folder: (-sizes[folder], folder))
    return tuple(FileGroup(folder, files[folder], sizes[folder]) for folder in ordered)


def plan_files(repo: Path, include_ignored: bool) -> FileTidyPlan:
    """List what `tidy --files` would remove, changing nothing."""
    paths, skipped = listed_paths(repo, include_ignored)
    groups = file_groups(repo, paths)
    return FileTidyPlan(tuple(paths), groups, sum(group.bytes for group in groups), tuple(skipped))


def archive_path(repo: Path, today: date) -> Path:
    """A free archive path for today under the git common dir, adding -2, -3, ..."""
    common = run_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    candidate = Path(common.decode().strip()) / "relay" / "archive" / f"{today}.tar.gz"
    number = 2
    while candidate.exists():
        candidate = candidate.with_name(f"{today}-{number}.tar.gz")
        number += 1
    return candidate


def write_archive(repo: Path, paths: tuple[str, ...], archive: Path) -> None:
    """Write every path to archive, then check it reads back as exactly those paths."""
    archive.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, "w:gz") as bundle:
            for path in paths:
                bundle.add(repo / path, arcname=path)
        with tarfile.open(archive, "r:gz") as bundle:
            names = set(bundle.getnames())
    except (OSError, tarfile.TarError, EOFError) as error:
        archive.unlink(missing_ok=True)
        raise TidyError(f"cannot write {archive}: {error}") from error
    if names != set(paths):
        archive.unlink(missing_ok=True)
        missing = len(set(paths) - names)
        raise TidyError(f"archive {archive} is missing {missing} of {len(paths)} listed files")


def record_fingerprints(repo: Path, paths: tuple[str, ...]) -> dict[str, Fingerprint]:
    """Record every file's size and mtime before it is archived."""
    records: dict[str, Fingerprint] = {}
    for path in paths:
        current = fingerprint(repo / path)
        if current is not None:
            records[path] = current
    return records


def remove_empty_directories(repo: Path, paths: list[str]) -> int:
    """Remove directories left empty by the removed paths, deepest first."""
    folders: set[str] = set()
    for path in paths:
        parts = path.split("/")
        folders.update("/".join(parts[:depth]) for depth in range(1, len(parts)))
    removed = 0
    for folder in sorted(folders, key=lambda name: name.count("/"), reverse=True):
        try:
            (repo / folder).rmdir()
        except OSError:
            continue
        removed += 1
    return removed


def remove_files(
    repo: Path, paths: tuple[str, ...], records: dict[str, Fingerprint]
) -> tuple[tuple[KeptFile, ...], int]:
    """Remove each unchanged file, keeping any that changed or cannot be removed."""
    kept: list[KeptFile] = []
    removed: list[str] = []
    for path in paths:
        target = repo / path
        current = fingerprint(target)
        if current is None:
            kept.append(KeptFile(path, "cannot be read any more"))
        elif records.get(path) != current:
            kept.append(KeptFile(path, "changed since it was archived"))
        else:
            try:
                target.unlink()
            except OSError as error:
                kept.append(KeptFile(path, f"could not be removed: {error}"))
                continue
            removed.append(path)
    return tuple(kept), remove_empty_directories(repo, removed)


def apply_files(
    repo: Path, plan: FileTidyPlan, today: date
) -> tuple[Path, tuple[KeptFile, ...], int]:
    """Archive the plan, then remove the files that did not change since archiving."""
    records = record_fingerprints(repo, plan.paths)
    archive = archive_path(repo, today)
    write_archive(repo, plan.paths, archive)
    kept, removed_folders = remove_files(repo, plan.paths, records)
    return archive, kept, removed_folders
