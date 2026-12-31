"""What one account's Holomem Boards can give, each bought alone, for the team screen.

A plan buys every board of the account at once out of one wallet. Here each board is bought alone
at a PRICE for the one material that runs out (the green nodes'), and at a price for every owned
node a purchase drops when the resets are capped. With prices the boards of a team separate, and
its Overall Power is a sum of table entries (`team_screen.py`).

One curve gives the best purchase of a board in one role for every number of points and of cooldown
nodes at once (`kernel/board_curve.h`, exact for the Connect classes tried). Boards that are equal
-- the same model, points, role and worths -- are bought once.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import board_plan_solver as bps
import numpy as np
import teamscreen as kernel

from hbuilder.domain.board import _GROUPING_RE, BoardEffect
from hbuilder.domain.board_node_values import compile_node_recipes
from hbuilder.domain.board_plan import pinned_sockets, unpinned_cards

STATS = ("performance", "technique", "sense")
GREEN = "item-skill_tree_allmember-1"  # the material the boards run out of first
ROOT = "S-001"
SOCKETS = ("S-001", "S-002", "S-003", "S-004")
LEVELS = kernel.LEVELS
NOTHING = (0.0, 0.0, 0.0)
_PRIZE = 1e8  # added to a node a purchase must hold and taken off afterwards
_NO = kernel.NONE
_REACHED = _NO / 10
_TIE = 0.01  # what a node costs that gives nothing: a purchase holds none of them

Socketed = tuple[str, int]  # a Connect card as the tables see it: `(its shape, its permil)`


class Unreadable(ValueError):
    """The account or its cards ask for something the team screen has no table for."""


@dataclass
class Purchase:
    """One board as bought: its nodes, the Connect class in each socket, what each node is lifted
    by, and what the whole gives the team (`gives`), costs (`green`) and drops."""

    nodes: frozenset[str]
    cards: dict[str, Socketed]
    lifts: dict[str, float]
    green: int
    drops: int
    gives: dict[Any, float] = field(default_factory=dict)


@dataclass
class _Board:
    """One holomem's board under this request."""

    model: str
    nodes: list[str]
    near: dict[str, set[str]]
    points: dict[str, int]
    green: dict[str, int]
    held: set[str]
    owned: set[str]
    effects: dict[str, list[BoardEffect]]
    budget: int
    place: dict[str, tuple[int, int]]
    at: dict[tuple[int, int], str]
    asks: tuple  # what tells two boards of one model apart


def node_effects(leaf: Any, c: str) -> dict[str, list[BoardEffect]]:
    """What each node of holomem `c`'s board does, before any Connect card."""
    effects: dict[str, list[BoardEffect]] = {}
    for n, over, found in compile_node_recipes(leaf.node_effect_ids, leaf.skilltree["nodes"], c):
        # an effect listed twice under one id is one effect
        effects[n] = [e for e in dict.fromkeys(found) if e.kind != "ignored"]
        match = _GROUPING_RE.match(over["tgt"]) if over else None
        if over and match:  # a generation's green: the holomem's own row says how much, to whom
            effects[n] = [
                BoardEffect("", "stat", "all", float(over["v"]), "grouping", match.group("grouping"))
            ]
    return effects


