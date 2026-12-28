"""`teamscreen.c`'s arithmetic in Python: the reference its tests hold it to, bit for bit.

The value of a team, its SPECIALs' order and its best cooldown nodes, over the same `World` the
kernel reads. Slow, and never used to answer anything.
"""

from __future__ import annotations

import itertools
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from teamscreen import GENS, LEVELS, NONE, TYPES, Card, Gate, World  # noqa: E402

GROUP_CAP = 900.0


class _Counts:
    """A team as the gates read it."""

    def __init__(self, leader: Card, members: Sequence[Card]) -> None:
        self.types, self.gens, self.leader = [0] * TYPES, [0] * GENS, leader
        for c in members:
            self.types[c.type] += 1
            for g in c.gen:
                if g >= 0:
                    self.gens[g] += 1

    def meets(self, g: Gate) -> bool:
        if g.kind == 3:
            return g.value in list(self.leader.gen)
        return g.kind == 0 or (self.types[g.value] if g.kind == 1 else self.gens[g.value]) >= g.count


def _belongs(c: Card, kind: int, value: int) -> bool:
    return c.type == value if kind == 1 else value in list(c.gen)


def _float_sum(values: np.ndarray) -> float:
    """The sum in order in single precision (numpy's own adds in pairs)."""
    return float(np.cumsum(values, dtype=np.float32)[-1]) if len(values) else 0.0


def cues(w: World, m: Sequence[int], row: Sequence[int], live: np.ndarray) -> tuple[float, list[int]]:
    """What the SPECIALs add at their best order, and that order."""
    gain = [[0.0] * 5 for _ in range(5)]
    for s in range(5):
        total, done = 0.0, w.cue_from[s]
        for a in sorted(range(5), key=lambda a: w.cue_to[m[a] * 5 + s]):
            end = w.cue_to[m[a] * 5 + s]
            if end > done:
                total += _float_sum(live[done:end])
                done = end
            gain[s][a] = total * w.cue[row[a] * 5 + s]
    top, came = [0.0] * 32, [0] * 32
    for k in range(1, 32):
        s = bin(k).count("1") - 1
        top[k] = -1.0
        for a in range(5):
            if k >> a & 1 and top[k & ~(1 << a)] + gain[s][a] > top[k]:
                top[k], came[k] = top[k & ~(1 << a)] + gain[s][a], a
    order, k = [0] * 5, 31
    for s in range(4, -1, -1):
        order[s] = came[k]
        k &= ~(1 << came[k])
    return top[31], order


def walk(
    w: World,
    m: Sequence[int],
    row: Sequence[int],
    special: Sequence[int],
    level: Sequence[int],
    boost: Sequence[float],
    lift: Sequence[float],
) -> tuple[float, float, list[int]]:
    """The notes' weight with both skills on them, what one more unit of effect adds, and the
    SPECIALs' order."""
    n = w.lanes
    weight = np.ctypeslib.as_array(w.weight, (n,))
    rows = [
        np.array(
            [w.active[(row[a] * LEVELS + level[a]) * n + i] if boost[a] > 0 else 0.0 for i in range(n)],
            np.float32,
        )
        for a in range(5)
    ]
    more = np.zeros(n, np.float32)
    for q, amount in zip(rows, lift):
        more = np.maximum(more, np.where(q > 0, np.float32(amount), np.float32(0)))
    own, value = rows[0], rows[0] * (np.float32(boost[0]) + more)
    for q, by in zip(rows[1:], boost[1:]):
        x = q * (np.float32(by) + more)
        over = x > value
        own, value = np.where(over, q, own), np.where(over, x, value)
    live = own * weight
    t = p = 0.0
    lanes = np.cumsum((value * weight).reshape(-1, 8), axis=0, dtype=np.float32)[-1]
    plain = np.cumsum(live.reshape(-1, 8), axis=0, dtype=np.float32)[-1]
    for j in range(8):
        t += float(lanes[j])
        p += float(plain[j])
    added, order = cues(w, m, special, live)
    return w.weight_sum + t + added, p, order


