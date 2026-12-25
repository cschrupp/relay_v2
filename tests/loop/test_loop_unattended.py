"""What the developer sees of an unattended turn: the agent's last message and progress."""

import io
from pathlib import Path

import pytest
from loop_fixture import SETTINGS, FakeAgent, FakePublisher, ScriptedConsole, packet, repo

from relay.loop.agent import TurnResult
from relay.loop.cascade import retry_prompt
from relay.loop.present import format_reply, initial_prompt, redirect_prompt
from relay.loop.progress import Progress
from relay.loop.steer import run_packet

__all__ = ["repo"]


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class AskingAgent(FakeAgent):
    def turn(self, session: str, prompt: str) -> TurnResult:
        super().turn(session, prompt)
        return TurnResult(reply="Which file should I change?")


def test_the_reply_is_shown_with_the_card_but_not_published(repo: Path) -> None:
    console, publisher = ScriptedConsole("accept"), FakePublisher()
    helper: dict[str, str | None] = {"src/pkg/low/helper.py": "y = 2\n"}

    run_packet(repo, packet(repo), SETTINGS, AskingAgent(helper), publisher, console)

    [card] = [text for text in console.shown if "Drift card" in text]
    assert card.endswith("  Agent's last message:\n    Which file should I change?")
    assert "Which file" not in publisher.published[0][2]


def test_a_long_reply_keeps_its_start_and_its_end() -> None:
    text = format_reply("start " + "x" * 5000 + " which one?")

    assert "start x" in text and text.endswith("which one?")
    assert "characters ...]" in text and len(text) < 1700


def test_every_prompt_says_to_ask_in_the_final_reply(repo: Path) -> None:
    prompts = [initial_prompt(packet(repo)), redirect_prompt("x", "card"), retry_prompt("x", "c")]

    assert all("state the question in your final reply" in prompt for prompt in prompts)


def progress_at(monkeypatch: pytest.MonkeyPatch, stream: io.StringIO, *times: float) -> Progress:
    clock = iter(times)
    monkeypatch.setattr("relay.loop.progress.time.monotonic", lambda: next(clock))
    return Progress(stream)


def test_progress_rewrites_one_line_on_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = Terminal()
    progress = progress_at(monkeypatch, stream, 0.0, 0.5, 65.0)

    progress.update(1, None)
    progress.update(2, "src/a.py")
    progress.clear()

    assert stream.getvalue() == "\r\x1b[K  1m05s, 2 tool calls, last file: src/a.py\r\x1b[K"


def test_progress_logs_a_line_a_minute_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.StringIO()
    progress = progress_at(monkeypatch, stream, 0.0, 30.0, 61.0)

    progress.update(0, None)
    progress.update(1, None)

    assert stream.getvalue() == "  1m01s, 1 tool call\n"
