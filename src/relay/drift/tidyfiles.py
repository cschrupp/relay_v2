"""List untracked files and remove them, archiving before anything goes.

`relay tidy --files` lists untracked (and, with `--include-ignored`, also ignored)
files grouped by top-level folder with counts and sizes, and removes them on
`--apply`. Removal is safe: every listed file is first written to
`<git common dir>/relay/archive/<date>.tar.gz` (never overwriting an existing
archive), the archive is read back, and only then are the files removed along with
any directory they leave empty. Tracked files, `.git` and the root `.venv` are never
listed or removed. Nothing here runs unless asked; the dry run only reads the disk.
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


def listed_paths(repo: Path, include_ignored: bool) -> list[str]:
    """Every untracked path that can go, sorted; ignored files are added on request.

    Tracked paths never appear; `.git` and the root `.venv` are dropped even when
    ignored files are included.
    """
    paths = set(git_paths(repo))
    if include_ignored:
        paths |= set(git_paths(repo, "--ignored"))
    return sorted(path for path in paths if path.split("/", 1)[0] not in NEVER_TIDIED)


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
    paths = listed_paths(repo, include_ignored)
    groups = file_groups(repo, paths)
    return FileTidyPlan(tuple(paths), groups, sum(group.bytes for group in groups))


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


def remove_files(repo: Path, paths: tuple[str, ...]) -> int:
    """Remove every listed file, then any directory left empty; return folders removed."""
    for path in paths:
        (repo / path).unlink(missing_ok=True)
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


def apply_files(repo: Path, plan: FileTidyPlan, today: date) -> tuple[Path, int]:
    """Archive the plan, then remove its files and the directories they leave empty."""
    archive = archive_path(repo, today)
    write_archive(repo, plan.paths, archive)
    return archive, remove_files(repo, plan.paths)
