"""An independent Python reference for the purchase from tables (`teambuy.c`).

Written from the description of what each piece computes, not from the kernel, so that the two can be compared.
It is slow and meant for tests only. An arm is given as the kernel's `Sweep` takes it: its nodes in order, the
root first, and per node its earlier neighbours.

Table values are single precision, added one at a time in the arm's order: `numpy.sum` adds in pairs and rounds
otherwise. The root of an arm is always bought; its points, amounts and worth are given as 0.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

import numpy as np

F = np.float32
NO = F(-1e30)
UNIT = 1_000_000.0
FREE, MUST, NEVER = 0, 1, 2
Prev = Sequence[Sequence[int]]


def last_of(prev: Prev) -> list[int]:
    """The position of each node's last neighbour (its own when none comes later)."""
    last = list(range(len(prev)))
    for i, before in enumerate(prev):
        for j in before:
            last[j] = max(last[j], i)
    return last


def connected_sets(prev: Prev) -> Iterator[tuple[int, ...]]:
    """Every set of nodes that holds the root and whose nodes all reach it through nodes of the set, grown from
    the root one neighbour at a time."""
    near: list[set[int]] = [set(p) for p in prev]
    for i, before in enumerate(prev):
        for j in before:
            near[j].add(i)
    seen = {frozenset([0])}
    grown = [frozenset([0])]
    while grown:
        now = grown.pop()
        yield tuple(sorted(now))
        for n in {m for x in now for m in near[x]} - now:
            more = now | {n}
            if more not in seen:
                seen.add(more)
                grown.append(more)


def added(values: Iterable[float]) -> np.float32:
    """The sum in single precision, one addition at a time."""
    total = F(0)
    for v in values:
        total = F(total + F(v))
    return total


def node_worth(base, root_row, own_row) -> np.ndarray:
    """What each node gives under a card in the root and one in the arm's own socket."""
    first = np.asarray(base, F) + np.asarray(root_row, F)
    return (first + np.asarray(own_row, F)).astype(F)


def must_with_socket(must: Sequence[int], socket: int, own_row) -> list[int]:
    """`must`, with the arm's own socket bought too when its card gives something."""
    out = [int(m) for m in must]
    if socket >= 0 and np.any(np.asarray(own_row, F) != 0):
        out[socket] = NEVER if out[socket] == NEVER else MUST
        if must[socket] == NEVER:
            return [NEVER] * len(out)
    return out


# ---- an arm's table, by every legal purchase -------------------------------------------------------------------


def arm_table_by_sets(prev: Prev, top: int, points, counts, worth, must) -> np.ndarray:
    """`[count][points]`: the most a legal purchase with exactly that count and at most those points is worth."""
    table = np.full((int(np.sum(counts)) + 1, top + 1), NO, F)
    needed = {i for i, m in enumerate(must) if m == MUST}
    barred = {i for i, m in enumerate(must) if m == NEVER}
    for held in connected_sets(prev):
        if not needed <= set(held) or barred & set(held):
            continue
        p = sum(int(points[i]) for i in held)
        if p > top:
            continue
        u = sum(int(counts[i]) for i in held)
        table[u, p] = max(table[u, p], added(worth[i] for i in held))
    return at_most(table)


def at_most(exact: np.ndarray) -> np.ndarray:
    """From the best at exactly each number of points, the best at no more than it."""
    return np.maximum.accumulate(exact, axis=-1)


# ---- the same table by a sweep: for arms too large to list their purchases ---------------------------------------


Groups = tuple[tuple[int, ...], ...]


def _joined(groups: Groups, new: int, beside: set[int]) -> Groups:
    """The groups of bought open nodes once `new` is bought: it joins the groups of its neighbours."""
    one = {new}
    rest = []
    for g in groups:
        if beside & set(g):
            one |= set(g)
        else:
            rest.append(g)
    return tuple(sorted([*rest, tuple(sorted(one))]))


def _closed(groups: Groups, gone: int) -> Groups | None:
    """The groups once node `gone` has no neighbour left to decide. None when that cuts a group from the root:
    the root stays open to the end, so a group without open nodes can no longer reach it."""
    out = []
    for g in groups:
        kept = tuple(n for n in g if n != gone)
        if not kept:
            return None
        out.append(kept)
    return tuple(sorted(out))


