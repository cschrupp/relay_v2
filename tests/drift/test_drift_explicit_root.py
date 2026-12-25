import pytest

from conftest import FixtureRepo
from relay.cli.main import main


def test_explicit_root_without_python_files_is_still_an_error(
    repo: FixtureRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit({"README.md": "hi\n"})

    code = main(["drift", "report", str(repo.path), "--root", "src/missing"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("relay: no Python files under src/missing")
    assert captured.out == ""
