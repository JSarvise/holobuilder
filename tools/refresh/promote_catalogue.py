"""Stage catalogue files for an owner-approved increase in the app minimum."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import card_append

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from catalogue_floor import BASE_VERSION, vocabulary  # noqa: E402

from hbuilder import paths  # noqa: E402
from hbuilder.domain.catalogue import (  # noqa: E402
    extension,
    read_cards_document,
    read_ladder_document,
    valid_ladder,
    with_records,
)


def stage(cards: Path, ladder: Path, output: Path, minimum: str) -> None:
    floor = vocabulary(minimum)
    if tuple(map(int, minimum.split("."))) <= tuple(map(int, BASE_VERSION.split("."))):
        raise ValueError(f"the new minimum must exceed {BASE_VERSION}")
    read_cards_document(cards, strict=True)
    full = read_ladder_document(ladder, strict=True)
    if full is None:
        raise ValueError("the base skill ladder is missing")
    valid_ladder(full, strict=True)
    base = json.loads(cards.read_bytes())
    extra = json.loads(extension(cards).read_bytes())
    base_levels = json.loads(ladder.read_bytes())
    extra_levels = json.loads(extension(ladder).read_bytes())
    hold = {c["id"] for c in extra["cards"] if floor.card_problem(c)}
    hold.update(cid for cid, levels in extra_levels["cards"].items() if floor.ladder_problem(levels))
    promote = [c for c in extra["cards"] if c["id"] not in hold]
    base = with_records(base, card_append._merge(base["cards"], promote))
    extra = with_records(extra, [c for c in extra["cards"] if c["id"] in hold])
    for cid in list(extra_levels["cards"]):
        if cid not in hold:
            base_levels["cards"][cid] = extra_levels["cards"].pop(cid)
    for card in base["cards"]:
        if problem := floor.card_problem(card):
            raise ValueError(f"{card['id']}: {problem}")
    for cid, levels in base_levels["cards"].items():
        if problem := floor.ladder_problem(levels):
            raise ValueError(f"{cid}: {problem}")
    output.mkdir(parents=True, exist_ok=False)
    for source, doc in (
        (cards, base),
        (extension(cards), extra),
        (ladder, base_levels),
        (extension(ladder), extra_levels),
    ):
        (output / source.name).write_bytes(card_append.encode(doc))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minimum", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    stage(paths.DATA / "cards.json", paths.DUMPS / "skill_ladder.json", args.output, args.minimum)
