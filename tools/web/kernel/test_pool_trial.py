"""The judge of a plan on several charts (`score_batch.PoolTrial`, `score_trial.h`'s `hb_pool_measure`)
against the loop it stands for: each chart's own `measure` by its share, in the charts' order, plus the
song bonus's terms, to the last bit. On teams, boards and charts of the test's own, with no data."""

from __future__ import annotations

import dataclasses
import random
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import score_batch as batch  # noqa: E402
import selfcheck  # noqa: E402
from board_score_input import BoardProgram  # noqa: E402

from hbuilder.domain.board import BoardEffect, BoardModel, BoardNode, CharacterBoard  # noqa: E402
from hbuilder.domain.team import Team  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="requires kernel compiler")

SOCKETS, CARDS = 7, 9


class Reference:
    """What `measure` answers, one chart after another and one term after another."""

    def __init__(self, shares, at, charts, layout, terms, occupants, bought):
        self.shares, self.at, self.charts, self.layout = shares, at, charts, layout
        self.terms, self.occupants, self.bought = terms, list(occupants), list(bought)
        self.mult = layout.place(occupants)
        self.supply = self.supplies(self.bought, self.mult)
        self.bonus = self.bonus_of(self.supply)

    def supplies(self, bought, mult):
        return [sum(a * mult[i] for i, a in amounts if bought[i]) for _slope, _cap, amounts in self.terms]

    def bonus_of(self, supply):
        return sum(slope * min(cap, s) for (slope, cap, _a), s in zip(self.terms, supply))

    def measure(self, sockets=(), nodes=()):
        total = 0.0
        for w, h, at in zip(self.shares, self.charts, self.at):
            here = [(at[i], b) for i, b in nodes if at[i] >= 0]
            got = [part.measure(sockets=sockets, nodes=here) for part in h]
            if any(g is None for g in got):
                return None
            total += w * max(got)
        if not self.terms:
            return total
        if sockets:
            occupants, bought = list(self.occupants), list(self.bought)
            for s, card in sockets:
                occupants[s] = card
            for i, b in nodes:
                bought[i] = 1 if b else 0
            return total + self.bonus_of(self.supplies(bought, self.layout.place(occupants)))
        moved: dict = {}
        for i, b in nodes:
            if (1 if b else 0) == self.bought[i]:
                continue
            sign = 1.0 if b else -1.0
            for t, (_slope, _cap, amounts) in enumerate(self.terms):
                for j, a in amounts:
                    if j == i:
                        moved[t] = moved.get(t, self.supply[t]) + sign * a * self.mult[i]
        bonus = self.bonus
        for t, s in moved.items():
            slope, cap, _amounts = self.terms[t]
            bonus += slope * (min(cap, s) - min(cap, self.supply[t]))
        return total + bonus


def _effect(rng: random.Random) -> BoardEffect:
    kind, stat, value = rng.choice(
        (
            ("stat", "all", rng.choice((30.0, 120.0))),
            ("stat", "all", 55.0),
            ("rate", "all", 0.01),
            ("cooldown_shorten", "", 0.03),
            ("activation_rate_up", "", 0.04),
            ("skill_effect_up", "", 0.05),
        )
    )
    scope = (
        "member" if kind in ("cooldown_shorten", "activation_rate_up") else rng.choice(("member", "account"))
    )
    return BoardEffect(family=kind, kind=kind, stat=stat, value=value, scope=scope)


def _pool(rng: random.Random, seed: int, odd: bool = False):
    """A team, its board, and one to five charts of it: `(shares, at, programs, layouts, terms)`, a
    node of some charts' programs declining the plans that hold it."""
    members, leader, chart, cfg = selfcheck._team_and_chart(seed)
    names = [c.member for c in (leader, *members)]
    board = {n: [BoardNode(f"R-{i:03d}", (_effect(rng),)) for i in range(rng.randrange(1, 9))] for n in names}
    keys = [(n, node.node_id) for n, nodes in board.items() for node in nodes]
    reaches = [
        sorted({(rng.randrange(SOCKETS), rng.randrange(3)) for _ in range(rng.choice((0, 1, 1, 2, 3)))})
        for _ in keys
    ]
    cards = (
        [rng.randrange(3) for _ in range(CARDS)],
        [rng.choice((150, 300, 550, 1200)) for _ in range(CARDS)],
    )
    at, programs, layouts = [], [], []
    for c in range(rng.randrange(1, 6)):
        # a chart's program can lack some of the nodes the first one has
        whole = not c or rng.random() < 0.5
        held = [i for i in range(len(keys)) if whole or rng.random() < 0.85]
        own = {i: j for j, i in enumerate(held)}
        at.append([own.get(i, -1) for i in range(len(keys))])
        template = BoardModel(
            characters={
                n: CharacterBoard(
                    holomem=n, nodes=tuple(x for x in nodes if keys.index((n, x.node_id)) in own)
                )
                for n, nodes in board.items()
            }
        )
        notes = tuple(x for x in chart.notes if rng.random() < 0.7)
        song = dataclasses.replace(chart, notes=notes, difficulty_level=rng.randrange(20, 32))
        program = BoardProgram(template, Team(leader, members), song, cfg, absolute=True)
        if odd and rng.random() < 0.15:
            program._uncertain = {rng.randrange(len(held))}
        programs.append(program)
        layouts.append(batch.Layout.build([reaches[i] for i in held], SOCKETS, *cards))
    shares = [rng.uniform(0.01, 1.0) for _ in programs]
    terms = []
    for _ in range(rng.choice((0, 1, 4, 9))):
        some = rng.sample(range(len(keys)), rng.randrange(1, len(keys) + 1))
        amounts = [(i, rng.choice((5.0, 7.5, 0.1, 30.0))) for i in some]
        terms.append((rng.choice((0.3, 17.1, 1e5, -2.0)), rng.choice((20.0, 100.0, 1e6)), amounts))
    return [s / sum(shares) for s in shares], at, programs, layouts, terms


