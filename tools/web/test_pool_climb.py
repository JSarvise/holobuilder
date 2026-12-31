"""The pool's climb (`pool_climb`): a plan measured by several charts, its cooldown counts judged on
the pool and the purchases that hold them."""

import copy
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import joint_plan as jp
import pool_climb as pc
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "kernel"))
import test_pool_trial as pools  # noqa: E402


def pool(seed=5, yellow=()):
    """`PoolExact` over the charts of `test_pool_trial`'s random pool, with the song bonus terms
    `yellow` (`(slope, cap, {node: amount})`), and a plan's cards and nodes on it."""
    rng = random.Random(seed)
    shares, at, programs, layouts, _terms = pools._pool(rng, seed)
    sockets = {("socket", f"S-{i}"): i for i in range(pools.SOCKETS)}
    parts = []
    for share, program, layout in zip(shares, programs, layouts):
        ex = SimpleNamespace(**dict.fromkeys(pc_fields), chart=None, program=program, socket=sockets)
        ex.atlas = SimpleNamespace(
            sockets=tuple(sockets), cards={f"card-{c}": c for c in range(pools.CARDS)}, layout=layout
        )
        ex.index = {key: i for i, key in enumerate(program.keys)}
        ex.bought = lambda whole, ex=ex: pc.ee.ExactBoards.bought(ex, whole)
        ex.occupants = lambda deal, ex=ex: pc.ee.ExactBoards.occupants(ex, deal)
        parts.append((share, ex))
    it = pc.PoolExact(parts)
    if yellow:
        lead = it.lead.program.keys
        terms = [{"slope": s, "amounts": {lead[i]: a for i, a in amounts.items()}} for s, amounts in yellow]
        it.price_bonus(terms, 60.0)
    return it, {("socket", "S-0"): "card-3", ("socket", "S-4"): "card-1"}


pc_fields = "leaf team cfg tree_for budget_for team_chrs names cards template back kind by_kind kinds memo card_at".split()


def plan(it, bought):
    """The boards that hold the lead's nodes `bought`."""
    whole: dict = {}
    for (name, node), has in zip(it.lead.program.keys, bought):
        whole.setdefault(name, {"nodes": []})["nodes"] += [node] * has
    return whole


def test_a_plan_is_worth_the_charts_by_their_shares():
    it, deal = pool()
    assert len(it.parts) > 2 and abs(sum(w for w, _ex in it.parts) - 1.0) < 1e-12
    whole = plan(it, [1] * len(it.lead.program.keys))
    own = [ex.program.trial(ex.atlas.layout, ex.occupants(deal), ex.bought(whole)) for _w, ex in it.parts]
    with it.handle(whole, deal) as h:
        assert h.state[0] == sum(w * one.state[0] for (w, _ex), one in zip(it.parts, own))
        assert it.value_of(whole, deal) == h.state[0]
        for i in range(len(it.lead.program.keys)):
            total = 0.0
            for (w, _ex), one, at in zip(it.parts, own, it.at):
                # a node with no term on a chart moves the others' scores alone
                total += w * one.measure(nodes=[(at[i], 0)] if at[i] >= 0 else [])
            assert h.measure(nodes=[(i, 0)]) == total
    # the heaviest chart alone, as `PoolPolish.levels` reads it
    sub = copy.copy(it)
    sub.parts, sub.at = [(1.0, it.parts[0][1])], it.at[:1]
    assert sub.value_of(whole, deal) == own[0].state[0] and it.value_of(whole, deal) == h.state[0]


def test_a_plan_one_chart_cannot_score_is_not_scored():
    it, deal = pool()
    whole = plan(it, [1] * len(it.lead.program.keys))
    it.parts[1][1].program._uncertain = {0}
    assert it.handle(whole, deal).state is None and it.value_of(whole, deal) is None


@pytest.mark.parametrize("moves", [[(0, 0)], [(2, 1)], [(1, 0), (2, 1)], [(0, 1)], [(0, 0), (1, 0)]])
def test_the_song_bonus_of_a_swap_is_the_bought_plans(moves):
    """`measure` moves only the bonus terms of the nodes that change: it reads what a new handle on the
    nodes it leaves does, the cap reached or not."""
    yellow = [(3000.0, {0: 10.0, 1: 8.0, 3: 40.0}), (500.0, {1: 8.0, 2: 30.0})]
    bonuses = set()
    before = [1, 1, 0]
    for seed in range(5, 9):
        it, deal = pool(seed, yellow)
        rest = [1] * (len(it.lead.program.keys) - 3)
        after = list(before)
        for i, b in moves:
            after[i] = b
        with it.handle(plan(it, before + rest), deal) as h, it.handle(plan(it, after + rest), deal) as then:
            charts = 0.0
            for (w, _ex), one, at in zip(it.parts, h.handles, it.at):
                charts += w * one.measure(nodes=[(at[i], b) for i, b in moves if at[i] >= 0])
            assert h.measure(nodes=moves) - charts == pytest.approx(then.trial.bonus)
            bonuses.add(then.trial.bonus - h.trial.bonus)
    assert any(bonuses) == (moves != [(0, 1)])


