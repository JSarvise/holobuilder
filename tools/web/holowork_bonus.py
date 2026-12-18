"""Each holomem's Holowork node bonus with the Connect of its board sockets, as the Holowork page
counts it, printed node by node to compare with the game's board (a node's text shows its raised
value: `Cube Drop Rate from Holowork rewards UP 12.8%`).

    .venv\\Scripts\\python tools/web/holowork_bonus.py              # holomems with a raised node
    .venv\\Scripts\\python tools/web/holowork_bonus.py --who Nene   # one holomem, by name or chr id
    .venv\\Scripts\\python tools/web/holowork_bonus.py --all        # every holomem with a node

Reads the account snapshot and `skilltree.json` (the defaults are the page's own files); writes
nothing. `--rounding` and `--scope` try the other ways of making a raised node whole
(`holowork.CONNECT_ROUNDING`, `CONNECT_SCOPE`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
sys.path.insert(0, str(Path(__file__).resolve().parent))

import board_values  # noqa: E402
from hbweb import config  # noqa: E402
from hbweb import holowork as route  # noqa: E402

from hbuilder.domain import holowork as hw  # noqa: E402


def _pct(permil: float) -> str:
    return f"{permil / 10:.1f}%"


def report(
    snapshot: dict[str, Any],
    skilltree: dict[str, Any],
    *,
    who: str | None = None,
    every: bool = False,
    rounding: str = hw.CONNECT_ROUNDING,
    scope: str = hw.CONNECT_SCOPE,
) -> list[str]:
    """The printed lines: per holomem, each socket's card, Connect level and permil and the
    Holowork nodes it covers, then each held Holowork node raised, and the bonus per category
    with and without the Connect."""
    categories = hw.node_categories(skilltree.get("nodes") or {})
    names = {m.get("chr"): m.get("name") or m.get("chr") for m in skilltree.get("members") or []}
    cards = {str(c.get("card_id")): c for c in snapshot.get("cards") or [] if isinstance(c, dict)}
    boards = [b for b in snapshot.get("boards") or [] if isinstance(b, dict) and b.get("character_id")]
    connect, notes = route.connect_permil(skilltree, boards, cards, set(categories))
    blooms = {cid: {"bloom": int(c.get("bloom") or 0)} for cid, c in cards.items()}
    catalogue = board_values.connect_cards(skilltree, {"cards": blooms}, maxed=False)
    lines = [f"rounding={rounding} scope={scope}", *notes]
    for b in sorted(boards, key=lambda b: str(names.get(b["character_id"]) or b["character_id"])):
        chr_id = b["character_id"]
        name = str(names.get(chr_id) or chr_id)
        held = [n for n in sorted(categories) if n in set(b.get("released_ids") or ())]
        raised = connect.get(chr_id) or {}
        if who and who.lower() not in name.lower() and who != chr_id:
            continue
        if not who and not (raised if not every else held):
            continue
        lines.append(f"{name} ({chr_id})")
        for socket, card_id in zip(
            b.get("connected_node_ids") or [], b.get("connected_card_ids") or [], strict=False
        ):
            info = catalogue.get(card_id)
            if info is None:
                lines.append(f"  {socket} {card_id}: no Connect in skilltree.json")
                continue
            lines.append(
                f"  {socket} {card_id} {info['area']} Lv{info['level']} ({info['level_basis']}) "
                f"+{info['permil']} permil"
            )
        for node in held:
            cat, permil = categories[node]
            c = raised.get(node, 0)
            up = hw.connected_permil(permil, c, rounding) if c else permil
            more = f" x{(1000 + c) / 1000:g} -> {up} ({_pct(up)})" if c else ""
            lines.append(f"  {node} {cat} {permil} ({_pct(permil)}){more}")
        for node in sorted(n for n in raised if n in categories and n not in held):
            lines.append(f"  {node} under a Connect but not unlocked: adds nothing")
        plain = hw.holomem_bonus(held, categories)
        total = hw.holomem_bonus(held, categories, raised, rounding=rounding, scope=scope)
        lines.append(
            "  bonus "
            + ", ".join(
                f"{cat} {_pct(total[cat])} (nodes alone {_pct(plain.get(cat, 0))})" for cat in sorted(total)
            )
            if total
            else "  bonus none"
        )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--who", help="one holomem: part of its name, or its chr id")
    parser.add_argument("--all", action="store_true", help="every holomem holding a Holowork node")
    parser.add_argument("--snapshot", type=Path, default=config.SNAPSHOT_PATH)
    parser.add_argument("--skilltree", type=Path, default=config.SKILLTREE_PATH)
    parser.add_argument("--rounding", choices=("ceil", "floor"), default=hw.CONNECT_ROUNDING)
    parser.add_argument("--scope", choices=("node", "sum"), default=hw.CONNECT_SCOPE)
    args = parser.parse_args(argv)
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    skilltree = json.loads(args.skilltree.read_text(encoding="utf-8"))
    lines = report(
        snapshot, skilltree, who=args.who, every=args.all, rounding=args.rounding, scope=args.scope
    )
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
