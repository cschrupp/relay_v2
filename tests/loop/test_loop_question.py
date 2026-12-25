"""An agent's question, marked "QUESTION:", goes to the developer instead of the cascade."""

from pathlib import Path

import pytest
from loop_fixture import Edits, FakeAgent, FakePublisher, ScriptedConsole, packet, repo

from relay.loop.agent import TurnResult
from relay.loop.present import initial_prompt
from relay.loop.steer import AgentSettings, Cascade, run_packet

__all__ = ["repo"]

FAILING: Edits = {}  # the acceptance check wants src/pkg/low/helper.py
PASSING: Edits = {"src/pkg/low/helper.py": "def helper():\n    return 1\n"}
CHEAP = AgentSettings("implementer", "openrouter", "cheap-model")
ESCALATING = Cascade(AgentSettings("implementer", "anthropic", "strong-model"))
NOTICE = "Relay: the agent asked a question; you decide."


class ReplyingAgent(FakeAgent):
    def __init__(self, reply: str, *turns: Edits) -> None:
        super().__init__(*turns)
        self.reply = reply

    def turn(self, session: str, prompt: str) -> TurnResult:
        super().turn(session, prompt)
        return TurnResult(reply=self.reply)


def steer(repo: Path, agent: FakeAgent, *answers: str) -> ScriptedConsole:
    console = ScriptedConsole(*answers)
    run_packet(repo, packet(repo), CHEAP, agent, FakePublisher(), console, None, None, ESCALATING)
    return console


@pytest.mark.parametrize(
    "reply",
    ["QUESTION: may I edit test_low.py?", "**QUESTION:** which file?", "Done so far.\nQUESTION: x"],
)
def test_a_question_on_a_failing_attempt_stops_the_cascade(repo: Path, reply: str) -> None:
    agent = ReplyingAgent(reply, FAILING)

    console = steer(repo, agent, "reject")

    assert len(agent.prompts) == 1 and NOTICE in console.shown


def test_a_question_after_the_retry_stops_the_escalation(repo: Path) -> None:
    class AsksOnRetry(ReplyingAgent):
        def turn(self, session: str, prompt: str) -> TurnResult:
            result = super().turn(session, prompt)
            return result if len(self.prompts) == 2 else TurnResult()

    agent = AsksOnRetry("QUESTION: which file?", FAILING, FAILING)

    console = steer(repo, agent, "reject")

    assert len(agent.prompts) == 2 and NOTICE in console.shown


@pytest.mark.parametrize(
    "reply", ["Should I change the test?", "I had no QUESTION: all clear", "question: which file?"]
)
def test_only_the_marker_at_the_start_of_a_line_counts(repo: Path, reply: str) -> None:
    agent = ReplyingAgent(reply, FAILING, PASSING)

    console = steer(repo, agent, "reject")

    assert len(agent.prompts) == 2 and NOTICE not in console.shown


def test_the_prompt_asks_for_the_marker(repo: Path) -> None:
    assert 'start with a line "QUESTION: ..."' in initial_prompt(packet(repo))
