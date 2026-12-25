import json
from pathlib import Path

import pytest

from conftest import FixtureRepo
from relay.cli.main import main
from relay.drift.workspace import FolderCount, FolderSize, build_workspace


def write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


@pytest.fixture
def messy(repo: FixtureRepo) -> FixtureRepo:
    repo.commit({".gitignore": "big/\nsmall/\n.venv/\n", "a.py": "x = 1\n", "old/keep.py": ""})
    write(
        repo.path,
        {
            "notes.txt": "",
            "docs/a.md": "",
            "docs/b.md": "",
            "scripts/run.sh": "",
            "tools/env/pyvenv.cfg": "",
            "web/node_modules/x/index.js": "",
            "tmp/t.txt": "",
            "x.bak/f": "",
            "big/data.bin": "x" * 5000,
            "small/data.bin": "x" * 10,
            ".venv/pyvenv.cfg": "",
        },
    )
    return repo


def test_workspace_lines_match_the_working_tree(messy: FixtureRepo) -> None:
    workspace = build_workspace(messy.path)

    assert workspace.untracked == (
        FolderCount("docs", 2),
        FolderCount(".", 1),
        FolderCount("scripts", 1),
        FolderCount("tmp", 1),
        FolderCount("tools", 1),
        FolderCount("web", 1),
        FolderCount("x.bak", 1),
    )
    assert workspace.environments == ("tools/env", "web/node_modules")
    assert workspace.temp_folders == ("old", "tmp", "x.bak")
    assert workspace.ignored == (
        FolderSize("big", 5000),
        FolderSize("small", 10),
        FolderSize(".venv", 0),
    )


def test_workspace_changes_nothing(messy: FixtureRepo) -> None:
    before = messy.git("status", "--porcelain", "--ignored")

    build_workspace(messy.path)

    assert messy.git("status", "--porcelain", "--ignored") == before


def test_report_without_a_package_still_prints_hygiene_and_workspace(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})
    write(repo.path, {"scratch/a": ""})

    code = main(["drift", "report", str(repo.path), "--rev", "HEAD"])

    out = capsys.readouterr().out
    assert code == 0
    assert "Structure skipped: cannot pick a root package" in out
    assert "Branch hygiene" in out
    assert "Workspace (working tree as on disk)" in out
    assert "scratch" in out


def test_json_has_workspace_and_the_skip_reason(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})

    code = main(["drift", "report", str(repo.path), "--json"])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["workspace"]["untracked"] == []
    assert "cannot pick a root package" in report["structure_skipped"]
