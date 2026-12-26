import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from conftest import FixtureRepo
from relay.cli.main import main
from relay.drift import tidyfiles
from relay.drift.tidyfiles import FileGroup, plan_files

GITIGNORE = "big/\nnode_modules/\n.venv/\n"


def write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def common(repo: FixtureRepo) -> Path:
    return Path(repo.git("rev-parse", "--path-format=absolute", "--git-common-dir"))


@pytest.fixture
def messy(repo: FixtureRepo) -> FixtureRepo:
    repo.commit({".gitignore": GITIGNORE, "keep/tracked.txt": "tracked\n"})
    write(
        repo.path,
        {
            "notes.txt": "",
            "docs/a.md": "a\n",
            "docs/b.md": "b\n",
            "scripts/run.sh": "",
            "big/data.bin": "x" * 5000,
            "node_modules/x/index.js": "",
            ".venv/pyvenv.cfg": "",
        },
    )
    return repo


def test_plan_groups_by_folder_with_sizes(messy: FixtureRepo) -> None:
    plan = plan_files(messy.path, include_ignored=False)

    assert plan.paths == ("docs/a.md", "docs/b.md", "notes.txt", "scripts/run.sh")
    assert plan.groups[0] == FileGroup("docs", 2, 4)
    assert plan.bytes == 4


def test_dry_run_lists_only_untracked_and_changes_nothing(
    messy: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    before = messy.git("status", "--porcelain", "--ignored")

    code = main(["tidy", str(messy.path), "--files"])

    out = capsys.readouterr().out
    assert code == 0
    assert "Dry run: 4 untracked files can go" in out
    assert "Total: 4 files" in out
    assert "docs" in out and "scripts" in out
    assert "big" not in out and "node_modules" not in out and ".venv" not in out
    assert messy.git("status", "--porcelain", "--ignored") == before


def test_include_ignored_adds_ignored_but_never_tracked_git_or_venv(
    messy: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["tidy", str(messy.path), "--files", "--include-ignored"])

    out = capsys.readouterr().out
    assert code == 0
    assert "Dry run: 6 untracked files (including ignored) can go" in out
    assert "big" in out and "node_modules" in out
    assert ".venv" not in out and "keep" not in out


def test_apply_archives_before_removing_and_keeps_tracked_files(
    messy: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["tidy", str(messy.path), "--files", "--apply"])

    out = capsys.readouterr().out
    archive = common(messy) / "relay" / "archive" / f"{datetime.now(UTC).date()}.tar.gz"
    assert code == 0
    with tarfile.open(archive) as bundle:
        assert set(bundle.getnames()) == {"docs/a.md", "docs/b.md", "notes.txt", "scripts/run.sh"}
    assert str(archive) in out
    assert f"tar -xzf {archive} -C {messy.path}" in out
    assert not (messy.path / "docs").exists()
    assert not (messy.path / "scripts").exists()
    assert not (messy.path / "notes.txt").exists()
    assert (messy.path / "keep" / "tracked.txt").read_text() == "tracked\n"
    assert (messy.path / "big" / "data.bin").exists()
    assert (messy.path / ".venv" / "pyvenv.cfg").exists()


def test_second_apply_same_day_uses_a_numbered_archive(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"one.txt": "1\n"})
    assert main(["tidy", str(repo.path), "--files", "--apply"]) == 0
    write(repo.path, {"one.txt": "1\n"})

    assert main(["tidy", str(repo.path), "--files", "--apply"]) == 0

    folder = common(repo) / "relay" / "archive"
    today = datetime.now(UTC).date()
    assert (folder / f"{today}.tar.gz").exists()
    assert (folder / f"{today}-2.tar.gz").exists()


def test_archive_failure_removes_nothing_and_exits_2(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"notes.txt": "n\n"})

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("relay.drift.tidyfiles.tarfile.open", boom)

    code = main(["tidy", str(repo.path), "--files", "--apply"])

    assert code == 2
    assert (repo.path / "notes.txt").exists()
    assert "cannot write" in capsys.readouterr().err


def test_nothing_to_tidy_says_so_and_writes_no_archive(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})

    code = main(["tidy", str(repo.path), "--files", "--apply"])

    assert code == 0
    assert "Nothing to tidy." in capsys.readouterr().out
    assert not (common(repo) / "relay").exists()


def test_file_edited_after_archiving_is_kept(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"edited.txt": "original\n", "gone.txt": "g\n"})
    real_write = tidyfiles.write_archive

    def edit_after_archive(repo_path: Path, paths: tuple[str, ...], archive: Path) -> None:
        real_write(repo_path, paths, archive)
        (repo_path / "edited.txt").write_text("changed after archiving\n")

    monkeypatch.setattr(tidyfiles, "write_archive", edit_after_archive)

    code = main(["tidy", str(repo.path), "--files", "--apply"])

    out = capsys.readouterr().out
    assert code == 2
    assert (repo.path / "edited.txt").read_text() == "changed after archiving\n"
    assert not (repo.path / "gone.txt").exists()
    assert "Kept edited.txt: changed since it was archived" in out
    archive = common(repo) / "relay" / "archive" / f"{datetime.now(UTC).date()}.tar.gz"
    with tarfile.open(archive) as bundle:
        assert bundle.extractfile("edited.txt").read() == b"original\n"


def test_unremovable_file_is_kept_and_reported(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"stuck.txt": "s\n", "gone.txt": "g\n"})
    real_unlink = Path.unlink

    def guarded_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == "stuck.txt":
            raise PermissionError("read-only directory")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)

    code = main(["tidy", str(repo.path), "--files", "--apply"])

    out = capsys.readouterr().out
    assert code == 2
    assert (repo.path / "stuck.txt").exists()
    assert not (repo.path / "gone.txt").exists()
    assert "Kept stuck.txt: could not be removed" in out


def test_nested_repository_is_skipped(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"notes.txt": "n\n"})
    repo.git("init", "-q", "-b", "main", "inner")
    (repo.path / "inner" / "inner.txt").write_text("i\n")

    code = main(["tidy", str(repo.path), "--files"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Dry run: 1 untracked files can go" in out
    assert "Skipped (nested repository" in out and "inner/" in out

    code = main(["tidy", str(repo.path), "--files", "--apply"])
    out = capsys.readouterr().out
    assert code == 0
    assert not (repo.path / "notes.txt").exists()
    assert (repo.path / "inner" / "inner.txt").exists()
    assert "Skipped (nested repository" in out and "inner/" in out
    archive = common(repo) / "relay" / "archive" / f"{datetime.now(UTC).date()}.tar.gz"
    with tarfile.open(archive) as bundle:
        assert set(bundle.getnames()) == {"notes.txt"}