def sweep_states(prev: Prev, must, empty: np.ndarray, buy) -> np.ndarray | None:
    """The best over every legal purchase of a table of amounts: `buy(table, node)` is a table after buying the
    node, `empty` the one before anything is bought. Two part purchases that leave the same open nodes bought
    and joined alike go on alike, so only the best of each amount is kept. None when nothing is legal."""
    last = last_of(prev)
    last[0] = len(prev)  # the root is kept open so that every purchase ends in its one group
    if must[0] == NEVER:
        return None
    states: dict[Groups, np.ndarray] = {((0,),): buy(empty, 0)}
    if len(prev) == 1:
        return next(iter(states.values()))
    for i in range(1, len(prev)):
        after: dict[Groups, np.ndarray] = {}
        for groups, table in states.items():
            options = []
            if must[i] != MUST:
                options.append((groups, table))
            if must[i] != NEVER:
                options.append((_joined(groups, i, set(prev[i])), buy(table, i)))
            for now, amounts in options:
                shut: Groups | None = now
                for n in [n for g in now for n in g]:
                    if last[n] <= i and shut is not None:
                        shut = _closed(shut, n)
                if shut is None:
                    continue
                old = after.get(shut)
                after[shut] = amounts.copy() if old is None else np.maximum(old, amounts)
        states = after
    whole = [t for groups, t in states.items() if len(groups) == 1]
    if not whole:
        return None
    return np.maximum.reduce(whole)


def _moved(table: np.ndarray, steps: Sequence[int], worth: np.float32) -> np.ndarray:
    """The table after buying a node of `steps` in each amount: shifted that far and worth more."""
    out = np.full_like(table, NO)
    if any(s >= n for s, n in zip(steps, table.shape, strict=True)):
        return out
    to = tuple(slice(s, None) for s in steps)
    of = tuple(slice(None, n - s) for s, n in zip(steps, table.shape, strict=True))
    held = table[of]
    out[to] = np.where(held > NO / 2, (held + F(worth)).astype(F), NO)
    return out


def arm_table(prev: Prev, top: int, points, counts, worth, must) -> np.ndarray:
    """`arm_table_by_sets` by a sweep of the arm."""
    empty = np.full((int(np.sum(counts)) + 1, top + 1), NO, F)
    nothing = empty.copy()
    empty[0, 0] = F(0)
    got = sweep_states(
        prev, must, empty, lambda t, i: _moved(t, (int(counts[i]), int(points[i])), F(worth[i]))
    )
    return at_most(nothing if got is None else got)


# ---- the green arm's list ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GreenBuy:
    """A purchase of a green arm: the set of its generation nodes, its points, its units and what it is worth."""

    mark: int
    points: int
    units: int
    value: float


def green_best_by_sets(prev: Prev, top: int, points, units, worth, mark, must) -> np.ndarray:
    """`[mark][points][units]`: the most a legal purchase of exactly those amounts is worth."""
    best = np.full((8, top + 1, int(np.sum(units)) + 1), NO, F)
    needed = {i for i, m in enumerate(must) if m == MUST}
    barred = {i for i, m in enumerate(must) if m == NEVER}
    for held in connected_sets(prev):
        if not needed <= set(held) or barred & set(held):
            continue
        p = sum(int(points[i]) for i in held)
        if p > top:
            continue
        at = (sum(int(mark[i]) for i in held), p, sum(int(units[i]) for i in held))
        best[at] = max(best[at], added(worth[i] for i in held))
    return best


def green_best(prev: Prev, top: int, points, units, worth, mark, must) -> np.ndarray:
    """`green_best_by_sets` by a sweep of the arm."""
    shape = (8, top + 1, int(np.sum(units)) + 1)
    empty = np.full(shape, NO, F)
    nothing = empty.copy()
    empty[0, 0, 0] = F(0)
    got = sweep_states(
        prev,
        must,
        empty,
        lambda t, i: _moved(t, (int(mark[i]), int(points[i]), int(units[i])), F(worth[i])),
    )
    return nothing if got is None else got


def green_list(best: np.ndarray, over: float = 1e-4) -> list[GreenBuy]:
    """The purchases no other of the same generation nodes matches with as few points and units: each is worth
    more than `over` above the best one kept before it that asks no more of either."""
    out: list[GreenBuy] = []
    for mark in range(best.shape[0]):
        # the most a kept purchase of at most these units is worth, as points grow
        under = np.full(best.shape[2], NO, F)
        for p in range(best.shape[1]):
            for u in np.flatnonzero(best[mark, p] > NO / 2):
                v = best[mark, p, u]
                if under[u] < NO / 2 or v > F(under[u] + F(over)):
                    out.append(GreenBuy(mark, p, int(u), float(v)))
                    under[u:] = np.maximum(under[u:], v)
    return out


