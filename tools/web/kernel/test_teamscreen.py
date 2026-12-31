"""`teamscreen.c` against its Python reference and against every team of a small pool, and the board
curves against every connected purchase of a small board. No game data: the worlds are drawn."""

from __future__ import annotations

import ctypes
import itertools
import math
import random
import shutil
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import teamscreen as ts  # noqa: E402
import teamscreen_ref as ref  # noqa: E402

pytestmark = pytest.mark.skipif(
    shutil.which("gcc") is None and not ts.LIBRARY.is_file(), reason="no gcc to build the kernel"
)

TYPES, GENS = 4, 6


def _gate(rng, often=0.5):
    if rng.random() > often:
        return ts.Gate(0, 0, 0)
    kind = rng.choice((1, 2, 2, 3))
    return ts.Gate(kind, rng.randrange(TYPES if kind == 1 else GENS), rng.randint(1, 4))


def by_chance(w, seed: int, cards: int, notes: int):
    """Gives a drawn world what makes its ACTIVEs fire: a team is then worth its expected score."""
    rng = random.Random(seed)
    made = (ts.Chance * cards)()
    for c in made:
        c.base, c.own, c.led = (
            rng.choice((0.37, 0.46, 0.55)),
            rng.choice((0, 0.12, 0.42)),
            rng.choice((0, 0.1)),
        )
        c.raise_, c.raise_gate = rng.choice((0, 0, 0.2)), _gate(rng)
        c.raise_kind, c.raise_value, c.raise_count = (
            rng.randint(0, 2),
            rng.randrange(TYPES),
            rng.randint(1, 5),
        )
        c.cue_raise, c.cue_gate, c.cue_row = rng.choice((0, 0.35, 0.45)), _gate(rng, 0.3), rng.randint(0, 1)
    checks = np.zeros((2, cards, 5, 2), np.int32)
    for row, i, s in itertools.product(range(2), range(cards), range(5)):
        if rng.random() < 0.6:
            first = min(notes - 1, w.cue_from[s] + rng.randint(0, 9))
            checks[row, i, s] = first, min(notes, first + rng.randint(4, 40))
    w._keep += [made, checks]
    w.chance, w.checks, w.cards = made, checks.ctypes.data_as(ctypes.POINTER(ctypes.c_int)), cards
    return w