def counted(small, big, held=(1, 0)):
    """`PoolCounts` of two members whose vectors the sample puts at `small` and the pool at `big`."""
    static = SimpleNamespace(boards={"a": {"cds": ["a1", "a2"]}, "b": {"cds": ["b1"]}})
    whole = {
        "a": {"nodes": ["x", *[f"a{i + 1}" for i in range(held[0])]]},
        "b": {"nodes": ["y", *[f"b{i + 1}" for i in range(held[1])]]},
    }
    q = SimpleNamespace(plan=SimpleNamespace(act_chars=["b", "a", "c"]), exact=None, whole=whole)
    asked = []

    def vectors(q, static, tables, mult=None):
        asked.append(q)
        return ["a", "b"], dict(small if len(asked) == 1 else big)

    return q, static, vectors


def test_the_counts_are_worth_what_the_pool_adds_to_the_sample(monkeypatch):
    small = {(1, 0): 100.0, (2, 0): 130.0, (1, 1): 90.0}
    big = {(1, 0): 80.0, (2, 0): 60.0, (1, 1): 95.0}
    q, static, vectors = counted(small, big)
    monkeypatch.setattr(jp, "vectors", vectors)
    counts = pc.PoolCounts(q, static, [("chart", 1.0)])
    assert counts.chars == ["a", "b"]  # a member with no board there has no count
    # the plan's own vector moves nothing; the rest move by the pool's difference less the sample's
    assert counts.extra == {(1, 0): 0.0, (2, 0): -50.0, (1, 1): 25.0}
    assert counts.of(q.whole) == 0.0
    assert counts.of(q.whole, "a", 2) == -50.0 and counts.of(q.whole, "b", 1) == 25.0
    assert counts.at(("b", "a"), (1, 1)) == 25.0  # whatever order the members are asked in
    assert counts.of(q.whole, "a", 0) == 0.0  # a vector never screened is the sample's


def test_with_no_screen_the_counts_are_the_samples(monkeypatch):
    q, static, _vectors = counted({}, {})
    monkeypatch.setattr(jp, "vectors", lambda *a, **k: None)
    counts = pc.PoolCounts(q, static, [("chart", 1.0)])
    assert counts.of(q.whole) == 0.0 and counts.at(("a", "b"), (1, 0)) == 0.0


def buyer(monkeypatch, *, buildable):
    """A `q` whose fast planner builds only the cooldown counts in `buildable`, and what it was asked."""
    asked = []

    def solve(static, tables, warm=None, tries=0, without=None):
        want = tuple(sorted({lv[0] for lv in tables[c]}) for c in ("a", "b"))
        asked.append((want, warm is not None, tries))
        one = tuple(k[0] for k in want) if all(len(k) == 1 for k in want) else None
        return [(1.0, one)] if one in buildable else []

    q = SimpleNamespace(whole={"a": {"nodes": []}, "b": {"nodes": []}}, _solve=solve)
    monkeypatch.setattr(jp, "level", lambda static, c, nodes: (0, 0.0))
    return q, asked


FULL = {c: {(k, 0.0): float(k) for k in range(3)} for c in ("a", "b")}


def test_a_vector_that_cannot_be_bought_takes_no_place(monkeypatch):
    q, asked = buyer(monkeypatch, buildable={(1, 1), (1, 0), (0, 1)})
    worth = {(0, 0): 9.0, (2, 2): 8.0, (1, 1): 7.0, (2, 0): 6.0, (1, 0): 5.0, (0, 1): 4.0}
    monkeypatch.setattr(jp, "vectors", lambda *a, **k: (("a", "b"), worth))
    # best screened first, without the plan's own: the two that no pass builds are not of the `PINNED`
    assert [b for _v, b in jp._pinned_buys(q, None, FULL)] == [(1, 1), (1, 0)]
    # and those are tried from nothing too before they are given up
    assert [w for v, w, _t in asked if v == ([2], [2])] == [True, False]


def test_the_restarts_hold_the_plans_own_counts(monkeypatch):
    q, asked = buyer(monkeypatch, buildable={(0, 0)})
    assert jp._held_buys(q, None, FULL) == [(1.0, (0, 0))]
    assert asked == [(([0], [0]), True, jp.HELD_TRIES)]