class BoardCurves:
    """The boards of one account (`leaf`) under one request (`plan`, the board planner's inputs)."""

    def __init__(self, leaf: Any, plan: Any) -> None:
        self.lib = kernel.load()
        tree = leaf.skilltree
        member = {m["chr"]: m for m in tree["members"]}
        self.names: dict[str, str] = {c: m["name"] for c, m in member.items()}
        self.shapes = tree["extents"]
        self.wallet: Mapping[str, int] | None = plan.wallet
        self.max_resets: int | None = plan.max_resets
        self.reset_price = 0.0
        shape = {k: tree["connect"][tree["card_connect"][k]]["area"] for k in (leaf.connect_cards or {})}
        permil = {k: int(card[1]) for k, card in (leaf.connect_cards or {}).items()}
        self.pins: dict[str, dict[str, Socketed]] = {  # the sockets whose card stays
            c: {s: (shape[k], permil[k]) for s, k in some.items()}
            for c, some in pinned_sockets(leaf.connect_cards).items()
        }
        self.classes: dict[Socketed, int] = defaultdict(int)  # the cards free to move, by class
        for card in unpinned_cards(leaf.connect_cards) or {}:
            self.classes[shape[card], permil[card]] += 1
        locked = bps._locked_nodes(plan)
        self.boards: dict[str, _Board] = {}
        for c in plan.all_chars:
            if plan.graphs.get(c):
                self.boards[c] = self._board(leaf, plan, member[c]["model"], c, locked)
        self.most = max((b.budget for b in self.boards.values()), default=0)
        self._curves: dict[tuple, _Curve] = {}
        # shared by the curves: worths that differ in one branch leave the other arms as they were
        self._sweeps: dict[tuple, Sweep] = {}
        self._arms: dict[tuple, list[_Bought]] = {}

    def _board(self, leaf: Any, plan: Any, model: str, c: str, locked: frozenset) -> _Board:
        graph, tree = plan.graphs[c], leaf.skilltree
        have = {n for n in plan.owned.get(c) or () if n in graph}
        held: set[str] = set()
        banned: set[str] = set()
        for n in graph if plan.constrained else ():
            aim = plan.targets.get(c, {}).get(n)
            if aim in ("hold", "keep") or (n[0] in "GBRY" and n[0] not in plan.branches):
                (held if n in have else banned).add(n)
            elif aim == "buy" and (n in have or n not in locked):
                held.add(n)
        nodes = sorted(n for n in graph if (n not in locked or n in have) and n not in banned)
        inside = set(nodes)
        prices = plan.prices
        paid = {n for n in nodes if plan.charged_free(c, n)}
        place = {n: tuple(xy) for n, xy in tree["models"][model].items()}
        pins = tuple(sorted(self.pins.get(c, {}).items()))
        return _Board(
            model=model,
            nodes=nodes,
            near={n: {m for m in graph[n] if m in inside} for n in nodes},
            points={n: int(prices.get(n, {}).get("points", 0)) for n in nodes},
            green={n: 0 if n in paid else int(prices.get(n, {}).get(GREEN, 0)) for n in nodes},
            held=held - {ROOT},
            owned=have - {ROOT},
            effects=node_effects(leaf, c),
            budget=int(plan.points.get(c, 0)),
            place=place,
            at={xy: n for n, xy in place.items()},
            asks=(len(nodes), tuple(sorted(held)), tuple(sorted(banned)), tuple(sorted(paid)), pins),
        )

    def cooldown_step(self) -> float:
        """What one cooldown node takes off an ACTIVE's interval (`interval / (1 + it)`)."""
        found = {
            e.value
            for b in self.boards.values()
            for n in b.nodes
            for e in b.effects.get(n, ())
            if e.kind == "cooldown_shorten"
        }
        if len(found) > 1:
            raise Unreadable(f"cooldown nodes of several sizes: {sorted(found)}")
        return found.pop() if found else 0.0

    def reach(self, c: str, socket: str, shape: str) -> list[str]:
        """The nodes a Connect card of that shape covers from that socket."""
        b = self.boards[c]
        x, y = b.place[socket]
        return [b.at[x + dx, y + dy] for dx, dy in self.shapes[shape] if (x + dx, y + dy) in b.at]

    def _worths(
        self,
        c: str,
        role: str,
        sings: bool,
        scope: str,
        rates: tuple[Sequence[float], Sequence[float]],
        count: float,
        skill_worth: float,
    ) -> tuple[dict[str, float], dict[str, dict]]:
        """`({node: its worth in power}, {node: {what: amount}})` of the board in that role."""
        value: dict[str, float] = {}
        gives: dict[str, dict] = {}
        lead, mine = role in ("lead", "both"), role in ("member", "both")
        for n, effects in self.boards[c].effects.items():
            v = 0.0
            g: dict[Any, float] = defaultdict(float)
            for e in effects:
                if e.conditional and not sings:
                    continue
                which = range(3) if e.stat == "all" else [STATS.index(e.stat)] if e.stat else []
                if e.kind == "song_score_bonus":
                    if scope and (sings or scope == "all") and (e.song_scope or "all") == scope:
                        g["bonus"] += e.value
                elif e.kind == "cooldown_shorten":
                    if mine and e.scope == "member":
                        g["cooldown"] += 1
                elif e.kind == "skill_effect_up":
                    if lead and e.scope == "leader":
                        g["skill"] += e.value
                        v += e.value * skill_worth
                elif e.kind == "stat":
                    if e.scope == "grouping":
                        g["group"] += e.value * len(which) / 3
                        v += e.value * len(which) * count
                    elif e.scope == "account" or (lead and e.scope == "leader"):
                        g["team"] += e.value * len(which) * 5
                        v += e.value * len(which) * 5
                    elif mine and e.scope == "member":
                        g["own"] += e.value * len(which)
                        v += e.value * len(which)
                elif e.kind == "rate":
                    if lead and e.scope == "leader":
                        for s in which:
                            g["team rate", s] += e.value
                            v += e.value * rates[1][s]
                    elif mine and e.scope == "member":
                        for s in which:
                            g["own rate", s] += e.value
                            v += e.value * rates[0][s]
            if g:
                value[n], gives[n] = v, dict(g)
        return value, gives

    def buy(
        self,
        c: str,
        role: str,
        *,
        sings: bool,
        scope: str,
        price: float,
        bonus_worth: float,
        classes: Sequence[Socketed],
        rates: tuple[Sequence[float], Sequence[float]] = (NOTHING, NOTHING),
        count: float = 1.0,
        level: int | None = None,
        skill_worth: float = 0.0,
        room: float = 0.1,
    ) -> Purchase | None:
        """The best board of holomem `c` in that role (`bench`, `member`, `lead`, or `both`: the
        leader with her own card in the team); None when no purchase holds what is asked.

        `scope`: the song bonus that counts on this chart ("": none). `price`: of a unit of the
        green material. `rates`: the stats her own rate nodes raise, and the team's sums the
        leader's raise. `count`: how many members her board's generation pays. `level`: the
        cooldown nodes held (None: any). `skill_worth`, `bonus_worth`: the power a unit of skill
        effect and of song bonus is worth; `room`: the song bonus still under its cap. `classes`:
        the Connect cards a socket may take."""
        b = self.boards[c]
        value, gives = self._worths(c, role, sings, scope, rates, count, skill_worth)
        key = (
            b.model,
            b.asks,
            role,
            price,
            tuple(sorted((n, round(v, 3), gives[n].get("bonus", 0.0)) for n, v in value.items())),
            round(room, 6),
            bonus_worth,
            tuple(sorted(classes)),
            self.reset_price,
            tuple(sorted(b.owned)) if self.reset_price else (),
        )
        worth = _Worths(role, bool(scope), value, gives, price, bonus_worth, classes, room)
        got = None
        for must in (b.held, set()) if b.held else (b.held,):
            # a request the points cannot meet is the planner's to weigh: here it asks for nothing
            curve = self._curves.get((key, bool(must)))
            if curve is None:
                curve = self._curves[key, bool(must)] = self._curve(c, worth, must)
            got = curve.read(level, b.budget)
            if got is not None or curve.read(None, b.budget) is not None:
                break
        if got is None:
            return None
        nodes, cards = got
        lifts: dict[str, float] = {}
        for s, (shape, permil) in cards.items():
            for n in self.reach(c, s, shape):
                lifts[n] = lifts.get(n, 1.0) + permil / 1000
        total: dict[Any, float] = defaultdict(float)
        for n in nodes:
            for k, amount in gives.get(n, {}).items():
                total[k] += amount * (1.0 if k == "cooldown" else lifts.get(n, 1.0))
        return Purchase(
            nodes, cards, lifts, sum(b.green[n] for n in nodes), len(b.owned - nodes), dict(total)
        )

    def _curve(self, c: str, w: _Worths, must: set[str]) -> _Curve:
        """The board's best purchase for every cooldown count and number of points: the arms that
        hang from the root socket bought apart, for each class of the root's card."""
        b, top = self.boards[c], self.most
        branches = {"G", "S"} | ({"Y"} if w.scoped else set())
        branches |= {"R"} if w.role in ("lead", "both") else set()
        branches |= {"B"} if w.role in ("member", "both") else set()
        branches |= {n[0] for n in must}  # the way to a node asked for runs through its branch
        nodes = {n for n in b.nodes if n[0] in branches} | {ROOT} | must
        if self.reset_price or must:  # dropping a node has a price whatever its branch
            nodes |= b.owned
        song = {n: g["bonus"] for n, g in w.gives.items() if g.get("bonus") and n in nodes}
        worth = {n: w.value.get(n, 0.0) + song.get(n, 0.0) * w.bonus_worth for n in nodes}
        sockets = _Sockets(self, c, worth, w.classes, must)
        arms = [self._sweep(b, part) for part in _parts(b, nodes)]
        whole: list[_Joined] = []
        firsts: Sequence[Socketed | None] = sockets.tried(ROOT, nodes) or [None]
        for first in firsts:
            rows: list[_Row] = [_Row(np.zeros(top + 1), [])] + [_Row.empty(top) for _ in range(LEVELS - 1)]
            for i, arm in enumerate(arms):
                bought = self._arm(b, w, arm, sockets, song, sockets.lifted(ROOT, first))
                rows = [_Row(r.best, [(r, None)]) for r in bought] if i == 0 else self._join(rows, bought)
            whole.append(_Joined(first, rows))
        return _Curve(whole)

    def _sweep(self, b: _Board, part: list[str]) -> Sweep:
        key = b.model, tuple(part)
        if key not in self._sweeps:
            self._sweeps[key] = Sweep(b.near, part)
        return self._sweeps[key]

    def _arm(
        self,
        b: _Board,
        w: _Worths,
        arm: Sweep,
        sockets: _Sockets,
        song: dict[str, float],
        from_root: dict[str, float],
    ) -> list[_Bought]:
        """One arm's best purchases: every way to fill its sockets, each a sweep of the kernel."""
        order, top = arm.order, self.most
        ways: list[tuple] = [()]
        for s in (n for n in order[1:] if n[0] == "S"):
            some = [*sockets.empty(s), *sockets.tried(s, order)]
            ways = [(*way, (s, card)) for way in ways for card in some]
        asked = sockets.must.intersection(order)
        # an arm of nothing but song bonus is worth at most the room under the cap
        capped = (
            not asked
            and not self.reset_price
            and any(n in song for n in order)
            and all(not w.value.get(n) for n in order)
        )
        points = np.array([b.points[n] for n in order], np.int32)
        points[0] = 0
        cooldown = np.array(["cooldown" in w.gives.get(n, ()) for n in order], np.int32)
        base = np.array([-w.price * b.green[n] - _TIE for n in order])
        if self.reset_price:
            base += [self.reset_price * (n in b.owned) for n in order]
        for n in asked:
            base[order.index(n)] += _PRIZE
        plain = np.array([sockets.worth[n] for n in order])
        lifted = np.array([1.0 + from_root.get(n, 0.0) for n in order])
        limit = w.room * w.bonus_worth if capped else None
        # all a sweep reads: the order of the arm's nodes fixes who hangs from whom on a model. `top` too: an
        # arm has a place per number of points, and one bought up to fewer has none for the others
        numbers = tuple(x.tobytes() for x in (points, cooldown, base, plain, lifted))
        key = b.model, top, tuple(order), numbers, tuple(ways), len(asked), limit
        if key in self._arms:
            return self._arms[key]
        out = [_Bought.empty(top, order) for _ in range(LEVELS)]
        best = np.empty((LEVELS, top + 1))
        low, high = np.zeros((LEVELS, top + 1), np.uint64), np.zeros((LEVELS, top + 1), np.uint64)
        for way in ways:
            lift = lifted.copy()
            for s, card in way:
                here = sockets.lifted(s, card)
                lift += [here.get(n, 0.0) for n in order]
            vals = plain * lift + base
            vals[0] = 0.0
            prizes = len(asked)
            for s, card in way:  # a card asks for its socket
                if card is not None:
                    vals[order.index(s)] += _PRIZE
                    prizes += 1
            failed = self.lib.hd_board_arm(
                len(order),
                points.ctypes.data,
                vals.ctypes.data,
                cooldown.ctypes.data,
                arm.start.ctypes.data,
                arm.prev.ctypes.data,
                arm.last.ctypes.data,
                top,
                best.ctypes.data,
                low.ctypes.data,
                high.ctypes.data,
            )
            if failed:
                raise Unreadable(f"board {b.model}: an arm too wide to sweep")
            got = np.where(best > (prizes - 0.5) * _PRIZE, best - prizes * _PRIZE, _NO)
            if limit is not None:
                got = np.where(got > _REACHED, np.minimum(got, limit), got)
            for k, r in enumerate(out):
                r.take(got[k], low[k], high[k], way)
        self._arms[key] = out
        return out

    def _join(self, rows: list[_Row], bought: list[_Bought]) -> list[_Row]:
        """The arms so far and one more on one budget. The cooldown nodes are all in one arm."""
        top = self.most
        out = []
        for k in range(LEVELS):
            pick = None
            for before in (0, k) if k else (0,):
                a, b = rows[before], bought[k - before]
                if a.best.max() < _REACHED or b.best.max() < _REACHED:
                    continue
                best, cut = np.empty(top + 1), np.zeros(top + 1, np.int32)
                self.lib.hd_board_join(
                    top, a.best.ctypes.data, b.best.ctypes.data, best.ctypes.data, cut.ctypes.data
                )
                if pick is None or best.max() > pick.best.max():
                    pick = _Row(best, [*a.trail, (b, cut)])
            out.append(pick or _Row.empty(top))
        return out


