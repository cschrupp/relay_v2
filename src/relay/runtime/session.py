"""One OpenCode session: what it is created with, how long it is silent, why it did nothing."""

import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from relay.runtime.http import OpenCodeError


@dataclass(frozen=True)
class SessionSpec:
    """`token_budget` caps the session's input, output and reasoning tokens, `cost_budget`
    its cost in US$ (the only cap that counts cache reads and writes); the caller enforces both.
    """

    directory: Path
    agent: str
    provider: str
    model: str
    token_budget: int | None = None
    cost_budget: Decimal | None = None


def no_step_error(spec: SessionSpec, error: str | None) -> OpenCodeError:
    """Explain a turn in which OpenCode never started a model step, with what to check."""
    model = f"{spec.provider}/{spec.model}"
    reason = f": {error}" if error else ""
    return OpenCodeError(
        f"OpenCode went idle without running a step with {model}{reason}\n"
        "Check:\n"
        f'  1. opencode run --model {model} "reply with ok"   (does the model answer?)\n'
        "  2. restart the server with `opencode serve --print-logs` and read its error\n"
        f"  3. `opencode models {spec.provider}` lists {spec.model}"
    )


@dataclass
class Silence:
    """How long a turn's session has sent no event, and when Relay last checked on it."""

    since: float
    checked: float

    def reset(self) -> None:
        self.since = self.checked = time.monotonic()

    def seconds(self) -> float:
        return time.monotonic() - self.since
