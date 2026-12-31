"""The common deal (`hbuilder.domain.common_deal.solve`) on small synthetic problems, against
every deal enumerated: each card group used at most its capacity, each socket at most once; with
no cap binding the deal is the maximum-weight matching; with caps its capped linear value is
never above the best enumerated one, which is never above the bound it reports."""

from __future__ import annotations

import dataclasses
import itertools
import random

import pytest

from hbuilder.domain import common_deal
from hbuilder.domain.common_deal import (
    INCUMBENT_TIE,
    DealContext,
    DealProblem,
    _joint_matching_class,
    improve,
    solve,
    worth,
)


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


def test_a_context_without_room_is_bisected_until_its_bound_is_near_the_value():
    """The song's cap is already met by the bought nodes, so a yellow card adds nothing: the context's
    multiplier falls round after round and the bound falls with it to what the deal is worth."""
    plain = [[0.0, 2.0], [0.0, 0.0], [0.0, 3.0], [0.0, 0.0]]
    lift = [[{"solo": 50.0}, {}], [{"solo": 40.0}, {}], [{}, {}], [{}, {}]]
    contexts = [DealContext(singers=frozenset({"chr-00001"}), scope="solo", share=1.0)]
    problem = _problem(4, [2, 2], plain, lift, contexts, base={("chr-00001", "solo"): 100.0})
    got = solve(problem)
    assert got.rooms == (0.0,)
    assert got.worth == pytest.approx(5.0)
    assert got.rounds > 1
    assert got.worth <= got.bound <= 1.05 * got.worth
    # the two yellow cards are worth nothing: neither is placed
    assert got.lifts == (0.0,) and len(got.deal) == 2


def test_a_context_that_binds_only_once_anothers_multiplier_has_fallen_is_bisected_too():
    """One card pays in either of two songs. The first takes it at its whole value and has no room
    for it; as its multiplier falls the card goes to the second, which has no more room. Were the
    second's multiplier to stay at 1, the bound could not be under that card's whole value there."""
    plain = [[0.0], [0.0], [0.0], [0.0]]
    lift = [[{"solo": 60.0}], [{}], [{"solo": 50.0}], [{}]]
    contexts = [
        DealContext(singers=frozenset({"chr-00001"}), scope="solo", share=0.5),
        DealContext(singers=frozenset({"chr-00002"}), scope="solo", share=0.5),
    ]
    base = {("chr-00001", "solo"): 99.0, ("chr-00002", "solo"): 99.0}
    got = solve(_problem(4, [1], plain, lift, contexts, base=base))
    assert got.worth == pytest.approx(0.5)
    assert got.worth < got.bound < 0.5 * 50.0


def test_the_polish_leaves_no_worthless_card_in_a_socket_the_account_has_empty():
    """Two cards share a song's room: either fills it, so one is worth nothing beside the other. The
    polish takes one out, unless the account has a card in both sockets."""
    plain = [[0.0], [0.0]]
    lift = [[{"solo": 30.0}], [{"solo": 30.0}]]
    contexts = [DealContext(singers=frozenset({"chr-00001"}), scope="solo", share=1.0)]
    problem = _problem(2, [2], plain, lift, contexts, base={("chr-00001", "solo"): 80.0})
    both = {0: 0, 1: 0}
    kept = improve(problem, both)
    assert len(kept) == 1 and worth(problem, kept) == worth(problem, both) == 20.0
    held = dataclasses.replace(problem, incumbent={problem.rows[0]: "card-0-0"})
    assert improve(held, both) == {0: 0}
    held = dataclasses.replace(problem, incumbent=dict(zip(problem.rows, ("card-0-0", "card-0-1"))))
    assert improve(held, both) == both


def test_the_deal_is_never_worth_less_than_the_uncapped_matching_polished():
    rng = random.Random(23)
    for _ in range(60):
        n, caps = 6, [2, 1, 2]
        plain = [[rng.choice([0.0, rng.uniform(0, 4)]) for _ in caps] for _ in range(n)]
        lift = [[{"solo": rng.choice([0.0, rng.uniform(5, 60)])} for _ in caps] for _ in range(n)]
        contexts = [
            DealContext(singers=frozenset({f"chr-0000{c}"}), scope="solo", share=rng.uniform(0.1, 1))
            for c in (1, 2, 3)
        ]
        base = {(f"chr-0000{c}", "solo"): rng.uniform(40, 100) for c in (1, 2, 3)}
        problem = _problem(n, caps, plain, lift, contexts, base=base, unit=rng.uniform(0.05, 0.3))
        assert solve(problem).worth >= solve(problem, rounds=1).worth - 1e-9


def _uncapped_weights(problem):
    """The first round's weights, summed as `unit * sum(share * lift)` on top of the plain value: a sum in
    another order rounds otherwise and can settle a tie on another matching."""
    weights = []
    for i, (chr_id, socket) in enumerate(problem.rows):
        own = problem.incumbent.get((chr_id, socket))
        row = []
        for j, (_offsets, _permil, ids) in enumerate(problem.groups):
            up = problem.lift[i][j]
            scale = {s: sum(c.share for c in problem.contexts if c.pays(chr_id, s)) for s in up}
            w = problem.plain[i][j] + problem.unit * sum(scale[s] * p for s, p in up.items())
            row.append(w * (1.0 + INCUMBENT_TIE) if own in ids and w > 0 else w)
        weights.append(row)
    return weights