@dataclass(frozen=True)
class _Worths:
    """What one curve is bought for."""

    role: str
    scoped: bool
    value: dict[str, float]
    gives: dict[str, dict]
    price: float
    bonus_worth: float
    classes: Sequence[Socketed]
    room: float


@dataclass(frozen=True)
class _Sockets:
    """What the sockets of one board may take, by what its nodes are worth. `must`: the nodes the
    purchase has to hold."""

    curves: BoardCurves
    chr: str
    worth: dict[str, float]
    classes: Sequence[Socketed]
    must: set[str]

    def tried(self, socket: str, inside: Iterable[str]) -> list[Socketed]:
        """The few classes worth most there, over the nodes `inside`; a pinned socket's own card."""
        pinned = self.curves.pins.get(self.chr, {}).get(socket)
        if pinned:
            return [pinned]
        some = set(inside)
        got = sorted(
            (sum(self.worth[n] for n in self._reach(socket, shape) if n in some) * permil, shape, permil)
            for shape, permil in self.classes
        )
        return [(shape, permil) for gain, shape, permil in got[-4:] if gain > 0]

    def empty(self, socket: str) -> list[None]:
        """`[None]` when the socket may stay without a card."""
        held = socket in self.must and socket in self.curves.pins.get(self.chr, {})
        return [] if held else [None]

    def lifted(self, socket: str, card: Socketed | None) -> dict[str, float]:
        return {n: card[1] / 1000 for n in self._reach(socket, card[0])} if card else {}

    def _reach(self, socket: str, shape: str) -> list[str]:
        return self.curves.reach(self.chr, socket, shape)


