"""`relay run PACKET`: the interactive steering loop on one work packet, recorded in the
repository's run store.

The model comes from `.relay/models.yaml` by the packet's role and tier, with the
cascade on: failing attempts are retried and escalated before you decide. `--model`
fixes one model instead (retries, no escalation); `--no-cascade` sends every card to you.
"""

import argparse
import os
import sys
from pathlib import Path

from relay.domain import ModelsError, PacketError, RulesError, WorkPacket, load_work_packet
from relay.drift.git import GitError
from relay.loop.agent import OpenCodeAgent
from relay.loop.progress import Progress
from relay.loop.publish import GitHubPublisher, PublishError, issue_title
from relay.loop.record import RunLog, developer_identity, store_path
from relay.loop.route import route
from relay.loop.steer import AgentSettings, Cascade, Console, run_packet
from relay.loop.workspace import WorkspaceError
from relay.runtime.opencode import OpenCodeClient, OpenCodeError
from relay.store.runs import ModelSource, RunStore, StoreError

DEFAULT_OPENCODE = "http://127.0.0.1:4096"
PASSWORD_VARIABLE = "OPENCODE_SERVER_PASSWORD"


def provider_and_model(text: str) -> tuple[str, str]:
    provider, _, model = text.partition("/")
    if not provider or not model:
        raise argparse.ArgumentTypeError("use PROVIDER/MODEL, e.g. anthropic/claude-sonnet-5-5")
    return provider, model


def add_run_arguments(run: argparse.ArgumentParser) -> None:
    run.add_argument("packet", type=Path, help="work packet YAML")
    run.add_argument("--repo", type=Path, default=Path("."), help="repository (default: .)")
    run.add_argument(
        "--model",
        type=provider_and_model,
        help="PROVIDER/MODEL instead of .relay/models.yaml (no escalation)",
    )
    run.add_argument(
        "--no-cascade",
        action="store_true",
        help="no automatic retry or escalation: every card comes to you",
    )
    run.add_argument("--agent", help="OpenCode agent (default: the packet's role)")
    run.add_argument(
        "--opencode",
        default=DEFAULT_OPENCODE,
        help="OpenCode server URL (password: $OPENCODE_SERVER_PASSWORD)",
    )


def run_command(args: argparse.Namespace) -> tuple[str, int]:
    console = Console(ask=input, show=print)
    try:
        path = store_path(args.repo)
    except GitError as error:
        return f"relay run stopped: {error}", 2
    try:
        message = steer_packet(args, console, path)
    except (
        PacketError,
        WorkspaceError,
        OpenCodeError,
        PublishError,
        GitError,
        StoreError,
        ModelsError,
        RulesError,
    ) as error:
        return f"relay run stopped: {error}\nRun store: {path}", 2
    except KeyboardInterrupt:
        pending = "Interrupted; the run stays pending and the next relay run offers cleanup."
        return f"\n{pending}\nRun store: {path}", 130
    return f"{message}\nRun store: {path}", 0


def choose_models(
    args: argparse.Namespace, packet: WorkPacket
) -> tuple[AgentSettings, Cascade | None]:
    if args.model is not None:
        provider, model = args.model
        settings, cascade = AgentSettings(args.agent or packet.role, provider, model), Cascade()
    else:
        settings, cascade = route(args.repo, packet.role, packet.tier, args.agent)
    return settings, None if args.no_cascade else cascade


def run_configuration(
    model: tuple[str, str] | None, cascade: Cascade | None
) -> tuple[ModelSource, bool]:
    """How this run was configured: `routed` or `fixed`, and whether the cascade is on."""
    source: ModelSource = "fixed" if model is not None else "routed"
    return source, cascade is not None


def steer_packet(args: argparse.Namespace, console: Console, path: Path) -> str:
    packet = load_work_packet(args.packet)
    settings, cascade = choose_models(args, packet)
    model_source, cascade_on = run_configuration(args.model, cascade)
    developer = developer_identity(args.repo)
    store = RunStore(path)
    client = OpenCodeClient(args.opencode, password=os.environ.get(PASSWORD_VARIABLE))
    try:
        runtime = f"opencode {client.check_health()}"
        result = run_packet(
            args.repo,
            packet,
            settings,
            OpenCodeAgent(client, console.show, Progress(sys.stdout)),
            GitHubPublisher(),
            console,
            lambda number: issue_title(args.repo, number),
            RunLog(
                store,
                developer,
                runtime=runtime,
                model_source=model_source,
                cascade=cascade_on,
            ),
            cascade,
        )
    finally:
        client.close()
        store.close()
    outcome = result.records[-1].outcome if result.records else "no attempt"
    return f"Packet {result.branch}: {outcome} after {len(result.records)} attempt(s)."
