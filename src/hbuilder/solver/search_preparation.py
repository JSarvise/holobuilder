"""Chart-independent inputs retained by a worker while its account contexts are live."""

from __future__ import annotations

import pickle
import threading
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from hbuilder.domain.board_node_values import GROUPING_GREEN_NODES

if TYPE_CHECKING:
    from hbuilder.domain.scoring_config import ScoringConfig
    from hbuilder.solver.parallel_refine import RefineContext

_worker = threading.local()
_TEAMS = 1024


def grouping_table(tree: Mapping) -> dict[str, tuple[dict[str, float], ...]]:
    """Resolve the three green switches for each character in their original sum order."""
    greens = sorted(GROUPING_GREEN_NODES)
    rows = [((tree.get("nodes", {}).get(node) or {}).get("chr") or {}) for node in greens]
    result = {}
    for name in set().union(*(r.keys() for r in rows)):
        masks = []
        for mask in range(1 << len(rows)):
            totals: dict[str, float] = {}
            for i, choices in enumerate(rows):
                row = choices.get(name)
                if mask & (1 << i) and row and row.get("v"):
                    target = row.get("tgt", "")
                    totals[target] = totals.get(target, 0.0) + float(row["v"])
            masks.append(totals)
        result[name] = tuple(masks)
    return result


class Preparation:
    def __init__(self, tree: Mapping) -> None:
        self.grouping = tree.get("nodes"), grouping_table(tree)
        self.teams: OrderedDict[tuple[str, tuple[str, ...]], list[Any]] = OrderedDict()

    def team(self, leader: str, members: tuple[str, ...], cfg_off: ScoringConfig) -> list[Any]:
        key = leader, members
        entry = self.teams.get(key)
        if entry is None:
            if len(self.teams) >= _TEAMS:
                self.teams.popitem(last=False)
            entry = self.teams[key] = []
        else:
            self.teams.move_to_end(key)
            if entry:
                entry[0] = cfg_off
        return entry


def for_context(ctx: RefineContext) -> Preparation:
    entries = getattr(_worker, "contexts", None)
    if entries is None:
        entries = _worker.contexts = {}
    key = id(ctx)
    hit = entries.get(key)
    if hit is not None and hit[0]() is ctx:
        return hit[2]
    cfg = pickle.dumps(ctx.cfg, protocol=pickle.HIGHEST_PROTOCOL)
    for ref, image, prepared in entries.values():
        old = ref()
        if old is not None and old.cards is ctx.cards and old.skilltree is ctx.skilltree and cfg == image:
            break
    else:
        prepared = Preparation(ctx.skilltree)
    entries[key] = weakref.ref(ctx, lambda ref: entries.pop(key, None)), cfg, prepared
    return prepared