@dataclass
class _Bought:
    """One arm at one cooldown count: per number of points the best value, the nodes (two words of
    bits in sweep order) and which way of filling the sockets it is."""

    best: np.ndarray
    low: np.ndarray
    high: np.ndarray
    way: np.ndarray
    ways: list[tuple]
    order: list[str]

    @classmethod
    def empty(cls, top: int, order: list[str]) -> _Bought:
        n = top + 1
        words = np.zeros(n, np.uint64), np.zeros(n, np.uint64)
        return cls(np.full(n, _NO), *words, np.zeros(n, np.int32), [], order)

    def take(self, best: np.ndarray, low: np.ndarray, high: np.ndarray, way: tuple) -> None:
        better = best > self.best
        if better.any():
            self.best[better], self.low[better], self.high[better] = best[better], low[better], high[better]
            self.way[better] = len(self.ways)
            self.ways.append(way)


@dataclass
class _Row:
    """Several arms at one cooldown count: the best value per number of points, and the arms with
    the points each takes of them (None: the first arm, which takes what is left)."""

    best: np.ndarray
    trail: list[tuple[_Bought, np.ndarray | None]]

    @classmethod
    def empty(cls, top: int) -> _Row:
        return cls(np.full(top + 1, _NO), [])


@dataclass
class _Joined:
    """The whole board under one class of the root's card, per cooldown count."""

    first: Socketed | None
    rows: list[_Row]


