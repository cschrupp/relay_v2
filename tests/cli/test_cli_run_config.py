"""`relay run`'s configuration, from the command line to the run store."""

from relay.cli.run_command import run_configuration
from relay.loop.cascade import Cascade


def test_run_configuration_reads_the_model_source_and_cascade() -> None:
    assert run_configuration(None, Cascade()) == ("routed", True)
    assert run_configuration(None, None) == ("routed", False)
    assert run_configuration(("openrouter", "m"), None) == ("fixed", False)
    assert run_configuration(("openrouter", "m"), Cascade()) == ("fixed", True)