# ---- the deal of the cards ---------------------------------------------------------------------------------------


def best_deal(worth: np.ndarray, stock: Sequence[int]) -> tuple[float, list[int]]:
    """A class for every socket that is worth the most in all, no class given more times than its stock; class 0
    never ends. Sockets come in one at a time, each by the best chain of changes (successive longest paths by
    Bellman-Ford, whose every step keeps the deal of the sockets so far the best one)."""
    slots, classes = worth.shape
    room = [slots if c == 0 else int(stock[c]) for c in range(classes)]
    given = [-1] * slots
    for new in range(slots):
        gain = [float(worth[new, c]) for c in range(classes)]
        came: list[int] = [new] * classes
        changed = True
        while changed:
            changed = False
            for s in range(new):
                a = given[s]
                for c in range(classes):
                    if c == a:
                        continue
                    through = gain[a] + float(worth[s, c]) - float(worth[s, a])
                    if through > gain[c] + 1e-9 * max(1.0, abs(gain[c])):
                        gain[c], came[c], changed = through, s, True
        ends = [c for c in range(classes) if given.count(c) < room[c]]
        c = max(ends, key=lambda x: gain[x])
        for _ in range(slots + 1):
            s = came[c]
            before = given[s]
            given[s] = c
            if s == new:
                break
            c = before
        else:
            raise AssertionError("a chain of changes that does not end")
    return math.fsum(float(worth[s, given[s]]) for s in range(slots)), given


def best_deal_of_all(worth: np.ndarray, stock: Sequence[int]) -> float:
    """`best_deal`'s total by every deal there is."""
    slots, classes = worth.shape
    best = -math.inf
    for deal in itertools.product(range(classes), repeat=slots):
        if all(deal.count(c) <= stock[c] for c in range(1, classes)):
            best = max(best, math.fsum(float(worth[s, c]) for s, c in enumerate(deal)))
    return best


# ---- a whole team of small boards, by every legal purchase ---------------------------------------------------------


@dataclass
class ToyArm:
    """An arm of a small board: `letter` G, B, Y or R, what a node gives alone and what each class of card adds in
    the root and in the arm's own socket. `amounts`: the units of a green node, the count of a blue one. `mark`:
    the bit of a generation node. `skill` and its two rows: a red node's second amount, the skill effect up."""

    letter: str
    prev: Prev
    socket: int
    points: list[int]
    amounts: list[int]
    base: np.ndarray
    root: np.ndarray
    own: np.ndarray
    must: list[int]
    mark: list[int]
    skill: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None

    def adds(self, c: int) -> bool:
        """Whether the class gives something in the arm's own socket: one that does not is read as no card."""
        return bool(np.any(self.own[c]) or (self.skill is not None and np.any(self.skill[2][c])))

    def given(self, held: Iterable[int], x: int, c: int) -> tuple[int, int, int, float, float]:
        """`(points, amounts, generation nodes, worth, skill effect up)` of a set of nodes under the classes `x` in
        the root and `c` in the arm's own socket."""
        held = list(held)
        worth = math.fsum(float(self.base[i] + self.root[x][i] + self.own[c][i]) for i in held)
        skill = 0.0
        if self.skill is not None:
            base, root, own = self.skill
            skill = math.fsum(float(base[i] + root[x][i] + own[c][i]) for i in held)
        return (
            sum(self.points[i] for i in held),
            sum(self.amounts[i] for i in held),
            sum(self.mark[i] for i in held),
            worth,
            skill,
        )