class _Curve:
    """The purchases of a board, read per cooldown count and budget."""

    def __init__(self, whole: list[_Joined]) -> None:
        self.whole = whole
        self._read: dict[tuple, tuple[frozenset[str], dict[str, Socketed]] | None] = {}

    def read(self, level: int | None, budget: int) -> tuple[frozenset[str], dict[str, Socketed]] | None:
        key = (level, budget)
        if key not in self._read:
            self._read[key] = self._best(level, budget)
        return self._read[key]

    def _best(self, level: int | None, budget: int) -> tuple[frozenset[str], dict[str, Socketed]] | None:
        top, at = _REACHED, None
        for k in range(LEVELS) if level is None else [level]:
            for joined in self.whole:
                best = joined.rows[k].best
                p = int(np.argmax(best[: budget + 1]))
                if best[p] > top:
                    top, at = best[p], (joined.first, joined.rows[k].trail, p)
        if at is None:
            return None
        first, trail, left = at
        nodes = {ROOT}
        cards = {ROOT: first} if first else {}
        for arm, cut in reversed(trail):
            p = left if cut is None else left - int(cut[left])
            if arm.ways:
                bits = int(arm.low[p]) | int(arm.high[p]) << 64
                nodes |= {n for i, n in enumerate(arm.order) if bits >> i & 1}
                cards.update({s: card for s, card in arm.ways[arm.way[p]] if card and s in nodes})
            left -= p
        return frozenset(nodes), cards


