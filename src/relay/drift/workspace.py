"""Workspace hygiene: what agents leave behind in the working tree.

Everything here reads the files on disk, not a commit, and changes nothing.
"""

import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from relay.drift.git import run_git

LARGEST_IGNORED = 5
ROOT_FOLDER = "."
TEMP_NAMES = frozenset({"tmp", "temp", "scratch", "old", "backup"})
TEMP_PREFIXES = ("tmp", "backup")
TEMP_SUFFIXES = (".bak", ".old", "~")


@dataclass(frozen=True)
class FolderCount:
    folder: str
    files: int


@dataclass(frozen=True)
class FolderSize:
    folder: str
    bytes: int


@dataclass(frozen=True)
class Workspace:
    untracked: tuple[FolderCount, ...]
    environments: tuple[str, ...]
    temp_folders: tuple[str, ...]
    ignored: tuple[FolderSize, ...]


def git_paths(repo: Path, *args: str) -> list[str]:
    """Paths printed by a `git ls-files` query, NUL-separated so any name is safe."""
    output = run_git(repo, "ls-files", "-z", "--others", "--exclude-standard", *args)
    return [path for path in output.decode("utf-8", errors="replace").split("\0") if path]


def count_untracked(repo: Path) -> tuple[FolderCount, ...]:
    """Untracked, unignored files per top-level folder, most files first."""
    counts = Counter(
        path.split("/", 1)[0] if "/" in path else ROOT_FOLDER for path in git_paths(repo)
    )
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(FolderCount(folder, files) for folder, files in ordered)


def is_temp_name(name: str) -> bool:
    return name in TEMP_NAMES or name.startswith(TEMP_PREFIXES) or name.endswith(TEMP_SUFFIXES)


def is_environment(directory: Path, name: str) -> bool:
    return name == "node_modules" or (directory / "pyvenv.cfg").is_file()


def scan_directories(repo: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Find stray environments and temp-pattern folders, without entering environments."""
    environments: list[str] = []
    temp_folders: list[str] = []
    for current, names, _ in os.walk(repo):
        kept: list[str] = []
        for name in sorted(names):
            path = Path(current, name)
            relative = path.relative_to(repo).as_posix()
            if relative == ".git":
                continue
            if is_environment(path, name):
                if relative != ".venv":
                    environments.append(relative)
                continue
            if is_temp_name(name):
                temp_folders.append(relative)
            kept.append(name)
        names[:] = kept
    return tuple(sorted(environments)), tuple(sorted(temp_folders))


def disk_size(directory: Path) -> int:
    """Total bytes of the regular files under directory; symlinks are not followed."""
    total = 0
    for current, _, files in os.walk(directory):
        for name in files:
            try:
                total += os.lstat(Path(current, name)).st_size
            except OSError:
                continue
    return total


def largest_ignored(repo: Path) -> tuple[FolderSize, ...]:
    """The largest ignored folders, biggest first."""
    folders = [path for path in git_paths(repo, "--ignored", "--directory") if path.endswith("/")]
    sizes = [FolderSize(path.rstrip("/"), disk_size(repo / path)) for path in folders]
    sizes.sort(key=lambda size: (-size.bytes, size.folder))
    return tuple(sizes[:LARGEST_IGNORED])


def build_workspace(repo: Path) -> Workspace:
    """Describe the working tree of repo as it is on disk."""
    environments, temp_folders = scan_directories(repo)
    return Workspace(count_untracked(repo), environments, temp_folders, largest_ignored(repo))