def _moves(rng: random.Random, occupants, nodes: int):
    """Cards put, taken and swapped, and nodes bought and sold: some already so, some twice."""
    sockets: list = []
    changed: list = []
    if rng.random() < 0.5:
        s, card = rng.randrange(SOCKETS), rng.randrange(-1, CARDS)
        sockets.append((s, card))
        if card in occupants and rng.random() < 0.9:  # else the card is in two sockets
            sockets.append((occupants.index(card), occupants[s]))
    if not sockets or rng.random() < 0.3:
        some = (
            range(nodes)
            if rng.random() < 0.05
            else rng.sample(range(nodes), min(nodes, rng.choice((0, 1, 2, 6))))
        )
        changed = [(i, rng.randrange(2)) for i in some]
        if changed and rng.random() < 0.2 and len(changed) < nodes:
            changed.append((changed[0][0], 1 - changed[0][1]))
    return sockets, changed


def _answer(judge, moves):
    try:
        got = judge.measure(*moves)
    except ValueError:
        return "invalid"
    return None if got is None else float(got).hex()


def test_a_plan_on_several_charts_is_worth_the_charts_by_their_shares_and_the_song_bonus():
    rng = random.Random(20261229)
    answers = {"invalid": 0, "cards": 0, "nodes": 0, "bonus": 0, "elsewhere": 0, "declined": 0, "parts": 0}
    for seed in range(60):
        shares, at, programs, layouts, terms = _pool(rng, seed, odd=True)
        nodes = layouts[0].nodes
        # some charts answer with the best of several programs: here, other charts' of the same nodes
        charts = [
            [c, *(k for k, row in enumerate(at) if k != c and row == at[c] and rng.random() < 0.7)]
            for c in range(len(at))
        ]
        pool = batch.Pool(
            layouts[0],
            shares,
            [sum(len(programs[k]._parts) for k in c) for c in charts],
            [None if row == list(range(nodes)) else row for row in at],
            terms,
        )
        for _plan in range(3):
            occupants = [c if rng.random() < 0.7 else -1 for c in rng.sample(range(CARDS), SOCKETS)]
            bought = [int(rng.random() < 0.7) for _ in range(nodes)]
            of = [[b for b, j in zip(bought, row) if j >= 0] for row in at]
            one, two = (
                [
                    [part for k in c for part in programs[k].trial(layouts[k], occupants, of[k]).parts]
                    for c in charts
                ]
                for _ in range(2)
            )
            judge = batch.PoolTrial(pool, [part for h in one for part in h], occupants, bytes(bought))
            want = Reference(shares, at, two, layouts[0], terms, occupants, bought)
            assert float(judge.bonus).hex() == float(want.bonus).hex()
            for _ in range(40):
                moves = _moves(rng, occupants, nodes)
                got, asked = _answer(judge, moves), _answer(want, moves)
                assert got == asked, (seed, moves)
                answers["invalid"] += got == "invalid"
                answers["cards"] += got != "invalid" and bool(moves[0])
                answers["nodes"] += got != "invalid" and bool(moves[1])
                answers["bonus"] += got != "invalid" and bool(terms)
                answers["elsewhere"] += any(row[i] < 0 for row in at for i, _b in moves[1])
                answers["declined"] += got is None
                answers["parts"] += got not in ("invalid", None) and any(len(h) > 1 for h in one)
            measure = judge.measure
            judge.close()
            with pytest.raises(ValueError):
                measure()
            for a, b in zip([p for h in one for p in h], [p for h in two for p in h]):
                assert a.counts() == b.counts()
                a.close()
                b.close()
    assert min(answers.values()) > 100, answers


def test_a_plan_of_other_charts_is_refused():
    shares, at, programs, layouts, terms = _pool(random.Random(3), 1)
    pool = batch.Pool(layouts[0], shares, [len(p._parts) for p in programs], at, terms)
    nodes = layouts[0].nodes
    with pytest.raises(ValueError):
        batch.PoolTrial(pool, [], [-1] * SOCKETS, bytes(nodes))
    bought = [[1 for j in row if j >= 0] for row in at]
    empty = [-1] * SOCKETS
    handles = [part for k, p in enumerate(programs) for part in p.trial(layouts[k], empty, bought[k]).parts]
    for occupants in (empty[1:], [*empty, -1]):
        with pytest.raises(ValueError):
            batch.PoolTrial(pool, handles, occupants, bytes([1] * nodes))
    batch.PoolTrial(pool, handles, empty, bytes([1] * nodes)).close()
    handles[0].close()
    with pytest.raises(ValueError):
        batch.PoolTrial(pool, handles, empty, bytes([1] * nodes))
    for node in (-1, nodes):
        with pytest.raises(ValueError):
            batch.Pool(layouts[0], shares, [1] * len(programs), at, [(1.0, 100.0, [(0, 5.0), (node, 5.0)])])
