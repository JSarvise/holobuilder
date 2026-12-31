"""`teambuy.c` against every legal purchase of small boards, and its tables against every connected purchase of
one arm. No game data: the boards are drawn."""

from __future__ import annotations

import itertools
import math
import random
import shutil
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import selfcheck  # noqa: E402
import teambuy as tb  # noqa: E402

pytestmark = pytest.mark.skipif(
    shutil.which("gcc") is None and not tb.LIBRARY.is_file(), reason="no gcc to build the kernel"
)


@pytest.mark.parametrize("seed", range(12))
def test_a_purchase_of_small_boards_is_the_best_of_all(seed):
    team, ways, w, stock = selfcheck.small_purchase(seed)
    got = tb.buy(team, 1.1 * team.p0, [2, 2, 0])
    want = selfcheck.best_purchase(team, ways, w, stock)
    assert math.exp(got.value / 1e6) == pytest.approx(want, rel=1e-6)
    # what the purchase says of itself is a legal one: its cards, its units and its points
    cards = [k for b in range(team.nb) for k in got.cls[b] if k]
    assert all(cards.count(k) <= stock[k] for k in range(1, len(stock)))
    assert sum(got.q[: team.nb]) <= team.units
    assert all(sum(got.p[b]) <= team.b[b].budget for b in range(team.nb))


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("stock", [(0, 1, 2), (0, 1, 1)])
def test_no_card_is_dealt_twice_where_the_boards_with_a_song_bonus_hold_two(seed, stock):
    """Their root and their yellow arm, on two boards: more places than there are cards of either class."""
    team, ways, w, _stock = selfcheck.small_purchase(seed, ("GBY", "GBY", "G"), 1)
    team.stock[:3] = stock
    got = tb.buy(team, 1.1 * team.p0, [2, 2, 0])
    cards = [k for b in range(team.nb) for k in got.cls[b] if k]
    assert all(cards.count(k) <= stock[k] for k in (1, 2))
    # a deal with a card too many would be worth more than any there is
    best = selfcheck.best_purchase(team, ways, w, stock)
    assert 0.99 * best < math.exp(got.value / 1e6) <= best * (1 + 1e-6)


def test_the_same_purchase_gives_the_same_plan():
    first, second = (tb.buy(selfcheck.small_purchase(5)[0], 4400.0, [2, 2, 0]) for _again in range(2))
    assert bytes(first) == bytes(second)


@pytest.fixture
def green_asked(monkeypatch):
    """Every green arm of `small_purchase` with these marks per node: a generation node's bit, and 1 for a node
    that must be bought."""

    def ask(mark, must):
        made = tb.Green.__init__

        def init(self, sweep, top, points, units, base, root, _mark, _must):
            made(self, sweep, top, points, units, base, root, mark, must)

        monkeypatch.setattr(tb.Green, "__init__", init)

    return ask


def _bought_in_time(team):
    """The purchase, by a thread that a kernel that never returns does not hold the tests with."""
    out: list = []
    work = threading.Thread(target=lambda: out.append(tb.buy(team, 1.1 * team.p0, [2, 2, 0])), daemon=True)
    work.start()
    work.join(60)
    assert out, "the purchase does not end"
    return out[0]


@pytest.mark.parametrize("generation", [False, True])
@pytest.mark.parametrize("seed", range(8))
def test_nodes_that_must_be_bought_and_cannot_be_paid_end_with_no_plan(green_asked, seed, generation):
    """With and without what the nodes give a generation, and one unit short of what they cost."""
    green_asked([0, generation, 0, 0, 0], [0, 1, 0, 0, 0])
    boards = ("BGY", "BGY", "G")
    team, *_rest = selfcheck.small_purchase(seed, boards)
    if generation:
        team.ng, team.group_cap, team.group_worth[0] = 1, 2.0, 50.0
        for b in range(team.nb):
            for held in range(8):
                team.b[b].group[held][0] = held & 1
    least = sum(int(arms["G"][4][1]) for arms in team.held[0])
    for units in (0, least - 1):
        team.units = units
        assert _bought_in_time(team) is None
    team.units = least
    got = _bought_in_time(team)
    assert got is not None and sum(got.q[: team.nb]) == least


# an arm that forks and closes: the root, then each node's earlier neighbours
PREV = ([], [0], [1], [1], [2, 3], [4], [0])
SOCKET = 3
CLASSES = 3


def _sweep(prev=PREV):
    last = [max([i, *(j for j, p in enumerate(prev) if i in p)]) for i in range(len(prev))]
    return tb.Sweep(np.cumsum([0, *map(len, prev)]), [j for p in prev for j in p], last)


def _legal():
    """Every connected set of nodes that holds the root."""
    for bits in itertools.product((False, True), repeat=len(PREV) - 1):
        held = np.array([True, *bits])
        reached, more = {0}, True
        while more:
            more = [
                i
                for i in range(1, len(PREV))
                if held[i]
                and i not in reached
                and any((j in PREV[i] or i in PREV[j]) and j in reached for j in range(len(PREV)))
            ]
            reached.update(more)
        if len(reached) == held.sum():
            yield held