@dataclass
class ToyTeam:
    """A purchase small enough to list. `groups[board][mark][group]` is what the generation nodes of `mark` give to
    a group; the product is `power · (1 + min(bonus, cap)) · W(counts, skill)`."""

    boards: list[list[ToyArm]]
    budgets: list[int]
    digit: list[int]
    stock: list[int]
    units: int
    p0: float
    cap: float
    w: np.ndarray
    slope: np.ndarray
    s0: float = 0.0
    groups: list[list[list[float]]] | None = None
    group_cap: float = 900.0
    group_worth: tuple[float, ...] = ()

    def product(self, power: float, bonus: float, skill: float, marks: Sequence[int], counts) -> float:
        """The logarithm of the product, in millionths."""
        power += self.p0
        if self.groups is not None:
            for g, worth in enumerate(self.group_worth):
                got = math.fsum(self.groups[b][m][g] for b, m in enumerate(marks))
                power += worth * min(got, self.group_cap)
        at = 0
        for d in range(max(self.digit, default=-1) + 1):
            at = 4 * at + (counts[self.digit.index(d)] if d in self.digit else 0)
        w = float(self.w[at]) + float(self.slope[at]) * (skill - self.s0)
        return UNIT * (math.log(power) + math.log(1 + min(bonus, self.cap)) + math.log(w))


Way = tuple[int, int, tuple[int, ...], int, float, float, float]


def toy_ways(
    arms: Sequence[ToyArm],
    budget: int,
    classes: int,
    dealt: dict[str, int] | None = None,
    rate: float | None = None,
) -> list[Way]:
    """Every legal state of one board, `(units, count, cards of each class, generation nodes, power, bonus, skill)`,
    but those another of the same first four matches in the last three. `dealt`: the class in the root ("root") and
    in each arm's socket (its letter), when they are given. `rate`: the red arm is bought from its table at that
    rate (`rate_curve`), not from every legal purchase."""
    legal = {
        a.letter: [
            held
            for held in connected_sets(a.prev)
            if all((m != MUST or i in held) and (m != NEVER or i not in held) for i, m in enumerate(a.must))
        ]
        for a in arms
    }
    curves: dict[tuple[int, int], set[tuple[int, ...]]] = {}

    def curve(a: ToyArm, x: int, c: int) -> set[tuple[int, ...]]:
        if (x, c) not in curves:
            curves[x, c] = rate_curve(a, legal[a.letter], x, c, rate or 0.0)
        return curves[x, c]

    found: dict[tuple, list[tuple[float, float, float]]] = {}
    for x in range(classes) if dealt is None else (dealt["root"],):
        partial: dict[tuple, list[tuple[float, float, float]]] = {
            (0, 0, 0, 0, tuple(int(k == x and x > 0) for k in range(classes))): [(0.0, 0.0, 0.0)]
        }
        for a in arms:
            some: dict[tuple, list[tuple[float, float]]] = {}
            for held in legal[a.letter]:
                for c in range(classes) if dealt is None else (dealt.get(a.letter, 0),):
                    if c and a.socket not in held and (dealt is None or a.adds(c)):
                        continue
                    if a.letter == "R" and rate is not None and held not in curve(a, x, c):
                        continue
                    points, amount, mark, worth, skill = a.given(held, x, c)
                    if points <= budget:
                        keep(some.setdefault((points, amount, mark, c), []), (worth, skill))
            joined: dict[tuple, list[tuple[float, float, float]]] = {}
            for (p, u, k, m, cards), before in partial.items():
                for (points, amount, mark, c), more in some.items():
                    if p + points > budget:
                        continue
                    now = tuple(n + int(j == c and c > 0) for j, n in enumerate(cards))
                    green = a.letter == "G"
                    key = (p + points, u + amount * green, k + amount * (not green), m | mark, now)
                    kept = joined.setdefault(key, [])
                    for power, bonus, had in before:
                        for worth, skill in more:
                            yellow = a.letter == "Y"
                            keep(kept, (power + worth * (not yellow), bonus + worth * yellow, had + skill))
            partial = joined
        for (_p, u, k, m, cards), some_ways in partial.items():
            for way in some_ways:
                keep(found.setdefault((u, k, cards, m), []), way)
    return [(u, k, cards, m, *way) for (u, k, cards, m), ways in found.items() for way in ways]


def rate_curve(
    a: ToyArm, legal: Iterable[tuple[int, ...]], x: int, c: int, rate: float
) -> set[tuple[int, ...]]:
    """The purchases a table made at `rate` holds: at no more than each number of points, the one worth the most
    with the second amount at that rate, and of those the first in points."""
    some = []
    for held in legal:
        if c and a.adds(c) and a.socket not in held:
            continue
        points, _amount, _mark, worth, skill = a.given(held, x, c)
        some.append((points, -(worth + rate * skill), held))
    out, best = set(), math.inf
    for _points, worth, held in sorted(some):
        if worth < best:
            best = worth
            out.add(held)
    return out


