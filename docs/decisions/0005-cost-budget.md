# 0005 — Bound cache-heavy models with a cost budget, not by counting cache tokens

**Date:** 19 December 2026
**Status:** Accepted

## Context

On measurement task 2 a 47-tool-call Sonnet turn cost US$0.46 yet the card said "42
tokens in". OpenCode reports cache reads and writes apart from input and output, and
the token budget counted only input, output and reasoning. A cache-heavy model can
spend most of its money in tokens the budget never sees.

## Decision

- `token_budget` keeps its meaning (input + output + reasoning), so results already
  measured stay comparable.
- A packet may add `cost_budget_usd`. The agent interrupts a session whose
  runtime-reported cost passes it, and the cascade stops and hands the card to the
  developer once the packet's total cost reaches it, as it does for tokens. An
  escalated session gets what is left. When OpenCode reports no cost for a model, the
  budget cannot be enforced and Relay says so once per session.
- Every token kind (input, output, reasoning, cache read, cache write) is recorded per
  attempt in the store (schema 4; NULL for attempts recorded before). The card and
  `relay runs` show cache reads and writes.

## Why not count cache tokens in `token_budget`

A cache read re-counts the same context on every step: a 60,000-token context over 47
steps is 2.8 million "tokens". That would stop a 300,000-token budget after about five
steps, and the same task would hit it at different points depending on cache hit rates.
Cost is the one unit that weighs reads, writes and fresh tokens by what they cost.

## Consequences

- A packet without `cost_budget_usd` is bounded by tokens only. Measurement packets for
  cache-heavy models should set it.
- The budget is checked after each finished step, so a single very expensive step can
  overshoot it.
