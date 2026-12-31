"""The pieces of a team purchase one by one against every case of small ones, drawn: the test library reads them
as the purchase does. No game data."""

from __future__ import annotations

import itertools
import math
import random
import shutil

import numpy as np
import pytest

from tests.support import teambuy_pieces as pieces

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the test library")
selfcheck, tb = pytest.importorskip("selfcheck"), pieces.tb


def _bought(prev, counts, points, units):
    """Every legal set of nodes of an arm of `small_purchase`: a node asks for its earlier neighbour."""
    for bits in itertools.product((False, True), repeat=len(prev) - 1):
        held = np.array([True, *bits])
        if all(not h or not p or any(held[j] for j in p) for h, p in zip(held, prev, strict=True)):
            yield held


@pytest.mark.parametrize("seed", range(6))
def test_an_arm_s_table_is_the_best_of_every_legal_purchase(seed):
    team, *_ = selfcheck.small_purchase(seed)
    arm, prev, socket, points, units, base, root, own = team.held[0][0]["B"]
    for r, c, k in itertools.product(range(3), range(3), range(arm.counts + 1)):
        value, second = pieces.arm_table(arm, r, c, k)
        assert second is None and len(value) == arm.top + 1 == points.sum() + 1
        for p, got in enumerate(value):
            some = [
                float((base + root[r] + own[c])[held].sum())
                for held in _bought(prev, k, points, units)
                if units[held].sum() == k and points[held].sum() <= p and (not c or held[socket])
            ]
            assert (got < -1e29) if not some else got == pytest.approx(max(some), rel=1e-6)


def test_the_second_amount_goes_with_the_purchase_at_the_rate():
    team, *_ = selfcheck.small_purchase(1)
    arm, prev, _socket, points, units, base, _root, _own = team.held[0][0]["B"]
    none = np.zeros((3, 5))
    arm = tb.Arm(arm.sweep, arm.top, -1, points, 0 * units, base, none, none, np.zeros(5))
    more = np.array([0.0, 3.0, 0.0, 5.0, 1.0])
    arm.more(more, none, none)
    for rate in (0.0, 40.0):
        value, second = pieces.arm_table(arm, 0, 0, 0, rate)
        assert second is not None
        for p in range(arm.top + 1):
            some = {
                (float((base + rate * more)[held].sum()), float(more[held].sum()))
                for held in _bought(prev, 0, points, units)
                if points[held].sum() <= p
            }
            want = max(some)
            assert value[p] == pytest.approx(want[0], rel=1e-6) and second[p] == pytest.approx(want[1])


@pytest.mark.parametrize("seed", range(6))
def test_the_green_list_is_every_purchase_no_other_beats(seed):
    team, *_ = selfcheck.small_purchase(seed)
    arm, prev, _socket, points, units, base, root, _own = team.held[0][0]["G"]
    for r in range(3):
        got = pieces.green_list(arm, r)
        some = [
            (int(points[h].sum()), int(units[h].sum()), float((base + root[r])[h].sum()))
            for h in _bought(prev, 0, points, units)
        ]
        best = {
            x[:2]: x[2]
            for x in some
            if not any(y != x and y[0] <= x[0] and y[1] <= x[1] and y[2] >= x[2] for y in some)
        }
        assert list(zip(got.points.tolist(), got.units.tolist(), strict=True)) == sorted(best)
        assert got.value.tolist() == pytest.approx([best[x] for x in sorted(best)], rel=1e-6)
        assert not got.held.any()
        for entry, nodes in enumerate(got.nodes.tolist()):
            held = np.array([nodes >> i & 1 for i in range(len(prev))], bool)
            assert arm.nodes(r, entry) == nodes and points[held].sum() == got.points[entry]


@pytest.mark.parametrize("seed", range(20))
def test_the_deal_of_the_cards_is_the_best_of_all(seed):
    rng = random.Random(seed)
    slots, stock = rng.randint(1, 5), [0, *(rng.randint(0, 2) for _ in range(3))]
    worth = np.array([[rng.uniform(0, 100) if c else 0.0 for c in range(4)] for _ in range(slots)])
    to, _price = pieces.assign(worth, stock)

    def legal(deal):
        return all(deal.count(c) <= stock[c] for c in range(1, 4))

    assert legal(to.tolist())
    best = max(
        sum(worth[i, c] for i, c in enumerate(deal))
        for deal in itertools.product(range(4), repeat=slots)
        if legal(deal)
    )
    assert sum(worth[i, c] for i, c in enumerate(to)) == pytest.approx(best)


@pytest.mark.parametrize("seed", range(6))
def test_a_purchase_s_own_cards_and_counts_give_it_again(seed):
    """The points bought anew under the cards and cooldown nodes of the team's purchase are worth as much."""
    team, *_ = selfcheck.small_purchase(seed)
    whole = tb.buy(team, 1.1 * team.p0, [2, 2, 0])
    cards = [list(whole.cls[b]) for b in range(team.nb)]
    prices = pieces.Prices(60.0, 1.0, whole.power, min(whole.bonus, team.cap))
    got = pieces.points(team, cards, whole.k[: team.nb], prices, whole=True)
    assert got is not None and got.plan.value == pytest.approx(whole.value, abs=1.0)
    assert sum(got.plan.q[: team.nb]) <= team.units and got.prices.unit >= 0
    assert all(sum(got.plan.p[b]) <= team.b[b].budget for b in range(team.nb))
    team.units = 0
    assert pieces.points(team, cards, whole.k[: team.nb], prices) is not None  # bare green arms ask for none


@pytest.mark.parametrize("seed", range(6))
def test_a_board_s_worth_is_its_best_split_at_the_prices(seed):
    team, *_ = selfcheck.small_purchase(seed, ("GB", "GBY", "G"))
    arms, budget = team.held[0][0], team.b[0].budget
    prices = pieces.Prices(25.0, 1.0, 4400.0, 0.05)
    for root, own, count in itertools.product(range(3), range(3), range(4)):
        blue, _second = pieces.arm_table(arms["B"][0], root, own, count)
        green = pieces.green_list(arms["G"][0], root)
        some = [
            float(
                value * 1e6 / prices.power
                - prices.unit * units
                + blue[min(budget - p, len(blue) - 1)] * 1e6 / prices.power
            )
            for p, units, value in zip(green.points, green.units, green.value, strict=True)
            if p <= budget
        ]
        got = pieces.board_worth(team, 0, [root, own, 0, 0], [count, 0, 0], prices)
        assert got < -1e29 / 2 if max(some) < -1e29 else got == pytest.approx(max(some), rel=1e-5)
    assert math.isfinite(got)