def _amounts(seed: int):
    rng = random.Random(seed)
    n = len(PREV)
    points = np.array([0, *(rng.randint(1, 4) for _ in range(n - 1))])
    base = np.array([0.0, *(float(rng.randint(1, 60)) for _ in range(n - 1))])
    root = np.array([[c * rng.randint(0, 9) for _ in range(n)] for c in range(CLASSES)], float)
    own = np.array([[c * rng.randint(0, 9) for _ in range(n)] for c in range(CLASSES)], float)
    return points, base, root, own


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("asked", [None, 2])
def test_an_arm_s_table_holds_the_best_purchase_of_every_count_and_points(seed, asked):
    points, base, root, own = _amounts(seed)
    counts = np.array([0, 0, 1, 0, 1, 1, 0])
    must = np.zeros(len(PREV), np.uint8)
    if asked is not None:
        must[asked] = 1
    top = int(points.sum())
    arm = tb.Arm(_sweep(), top, SOCKET, points, counts, base, root, own, must)
    legal = [held for held in _legal() if asked is None or held[asked]]
    seen = 0
    for r, o, k, p in itertools.product(range(CLASSES), range(CLASSES), range(4), range(top + 1)):
        # the card of the arm's own socket gives only with its node held
        gives = [
            (base + root[r] + own[o])[held].sum()
            for held in legal
            if counts[held].sum() == k and points[held].sum() <= p and (o == 0 or held[SOCKET])
        ]
        if not gives:
            continue
        held = arm.nodes(r, o, k, p).astype(bool)
        assert counts[held].sum() == k and points[held].sum() <= p and any((held == x).all() for x in legal)
        assert (base + root[r] + own[o] * held[SOCKET])[held].sum() == max(gives)
        seen += 1
    assert seen > 50


def test_what_the_tables_do_not_hold_is_an_error_and_not_a_wrong_table():
    points, base, root, own = _amounts(0)
    none = np.zeros(len(PREV), np.uint8)
    # more nodes than a purchase has room for: a chain of them
    n = 400
    with pytest.raises(tb.Unread):
        tb.Arm(
            _sweep([[], *([i] for i in range(n - 1))]),
            n - 1,
            -1,
            np.array([0, *[1] * (n - 1)]),
            np.zeros(n),
            np.ones(n),
            np.zeros((1, n)),
            np.zeros((1, n)),
            np.zeros(n),
        )
    # more units than an entry counts
    with pytest.raises(tb.Unread):
        tb.Green(_sweep(), int(points.sum()), points, [0, *[60] * 6], base, root, none, none)
    # an arm bought to a count it does not have
    arm = tb.Arm(_sweep(), int(points.sum()), SOCKET, points, np.zeros(len(PREV)), base, root, own, none)
    with pytest.raises(tb.Unread):
        arm.nodes(0, 0, 3, 5)


def test_a_green_arm_of_more_purchases_than_a_list_holds_is_an_error():
    """Many nodes that give what they cost, so that none is a better buy and every sum of them is kept."""
    rng, n = random.Random(0), 24
    wide = _sweep([[], *([0] for _ in range(n - 1))])
    points, units = ([0, *(rng.randint(1, 12) for _ in range(n - 1))] for _ in range(2))
    gives, none = np.array(points) + np.array(units), np.zeros(n)
    with pytest.raises(tb.Unread):
        tb.Green(wide, sum(points), points, units, gives, np.zeros((1, n)), none, none)
    assert tb.Green(wide, 12, points, units, gives, np.zeros((1, n)), none, none).handle


@pytest.mark.parametrize("classes, top", [(tb.CLASSES + 1, 10), (CLASSES, tb.POINTS)])
def test_an_arm_past_the_classes_or_points_of_a_purchase_is_an_error(classes, top):
    points, base, _root, _own = _amounts(0)
    none, adds = np.zeros(len(PREV)), np.zeros((classes, len(PREV)))
    with pytest.raises(tb.Unread):
        tb.Arm(_sweep(), top, SOCKET, points, none, base, adds, adds, none)
    with pytest.raises(tb.Unread):
        tb.Green(_sweep(), top, points, none, base, adds, none, none)


@pytest.mark.parametrize("root, own", [(CLASSES, 0), (0, CLASSES), (-1, 0), (0, -1)])
def test_a_class_an_arm_was_not_made_for_is_an_error(root, own):
    points, base, *cards = _amounts(0)
    arm = tb.Arm(_sweep(), int(points.sum()), SOCKET, points, 0 * points, base, *cards, 0 * points)
    with pytest.raises(tb.Unread):
        arm.nodes(root, own, 0, 5)


@pytest.mark.parametrize("root, entry", [(CLASSES, 0), (-1, 0), (0, -1), (0, 1024)])
def test_a_green_purchase_there_is_not_is_an_error(root, entry):
    points, base, cards, _own = _amounts(0)
    none = np.zeros(len(PREV))
    arm = tb.Green(_sweep(), int(points.sum()), points, none, base, cards, none, none)
    assert arm.nodes(0, 0) & 1
    with pytest.raises(tb.Unread):
        arm.nodes(root, entry)


