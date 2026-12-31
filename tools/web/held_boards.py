"""The account's Holomem Boards as they are, in the team screen's tables, and the teams it proposes for them.

Nothing is bought here: each holomem has the nodes she holds, lifted by the Connect cards in her own
sockets, so what a board gives in each role is a sum over them and the team screen
(`team_screen.py`) reads a team as it stands. `HeldBoards` answers for the boards as `BoardCurves`
does where they are bought, and `HeldTables` is `team_screen.AccountTables` over them. With nothing to
plan, the tables' value is a hundredth of a percent off the exact one on average and up to half a
percent at a single team, so they do not order the best ones: `proposed` gives a search
(`joint_search.search`) a few hundred teams to score exactly in place of the ones it would try.
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import numpy as np
import team_expected
import team_screen
from board_curves import NOTHING, BoardCurves, Purchase, Socketed, Unreadable, node_effects

from hbuilder.domain.board import _GENERATION_BY_GROUPING, BoardEffect
from hbuilder.solver.parallel_refine import draw_weights


@dataclass
class _Held:
    """One holomem's board: her nodes and what each does with the cards in her sockets."""

    nodes: list[str]
    effects: dict[str, list[BoardEffect]]


class HeldBoards(BoardCurves):
    """The boards of one account as `leaf.board_state` has them (`{chr: {nodes, slots}}`)."""

    def __init__(self, leaf: Any) -> None:
        tree = leaf.skilltree
        self.names = {m["chr"]: m["name"] for m in tree["members"]}
        self.wallet = self.max_resets = None
        self.reset_price = 0.0
        self.classes: dict[Socketed, int] = {}
        model = {m["chr"]: m["model"] for m in tree["members"]}
        self.boards: dict[str, Any] = {}
        for c, entry in (leaf.board_state or {}).items():
            if c not in model:
                continue
            place = {n: tuple(xy) for n, xy in tree["models"][model[c]].items()}
            held = {str(n) for n in entry["nodes"]} & place.keys()
            lift = _lifts(place, held, entry.get("slots") or {}, leaf.connect_cards or {})
            effects = {
                n: [e.scaled(lift.get(n, 1.0)) for e in found]
                for n, found in node_effects(leaf, c).items()
                if n in held
            }
            self.boards[c] = _Held(sorted(held), effects)

    def cooldown_step(self) -> float:
        return 0.0  # each card plays at her own board's (`HeldTables.shortened`)

    def buy(  # type: ignore[override]
        self,
        c: str,
        role: str,
        *,
        sings: bool,
        scope: str,
        rates: tuple[Sequence[float], Sequence[float]] = (NOTHING, NOTHING),
        count: float = 1.0,
        level: int | None = None,
        **_priced: Any,
    ) -> Purchase | None:
        """The board as it is: what it gives in that role, at no cost. It is the only one she has, so
        it stands at the first `level` and at no other."""
        if level:
            return None
        _value, gives = self._worths(c, role, sings, scope, rates, count, 0.0)
        total: dict[Any, float] = defaultdict(float)
        for given in gives.values():
            for what, amount in given.items():
                total[what] += amount
        return Purchase(frozenset(self.boards[c].nodes), {}, {}, 0, 0, dict(total))


def _lifts(
    place: Mapping[str, tuple], held: set[str], slots: Mapping[str, str], cards: Mapping[str, tuple]
) -> dict[str, float]:
    """What the cards in the sockets multiply each held node by (`board_plan._fixed_connect_placements`):
    where two reach a node, the larger."""
    at = {xy: n for n, xy in place.items()}
    lifts: dict[str, float] = {}
    for socket, card in slots.items():
        if card not in cards or socket not in place:
            continue
        offsets, permil = cards[card]
        x, y = place[socket]
        for dx, dy in offsets:
            n = at.get((x + dx, y + dy))
            if n in held:
                lifts[n] = max(lifts.get(n, 1.0), 1.0 + permil / 1000)
    return lifts


