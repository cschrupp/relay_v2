"""What an OpenCode session has used: tokens of every kind, and the cost OpenCode reports."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from relay.runtime.events import as_object

CostSource = Literal["runtime"]


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal | None
    cost_source: CostSource | None

    @property
    def tokens(self) -> int:
        """Tokens counted against a budget: input, output and reasoning."""
        return self.input_tokens + self.output_tokens + self.reasoning_tokens


def as_count(value: object) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def usage_from(session: dict[str, Any]) -> Usage:
    """Token usage and the cost OpenCode reports for a session (source "runtime")."""
    tokens = as_object(session.get("tokens"))
    cache = as_object(tokens.get("cache"))
    cost = session.get("cost")
    reported = isinstance(cost, int | float) and not isinstance(cost, bool) and cost >= 0
    return Usage(
        input_tokens=as_count(tokens.get("input")),
        output_tokens=as_count(tokens.get("output")),
        reasoning_tokens=as_count(tokens.get("reasoning")),
        cache_read_tokens=as_count(cache.get("read")),
        cache_write_tokens=as_count(cache.get("write")),
        cost_usd=Decimal(str(cost)) if reported else None,
        cost_source="runtime" if reported else None,
    )
