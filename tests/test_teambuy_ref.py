"""Each piece of the purchase from tables (`teambuy.c`) against a reference written from its description
(`tests/support/teambuy_ref.py`), on arms and teams drawn at random. No game data.

`pytest -m slow tests/test_teambuy_ref.py` draws many more cases, from other fixed seeds."""

from __future__ import annotations

import itertools
import math
import random
import shutil

import numpy as np
import pytest

from tests.support import teambuy_pieces as pieces
from tests.support import teambuy_ref as ref

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the test library")
cases = pytest.importorskip("tests.support.teambuy_cases")
tb = pieces.tb


def drawn(few: int, many: int, parts: int = 4):
    """Seeds of the short battery, and of the long one in parts that can run at once."""
    size = many // parts
    slow = [
        pytest.param(range(10**6 + k * size, 10**6 + (k + 1) * size), id=f"long-{k}", marks=pytest.mark.slow)
        for k in range(parts)
    ]
    return pytest.mark.parametrize("seeds", [pytest.param(range(few), id="short"), *slow])


def _same(got: np.ndarray, want: np.ndarray) -> bool:
    return bool((np.where(got < ref.NO / 2, ref.NO, got) == want).all())


@drawn(200, 8000)
def test_an_arm_s_table(seeds):
    """Every count and points of arms with nodes that must and cannot be bought, float for float."""
    for seed in seeds:
        rng = random.Random(seed)
        prev = cases.shape(rng, 1, 9)
        n, classes = len(prev), rng.randint(1, 3)
        socket = rng.choice([-1, *range(1, n)]) if n > 1 else -1
        points = [0, *(rng.randint(1, 5) for _ in range(1, n))]
        counts = [0, *(int(rng.random() < 0.3) for _ in range(1, n))]
        base = np.array([0.0, *(rng.uniform(-5, 300) for _ in range(1, n))])
        root, own = (
            cases.lifts(rng, n, classes, 0.5),
            cases.lifts(rng, n, classes, 0.6 if socket > 0 else 1.0),
        )
        # no card is offered in a socket that cannot be bought
        must = [0, *(rng.choice([0] * 8 + [1, 1 if i == socket else 2]) for i in range(1, n))]
        top = max(0, sum(points) - rng.randint(0, 6))
        arm = tb.Arm(cases.sweep(prev), top, socket, points, counts, base, root, own, must)
        legal = set(ref.connected_sets(prev))
        for x, c in itertools.product(range(classes), repeat=2):
            worth, asked = ref.node_worth(base, root[x], own[c]), ref.must_with_socket(must, socket, own[c])
            want = ref.arm_table_by_sets(prev, top, points, counts, worth, asked)
            assert (ref.arm_table(prev, top, points, counts, worth, asked) == want).all()
            for k in range(want.shape[0]):
                got, _second = pieces.arm_table(arm, x, c, k)
                assert _same(got, want[k]), (seed, x, c, k)
                if want[k, top] < ref.NO / 2:
                    with pytest.raises(tb.Unread):
                        arm.nodes(x, c, k, top)
                    continue
                held = tuple(np.flatnonzero(arm.nodes(x, c, k, top)).tolist())
                spent = sum(points[i] for i in held)
                assert held in legal and ref.added(worth[i] for i in held) == want[k, top]
                # of the purchases worth that, one of the fewest points
                assert spent <= top and (not spent or want[k, spent - 1] < want[k, top])
                assert all(
                    (m != ref.MUST or i in held) and (m != ref.NEVER or i not in held)
                    for i, m in enumerate(asked)
                )


