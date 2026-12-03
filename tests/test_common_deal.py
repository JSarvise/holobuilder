"""The common deal (`hbuilder.domain.common_deal.solve`) on small synthetic problems, against
every deal enumerated: each card group used at most its capacity, each socket at most once; with
no cap binding the deal is the maximum-weight matching; with caps its capped linear value is
never above the best enumerated one, which is never above the bound it reports."""

from __future__ import annotations

import itertools
import random

import pytest

from hbuilder.domain.common_deal import DealContext, DealProblem, solve, worth


def _problem(n_rows, groups, plain, lift, contexts, base=None, unit=1.0):
    rows = tuple((f"chr-0000{1 + i // 2}", f"S-00{1 + i % 2}") for i in range(n_rows))
    covered = tuple(tuple(("Y-001",) for _ in groups) for _ in rows)
    return DealProblem(
        rows=rows,
        groups=tuple(
            (((0, 0),), 500, tuple(f"card-{j}-{u}" for u in range(cap))) for j, cap in enumerate(groups)
        ),
        plain=tuple(tuple(r) for r in plain),
        lift=tuple(tuple(cell for cell in r) for r in lift),
        covered=covered,
        base=dict(base or {}),
        contexts=tuple(contexts),
        unit=unit,
        incumbent={},
    )


def _all_matchings(n_rows, caps):
    """Every `row -> group` map (a row may stay empty) within the groups' capacities."""
    choices = [None, *range(len(caps))]
    for combo in itertools.product(choices, repeat=n_rows):
        used = [0] * len(caps)
        ok = True
        for j in combo:
            if j is not None:
                used[j] += 1
                if used[j] > caps[j]:
                    ok = False
                    break
        if ok:
            yield {i: j for i, j in enumerate(combo) if j is not None}


def _matched_of(problem, deal):
    group_of = {card: j for j, g in enumerate(problem.groups) for card in g[2]}
    row_of = {r: i for i, r in enumerate(problem.rows)}
    return {row_of[key]: group_of[card] for key, card in deal.items()}


def _check_legal(problem, deal):
    cards = list(deal.values())
    assert len(cards) == len(set(cards))
    assert set(deal) <= set(problem.rows)


def test_without_yellows_the_deal_is_the_maximum_weight_matching():
    rng = random.Random(7)
    for _ in range(30):
        n, caps = 4, [1, 2, 1]
        plain = [[rng.choice([0.0, rng.uniform(1, 10)]) for _ in caps] for _ in range(n)]
        lift = [[{} for _ in caps] for _ in range(n)]
        problem = _problem(n, caps, plain, lift, [])
        got = solve(problem)
        _check_legal(problem, got.deal)
        best = max(sum(plain[i][j] for i, j in m.items()) for m in _all_matchings(n, caps))
        assert got.worth == pytest.approx(best)
        assert worth(problem, _matched_of(problem, got.deal)) == pytest.approx(got.worth)
        assert got.bound == pytest.approx(best)


def test_with_caps_the_deal_is_within_the_bound_and_never_above_the_best():
    rng = random.Random(11)
    hits = 0
    for trial in range(40):
        n, caps = 4, [1, 1, 2]
        plain = [[rng.uniform(0, 4) for _ in caps] for _ in range(n)]
        # rows 0-1 are holomem 1's sockets, rows 2-3 holomem 2's: yellow lifts on their solo yellows
        lift = [[{"solo": rng.choice([0.0, rng.uniform(5, 60)])} for _ in caps] for _ in range(n)]
        contexts = [
            DealContext(singers=frozenset({"chr-00001"}), scope="solo", share=rng.uniform(0.1, 1)),
            DealContext(singers=frozenset({"chr-00002"}), scope="solo", share=rng.uniform(0.1, 1)),
        ]
        base = {("chr-00001", "solo"): rng.uniform(40, 95), ("chr-00002", "solo"): rng.uniform(40, 95)}
        problem = _problem(n, caps, plain, lift, contexts, base=base, unit=rng.uniform(0.05, 0.3))
        got = solve(problem)
        _check_legal(problem, got.deal)
        best = max(worth(problem, m) for m in _all_matchings(n, caps))
        assert got.worth <= best + 1e-9
        assert best <= got.bound + 1e-9
        assert worth(problem, _matched_of(problem, got.deal)) == pytest.approx(got.worth)
        hits += got.worth >= best - 1e-9
    # the bisection and the single moves reach the enumerated optimum on most of these (32 of
    # 40 when written): a local optimum, not a proof, which is why every deal is judged exactly
    assert hits >= 30, hits


def test_a_group_context_caps_the_sum_over_its_singers():
    """Two singers of one group song share one cap: once it is met, a second yellow card on the
    other singer's socket is worth nothing, and the deal takes a card that pays elsewhere."""
    n, caps = 4, [1, 1]
    plain = [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 3.0]]
    lift = [[{"group": 30.0}, {}], [{}, {}], [{"group": 30.0}, {}], [{}, {}]]
    contexts = [DealContext(singers=frozenset({"chr-00001", "chr-00002"}), scope="group", share=1.0)]
    base = {("chr-00001", "group"): 40.0, ("chr-00002", "group"): 40.0}  # room 20 permil
    problem = _problem(n, caps, plain, lift, contexts, base=base, unit=1.0)
    got = solve(problem)
    best = max(worth(problem, m) for m in _all_matchings(n, caps))
    assert got.worth == pytest.approx(best) == pytest.approx(20.0 + 3.0)
    assert got.lifts == (30.0,) and got.rooms == (20.0,)


def test_the_adaptive_head_finds_the_n_best_whenever_the_ratio_bound_holds():
    """`common_board.adaptive_head`: with every candidate's value at most its estimate times
    (1 + ratio), the n best among all the candidates are among those it solved; it stops early
    when the estimates fall far enough below, and never solves fewer than `minimum`."""
    from hbuilder.solver.common_board import adaptive_head

    rng = random.Random(3)
    for _ in range(200):
        m = rng.randint(5, 80)
        estimates = [rng.uniform(1.0, 2.0) for _ in range(m)]
        ratio = rng.uniform(-0.02, 0.01)
        # each value within its bound, some far below it
        values = [e * (1 + ratio) * (1 - rng.choice([0.0, rng.uniform(0, 0.05)])) for e in estimates]
        asked: list[int] = []

        def solve(chunk, asked=asked, values=values):
            asked.extend(chunk)
            return [values[i] for i in chunk]

        n = rng.randint(1, 10)
        minimum = rng.randint(n, n + 5)
        got = adaptive_head(estimates, solve, n, ratio, minimum=minimum, batch=rng.randint(1, 8))
        assert len(asked) == len(set(asked)) == len(got)
        assert len(got) >= min(m, minimum)
        best = sorted(range(m), key=lambda i: -values[i])[:n]
        assert set(best) <= set(got)
    # a candidate far below the others' bound is never asked once the head is full
    estimates = [10.0] * 5 + [1.0] * 50
    got = adaptive_head(estimates, lambda c: [estimates[i] for i in c], 3, 0.0, minimum=5, batch=5)
    assert sorted(got) == [0, 1, 2, 3, 4]
