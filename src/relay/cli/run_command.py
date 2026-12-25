"""`relay run PACKET`: the interactive steering loop on one work packet, recorded in the
repository's run store.

The model comes from `.relay/models.yaml` by the packet's role and tier, with the
cascade on: failing attempts are retried and escalated before you decide. `--model`
fixes one model instead (retries, no escalation); `--no-cascade` sends every card to you.
`--dry-run` prints the plan and the agent's first prompt without creating anything.
"""

import argparse
import os
import sys
from pathlib import Path

from relay.domain import ModelsError, PacketError, RulesError, WorkPacket, load_work_packet
from relay.drift.git import GitError, resolve_commit
from relay.loop.agent import OpenCodeAgent
from relay.loop.present import initial_prompt
from relay.loop.progress import Progress
from relay.loop.publish import GitHubPublisher, PublishError, issue_title
from relay.loop.record import RunLog, developer_identity, store_path
from relay.loop.route import route
from relay.loop.rules import committed_rules
from relay.loop.steer import AgentSettings, Cascade, Console, run_packet
from relay.loop.workspace import WorkspaceError, branch_name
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
        "--dry-run",
        action="store_true",
        help="print the run's plan and the first prompt, creating nothing",
    )
    run.add_argument(
        "--opencode",
        default=DEFAULT_OPENCODE,
        help="OpenCode server URL (password: $OPENCODE_SERVER_PASSWORD)",
    )


def run_command(args: argparse.Namespace) -> tuple[str, int]:
    if args.dry_run:
        return dry_run_command(args)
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


def dry_run_command(args: argparse.Namespace) -> tuple[str, int]:
    try:
        return dry_run(args), 0
    except (PacketError, WorkspaceError, ModelsError, GitError, RulesError) as error:
        return f"relay run stopped: {error}", 2


def dry_run(args: argparse.Namespace) -> str:
    """Load the packet and print the plan a real run would follow, creating nothing."""
    packet = load_work_packet(args.packet)
    base_sha = resolve_commit(args.repo, packet.base_sha)
    settings, cascade = choose_models(args, packet)
    rules = committed_rules(args.repo, base_sha)
    return format_plan(packet, base_sha, branch_name(packet), settings, cascade, rules)


def format_plan(
    packet: WorkPacket,
    base_sha: str,
    branch: str,
    settings: AgentSettings,
    cascade: Cascade | None,
    rules: tuple[str, ...] = (),
) -> str:
    """The route and first prompt a run would use, as plain text, without doing anything."""
    strong = cascade.strong if cascade is not None else None
    lines = [
        "Dry run: nothing was created.",
        f"  Base: {base_sha}",
        f"  Branch: {branch}",
        f"  Agent: {settings.agent}",
        f"  Starting model: {settings.name}",
        f"  Escalation model: {strong.name if strong is not None else 'none'}",
        f"  Cascade: {'on' if cascade is not None else 'off'}",
        f"  Token budget: {packet.token_budget:,}",
    ]
    if packet.cost_budget_usd is not None:
        lines.append(f"  Cost budget: ${packet.cost_budget_usd:.2f}")
    lines += ["", "First prompt:", initial_prompt(packet, rules)]
    return "\n".join(lines)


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
