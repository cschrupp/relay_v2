import textwrap

from test_drift_card import BASE, packet

from conftest import FixtureRepo
from relay.drift.card import build_card


def block(size: int, indent: str = "    ") -> str:
    return "".join(f"{indent}step_{i}(value)\n" for i in range(size))


def function(name: str, body: str) -> str:
    return f"def {name}(value):\n{body}"


def duplication(
    repo: FixtureRepo, before: dict[str, str | None], after: dict[str, str | None]
) -> list[tuple[str, str | None, int | None, str]]:
    base = repo.commit({**BASE, **before})
    repo.commit(after)
    card = build_card(repo.path, packet(base), "HEAD")
    return [
        (f.severity, f.path, f.line, f.message) for f in card.findings if f.kind == "duplication"
    ]


def test_copied_block_is_reported_with_both_locations(repo: FixtureRepo) -> None:
    found = duplication(
        repo,
        {"src/pkg/old.py": "x = 1\n" + function("old", block(6))},
        {"src/pkg/new.py": function("new", block(6))},
    )

    assert found == [
        (
            "warning",
            "src/pkg/new.py",
            2,
            "6 duplicated lines at src/pkg/new.py:2 and src/pkg/old.py:3",
        )
    ]


def test_five_lines_are_not_a_duplicate(repo: FixtureRepo) -> None:
    found = duplication(
        repo,
        {"src/pkg/old.py": function("old", block(5))},
        {"src/pkg/new.py": function("new", block(5))},
    )

    assert found == []


def test_blank_lines_comments_and_indentation_do_not_hide_a_copy(repo: FixtureRepo) -> None:
    spread = "".join(f"    # note\n\n{line}" for line in block(6).splitlines(keepends=True))
    nested = "if True:\n" + textwrap.indent(function("new", spread), "    ")
    found = duplication(
        repo,
        {"src/pkg/old.py": function("old", block(6))},
        {"src/pkg/new.py": nested},
    )

    assert [(path, line) for _, path, line, _ in found] == [("src/pkg/new.py", 5)]


def test_duplicate_already_in_the_base_is_not_reported(repo: FixtureRepo) -> None:
    both = {
        "src/pkg/a.py": function("a", block(8)),
        "src/pkg/b.py": function("b", block(8)),
    }

    assert duplication(repo, both, {"src/pkg/c.py": "y = 2\n"}) == []


def test_edit_next_to_a_duplicate_is_not_reported(repo: FixtureRepo) -> None:
    both = {
        "src/pkg/a.py": function("a", block(8)),
        "src/pkg/b.py": function("b", block(8)),
    }

    assert duplication(repo, both, {"src/pkg/a.py": function("a", block(8)) + "z = 3\n"}) == []


def test_long_copy_is_reported_once(repo: FixtureRepo) -> None:
    found = duplication(
        repo,
        {"src/pkg/old.py": function("old", block(10))},
        {"src/pkg/new.py": function("new", block(10))},
    )

    assert [message for *_, message in found] == [
        "10 duplicated lines at src/pkg/new.py:2 and src/pkg/old.py:2"
    ]


def test_copy_inside_the_change_is_reported_once(repo: FixtureRepo) -> None:
    found = duplication(
        repo,
        {},
        {
            "src/pkg/one.py": function("one", block(6)),
            "tests/test_two.py": function("two", block(6)),
        },
    )

    assert [message for *_, message in found] == [
        "6 duplicated lines at src/pkg/one.py:2 and tests/test_two.py:2"
    ]
