"""The team screen's teams in the order of a cheap expected score.

The screen (`team_screen.py`) values a team by the Max: every ACTIVE fires. Here the same tables are
walked with each ACTIVE's chance: on every note the strongest of those that fired counts. The team
keeps the power, the song bonus and the cooldown nodes the screen gives it; its boards are read with
all of their rate nodes, at no price, and its SPECIALs in the order best for the expected score. It
only orders teams: no number it computes is ever reported.
"""

from __future__ import annotations

import ctypes
import itertools
import math
from bisect import bisect_left
from collections.abc import Iterable, Sequence
from typing import Any

import numpy as np
import team_screen
import teamscreen as kernel

from hbuilder.domain import song as song_domain
from hbuilder.domain.scoring import _passive_rate_rider

RATE = "activation_rate_up"
_ORDERS = np.array(list(itertools.permutations(range(5))))  # the member on each cue
_CUES = np.arange(5)


def reads(cards: Iterable[Any]) -> bool:
    """Whether every gate on a rate has a place in the tables. The screen does not count the rates, so it
    reads (`team_screen.reads`) cards whose expected score this module cannot tell."""
    return all(_reached(g) or team_screen._asks(g) for c in cards for g in _rate_gates(c))


def _rate_gates(card: Any) -> list[Any]:
    passive, special = _passive_rate_rider(card), card.skill("SPECIAL").rider
    raising = [passive] if passive is not None else []
    if getattr(special, "family", "") == RATE:
        raising.append(special)
    return [r.condition for r in raising]


def _reached(gate: Any) -> bool:
    """No gate, or a combo or a LIFE, which are read as reached."""
    return gate is None or gate.kind == "run_state"


def chances(tables: team_screen.ChartTables, chart: Any) -> None:
    """Gives a chart's tables what makes each card's ACTIVE fire, so that the kernel values a team by its
    expected score: `ExpectedTables.value`, with the SPECIALs' order chosen on those chances too.
    For boards with no cooldown nodes to choose: the checks during a SPECIAL are those of one count."""
    account, w = tables.account, tables.world
    if account.levels > 1:
        raise team_screen.Unreadable("the checks during a SPECIAL at more than one cooldown count")
    if account.cfg.activation_rate_model.name != "multiplicative":
        raise team_screen.Unreadable("a rate that the kernel does not raise so")
    cards, times = account.cards, song_domain._chart_times(chart)
    nodes = {c: _rates(b) for c, b in account.curves.boards.items()}
    out = tables._held((kernel.Chance * len(cards))())
    lasting: dict[float, int] = {}  # how long a SPECIAL that raises the chances plays: its row of `checks`
    for r, c, holomem in zip(out, cards, account.holomem):
        r.base = account.cfg.probability_tiers[c.skill("ACTIVE").probability_tier]
        r.own, r.led = nodes.get(holomem, (0.0, 0.0))
        passive: Any = _passive_rate_rider(c)
        special = c.skill("SPECIAL")
        if passive is not None:
            r.raise_, r.raise_count = passive.magnitude / 100, passive.target.count or 5
            r.raise_gate = _gate(tables, passive.condition)
            if passive.target.kind in ("type", "generation"):
                r.raise_kind, r.raise_value, _count = tables._targets(passive.target)
        if getattr(special.rider, "family", "") == RATE:
            r.cue_raise, r.cue_gate = special.rider.magnitude / 100, _gate(tables, special.rider.condition)
            r.cue_row = lasting.setdefault(special.duration, len(lasting))
    checks = np.zeros((max(1, len(lasting)), len(cards), 5, 2), np.int32)
    for i, c in enumerate(cards):
        active = c.skill("ACTIVE")
        every = active.interval / (1.0 + account.shortened(i, 0))
        for duration, row in lasting.items():
            for s, start in enumerate(chart.special_cues):
                first = max(1, math.ceil(start / every))
                last = math.ceil((start + duration) / every) - 1
                if first <= last:
                    end = bisect_left(times, last * every + active.duration)
                    checks[row, i, s] = bisect_left(times, first * every), end
    w.chance, w.checks = out, tables._array(checks, ctypes.c_int)


def _gate(tables: team_screen.ChartTables, gate: Any) -> kernel.Gate:
    return kernel.Gate() if _reached(gate) else kernel.Gate(*tables._gate(gate))


def ordered(
    account: team_screen.AccountTables, chart: Any, teams: Sequence[team_screen.Proposal], threads: int = 1
) -> list[team_screen.Proposal]:
    """`teams` by their expected score on the chart, best first, each at that value. The cooldown nodes of each
    are most of the work, shared between `threads`."""
    with account.lock:
        tables = ExpectedTables(account, chart, sorted({t.leader for t in teams}))
        nodes = team_screen.settled(tables.tables, [(t.leader, t.members) for t in teams], threads)
        made = [
            team_screen.Proposal(tables.value(t.leader, t.members, level=level), t.leader, t.members)
            for t, (_most, level) in zip(teams, nodes)
        ]
    return sorted(made, key=lambda p: (-p.value, p.leader, p.members))