@drawn(60, 4000)
def test_the_second_amount_of_an_arm(seeds):
    for seed in seeds:
        rng = random.Random(seed)
        prev = cases.shape(rng, 2, 8)
        n, classes, rate = len(prev), rng.randint(1, 3), rng.uniform(0, 900)
        socket = rng.randint(1, n - 1)
        points = [0, *(rng.randint(1, 5) for _ in range(1, n))]
        first = (
            np.array([0.0, *(rng.uniform(0, 300) for _ in range(1, n))]),
            cases.lifts(rng, n, classes, 0.5),
            cases.lifts(rng, n, classes, 0.6),
        )
        more = (
            np.array([0.0, *(rng.choice([0, rng.uniform(0, 0.2)]) for _ in range(1, n))]),
            cases.lifts(rng, n, classes, 0.7) / 900,
            cases.lifts(rng, n, classes, 0.7) / 900,
        )
        none = [0] * n
        arm = tb.Arm(cases.sweep(prev), sum(points), socket, points, none, *first, none)
        arm.more(*more)
        for x, c in itertools.product(range(classes), repeat=2):
            second = ref.node_worth(more[0], more[1][x], more[2][c])
            alone = ref.node_worth(first[0], first[1][x], first[2][c])
            worth = (alone + (ref.F(rate) * second).astype(ref.F)).astype(ref.F)
            must = ref.must_with_socket(none, socket, abs(first[2][c]) + abs(more[2][c]))
            got, amount = pieces.arm_table(arm, x, c, 0, rate)
            assert _same(got, ref.arm_table(prev, arm.top, points, none, worth, must)[0]), (seed, x, c)
            bought = [
                (sum(points[i] for i in h), ref.added(worth[i] for i in h), ref.added(second[i] for i in h))
                for h in ref.connected_sets(prev)
                if all(m != ref.MUST or i in h for i, m in enumerate(must))
            ]
            for p in range(arm.top + 1):
                some = [float(s) for spent, v, s in bought if spent <= p and v == got[p]]
                assert not some or min(abs(s - float(amount[p])) for s in some) < 1e-6, (seed, x, c, p)


@pytest.mark.parametrize("fine", [False, True], ids=["wide", "around-the-margin"])
@drawn(60, 6000)
def test_the_green_list(seeds, fine):
    """The same purchases in the same order; `fine`: worths about as far apart as the least a purchase must add."""
    for seed in seeds:
        rng = random.Random(seed)
        prev = cases.shape(rng, 2, 9)
        n, classes = len(prev), rng.randint(1, 3)
        points = [0, *(rng.randint(1, 4) for _ in range(1, n))]
        units = [0, *(rng.randint(0, 5) for _ in range(1, n))]
        some = (2e-5, 6e-5, 1e-4, 1.3e-4, 0.0, 1.0) if fine else (0.0, 10.0, 20.0, rng.uniform(0, 200))
        base = np.array(
            [0.0, *(rng.choice([*some, some[-1] if fine else rng.uniform(0, 200)]) for _ in range(1, n))]
        )
        root = cases.lifts(rng, n, classes, 1.0 if fine else 0.5)
        mark = [0] * n
        for bit, i in enumerate(rng.sample(range(1, n), min(n - 1, rng.randint(0, 3)))):
            mark[i] = 1 << bit
        must = [0, *(int(rng.random() < 0.08) for _ in range(1, n))]
        top = max(0, sum(points) - rng.randint(0, 5))
        arm = tb.Green(cases.sweep(prev), top, points, units, base, root, mark, must)
        for x in range(classes):
            worth = ref.node_worth(base, root[x], 0 * root[x])
            best = ref.green_best(prev, top, points, units, worth, mark, must)
            assert (best == ref.green_best_by_sets(prev, top, points, units, worth, mark, must)).all()
            want = [(b.mark, b.points, b.units, b.value) for b in ref.green_list(best)]
            got = pieces.green_list(arm, x)
            rows = zip(
                got.held.tolist(), got.points.tolist(), got.units.tolist(), got.value.tolist(), strict=True
            )
            assert list(rows) == want, (seed, x)
            for entry, bits in enumerate(got.nodes.tolist()):
                held = [i for i in range(n) if bits >> i & 1]
                assert arm.nodes(x, entry) == bits
                assert want[entry] == (
                    sum(mark[i] for i in held),
                    sum(points[i] for i in held),
                    sum(units[i] for i in held),
                    float(ref.added(worth[i] for i in held)),
                )


