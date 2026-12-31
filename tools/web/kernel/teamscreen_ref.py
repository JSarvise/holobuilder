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


def cues(w: World, m: Sequence[int], row: Sequence[int], live: np.ndarray) -> list[list[float]]:
    """What each SPECIAL adds at each cue."""
    gain = [[0.0] * 5 for _ in range(5)]
    for s in range(5):
        total, done = 0.0, w.cue_from[s]
        for a in sorted(range(5), key=lambda a: w.cue_to[m[a] * 5 + s]):
            end = w.cue_to[m[a] * 5 + s]
            if end > done:
                total += _float_sum(live[done:end])
                done = end
            gain[s][a] = total * w.cue[row[a] * 5 + s]
    return gain


def placed(gain: list[list[float]]) -> tuple[float, list[int]]:
    """The most the SPECIALs add, one at each cue, and that order."""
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
    t, p = _by_eights(value * weight), _by_eights(live)
    added, order = placed(cues(w, m, special, live))
    return w.weight_sum + t + added, p, order


def _by_eights(values: np.ndarray) -> float:
    """The sum in single precision, eight side by side."""
    total = 0.0
    for x in np.cumsum(values.reshape(-1, 8), axis=0, dtype=np.float32)[-1]:
        total += float(x)
    return total


def chance(base: float, up: float) -> np.float32:
    x = (np.float32(1000) + np.float32(up * 1000)) * np.float32(base * 1000)
    permil = int(np.float32(x) / np.float32(1000))
    return np.float32(1) if permil >= 1000 else np.float32(permil / 1000)


def walk_by_chance(
    w: World,
    m: Sequence[int],
    row: Sequence[int],
    special: Sequence[int],
    level: Sequence[int],
    boost: Sequence[float],
    lift: Sequence[float],
    up: Sequence[float],
    team: _Counts,
) -> tuple[float, float, list[int]]:
    """`walk` for the expected score."""
    n, at = w.lanes, np.arange(w.lanes)
    weight = np.ctypeslib.as_array(w.weight, (n,))
    zero, one = np.float32(0), np.float32(1)
    rows = [
        np.array(
            [w.active[(row[a] * LEVELS + level[a]) * n + i] if boost[a] > 0 else 0.0 for i in range(n)],
            np.float32,
        )
        for a in range(5)
    ]
    x = [q * np.float32(b) for q, b in zip(rows, boost)]

    def notes(p: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
        share: list[Any] = list(p)
        for a, z in itertools.combinations(range(5), 2):
            over = x[a] >= x[z]
            share[z] = share[z] * (one - np.where(over, p[a], zero))
            share[a] = share[a] * (one - np.where(over, zero, p[z]))
        own, value = share[0] * rows[0], share[0] * x[0]
        for a in range(1, 5):
            own, value = own + share[a] * rows[a], value + share[a] * x[a]
        if any(v > 0 for v in lift):
            more: Any = np.zeros(n, np.float32)
            for q, chances, amount in zip(rows, p, lift):
                more = np.maximum(more, np.where(q > 0, chances * np.float32(amount), zero))
            value = value + own * more
        return own * weight, value * weight

    base = [chance(w.chance[i].base, u) for i, u in zip(m, up)]
    live, worth = notes([np.full(n, p) for p in base])
    gain, tail = cues(w, m, special, live), [[0.0] * 5 for _ in range(5)]
    for a, i in enumerate(m):
        c = w.chance[i]
        if c.cue_raise <= 0 or not team.meets(c.cue_gate):
            continue
        raised = [chance(w.chance[j].base, u + c.cue_raise) for j, u in zip(m, up)]
        for s in range(5):
            spans = [[w.checks[((c.cue_row * w.cards + j) * 5 + s) * 2 + k] for k in (0, 1)] for j in m]
            some = [span for span in spans if span[0] < span[1]]
            if not some:
                continue
            first = min(lo for lo, _hi in some) // 8 * 8
            last = (max(hi for _lo, hi in some) + 7) // 8 * 8
            then, worth_then = notes(
                [np.where((at >= lo) & (at < hi), r, p) for (lo, hi), r, p in zip(spans, raised, base)]
            )
            then = np.where((at >= first) & (at < last), then, live)
            part = _float_sum(then[w.cue_from[s] : max(w.cue_from[s], w.cue_to[i * 5 + s])])
            added = _by_eights(worth_then[first:last] - worth[first:last])
            gain[s][a] = part * w.cue[special[a] * 5 + s] + added
            if s < 4:
                tail[s][a] = _float_sum((then - live)[w.cue_from[s + 1] : last])
    more, order = placed(gain)
    for s in range(4):
        more += tail[s][order[s]] * w.cue[special[order[s + 1]] * 5 + s + 1]
    return w.weight_sum + _by_eights(worth) + more, _by_eights(live), order


def raises(w: World, team: _Counts, leader: int, m: Sequence[int], rank: Sequence[float]) -> list[float]:
    """What raises each member's chance the whole song."""
    up = [w.chance[i].own + w.chance[leader].led for i in m]
    for i in m:
        c = w.chance[i]
        if c.raise_ <= 0 or not team.meets(c.raise_gate):
            continue
        some = [
            b for b, j in enumerate(m) if not c.raise_kind or _belongs(w.card[j], c.raise_kind, c.raise_value)
        ]
        for b in sorted(some, key=lambda b: -rank[b])[: c.raise_count]:
            up[b] += c.raise_
    return up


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
            how = (w, m, row, special, level, boost, lift)
            found = walk_by_chance(*how, raises(w, team, leader, m, rank), team) if w.chance else walk(*how)
            walked = (*found, board.skill)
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


def worth(w: World, leader: int, m: Sequence[int], level: Sequence[int]) -> float:
    """The team's value on every chart the world has, and as the points of a Live when it says so."""
    values, x = [], w
    while True:
        values.append(evaluate(x, leader, m, level)[0])
        if not x.next:
            break
        x = x.next.contents
    if NONE in values or (len(values) == 1 and not w.live):
        return min(values)
    total, x = values[0] * w.share, w
    for v in values[1:]:
        x = x.next.contents
        total += v * x.share
    bonus = 1.0
    for i in m if w.live else ():
        bonus += w.live[i]
    return (total + w.plus) * bonus if w.live else total


def settled(w: World, leader: int, members: Sequence[int]) -> float:
    """The team's value at the best of all its cooldown nodes."""
    return max(
        evaluate(w, leader, members, level)[0] for level in itertools.product(range(w.levels), repeat=5)
    )