class ExpectedTables:
    """One chart's tables with what raises each card's ACTIVE chance."""

    def __init__(self, account: team_screen.AccountTables, chart: Any, leaders: Sequence[int]) -> None:
        self.account, self.chart = account, chart
        self.tables = team_screen.ChartTables(account, chart, leaders)
        w, n, cards = self.tables.world, self.tables.lanes, account.cards
        rows = 1 + max(max(i, w.card[i].active_more_row) for i in range(len(cards)))
        self.active = np.ctypeslib.as_array(w.active, (rows * kernel.LEVELS * n,))
        self.active = self.active.reshape(rows, kernel.LEVELS, n)
        self.weight = self.tables.weight.astype(float)
        self.times = song_domain._chart_times(chart)
        self.actives = [c.skill("ACTIVE") for c in cards]
        self.base = [account.cfg.probability_tiers[a.probability_tier] for a in self.actives]
        nodes = {c: _rates(b) for c, b in account.curves.boards.items()}
        self.own = [nodes.get(c, (0.0, 0.0))[0] for c in account.holomem]
        self.led = [nodes.get(c, (0.0, 0.0))[1] for c in account.holomem]
        self.passive = [_passive_rate_rider(c) for c in cards]
        specials = [c.skill("SPECIAL") for c in cards]
        self.special = [s if getattr(s.rider, "family", "") == RATE else None for s in specials]

    def value(
        self,
        leader: int,
        members: Sequence[int],
        rate: float = 1.0,
        *,
        level: Sequence[int] | None = None,
    ) -> float:
        """The team's expected score; `rate`: the share of the boards' rate nodes; `level`: its cooldown
        nodes, the best for its Max unless given."""
        w, m = self.tables.world, list(members)
        if level is None:
            _most, level = kernel.settled(w, leader, m)
        (top,), (d,) = kernel.evaluate(w, [(leader, tuple(m), level)])
        if top <= 0:
            return top
        team = _Team(w, leader, m)
        up = self._raises(team, rate)
        chance = np.repeat([[self._chance(i, u)] for i, u in zip(m, up)], self.tables.lanes, axis=1)
        return w.unit * d.power * (1 + d.bonus) * self.walk(team, level, d.skill, chance, up) + w.notes * 0.5

    def walk(
        self, team: _Team, level: Sequence[int], skill: float, chance: np.ndarray, up: Sequence[float] | None
    ) -> float:
        """The notes' weight with both skills on them, at the members' chances on each note and the
        SPECIALs in their best order. `up`: what raises each chance already, for the SPECIALs that
        raise them further; None without those."""
        w, m = self.tables.world, team.members
        q = np.array([self.active[r, k] * p for r, k, p in zip(team.row, level, team.plays)], float)
        boost = 1 + team.everyone + skill + np.array(team.support)
        order = np.argsort(-q * boost[:, None], axis=0, kind="stable")
        strength, raised = np.take_along_axis(q, order, 0), boost[order]
        lift = np.array(team.lift)[:, None]

        def notes(p: np.ndarray) -> tuple[np.ndarray, float]:
            """The strength expected of the ACTIVE that counts on each note, weighted, and the notes'
            weight with it."""
            p = np.take_along_axis(p * (q > 0), order, 0)
            counts = p.copy()
            counts[1:] *= np.cumprod(1 - p[:-1], axis=0)  # none of the stronger ones fired
            live = counts * strength
            own = live.sum(0)
            value = (live * raised).sum(0)
            if lift.any():
                value += own * np.max(
                    p * np.take_along_axis(np.broadcast_to(lift, q.shape), order, 0), axis=0
                )
            return own * self.weight, float(value @ self.weight)

        def cued(own: np.ndarray, s: int, a: int) -> float:
            first, last = w.cue_from[s], w.cue_to[m[a] * 5 + s]
            return float(own[first:last].sum()) * w.cue[team.cue[a] * 5 + s] if last > first else 0.0

        own, plain = notes(chance)
        gain, raises = np.zeros((5, 5)), {}
        for a in range(5):
            rider = None if up is None else self.special[m[a]]
            if rider is not None and not self._meets(team, rider.rider.condition):
                rider = None
            for s in range(5):
                if rider is None:
                    gain[s, a] = cued(own, s, a)
                    continue
                more = raises[s, a] = np.maximum(chance, self._during(team, level, s, rider, up))
                there, total = notes(more)
                gain[s, a] = cued(there, s, a) + total - plain
        best = _ORDERS[np.argmax(gain[_CUES, _ORDERS].sum(1))]
        for s, a in enumerate(best):
            if (s, a) in raises:
                chance = np.maximum(chance, raises[s, a])
        own, value = notes(chance)
        return w.weight_sum + value + sum(cued(own, s, a) for s, a in enumerate(best))

    def _chance(self, card: int, up: float) -> float:
        return min(1.0, self.account.cfg.activation_rate_model.apply(self.base[card], up))

    def _raises(self, team: _Team, rate: float) -> list[float]:
        """What raises each member's chance for the whole song: her board's rate nodes, the leader's
        and the PASSIVEs."""
        up = [rate * (self.own[i] + self.led[team.leader]) for i in team.members]
        for i in team.members:
            r: Any = self.passive[i]
            if r is None or not self._meets(team, r.condition):
                continue
            who = [k for k, j in enumerate(team.members) if _reaches(r.target, self.account.cards[j])]
            who.sort(key=lambda k: -team.rank[k])
            for k in who[: r.target.count or 5]:
                up[k] += r.magnitude / 100
        return up

    def _during(self, team: _Team, level: Sequence[int], s: int, special: Any, up: Any) -> np.ndarray:
        """The members' chances on the notes of the checks made during `special` on cue `s`, which
        raises them; 0 on every other note."""
        start = self.chart.special_cues[s]
        end, out = start + special.duration, np.zeros((5, self.tables.lanes))
        for k, i in enumerate(team.members):
            every = self.actives[i].interval / (1.0 + self.account.shortened(i, level[k]))
            chance = self._chance(i, up[k] + special.rider.magnitude / 100)
            for turn in range(max(1, int(start // every)), int(end // every) + 1):
                at = turn * every
                if start <= at < end:
                    last = bisect_left(self.times, at + self.actives[i].duration)
                    out[k, bisect_left(self.times, at) : last] = chance
        return out

    def _meets(self, team: _Team, gate: Any) -> bool:
        return _reached(gate) or team.meets(kernel.Gate(*self.tables._gate(gate)))


class _Team:
    """The members as the gates read them, and what raises each ACTIVE besides the leader's board
    (`teamscreen_ref.evaluate`)."""

    def __init__(self, w: kernel.World, leader: int, members: Sequence[int]) -> None:
        self.leader, self.members, self.lead = leader, list(members), w.card[leader]
        cards = [w.card[i] for i in members]
        self.types, self.gens = [0] * kernel.TYPES, [0] * kernel.GENS
        for c in cards:
            self.types[c.type] += 1
            for g in c.gen:
                if g >= 0:
                    self.gens[g] += 1
        more = [bool(c.active_more.kind) and self.meets(c.active_more) for c in cards]
        cue = [bool(c.special_more.kind) and self.meets(c.special_more) for c in cards]
        self.row = [c.active_more_row if x else i for c, i, x in zip(cards, members, more)]
        self.rank = [c.more_rank if x else c.rank for c, x in zip(cards, more)]
        self.cue = [c.special_more_row if x else i for c, i, x in zip(cards, members, cue)]
        self.plays = [self.meets(c.active) for c in cards]
        self.lift = [c.lift if p and self.meets(c.lift_gate) else 0.0 for c, p in zip(cards, self.plays)]
        self.support, self.everyone = [0.0] * 5, 0.0
        lead = self.lead
        if lead.outfit_what == 4 and self.meets(lead.outfit_gate):
            if lead.outfit_kind:
                some = [b for b, c in enumerate(cards) if _belongs(c, lead.outfit_kind, lead.outfit_value)]
                self._raise(some, lead.outfit_count, lead.outfit)
            else:
                self.everyone += lead.outfit
        if lead.rider > 0 and self.meets(lead.rider_gate):
            self.everyone += lead.rider
        for a, x in enumerate(cards):
            if x.passive_what == 4 and self.meets(x.passive_gate):
                some = [b for b, c in enumerate(cards) if _belongs(c, x.to_kind, x.to_value)]
                self._raise(some if x.to_kind else [a], x.to_count if x.to_kind else 1, x.passive)

    def _raise(self, some: list[int], count: int, amount: float) -> None:
        for b in sorted(some, key=lambda b: -self.rank[b])[:count]:
            self.support[b] += amount

    def meets(self, g: kernel.Gate) -> bool:
        if g.kind == kernel.OF_LEADER:
            return g.value in list(self.lead.gen)
        if g.kind == kernel.ALWAYS:
            return True
        return (self.types if g.kind == kernel.OF_TYPE else self.gens)[g.value] >= g.count


def _belongs(card: kernel.Card, kind: int, value: int) -> bool:
    return card.type == value if kind == kernel.OF_TYPE else value in list(card.gen)


def _reaches(target: Any, card: Any) -> bool:
    if target.kind == "type":
        return card.type == target.value
    return target.kind != "generation" or target.value in card.generations


def _rates(board: Any) -> tuple[float, float]:
    """What a board's rate nodes add to its holomem's chance, and to every member's when she leads."""
    found = [e for n in board.nodes for e in board.effects.get(n, ()) if e.kind == RATE and not e.conditional]
    own, led = (sum(e.value for e in found if e.scope == scope) for scope in ("member", "leader"))
    return own, led