def _parts(b: _Board, nodes: set[str]) -> list[list[str]]:
    """The arms: the nodes that hang together once the root is taken away."""
    out = []
    seen = {ROOT}
    for n in sorted(nodes & b.near.get(ROOT, set())):
        if n in seen:
            continue
        part, todo = [], [n]
        seen.add(n)
        while todo:
            at = todo.pop()
            part.append(at)
            more = sorted(m for m in b.near[at] if m in nodes and m not in seen)
            seen.update(more)
            todo += more
        out.append(part)
    return out


class Sweep:
    """An arm's nodes in an order that keeps few of them open, the root first, with each one's
    earlier neighbours and the position of its last one, as the kernel reads them."""

    def __init__(self, beside: Mapping[str, Iterable[str]], part: Iterable[str]) -> None:
        inside = {ROOT, *part}
        near = {n: {m for m in beside.get(n, ()) if m in inside} for n in inside}
        order, done, front = [ROOT], {ROOT}, {ROOT}

        def opened(n: str) -> set[str]:
            return {x for x in front | {n} if any(m not in done and m != n for m in near[x])}

        while len(order) < len(inside):
            n = min((m for x in front for m in near[x] if m not in done), key=lambda m: (len(opened(m)), m))
            front = opened(n)
            done.add(n)
            order.append(n)
        at = {n: i for i, n in enumerate(order)}
        joined = [sorted(at[m] for m in near[n]) for n in order]
        prev = [[j for j in js if j < i] for i, js in enumerate(joined)]
        self.order = order
        self.start = np.cumsum([0] + [len(p) for p in prev]).astype(np.int32)
        self.prev = np.array([j for p in prev for j in p] or [0], np.int32)
        self.last = np.array([max(js, default=i) for i, js in enumerate(joined)], np.int32)