def world(seed: int, cards: int = 24, holomems: int = 12, notes: int = 203, apart: int = 0):
    """A drawn account on a drawn chart: every gate, target, second row and choice of the kernel."""
    rng = random.Random(seed)
    w, keep = ts.World(levels=ts.LEVELS), []

    def array(values, kind):
        arr = np.ascontiguousarray(values, dtype=np.dtype(kind))
        keep.append(arr)
        return arr.ctypes.data_as(ctypes.POINTER(kind))

    lanes = (notes + 7) // 8 * 8
    rows = 2 * cards
    weight = np.zeros(lanes, np.float32)
    weight[:notes] = [rng.choice((0.1, 1.0, 1.05)) * (1 + 0.01 * (i // 100)) for i in range(notes)]
    active = np.zeros((rows, ts.LEVELS, lanes), np.float32)
    for row, k in itertools.product(range(rows), range(ts.LEVELS)):
        every = rng.randint(17, 40)
        for at in range(every, notes, every):
            active[row, k, at : min(notes, at + rng.randint(4, 14))] = rng.choice((0.35, 0.55, 0.7, 1.1))
    starts = sorted(rng.sample(range(notes - 30), 5))
    cue_to = [[s + rng.randint(0, 25) for s in starts] for _ in range(cards)]
    made = (ts.Card * cards)()
    for i, c in enumerate(made):
        c.chr, c.type = i % holomems, rng.randrange(TYPES)
        gens = rng.sample(range(GENS), rng.randint(1, 3))
        c.gen[:] = [*gens, *[-1] * (ts.CARD_GENS - len(gens))]
        c.stat[:] = [rng.randint(4000, 9000) for _ in range(3)]
        # no two alike: which of two equal ones a passive raises is their order's to say
        c.active, c.rank = _gate(rng, 0.2), rng.choice((35, 55, 70, 110)) + i * 1e-4
        c.active_more, c.active_more_row = _gate(rng, 0.4), cards + i
        c.more_rank = c.rank + 20
        c.special_more, c.special_more_row = _gate(rng, 0.4), cards + i
        c.passive_what, c.passive = rng.randint(-1, 4), rng.choice((0.08, 0.14, 0.2))
        c.passive_gate = _gate(rng)
        c.to_kind, c.to_value = rng.randint(0, 2), rng.randrange(TYPES)
        c.to_count = rng.randint(1, 3)
        c.lift, c.lift_gate = rng.choice((0.0, 0.0, 0.15)), _gate(rng, 0.3)
        c.outfit_what, c.outfit, c.outfit_gate = rng.randint(-1, 4), 0.15, _gate(rng)
        c.outfit_kind, c.outfit_value, c.outfit_count = rng.randint(0, 2), rng.randrange(TYPES), 2
        c.rider, c.rider_gate = rng.choice((0.0, 0.25)), _gate(rng)
        c.memory = rng.randint(0, 900)
        for k in range(ts.LEVELS):
            c.power[k] = 9000 - 1500 * k + rng.randint(0, 900)
            c.bonus[k] = rng.choice((0.0, 0.01))
            c.kept_power[k] = c.power[k] - rng.choice((0, 700))
            c.kept_bonus[k] = c.bonus[k] + rng.choice((0.0, 0.02, 0.04))
    keep.append(made)
    options, lead_from = [], [0]
    for holomem in range(holomems):
        if holomem != holomems - 1:  # one holomem has no board to lead with
            mine = [-1, *(i for i in range(cards) if made[i].chr == holomem)]
            for i, k in itertools.product(mine, range(ts.LEVELS)):
                if i < 0 and k:
                    continue
                for _ in range(2):
                    rate = (ctypes.c_double * 3)(*(rng.choice((0.0, 0.05, 0.1)) for _ in range(3)))
                    power, skill = rng.randint(0, 9000), rng.choice((0.0, 0.1, 0.35))
                    options.append(ts.Lead(power, rate, skill, rng.choice((0.0, 0.02)), i, k))
        lead_from.append(len(options))
    leads = (ts.Lead * len(options))(*options)
    keep.append(leads)
    w.notes, w.lanes, w.gens, w.apart = notes, lanes, GENS, apart
    w.card, w.lead = made, leads
    w.weight = array(weight, ctypes.c_float)
    w.active = array(active, ctypes.c_float)
    w.cue_from, w.cue_to = array(starts, ctypes.c_int), array(cue_to, ctypes.c_int)
    w.cue = array([[rng.choice((0.5, 0.7, 0.9))] * 5 for _ in range(rows)], ctypes.c_float)
    w.group = array([[rng.choice((200.0, 500.0))] * 6 for _ in range(GENS)], ctypes.c_double)
    w.flat = array([[rng.randint(0, 5000) for _ in range(6)] for _ in range(GENS)], ctypes.c_double)
    w.base, w.up, w.unit, w.bonus, w.cap = 21000.0, 1.0375, 0.0123, 0.03, 0.1
    w.weight_sum = float(weight.sum())
    w.lead_from = array(lead_from, ctypes.c_int)
    w._keep = keep
    return w, cards, holomems


def _draw(rng, w, cards):
    while True:
        m = rng.sample(range(cards), 5)
        if len({w.card[i].chr for i in m}) == 5:
            return rng.randrange(cards), tuple(m), tuple(rng.randrange(ts.LEVELS) for _ in range(5))


@pytest.mark.parametrize("seed", range(6))
def test_a_team_is_worth_what_the_reference_says(seed):
    w, cards, _ = world(seed)
    rng = random.Random(seed)
    rows = [_draw(rng, w, cards) for _ in range(120)]
    values, details = ts.evaluate(w, rows)
    for (leader, m, level), value, d in zip(rows, values, details):
        expected, parts = ref.evaluate(w, leader, m, level)
        assert value == expected
        if parts:
            assert {k: getattr(d, k) if k != "order" else list(d.order) for k in parts} == parts
    assert any(v == ts.NONE for v in values) and any(v > 0 for v in values)


@pytest.mark.parametrize("seed", range(6))
def test_a_teams_expected_score_is_what_the_reference_says(seed):
    w, cards, _ = world(seed)
    by_chance(w, seed, cards, 203)
    rng = random.Random(seed)
    rows = [_draw(rng, w, cards) for _ in range(60)]
    values, details = ts.evaluate(w, rows)
    for (leader, m, level), value, d in zip(rows, values, details):
        expected, parts = ref.evaluate(w, leader, m, level)
        assert value == expected
        if parts:
            assert {k: getattr(d, k) if k != "order" else list(d.order) for k in parts} == parts


@pytest.mark.parametrize("chances", [False, True])
def test_a_team_on_several_charts_is_worth_its_share_on_each(chances):
    """And its members' part of a Live's points, when the world says so."""
    charts = [world(50, notes=n) for n in (203, 61, 150)]
    cards, rng = charts[0][1], random.Random(50)
    # one account on three charts: the same cards, boards and gates, other notes
    for (w, *_), share, notes in zip(charts, (0.5, 0.3, 0.2), (203, 61, 150)):
        w.share = share
        if chances:
            by_chance(w, 50, cards, notes)
    first = charts[0][0]
    for (w, *_), (after, *_) in itertools.pairwise(charts):
        w.next = ctypes.pointer(after)
    rows = [_draw(rng, first, cards) for _ in range(40)]
    assert ts.evaluate(first, rows)[0] == [ref.worth(first, *row) for row in rows]
    first.live, first.plus = (ctypes.c_double * cards)(*(0.1 * (i % 4) for i in range(cards))), 5000.0
    got = ts.evaluate(first, rows)[0]
    assert got == [ref.worth(first, *row) for row in rows] and any(v > 0 for v in got)


def test_the_cooldown_nodes_settle_on_the_best_of_all():
    w, cards, _ = world(11, notes=61)
    rng = random.Random(11)
    leader, m, _level = _draw(rng, w, cards)
    while w.card[leader].chr == 11:  # she has no board to lead with
        leader, m, _level = _draw(rng, w, cards)
    value, level = ts.settled(w, leader, m)
    assert value == pytest.approx(ref.settled(w, leader, m), rel=1e-12)
    assert ts.evaluate(w, [(leader, m, level)])[0] == [value]


def _best(w, cards, leaders, pool, must=()):
    """The best value of every legal team of the pool, at every cooldown count."""
    best = ts.NONE
    levels = list(itertools.product(range(w.levels), repeat=5))
    for m in itertools.combinations(pool, 5):
        chrs = {w.card[i].chr for i in m}
        if len(chrs) < 5 or not set(must) <= set(m):
            continue
        for leader in leaders:
            if w.apart and w.card[leader].chr in chrs:
                continue
            best = max(best, *ts.evaluate(w, [(leader, m, k) for k in levels])[0])
    return best


HOW = {"starts": 4, "kicks": 40, "slack": 0.06, "seed": 7, "room": 16}


@pytest.mark.parametrize("seed, apart", [(20, 0), (21, 1), (22, 0)])
def test_the_search_finds_the_best_team_of_a_small_pool(seed, apart):
    w, cards, _ = world(seed, cards=9, holomems=7, notes=61, apart=apart)
    leaders, pool = [0, 3], list(range(cards))
    found, evaluated = ts.search(w, leaders, pool, **HOW)
    assert evaluated > 0
    assert found[0][0] == pytest.approx(_best(w, cards, leaders, pool), rel=1e-12)
    values = ts.evaluate(w, [t[1:] for t in found])[0]
    # the members come back in another order than they were scored in: the same but for rounding
    assert values == pytest.approx([t[0] for t in found], rel=1e-12)
    assert [t[0] for t in found] == sorted((t[0] for t in found), reverse=True)
    for _v, leader, m, _level in found:
        chrs = {w.card[i].chr for i in m}
        assert len(chrs) == 5 and leader in leaders
        assert not apart or w.card[leader].chr not in chrs
    assert len({t[1:3] for t in found}) == len(found)
    assert ts.search(w, leaders, pool, **HOW)[0] == found


@pytest.mark.parametrize("seed, levels", [(20, 1), (22, 1), (24, 2)])
def test_the_search_by_the_expected_score_finds_the_best_team_too(seed, levels):
    """Its evaluations stop at a number no lower than the score where that cannot enter: every team it
    returns is still at its own value."""
    w, cards, _ = world(seed, cards=9, holomems=7, notes=61)
    by_chance(w, seed, cards, 61)
    w.levels = levels
    leaders, pool = [0, 3], list(range(cards))
    found, _ = ts.search(w, leaders, pool, **HOW)
    # in single precision, and in another order of the members than they were scored in
    assert found[0][0] == pytest.approx(_best(w, cards, leaders, pool), rel=1e-6)
    values = ts.evaluate(w, [t[1:] for t in found])[0]
    assert values == pytest.approx([t[0] for t in found], rel=1e-6)
    assert all(max(level) < levels for *_t, level in found)


@pytest.mark.parametrize("chances", [False, True])
def test_with_no_nodes_to_choose_every_team_a_climb_passes_is_kept(chances):
    """All the changes of one member of the team it ends at, the best there is room for."""
    w, cards, _ = world(41, cards=30, holomems=15)
    if chances:
        by_chance(w, 41, cards, 203)
    w.levels = 1
    room = 100
    given = [(1, (2, 3, 4, 5, 6), (0,) * 5)]
    found, _ = ts.search(w, [1], range(cards), **{**HOW, "starts": 0, "kicks": 0, "room": room}, given=given)
    _value, leader, m, level = found[0]
    near = [
        (leader, (*m[:a], card, *m[a + 1 :]), level)
        for a, card in itertools.product(range(5), range(cards))
        if card not in m and w.card[card].chr not in {w.card[i].chr for i in (*m[:a], *m[a + 1 :])}
    ]
    held = {t[2] for t in found}
    values = ts.evaluate(w, near)[0]
    assert len(found) == room
    assert all(tuple(sorted(t[1])) in held for t, v in zip(near, values) if v > found[-1][0] * (1 + 1e-9))


@pytest.mark.parametrize("seed", [41, 43, 46])
def test_no_team_is_passed_over_by_the_cheap_value_of_its_chances(seed):
    """A SPECIAL that adds nothing at its cue and only raises the others' chances after it: what a search
    puts in place of a team's expected score to pass it over is no less than that score."""
    w, cards, _ = world(seed, cards=30, holomems=15)
    by_chance(w, seed, cards, 203)
    w.levels = 1
    for k in range(2 * cards * 5):
        w.cue[k] = 0.0
    for i in range(cards):
        w.chance[i].cue_raise, w.chance[i].cue_gate = 0 if i % 3 else 0.45, ts.Gate(0, 0, 0)
    how = {**HOW, "starts": 0, "kicks": 0, "room": 50}
    found, _ = ts.search(w, [1], range(cards), **how, given=[(1, (2, 3, 4, 5, 6), (0,) * 5)])
    _value, leader, m, level = found[0]
    near = [
        (leader, (*m[:a], card, *m[a + 1 :]), level)
        for a, card in itertools.product(range(5), range(cards))
        if card not in m and w.card[card].chr not in {w.card[i].chr for i in (*m[:a], *m[a + 1 :])}
    ]
    held, last = {t[2] for t in found}, found[-1][0]
    # in single precision, and in another order of the members than they were scored in
    better = [t[1] for t, v in zip(near, ts.evaluate(w, near)[0]) if v > last * (1 + 1e-6)]
    assert better and all(tuple(sorted(team)) in held for team in better)


@pytest.mark.parametrize("given", [False, True])
def test_every_team_found_is_put_in_order_by_its_best_cooldown_nodes(given):
    """A climb sees a team one member away from another, with that one's nodes: not the value it is
    ordered by."""
    w, cards, _ = world(23, cards=14, holomems=9, notes=61)
    how = HOW
    teams = []
    if given:
        how = {**HOW, "starts": 0, "kicks": 0}
        teams = [(0, tuple(m), (0,) * 5) for m in ([1, 2, 3, 4, 5], [2, 3, 4, 5, 6])]
    found, _ = ts.search(w, [0, 3], range(cards), **how, given=teams)
    assert len(found) == how["room"]
    best = [ts.settled(w, leader, m)[0] for _v, leader, m, _level in found]
    assert [t[0] for t in found] == pytest.approx(best, rel=1e-12)
    assert [t[0] for t in found] == sorted((t[0] for t in found), reverse=True)


@pytest.mark.parametrize("must", [(2,), (1, 4), (0, 1, 2, 3, 4)])
def test_the_cards_asked_for_are_in_every_team(must):
    w, cards, _ = world(30, cards=9, holomems=8, notes=61)
    for i in must:
        w.card[i].must = 1
    found, _ = ts.search(w, [5], list(range(cards)), **HOW)
    assert found and all(set(must) <= set(t[2]) for t in found)
    assert found[0][0] == pytest.approx(_best(w, cards, [5], range(cards), must), rel=1e-12)


def test_a_leader_whose_holomem_must_be_a_member_leads_no_team_apart():
    """With no member of the leader's holomem allowed, the cards asked for rule out the leaders of
    their holomems; the others lead."""
    w, cards, _ = world(30, cards=9, holomems=8, notes=61, apart=1)
    w.card[2].must = 1
    pool = list(range(cards))
    found, _ = ts.search(w, [2, 5], pool, **HOW)
    assert {t[1] for t in found} == {5} and all(2 in t[2] for t in found)
    assert found[0][0] == pytest.approx(_best(w, cards, [5], pool, (2,)), rel=1e-12)
    assert ts.search(w, [2], pool, **HOW)[0] == []
    # nor from a team given
    given = [(2, (1, 2, 3, 4, 5), (0,) * 5)]
    assert ts.search(w, [2], pool, **HOW, given=given)[0] == []


def test_a_search_with_nothing_to_choose_from_finds_nothing():
    w, cards, _ = world(31)
    given = [(1, (2, 3, 4, 5, 6), (0,) * 5)]
    assert ts.search(w, [1], [], **HOW, given=given) == ([], 0)
    assert ts.search(w, [], range(cards), **HOW, given=given) == ([], 0)
    assert ts.search(w, [1], range(cards), **{**HOW, "room": 0}) == ([], 0)


def test_no_legal_team_is_no_team():
    w, _cards, _ = world(31)
    pool = [0, 1, 2, 3, 12]  # 0 and 12 are one holomem's
    assert ts.search(w, [5], pool, **HOW)[0] == []
    assert ts.search(w, [11], range(12), **HOW)[0] == []  # a leader without a board


def test_a_search_starts_from_the_teams_given():
    w, cards, _ = world(33)
    leader, m = 1, (2, 3, 4, 5, 6)
    first = ts.settled(w, leader, m)
    found, _ = ts.search(
        w, [1], range(cards), **{**HOW, "starts": 0, "kicks": 0}, given=[(leader, m, first[1])]
    )
    assert found[0][0] >= first[0]


@pytest.mark.parametrize("seed", range(40, 46))
def test_the_best_change_of_a_team_found_is_found_too(seed):
    """Of the teams a member's change makes from one of the best found, the best one is among those
    found when it is worth more than the team it comes from."""
    w, cards, _ = world(seed, cards=40, holomems=20)
    rows, _ = ts.search(w, [1, 21], range(cards), **{**HOW, "starts": 1, "kicks": 1, "room": 64})
    found = {(leader, m) for _v, leader, m, _k in rows}
    for value, leader, m, level in rows[:24]:
        tries = [
            (leader, (*m[:a], card, *m[a + 1 :]), (*level[:a], k, *level[a + 1 :]))
            for a, card, k in itertools.product(range(5), range(cards), range(ts.LEVELS))
            if w.card[card].chr not in {w.card[i].chr for i in (*m[:a], *m[a + 1 :])}
        ]
        values = ts.evaluate(w, tries)[0]
        best = max(range(len(tries)), key=values.__getitem__)
        assert values[best] <= value + 1e-6 or (leader, tuple(sorted(tries[best][1]))) in found


@pytest.mark.parametrize("seed", [16, 17, 18, 19, 20])
def test_the_best_change_of_two_members_of_the_best_team_is_found_too(seed):
    """Each of the two with the cooldown nodes that are best for the pair: two cards that ask for
    different ones look worse than others while both are tried with the same."""
    w, cards, _ = world(seed, cards=30, holomems=15)
    rows, _ = ts.search(w, [1], range(cards), **{**HOW, "starts": 1, "kicks": 1, "room": 64})
    _value, leader, m, level = rows[0]
    tries = []
    for a, b in itertools.combinations(range(5), 2):
        rest = {w.card[m[i]].chr for i in range(5) if i not in (a, b)}
        some = [c for c in range(cards) if w.card[c].chr not in rest and c not in m]
        for x, y in itertools.product(some, some):
            if w.card[x].chr == w.card[y].chr:
                continue
            for i, j in itertools.product(range(ts.LEVELS), range(ts.LEVELS)):
                team, nodes = list(m), list(level)
                team[a], team[b], nodes[a], nodes[b] = x, y, i, j
                tries.append((leader, tuple(team), tuple(nodes)))
    values = ts.evaluate(w, tries)[0]
    best = max(range(len(tries)), key=values.__getitem__)
    assert (leader, tuple(sorted(tries[best][1]))) in {(lead, team) for _v, lead, team, _k in rows}


@pytest.mark.parametrize("room", [4, 6, 64])
def test_every_leader_has_her_best_team_among_those_found(room):
    """However many teams of the others are better than it."""
    w, cards, _ = world(35)
    leaders = [1, 2, 3, 13]
    rows, _ = ts.search(w, leaders, range(cards), **{**HOW, "room": room})
    values = [v for v, *_ in rows]
    assert values == sorted(values, reverse=True) and len({r[1:3] for r in rows}) == len(rows) <= room
    assert {leader for _v, leader, _m, _k in rows} == set(leaders)
    whole, _ = ts.search(w, leaders, range(cards), **{**HOW, "room": 256})
    assert rows[0] == whole[0]


def test_a_set_stop_ends_the_search():
    w, cards, _ = world(34, cards=60, holomems=40, notes=900)
    stop = ctypes.c_int(0)
    timer = threading.Timer(0.2, lambda: setattr(stop, "value", 1))
    t = time.perf_counter()
    timer.start()
    ts.search(w, [0], range(cards), **{**HOW, "kicks": 10**6}, stop=stop)
    assert time.perf_counter() - t < 10


# ---------------------------------------------------------------- one board
def _arm(near, points, worth, cooldown, top):
    """`hd_board_arm` over the nodes in their order: `best[k][p]` and the nodes behind each."""
    n = len(points)
    prev = [[j for j in near[i] if j < i] for i in range(n)]
    start = np.cumsum([0] + [len(p) for p in prev]).astype(np.int32)
    flat = np.array([j for p in prev for j in p] or [0], np.int32)
    last = np.array([max(near[i], default=i) for i in range(n)], np.int32)
    best = np.empty((ts.LEVELS, top + 1))
    low, high = (np.zeros((ts.LEVELS, top + 1), np.uint64) for _ in range(2))
    arrays = (
        np.array(points, np.int32),
        np.array(worth, float),
        np.array(cooldown, np.int32),
        start,
        flat,
        last,
    )
    failed = ts.load().hd_board_arm(
        n, *(a.ctypes.data for a in arrays), top, best.ctypes.data, low.ctypes.data, high.ctypes.data
    )
    assert not failed
    return best, low


@pytest.mark.parametrize("seed", range(8))
def test_a_board_curve_is_the_best_connected_purchase(seed):
    rng = random.Random(seed)
    n, top = 11, 14
    near = [set() for _ in range(n)]
    for i in range(1, n):  # a tree with some loops, the root first
        for j in {rng.randrange(max(0, i - 4), i), *([rng.randrange(i)] if rng.random() < 0.3 else [])}:
            near[i].add(j)
            near[j].add(i)
    points = [0] + [rng.randint(1, 4) for _ in range(n - 1)]
    worth = [0.0] + [round(rng.uniform(-3, 9), 2) for _ in range(n - 1)]
    cooldown = [0] + [int(rng.random() < 0.3) for _ in range(n - 1)]
    best, low = _arm(near, points, worth, cooldown, top)
    expected = np.full((ts.LEVELS, top + 1), ts.NONE)
    for bits in range(1, 1 << n, 2):  # node 0 is always bought
        nodes = [i for i in range(n) if bits >> i & 1]
        seen, todo = {0}, [0]
        while todo:
            for j in near[todo.pop()]:
                if bits >> j & 1 and j not in seen:
                    seen.add(j)
                    todo.append(j)
        p, k = sum(points[i] for i in nodes), sum(cooldown[i] for i in nodes)
        if len(seen) == len(nodes) and p <= top and k < ts.LEVELS:
            expected[k, p] = max(expected[k, p], math.fsum(worth[i] for i in nodes))
    np.testing.assert_allclose(np.where(best < -1e17, ts.NONE, best), expected, atol=1e-9)
    for k, p in zip(*np.nonzero(best > -1e17)):
        nodes = [i for i in range(n) if int(low[k, p]) >> i & 1]
        assert sum(points[i] for i in nodes) == p and sum(cooldown[i] for i in nodes) == k
        assert math.fsum(worth[i] for i in nodes) == pytest.approx(best[k, p])


def test_two_arms_share_one_budget():
    rng = np.random.default_rng(3)
    top = 40
    a, b = (np.where(rng.random(top + 1) < 0.2, ts.NONE, rng.random(top + 1) * 100) for _ in range(2))
    out, cut = np.empty(top + 1), np.zeros(top + 1, np.int32)
    ts.load().hd_board_join(top, a.ctypes.data, b.ctypes.data, out.ctypes.data, cut.ctypes.data)
    for p in range(top + 1):
        assert out[p] == max(a[q] + b[p - q] for q in range(p + 1)) == a[cut[p]] + b[p - cut[p]]


def test_a_sweep_too_wide_is_refused():
    """A star of a hub's many leaves keeps them all open: the kernel says so instead of an answer."""
    n = 40
    near = [set(range(1, n - 1))] + [{0, n - 1} for _ in range(n - 2)] + [set(range(1, n - 1))]
    with pytest.raises(AssertionError):
        _arm(near, [0] + [1] * (n - 1), [0.0] + [1.0] * (n - 1), [0] * n, 5)