class HeldTables(team_screen.AccountTables):
    """`team_screen.AccountTables` of the boards as they are: no wallet and no cooldown nodes to choose."""

    levels = 1
    room = 256  # the caller scores every one of them exactly
    closed = 48

    def __init__(self, leaf: Any, cards: Sequence[Any]) -> None:
        if not leaf.board_state:
            raise Unreadable("the account has no boards")
        super().__init__(leaf, SimpleNamespace(), cards)
        self._shorten = [self._uptime(c, "cooldown_shorten") for c in self.holomem]

    def _curves(self, leaf: Any, _plan: Any) -> BoardCurves:
        return HeldBoards(leaf)

    def _uptime(self, c: str, kind: str) -> float:
        held = self.curves.boards.get(c)
        found = (e for effects in held.effects.values() for e in effects) if held else ()
        return sum(e.value for e in found if e.kind == kind and e.scope == "member" and not e.conditional)

    def shortened(self, card: int, level: int) -> float:
        return self._shorten[card]

    def groups(
        self, cast: tuple[frozenset[str], str], price: float | None = None
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """`AccountTables.groups` of boards that are the same whoever is in the team: each generation is
        paid what every board gives it, and the rest is counted once, in the row of no generation."""
        shape = (len(self.gens), team_screen.MOST_IN_GENERATION)
        group, flat, green, bonus = (np.zeros(shape) for _ in range(4))
        for c, held in sorted(self.curves.boards.items()):
            for effects in held.effects.values():
                for e in effects:
                    if e.kind == "stat" and e.scope == "grouping":
                        name = _GENERATION_BY_GROUPING.get(e.grouping, e.grouping)  # type: ignore[arg-type]
                        if name in self.gens:
                            group[self.gens.index(name)] += e.value
            bench = self.bench(cast, c)
            flat[-1] += self.worth(bench)
            bonus[-1] += bench.gives.get("bonus", 0.0)
        return group, flat, green, bonus


def reads(leaf: Any, cards: Sequence[Any]) -> bool:
    """Whether the tables read a search on this leaf: boards as they are, one run played for the
    player's own score, and cards that the screen and its expected score know."""
    return (
        bool(leaf.board_state)
        and bool(leaf.board_state_slots)
        and not leaf.cfg.fever_weight
        and not os.environ.get("HBUILDER_NO_KERNEL")
        and team_screen.reads(cards)
        and team_expected.reads(cards)
    )


def formation(leaf: Any, cards: Sequence[Any]) -> tuple[float, list[float]] | None:
    """A stage's formation bonus as `team_screen.propose_led`'s `points`: each member it names adds her
    share of the whole score. None without one."""
    if leaf.cfg.formation is None:
        return None
    return 0.0, [leaf.cfg.formation_permil((c,)) / 1000 for c in cards]


def proposed(
    leaf: Any,
    charts: Sequence[int],
    pool: Sequence[Any],
    leaders: Sequence[Any],
    *,
    by_max: bool,
    require: Sequence[int] = (),
    apart: bool = False,
    threads: int = 1,
    check: Callable[[], None] | None = None,
    **worth: Any,
) -> list[tuple[int, tuple[int, ...]]] | None:
    """The teams to score for a search on `leaf`'s boards as they are, `(position in leaders, positions
    in pool)`, best first by the tables; None where these do not read the request, or it names the
    whole team. `charts`: positions in `leaf.charts`; a team is worth its mean over them, each with its
    share of the leaf's draw. `by_max`: by the Max, else by the expected score. `require` (positions in
    `pool`) and `apart` are the search's filters; `worth`: an event's bonus or points
    (`team_screen.propose_led`)."""
    cards = list({c.id: c for c in (*pool, *leaders)}.values())
    if len(require) > 4 or not reads(leaf, cards):
        return None
    if (stage := formation(leaf, cards)) is not None:
        if "points" in worth:
            return None  # one share of the score by member, and an event's points have it
        worth["points"] = stage
    at = {c.id: k for k, c in enumerate(cards)}
    try:
        found = team_screen.propose_led(
            HeldTables(leaf, cards),
            leaf.charts[charts[0]],
            beside=[leaf.charts[k] for k in charts[1:]],
            shares=draw_weights(leaf, charts) or (),
            leaders=[at[c.id] for c in leaders if c.costume_skill is not None or len(leaders) == 1],
            pool=range(len(pool)),
            must=require,
            apart=apart,
            keep=HeldTables.room if len(charts) == 1 else 2 * HeldTables.room,
            effort=team_screen.GIVEN_ONLY,
            threads=threads,
            check=check,
            chances=None if by_max else team_expected.chances,
            **worth,
        )
    except (RuntimeError, Unreadable) as exc:
        print(f"team screen: {exc}; the search before it answers", file=sys.stderr, flush=True)
        return None
    of = {c.id: k for k, c in enumerate(leaders)}
    return [(of[cards[p.leader].id], tuple(sorted(p.members))) for p in found] or None
