from test_drift_card import BASE, packet

from conftest import FixtureRepo
from relay.domain import DriftCard
from relay.drift.card import build_card

RULES = "layout:\n  - src/**\n  - tests/**\n  - '*.md'\n"
LAYOUT_KINDS = {"stray_file", "unsupported_rule"}


def layout_findings(card: DriftCard) -> list[tuple[str, str, str | None]]:
    return [(f.kind, f.severity, f.path) for f in card.findings if f.kind in LAYOUT_KINDS]


def test_added_files_matching_no_pattern_warn(repo: FixtureRepo) -> None:
    base = repo.commit({**BASE, ".relay/rules.yaml": RULES})
    repo.commit(
        {
            "src/pkg/low/new.py": "y = 2\n",
            "NOTES.md": "notes\n",
            "scratch.txt": "x\n",
            "docs/a.rst": "x\n",
            "pyproject.toml": f"{BASE['pyproject.toml']}# edited\n",
            "src/pkg/low/grow.py": None,
        }
    )

    card = build_card(repo.path, packet(base), "HEAD")

    assert layout_findings(card) == [
        ("stray_file", "warning", "docs/a.rst"),
        ("stray_file", "warning", "scratch.txt"),
    ]


def test_layout_is_read_from_the_base_commit(repo: FixtureRepo) -> None:
    base = repo.commit(BASE)
    repo.commit({".relay/rules.yaml": RULES, "scratch.txt": "x\n"})

    card = build_card(repo.path, packet(base), "HEAD")

    assert layout_findings(card) == []


def test_unreadable_layout_is_reported_not_checked(repo: FixtureRepo) -> None:
    base = repo.commit({**BASE, ".relay/rules.yaml": "layout: ['!src']\n"})
    repo.commit({"scratch.txt": "x\n"})

    card = build_card(repo.path, packet(base), "HEAD")

    assert layout_findings(card) == [("unsupported_rule", "warning", ".relay/rules.yaml")]
