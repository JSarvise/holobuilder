"""The exact score of a team on one chart as a product of factors that boards move one by one.

A note scores `ceil(c x P x (1 + Y) x w x F(k, S, r))`: P is the Overall Power, Y the song bonus up to its
cap, and the rest, summed over the notes, a function W of the members' cooldown shortenings k, the skill
effect up S and the ACTIVEs' activation rates r. P, Y, S, k and r are sums over the nodes bought, each times
its Connect multiplier, so a purchase can add tables of them up (`tools/web/team_buy.py`). `Factors` reads
those sums from a compiled `BoardProgram`; `Walks` works W out with the kernel that scores the charts.

The product leaves out the rounding of each note and of the power: it chooses a plan, and the exact scorer
values it.
"""

from __future__ import annotations

import ctypes as C
from collections.abc import Iterable, Mapping
from typing import Any

import numpy as np
import score_batch as batch
from board_score_input import BoardProgram

from hbuilder.domain import song

Node = tuple[str, str]  # (the holomem's chr id, the node)
FLAT, GROUPING, CONDITIONAL_FLAT = 0, 1, 3  # `score_batch.StatOp.kind`s with an amount a card rounds up


class Unread(ValueError):
    """The program has something these factors do not say."""


class Factors:
    """What each node of `program` adds, without its card. `nodes`: each node's index in the program.

    `power`: to P (a generation's green apart, `group`); `p0`: P with no board; `up`: what the Member Power-Up
    multiplies the stats by; `yellow`: to Y (`cap`: where it stops); `skill`: to S; `cooldowns` and `rates`: per
    ACTIVE, to its shortening and its activation rate; `leader`: to every ACTIVE's rate; `flat`: the amounts a
    card's lift rounds up to a whole number; `group`: per member, what a generation's green raises each of
    their stats by (`group_cap`: where it stops). `fires`: every ACTIVE fires, whatever its rate (the Max)."""

    def __init__(self, program: BoardProgram, nodes: Mapping[Node, int]) -> None:
        if len(program._parts) != 1:
            raise Unread("the members' rates depend on the slot order")
        part = self.part = program._parts[0]
        if not part._available or not part.outcomes:
            raise Unread("the chart needs the Python walk")
        first = part.outcomes[0]
        self.unit = song.SCORE_COEFFICIENT * first.music / first.perfect
        self.fires = bool(part._all_fire)
        at = {i: key for key, i in nodes.items()}
        basis = part._basis
        self.up = 1.0 + (basis.permyriad / 1e4 if basis.absolute else 0.0)
        self.p0 = basis.fixed + (basis.memory if basis.absolute else 0.0)
        if basis.absolute and basis.permyriad:
            self.p0 += sum(basis.bases) * (self.up - 1.0)
        self.group: list[dict[Node, float]] = [{} for _ in range(5)]
        self.group_cap = float(basis.grouping_cap)
        self.power: dict[Node, float] = {}
        self.flat: dict[Node, list[float]] = {}
        for op in part._ops:
            key = at[op.node]
            members = [m for m in range(5) if op.member_mask & (1 << m)]
            stats = [s for s in range(3) if op.stat_mask & (1 << s)]
            if op.kind == GROUPING:
                for m in members:
                    self.group[m][key] = self.group[m].get(key, 0.0) + op.value
                self.flat.setdefault(key, []).append(op.value)
                continue
            if op.kind in (FLAT, CONDITIONAL_FLAT):
                worth = op.value * len(members) * len(stats)
                self.flat.setdefault(key, []).append(op.value)
            else:
                worth = op.value * sum(basis.stats[m][s] for m in members for s in stats)
            self.power[key] = self.power.get(key, 0.0) + worth * self.up

        def added(pairs: Iterable[tuple[int, float]]) -> dict[Node, float]:
            out: dict[Node, float] = {}
            for i, value in pairs:
                if i < len(part.keys):  # past them, a PASSIVE's own rate
                    out[at[i]] = out.get(at[i], 0.0) + value
            return out

        def of(span: batch.Span) -> dict[Node, float]:
            some = (part._effects[i] for i in range(span.start, span.start + span.count))
            return added((e.node, e.value) for e in some)

        self.yellow: dict[Node, float] = {}
        for span in part._singers:
            for key, value in of(span).items():
                self.yellow[key] = self.yellow.get(key, 0.0) + value
        self.cap = float(part._cap) if len(part._singers) else 0.0
        self.skill = added((*part._skill[0], *part._skill[1]))
        self.leader = {at[i]: value for i, value in part._leader_rate}
        self.cooldowns = [of(a.cd) for a in part._active]
        self.rates = [of(a.prob) for a in part._active]


class Walks:
    """W for each row of `cooldowns` (every ACTIVE's shortening) at the skill effect up `skill`, with `rates` more
    of activation rate per ACTIVE: `w`. `moves`: the same runs as `score_batch.Move`s, for the kernel to walk
    one again elsewhere (`score_batch.h`, `hb_fold_score_batch`)."""

    BIG = 1e9  # a power no rounding of a note shows under; W is the total over it

    def __init__(self, factors: Factors, cooldowns: np.ndarray, rates: np.ndarray, skill: float) -> None:
        part = factors.part
        nodes = len(part.keys) + int(part._passive_node)
        multipliers = (batch.D * nodes)()
        if part._passive_node:
            multipliers[nodes - 1] = 1.0
        power = batch.Power(self.BIG, 1.0, 1.0, 1.0, 0.0)
        actives, n = len(part._active), len(cooldowns)
        one = (batch.Active * actives)(*part._active)
        active = np.tile(np.frombuffer(one, dtype=np.dtype(batch.Active)).copy(), (n, 1))
        active["manual_cd"] += cooldowns
        active["team_rate"] += rates
        jobs = part._jobs_with(skill)
        move = batch.Move(
            jobs,
            len(jobs),
            multipliers,
            nodes,
            part._effects,
            len(part._effects),
            part._singers,
            0,
            0.0,
            C.cast(active.ctypes.data, C.POINTER(batch.Active)),
            actives,
            part._all_fire,
            part._rates,
            C.pointer(power),
        )
        words = np.tile(np.frombuffer(bytes(move), dtype=np.uint64), (n, 1))
        rows = np.arange(n, dtype=np.uint64) * np.uint64(active.strides[0])
        words[:, batch.Move.active.offset // 8] = rows + np.uint64(active.ctypes.data)
        self.moves = words
        self.notes = len(part.outcomes[0].times)
        self.walk: Any = batch.load().hb_fold_score_batch
        self._held = (active, jobs, multipliers, power, move, factors)
        room = self.notes
        out = (batch.Result * n)()
        rooms = ((batch.D * room)(), (batch.U * room)(), (batch.U * room)())
        bad = self.walk(C.cast(words.ctypes.data, C.POINTER(batch.Move)), n, room, *rooms, out)
        got = np.frombuffer(out, dtype=np.dtype(batch.Result))
        if bad or got["status"].any():
            raise Unread("the chart needs the Python walk")
        self.w = got["total"] / self.BIG