@drawn(60, 1600)
def test_the_deal_of_the_cards(seeds):
    """Worth as much as the best deal; which of two equal ones it is may differ."""
    for seed in seeds:
        rng = random.Random(seed)
        slots = rng.choice([1, 2, 3, 4, 6, 12, 30] if seed < 10**6 else [1, 3, 4, 12, 30, 60, 96])
        classes = rng.choice([2, 3, 5, 12, 40]) if slots > 4 else rng.randint(2, 4)
        stock = [0, *(rng.randint(0, 3) for _ in range(classes - 1))]
        worth = np.zeros((slots, classes))
        for s, c in itertools.product(range(slots), range(1, classes)):
            worth[s, c] = rng.choice(
                [-1e18, rng.uniform(-50, 900), rng.uniform(-50, 900), 100.0 * rng.randint(0, 5)]
            )
        best, _deal = ref.best_deal(worth, stock)
        if slots <= 4:
            assert ref.best_deal_of_all(worth, stock) == pytest.approx(best, abs=1e-6)
        got = pieces.assign(worth, stock)[0].tolist()
        assert all(got.count(c) <= stock[c] for c in range(1, classes)), seed
        assert math.fsum(worth[s, c] for s, c in enumerate(got)) == pytest.approx(best, abs=1e-6), seed


def _priced(seed: int, toy: ref.ToyTeam, unit: float | None = None):
    """A team with cards, cooldown nodes, prices and a rate of its red arms drawn; None when a board holds none."""
    rng = random.Random(-seed - 1)
    given = cases.dealt(toy, rng)
    if given is None:
        return None
    price = rng.choice([0.0, 60.0, rng.uniform(0, 9000)]) if unit is None else unit
    part, bonus, rate = (
        rng.choice([1.0, rng.random()]),
        rng.uniform(0, 0.1),
        rng.choice([0.0, rng.uniform(200, 3000)]),
    )
    team, arms = cases.built(toy)
    for held in arms:
        if "R" in held:
            pieces.arm_table(held["R"], 0, 0, 0, rate)
    return team, *given, ref.Prices(price, part, 4400.0, bonus), rate, rng


@drawn(150, 6000)
def test_a_board_at_given_prices(seeds):
    for seed in seeds:
        toy = cases.toy_team(seed)
        if (given := _priced(seed, toy)) is None:
            continue
        team, cards, counts, prices, rate, rng = given
        at, asked = cases.place(toy, counts), cases.as_kernel(cards)
        for b, sets in itertools.product(range(len(toy.boards)), (255, rng.randint(1, 255))):
            allowed = [m for m in range(8) if sets >> m & 1]
            want = ref.toy_board_worth(toy, b, cards[b], counts[b], at, prices, allowed, rate)
            told = pieces.Prices(prices.unit, prices.part, prices.power, prices.bonus)
            got = pieces.board_worth(team, b, asked[b], counts, told, sets)
            if want is None:
                assert got < ref.NO / 2, (seed, b, sets)
            else:
                assert got == pytest.approx(want, rel=2e-6, abs=0.05), (seed, b, sets)


@drawn(80, 4000)
def test_the_generation_nodes_of_all_the_boards(seeds):
    """With units to spare, the sets chosen are worth as much as the best choice for all the boards at once."""
    for seed in seeds:
        toy = cases.toy_team(seed, boards=4, units=200)
        if toy.groups is None or (given := _priced(seed, toy, unit=0.0)) is None:
            continue
        team, cards, counts, prices, rate, _rng = given
        at, groups, boards = cases.place(toy, counts), toy.groups, range(len(toy.boards))
        worth = [
            [
                ref.toy_board_worth(toy, b, cards[b], counts[b], at, prices, [m], rate, by_w=True)
                for m in range(8)
            ]
            for b in boards
        ]

        def total(marks, worth=worth, toy=toy, groups=groups, power=prices.power):
            raised = (
                w * min(sum(groups[b][m][g] for b, m in enumerate(marks)), toy.group_cap)
                for g, w in enumerate(toy.group_worth)
            )
            return sum(worth[b][m] for b, m in enumerate(marks)) + ref.UNIT / power * sum(raised)

        there = [[m for m in range(8) if worth[b][m] is not None] for b in boards]
        got = pieces.points(
            team, cases.as_kernel(cards), counts, pieces.Prices(0.0, prices.part, 4400.0, prices.bonus)
        )
        assert got is not None, seed
        chosen = [
            max((m for m in there[b] if int(got.sets[b]) >> m & 1), key=lambda m: worth[b][m]) for b in boards
        ]
        assert total(chosen) == pytest.approx(max(map(total, itertools.product(*there))), abs=0.5), seed


