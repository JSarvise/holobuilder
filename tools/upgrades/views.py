"""The context file of an account variant: the base context's file plus what changes.

A variant (a new card, a bloom) changes a handful of a context's fields: the changed card's
position, bonuses, Connect map and plan store, and any projected grants and bench. Its pool writes those changes
only (`Delta`); a worker rebuilds the context from the base's file, which it keeps loaded
(`resident`). Imported in the workers, so it imports nothing heavy.
"""

from __future__ import annotations

import functools
import pickle
from dataclasses import dataclass, replace
from typing import Any


@functools.lru_cache(maxsize=1)
def resident(path: str) -> Any:
    with open(path, "rb") as f:
        return pickle.load(f)


def rebuild(path: str, changes: dict) -> Any:
    base = resident(path)
    changes = dict(changes)
    cards = list(base.cards)
    for pos, card in changes.pop("positions"):
        cards[pos] = card
    return replace(base, cards=tuple(cards), cfg=replace(base.cfg, account=changes.pop("account")), **changes)


@dataclass
class Delta:
    path: str
    changes: dict

    def __reduce__(self) -> tuple:
        return rebuild, (self.path, self.changes)
