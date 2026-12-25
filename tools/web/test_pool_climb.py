"""The pool's climb (`pool_climb`): a plan measured by several charts, its cooldown counts judged on
the pool and the purchases that hold them."""

from types import SimpleNamespace

import joint_plan as jp
import pool_climb as pc
import pytest


class Chart:
    """A chart's trial handle: each node bought is worth its own amount there."""

    def __init__(self, worth, bought):
        self.worth, self.bought = worth, list(bought)
        self.state = (float(sum(w for w, b in zip(worth, bought) if b)), ())

    def measure(self, sockets=(), nodes=()):
        now = list(self.bought)
        for i, b in nodes:
            now[i] = 1 if b else 0
        return float(sum(w for w, b in zip(self.worth, now) if b))

    def close(self):
        pass


def pool(yellow=(), at=((0, 1, 2), (1, -1, 0))):
    """Two charts, 3 to 1, over three nodes; the second one lists them in another order and has no
    term for the second."""
    it = SimpleNamespace(parts=[(0.75, None), (0.25, None)], at=at, yellow=list(yellow))
    it.terms_of = {}
    for t, (_slope, _cap, amounts) in enumerate(yellow):
        for i, a in amounts:
            it.terms_of.setdefault(i, []).append((t, a))
    it.multipliers = lambda deal: [1.0, 2.0, 1.0]
    it.supplies = lambda bought, mult: pc.PoolExact.supplies(it, bought, mult)
    it.bonus_of = lambda supply: pc.PoolExact.bonus_of(it, supply)
    return it


def handle(it, bought):
    second = [0] * 2
    for i, j in enumerate(it.at[1]):
        if j >= 0:
            second[j] = bought[i]
    return pc.PoolHandle(it, [Chart([10, 20, 40], bought), Chart([4, 8], second)], bought, {})


def test_a_plan_is_worth_the_charts_by_their_shares():
    h = handle(pool(), [1, 1, 0])
    assert h.state[0] == 0.75 * 30 + 0.25 * 8
    # a node with no term on a chart moves the other's score alone
    assert h.measure(nodes=[(1, 0)]) == 0.75 * 10 + 0.25 * 8
    assert h.measure(nodes=[(2, 1)]) == 0.75 * 70 + 0.25 * 12


def test_a_plan_one_chart_cannot_score_is_not_scored():
    it = pool()
    one, two = Chart([10, 20, 40], [1, 0, 0]), Chart([4, 8], [0, 1])
    two.state = None
    assert pc.PoolHandle(it, [one, two], [1, 0, 0], {}).state is None


@pytest.mark.parametrize("moves", [[(0, 0)], [(2, 1)], [(1, 0), (2, 1)], [(0, 1)], [(0, 0), (1, 0)]])
def test_the_song_bonus_of_a_swap_is_the_bought_plans(moves):
    """`measure` moves only the bonus terms of the nodes that change: it reads what a new handle on the
    nodes it leaves does, the cap reached or not."""
    it = pool(yellow=[(3.0, 25.0, [(0, 10.0), (1, 8.0)]), (0.5, 100.0, [(1, 8.0), (2, 30.0)])])
    after = [1, 1, 0]
    for i, b in moves:
        after[i] = b
    assert handle(it, [1, 1, 0]).measure(nodes=moves) == pytest.approx(handle(it, after).state[0])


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