@pytest.mark.parametrize("cards_given", [True, False], ids=["cards-given", "whole"])
@drawn(150, 4000, parts=8)
def test_a_team_s_purchase_is_legal_worth_what_it_says_and_never_above_the_best(seeds, cards_given):
    """It is a search: it may end below the best of every legal purchase, never above it. There is a plan when,
    and only when, a legal purchase exists."""
    for seed in seeds:
        toy = cases.toy_team(seed)
        if cards_given:
            if (given := _priced(seed, toy)) is None:
                continue
            team, cards, counts, prices, _rate, _rng = given
            best = ref.toy_best(toy, cards, counts)
            told = pieces.Prices(prices.unit, prices.part, prices.power, prices.bonus)
            got = pieces.points(team, cases.as_kernel(cards), counts, told, whole=True)
            plan, arms = None if got is None else got.plan, team.held[0]
        else:
            team, arms = cases.built(toy)
            best = ref.toy_best(toy)
            plan = tb.buy(team, 1.1 * toy.p0, cases.begin(toy))
        assert (plan is None) == (best is None), seed
        if plan is None or best is None:
            continue
        worth = cases.read_again(toy, arms, plan)
        assert plan.value == pytest.approx(worth, abs=2), seed
        assert worth <= best + 1e-3, seed


@pytest.mark.parametrize("seed", [1003473, 3007924, 3011467, 3019322])
def test_two_purchases_worth_the_same_leave_the_units_that_fit(seed):
    """Sets of generation nodes that raise the members alike and ask for different units."""
    toy = cases.toy_team(seed)
    team, arms = cases.built(toy)
    plan = tb.buy(team, 1.1 * toy.p0, cases.begin(toy))
    assert sum(plan.q[: team.nb]) <= toy.units
    assert plan.value == pytest.approx(cases.read_again(toy, arms, plan), abs=2)


@pytest.mark.parametrize(("singers", "bought"), [(tb.SINGERS, True), (tb.SINGERS + 1, False)])
def test_the_most_boards_that_sing(singers, bought):
    rng = random.Random(1)
    toy = cases.toy_team(0, boards=1)
    toy.boards = [[cases.toy_arm(rng, a, 3, False, False) for a in "GY"] for _ in range(singers)]
    toy.budgets, toy.digit, toy.stock, toy.units = [12] * singers, [-1] * singers, [0, 2, 2], 60
    toy.w, toy.slope, toy.groups, toy.group_worth = np.ones(1), np.zeros(1), None, ()
    team, _arms = cases.built(toy)
    assert (tb.buy(team, 1.1 * toy.p0, [0] * singers) is not None) is bought


@pytest.mark.parametrize(
    ("change", "past"),
    [
        ("nb", tb.BOARDS + 1),
        ("nc", tb.CLASSES + 1),
        ("ng", tb.GENS + 1),
        ("digits", tb.DIGITS + 1),
        ("budget", tb.POINTS),
        ("group_step", 900.0 / tb.PLACES),
    ],
)
def test_a_team_past_a_bound_is_refused(change, past):
    toy = cases.toy_team(3)
    team, _arms = cases.built(toy)
    assert tb.buy(team, 1.1 * toy.p0, cases.begin(toy)) is not None
    setattr(team.b[0] if change == "budget" else team, change, past)
    assert tb.buy(team, 1.1 * toy.p0, cases.begin(toy)) is None