def _uncapped_polished(problem):
    """The deal of the first round alone."""
    weights = _uncapped_weights(problem)
    matched = _joint_matching_class()(weights, [len(g[2]) for g in problem.groups]).assignment()
    return improve(problem, {i: j for i, j in matched.items() if weights[i][j] > 0})


def _tied(chrs, cells, contexts, base, unit, incumbent=None):
    """A problem of one-card groups: `chrs` each socket's holomem, a cell `(plain, {scope: permil})`."""
    rows = tuple((f"chr-{c}", f"S-{i:03}") for i, c in enumerate(chrs))
    return DealProblem(
        rows=rows,
        groups=tuple((((0, 0),), 500, (f"card-{j}",)) for j in range(len(cells[0]))),
        plain=tuple(tuple(plain for plain, _up in row) for row in cells),
        lift=tuple(tuple(up for _plain, up in row) for row in cells),
        covered=tuple(tuple(("Y-001",) for _ in row) for row in cells),
        base={(f"chr-{c}", s): v for (c, s), v in base.items()},
        contexts=tuple(
            DealContext(frozenset(f"chr-{c}" for c in who), s, share) for who, s, share in contexts
        ),
        unit=unit,
        incumbent={rows[i]: f"card-{j}" for i, j in (incumbent or {}).items()},
    )


def test_a_tie_of_the_first_round_is_settled_by_the_weights_own_rounding():
    """Five sockets and four cards whose weights tie up to the last bit: the polish of one of the tied
    matchings ends at 2602.0, of the other at 2598.7."""

    def cell(plain=0.0, solo=0, group=0, cast=0):
        return plain, {s: p for s, p in (("solo", solo), ("group", group), ("all", cast)) if p}

    cells = [
        [cell(), cell(), cell(), cell(646.7)],
        [cell(), cell(636.15, 20, 0, 5), cell(610.4, 0, 0, 40), cell(611.4, 0, 0, 40)],
        [cell(), cell(636.8, 0, 40), cell(626.9, 0, 40, 10), cell()],
        [cell(639.45, 20, 5), cell(), cell(), cell(627.9, 40, 10)],
        [cell(648.525, 5), cell(647.7, 0, 10), cell(), cell()],
    ]
    contexts = [
        ("ABCD", "group", 0.1),
        ("", "all", 0.3),
        ("C", "solo", 0.15),
        ("D", "solo", 0.15),
        ("A", "solo", 0.3),
    ]
    problem = _tied("BCCDD", cells, contexts, {("A", "all"): 55, ("C", "solo"): 100}, 3.3)
    assert worth(problem, _uncapped_polished(problem)) == pytest.approx(2602.0)
    assert solve(problem).worth == pytest.approx(2602.0)


def test_the_deal_is_never_worth_less_than_the_first_round_alone_where_weights_tie(monkeypatch):
    """Every cell's weight is one of three, so most matchings tie and only the rounding tells them apart:
    the first round is given those weights to the last bit, and no deal ends below its polish."""
    kernel, given = _joint_matching_class(), []

    def recorded(weights, caps):
        given.append([list(row) for row in weights])
        return kernel(weights, caps)

    monkeypatch.setattr(common_deal, "_joint_matching_class", lambda: recorded)
    # the weights are read off the Python's matching: the compiled deal has its own
    monkeypatch.setattr(common_deal, "DEAL_KERNEL", None)
    monkeypatch.setenv(common_deal.DEAL_KERNEL_ENV, "")
    rng = random.Random(5)
    for _ in range(400):
        shares = {("ABC", "group"): 0.1, ("", "all"): 0.3, ("A", "solo"): 0.15, ("B", "solo"): 0.3}
        contexts = [(who, s, share) for (who, s), share in shares.items()]
        chrs = [rng.choice("ABC") for _ in range(5)]
        unit = rng.choice([0.7, 1.1, 3.3])
        cells = []
        for c in chrs:
            row = []
            for _ in range(4):
                up = {s: rng.choice([5, 10, 20, 40]) for s in ("solo", "group", "all") if rng.random() < 0.5}
                paid = sum(
                    v * p
                    for (who, s), v in shares.items()
                    for q, p in up.items()
                    if q == s and (s == "all" or c in who)
                )
                row.append((rng.choice([600.0, 646.7, 650.0]) - unit * paid, up))
            cells.append(row)
        base = {(c, s): rng.choice([0, 55, 80, 100]) for c in "ABC" for s in ("solo", "group", "all")}
        held = {i: j for i, j in enumerate(rng.sample(range(5), 5)) if j < 4 and rng.random() < 0.3}
        problem = _tied(chrs, cells, contexts, base, unit, held)
        given.clear()
        got = solve(problem)
        assert given == [_uncapped_weights(problem)]
        assert got.worth >= worth(problem, _uncapped_polished(problem)) - 1e-8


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