def keep(kept: list, new: tuple[float, ...]) -> None:
    """Add `new` unless one already there matches it in everything, and drop those it matches."""
    if any(all(a >= b for a, b in zip(old, new, strict=True)) for old in kept):
        return
    kept[:] = [old for old in kept if not all(b >= a for a, b in zip(old, new, strict=True))]
    kept.append(new)


def toy_best(
    team: ToyTeam, dealt: Sequence[dict[str, int]] | None = None, counts: Sequence[int] | None = None
) -> float | None:
    """The logarithm of the highest product any legal purchase of the team reaches; None when none is legal. `dealt` and `counts`:
    the cards of every board (`toy_ways`) and its cooldown nodes, when they are given."""
    classes = len(team.stock)
    states: dict[tuple, list[tuple[float, float, float]]] = {(0, (0,) * classes, (), ()): [(0.0, 0.0, 0.0)]}
    for b, (arms, budget) in enumerate(zip(team.boards, team.budgets, strict=True)):
        ways = toy_ways(arms, budget, classes, None if dealt is None else dealt[b])
        if counts is not None:
            ways = [way for way in ways if way[1] == counts[b]]
        after: dict[tuple, list[tuple[float, float, float]]] = {}
        for (units, cards, ks, marks), before in states.items():
            for u, k, more, m, power, bonus, skill in ways:
                held = tuple(a + b for a, b in zip(cards, more, strict=True))
                if units + u > team.units or any(
                    h > s for h, s in zip(held[1:], team.stock[1:], strict=True)
                ):
                    continue
                kept = after.setdefault((units + u, held, (*ks, k), (*marks, m)), [])
                for p, y, s in before:
                    keep(kept, (p + power, y + bonus, s + skill))
        states = after
    best = [
        team.product(p, y, s, marks, ks)
        for (_u, _c, ks, marks), ways_of in states.items()
        for p, y, s in ways_of
    ]
    return max(best, default=None)


# ---- a board at given prices ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Prices:
    """What a green unit costs, the part of the song bonus that counts, and the power and the bonus at which
    their logarithms are taken."""

    unit: float
    part: float
    power: float
    bonus: float


def toy_board_worth(
    team: ToyTeam,
    board: int,
    dealt: dict[str, int],
    count: int,
    at: int,
    prices: Prices,
    sets: Iterable[int],
    rate: float = 0.0,
    *,
    by_w: bool = False,
) -> float | None:
    """The most a legal state of one board is worth at the prices, its generation nodes one of `sets`. `at`: the
    place of the team's cooldown counts in W. A board that sings alone has its bonus at its true logarithm. The
    red arm is bought from its table at `rate`: worth its table's value at the price of power, or `by_w`, as when
    a board's points are split, its power there and its skill effect up through W."""
    arms = team.boards[board]
    alone = sum(any(a.letter == "Y" for a in arms) for arms in team.boards) == 1
    slope = float(team.slope[at])
    w = float(team.w[at]) - slope * team.s0
    allowed, best = set(sets), None
    for units, k, _cards, mark, power, bonus, skill in toy_ways(
        arms, team.budgets[board], len(team.stock), dealt, rate
    ):
        if k != count or mark not in allowed:
            continue
        if alone:
            song = math.log(1 + min(bonus, team.cap))
        else:
            song = prices.part * bonus / (1 + prices.bonus)
        lifted = math.log(w + slope * skill) - math.log(w) if by_w else rate * skill / prices.power
        worth = UNIT * (power / prices.power + lifted + song) - prices.unit * units
        best = worth if best is None else max(best, worth)
    return best


def worth_from_tables(
    green: Iterable[GreenBuy], arms: Iterable[np.ndarray], budget: int, weight: float, unit: float
) -> float | None:
    """`toy_board_worth` of a board too large to list: the best split of its points between the green purchases
    offered and its other arms, each one's worth in millionths at no more than 0, 1, … points."""
    best = np.full(budget + 1, -math.inf)
    for buy in green:
        if buy.points <= budget:
            best[buy.points] = max(best[buy.points], buy.value * weight - unit * buy.units)
    best = np.maximum.accumulate(best)
    for arm in arms:
        joined = np.full(budget + 1, -math.inf)
        for p, v in enumerate(arm[: budget + 1]):
            if v > -math.inf:
                joined[p:] = np.maximum(joined[p:], best[: budget + 1 - p] + float(v))
        best = np.maximum.accumulate(joined)
    return None if best[-1] == -math.inf else float(best[-1])
