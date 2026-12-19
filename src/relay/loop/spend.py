"""What an attempt cost: the latest turn's usage, its price, and the packet's total."""

from decimal import Decimal

from relay.domain import RunRecord
from relay.domain.steer import CostSource
from relay.loop.cascade import AgentSettings
from relay.loop.present import Spend
from relay.runtime.opencode import Usage


def spent_since(now: Usage, before: Usage | None) -> Usage:
    """Every token kind and the cost of the latest turn (session usage is cumulative)."""
    if before is None:
        return now
    cost = None
    if now.cost_usd is not None and before.cost_usd is not None:
        cost = now.cost_usd - before.cost_usd
    return Usage(
        now.input_tokens - before.input_tokens,
        now.output_tokens - before.output_tokens,
        now.reasoning_tokens - before.reasoning_tokens,
        now.cache_read_tokens - before.cache_read_tokens,
        now.cache_write_tokens - before.cache_write_tokens,
        cost,
        now.cost_source if cost is not None else None,
    )


def priced(settings: AgentSettings, spent: Usage) -> tuple[Decimal | None, CostSource | None]:
    """The turn's cost: the runtime's when reported, else from the price table, else None."""
    if spent.cost_usd is not None:
        return spent.cost_usd, spent.cost_source
    if settings.price is not None:
        return settings.price.cost(spent.input_tokens, spent.output_tokens), "price_table"
    return None, None


def total_spend(records: list[RunRecord]) -> Spend:
    """What the packet cost over every attempt and model."""
    models = ", ".join(dict.fromkeys(f"{r.provider}/{r.model}" for r in records))
    costs = [r.cost_usd for r in records]
    known = [cost for cost in costs if cost is not None]
    cost = sum(known, Decimal(0)) if len(known) == len(costs) else None
    source = "+".join(sorted({r.cost_source for r in records if r.cost_source})) or None
    return Spend(
        models,
        sum(r.input_tokens for r in records),
        sum(r.output_tokens for r in records),
        cost,
        source,
        sum(r.cache_read_tokens or 0 for r in records),
        sum(r.cache_write_tokens or 0 for r in records),
    )