def _too(team, name, value):
    setattr(team, name, value)


@pytest.mark.parametrize(
    "spoil",
    [
        lambda t: _too(t, "nb", tb.BOARDS + 1),
        lambda t: _too(t, "nc", tb.CLASSES + 1),
        lambda t: _too(t, "nc", t.nc - 1),
        lambda t: _too(t, "digits", tb.DIGITS + 1),
        lambda t: _too(t, "armed", 1),
        lambda t: _too(t.b[0], "budget", tb.POINTS),
        lambda t: _too(t.b[0], "digit", 2),
        lambda t: _too(t.b[2], "digit", 1),
        lambda t: (_too(t, "ng", 1), _too(t, "group_cap", float(tb.PLACES))),
    ],
)
def test_a_team_past_what_a_purchase_holds_is_no_purchase(spoil):
    team, *_ = selfcheck.small_purchase(0)
    assert tb.buy(team, 4400.0, [2, 2, 0]) is not None
    spoil(team)
    assert tb.buy(team, 4400.0, [2, 2, 0]) is None


@pytest.mark.parametrize("nodes", [0, 1, 2])
def test_a_board_without_its_three_cooldown_nodes_is_no_purchase(nodes):
    """Its blue table has no row for the counts the search goes over."""
    team, *_ = selfcheck.small_purchase(2)
    blue, prev, socket, points, units, base, root, own = team.held[0][0]["B"]
    few = units * (np.cumsum(units) <= nodes)
    short = tb.Arm(blue.sweep, blue.top, socket, points, few, base, root, own, np.zeros(len(prev)))
    team.b[0].arm[0] = short.handle
    assert tb.buy(team, 4400.0, [0, 0, 0]) is None


def _green_board(units, marks):
    """A green arm of nodes beside the root, each of 5 points and worth 400, and its team's first fields."""
    n = len(units) + 1
    wide = _sweep([[], *([0] for _ in units)])
    base, none = [0.0, *[400.0] * (n - 1)], np.zeros(n)
    return tb.Green(
        wide, 5 * (n - 1), [0, *[5] * (n - 1)], [0, *units], base, np.zeros((1, n)), [0, *marks], none
    )


def _bare_team(greens, budget=5):
    team, w, slope = tb.Team(), np.ones(1), np.zeros(1)
    team.nb, team.nc, team.p0, team.p_real = len(greens), 1, 4000.0, 4000.0
    team.w, team.slope, team.held = w.ctypes.data, slope.ctypes.data, (greens, w, slope)
    for b, green in enumerate(greens):
        team.b[b].budget, team.b[b].digit, team.b[b].green = budget, -1, green.handle
    return team


def test_of_two_purchases_worth_the_same_the_one_of_fewest_units_is_bought():
    """Two generation nodes that give the same, the dearer listed first: only the cheaper fits the units."""
    team = _bare_team([_green_board([10, 8], [1, 2]), _green_board([6], [0])])
    team.ng, team.group_cap, team.group_step, team.group_worth[0] = 1, 4.0, 1.0, 10.0
    for held in (1, 2, 3):
        team.b[0].group[held][0] = 1.0
    for units in (14, 16):
        team.units = units
        got = tb.buy(team, 4400.0, [0, 0])
        assert got is not None and got.q[:2] == [8, 6]


def test_more_boards_with_a_song_bonus_than_are_weighed_together_are_no_purchase():
    points, gives, none = np.array([0, 1]), np.array([0.0, 0.05]), np.zeros((1, 2))
    chain = _sweep([[], [0]])
    for boards in (tb.SINGERS, tb.SINGERS + 1):
        yellow = [tb.Arm(chain, 1, -1, points, 0 * points, gives, none, none, none[0]) for _ in range(boards)]
        team = _bare_team([_green_board([1], [0]) for _ in yellow])
        team.armed, team.cap, team.units = boards, 0.3, boards
        for b, arm in enumerate(yellow):
            team.b[b].arm[1] = arm.handle
        got = tb.buy(team, 4400.0, [0] * boards)
        assert (got is None) == (boards > tb.SINGERS)


def test_more_cooldown_nodes_to_begin_with_than_there_are_is_no_purchase():
    team, *_ = selfcheck.small_purchase(0)
    assert tb.buy(team, 4400.0, [4, 2, 0]) is None and tb.buy(team, 4400.0, [2, 2, 1]) is None


def test_a_library_of_another_version_is_told_once_and_not_called(monkeypatch):
    monkeypatch.setattr(tb, "_lib", None)
    monkeypatch.setattr(tb, "_failed", None)
    monkeypatch.setattr(tb, "SLOTS", tb.SLOTS + 1)
    assert "two versions" in tb.missing()
    monkeypatch.setattr(tb, "SLOTS", tb.SLOTS - 1)
    assert "two versions" in tb.missing()
