"""`relay drift card PACKET`: one commit's drift card against the packet's base.

Read-only: no agent, no spend, no acceptance checks. It measures work done without
Relay, against the packet's base and allowed paths.
"""

import argparse
import json
from pathlib import Path

from relay.domain import DriftCard, load_work_packet
from relay.drift.card import build_card
from relay.loop.present import format_card


def add_card_arguments(card: argparse.ArgumentParser) -> None:
    card.add_argument("packet", type=Path, help="work packet YAML")
    card.add_argument("--repo", type=Path, default=Path("."), help="repository (default: .)")
    card.add_argument("--head", default="HEAD", help="commit to measure (default: HEAD)")
    card.add_argument("--json", action="store_true", help="print the card as JSON")


def card_text(card: DriftCard, as_json: bool) -> str:
    if as_json:
        return json.dumps(card.model_dump(mode="json"), indent=2)
    return format_card(card, [], None)


def card_command(args: argparse.Namespace) -> tuple[str, int]:
    """Build the card and return its text with exit code 1 when it has blocking findings."""
    packet = load_work_packet(args.packet)
    card = build_card(args.repo, packet, args.head)
    return card_text(card, args.json), 1 if card.blocking else 0
