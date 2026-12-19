import pytest

from relay.domain import Rules, RulesError, parse_rules


def test_layout_is_absent_or_a_list_of_patterns() -> None:
    assert Rules().layout is None
    assert parse_rules("layout: [src/**, '*.md']\n").layout == ("src/**", "*.md")
    assert parse_rules("layout: []\n").layout == ()


@pytest.mark.parametrize("text", ["layout: ['!src']\n", "layout: src\n", "layout: ['']\n"])
def test_invalid_layout_is_rejected(text: str) -> None:
    with pytest.raises(RulesError, match=".relay/rules.yaml"):
        parse_rules(text)