def evaluate(w: World, leader: int, m: Sequence[int], level: Sequence[int]) -> tuple[float, dict[str, Any]]:
    """One team's value and what it is made of (`Detail`'s fields); `NONE` and {} without a board
    for its leader."""
    c = [w.card[i] for i in m]
    lead = w.card[leader]
    team, total = _Counts(lead, c), [0.0] * 3
    gens = team.gens
    for x in c:
        for s in range(3):
            total[s] += x.stat[s]
    power, memory = total[0] + total[1] + total[2], 0.0
    row, special, rank = [], [], []
    for a, x in enumerate(c):
        more = bool(x.active_more.kind) and team.meets(x.active_more)
        row.append(x.active_more_row if more else m[a])
        rank.append(x.more_rank if more else x.rank)
        cue = bool(x.special_more.kind) and team.meets(x.special_more)
        special.append(x.special_more_row if cue else m[a])
    support, everyone = [0.0] * 5, 0.0

    def raised(reached: list[int], count: int, what: int, amount: float) -> float:
        """An effect on the `count` members with most of what it raises: the power it gives."""

        def strength(b: int) -> float:
            if what == 4:
                return rank[b]
            return c[b].stat[0] + c[b].stat[1] + c[b].stat[2] if what == 3 else c[b].stat[what]

        gained = 0.0
        for b in sorted(reached, key=lambda b: -strength(b))[:count]:
            if what == 4:
                support[b] += amount
            else:
                gained += amount * strength(b)
        return gained

    if lead.outfit_what >= 0 and team.meets(lead.outfit_gate):
        if lead.outfit_kind:
            some = [b for b in range(5) if _belongs(c[b], lead.outfit_kind, lead.outfit_value)]
            power += raised(some, lead.outfit_count, lead.outfit_what, lead.outfit)
        elif lead.outfit_what == 4:
            everyone += lead.outfit
        else:
            what = total[0] + total[1] + total[2] if lead.outfit_what == 3 else total[lead.outfit_what]
            power += lead.outfit * what
    if lead.rider > 0 and team.meets(lead.rider_gate):
        everyone += lead.rider
    own_place, choice, bonus = -1, [], w.bonus
    for a, x in enumerate(c):
        k = level[a]
        memory += x.memory
        if x.chr == lead.chr:
            own_place = a
        else:
            power += x.power[k]
            bonus += x.bonus[k]
            if x.kept_bonus[k] > x.bonus[k] + 1e-9:
                choice.append(a)
        amount = 0.0
        for g in x.gen:
            if g >= 0:
                amount += w.group[g * 6 + gens[g]]
        power += 3 * min(amount, GROUP_CAP)
        if x.passive_what < 0 or not team.meets(x.passive_gate):
            continue
        reached = [a] if x.to_kind == 0 else [b for b in range(5) if _belongs(c[b], x.to_kind, x.to_value)]
        power += raised(reached, x.to_count if x.to_kind else 1, x.passive_what, x.passive)
    for g in range(w.gens):
        power += w.flat[g * 6 + min(gens[g], 5)]
    less, more_bonus, who = [0.0], [0.0], [0]
    for s in range(1, 1 << len(choice)):
        b = (s & -s).bit_length() - 1
        a, q = choice[b], s & (s - 1)
        k = level[a]
        less.append(less[q] + c[a].kept_power[k] - c[a].power[k])
        more_bonus.append(more_bonus[q] + c[a].kept_bonus[k] - c[a].bonus[k])
        who.append(who[q] | 1 << a)
    best, detail, walked = NONE, {}, None
    for o in range(w.lead_from[lead.chr], w.lead_from[lead.chr + 1]):
        board = w.lead[o]
        if board.with_ != (m[own_place] if own_place >= 0 else -1):
            continue
        if own_place >= 0 and board.level != level[own_place]:
            continue
        if walked is None:
            plays = [team.meets(x.active) for x in c]
            boost = [1 + everyone + board.skill + support[a] if plays[a] else 0.0 for a in range(5)]
            lift = [x.lift if plays[a] and team.meets(x.lift_gate) else 0.0 for a, x in enumerate(c)]
            walked = (*walk(w, m, row, special, level, boost, lift), board.skill)
        base, slope, order, at = walked
        red = board.rate[0] * total[0] + board.rate[1] * total[1] + board.rate[2] * total[2]
        p0 = w.up * (w.base + power + board.power + red) + memory
        notes = base + (board.skill - at) * slope
        top, chosen = NONE, (0.0, 0.0, 0)
        for s in range(1 << len(choice)):
            q = p0 + w.up * less[s]
            z = min(bonus + more_bonus[s] + board.bonus, w.cap)
            if q * (1 + z) > top:
                top, chosen = q * (1 + z), (q, z, who[s])
        p, y, keep = chosen
        v = w.unit * p * (1 + y) * notes + w.notes * 0.5
        if v > best:
            best = v
            detail = {
                "score": v,
                "power": p,
                "walk": notes,
                "skill": board.skill,
                "bonus": y,
                "option": o,
                "keep": keep,
                "order": order,
            }
    return best, detail


def settled(w: World, leader: int, members: Sequence[int]) -> float:
    """The team's value at the best of all its cooldown nodes."""
    return max(evaluate(w, leader, members, level)[0] for level in itertools.product(range(LEVELS), repeat=5))
