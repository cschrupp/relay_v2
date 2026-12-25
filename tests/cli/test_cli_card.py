"""`relay drift card PACKET`: the card for one commit against the packet's base."""

import json
from pathlib import Path

import pytest

from conftest import FixtureRepo
from relay.cli.main import main

PACKET = (
    'goal: change low\nbase_sha: "{base}"\n'
    'allowed_paths: ["src/pkg/**", "tests/**"]\n'
    "expected_lines: {{source: 20, tests: 20}}\n"
    'acceptance_commands: ["pytest"]\ntoken_budget: 1000\nrole: implementer\ntier: cheap\n'
)
BASE = {
    "src/pkg/__init__.py": "",
    "src/pkg/low/__init__.py": "x = 1\n",
    "tests/test_low.py": "def test_low():\n    pass\n",
}


@pytest.fixture
def card_repo(repo: FixtureRepo, tmp_path: Path) -> tuple[FixtureRepo, Path]:
    """A repository with a base commit, and a packet YAML pointing at it."""
    packet = tmp_path / "packet.yaml"
    packet.write_text(PACKET.format(base=repo.commit(BASE, "base")))
    return repo, packet


def test_clean_card_prints_and_exits_0(
    card_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = card_repo
    repo.commit({"src/pkg/low/more.py": "y = 2\n"})

    code = main(["drift", "card", str(packet), "--repo", str(repo.path)])

    out = capsys.readouterr().out
    assert code == 0
    assert "Drift card" in out
    assert "No drift findings." in out


def test_blocking_card_exits_1(
    card_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = card_repo
    repo.commit({"tests/test_low.py": "def test_low():\n    assert True\n"})

    code = main(["drift", "card", str(packet), "--repo", str(repo.path)])

    assert code == 1
    assert "BLOCKING edited_test: existing test edited" in capsys.readouterr().out


def test_json_card(card_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]) -> None:
    repo, packet = card_repo
    repo.commit({"src/pkg/low/more.py": "y = 2\n"})

    code = main(["drift", "card", str(packet), "--repo", str(repo.path), "--json"])

    card = json.loads(capsys.readouterr().out)
    assert code == 0
    assert card["actual_lines"] == {"source": 1, "tests": 0}
    assert card["findings"] == []


def test_head_picks_the_measured_commit(
    card_repo: tuple[FixtureRepo, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repo, packet = card_repo
    repo.commit({"src/pkg/low/more.py": "y = 2\n"})
    clean = repo.git("rev-parse", "HEAD")
    repo.commit({"tests/test_low.py": "def test_low():\n    assert True\n"})

    code = main(["drift", "card", str(packet), "--repo", str(repo.path), "--head", clean])

    assert code == 0
    assert "No drift findings." in capsys.readouterr().out


def test_unreadable_packet_exits_2(tmp_path: Path) -> None:
    assert main(["drift", "card", str(tmp_path / "missing.yaml")]) == 2
