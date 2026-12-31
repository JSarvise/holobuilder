"""Purchases drawn at random for `teambuy`, each as the reference takes it (`teambuy_ref`) and as the kernel does."""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

import numpy as np

from tests.support import teambuy_ref as ref
from tests.support.teambuy_pieces import tb

LETTERS = "BYR"
GROUP_CAP, GROUP_STEP = 900.0, 25.0


def sweep(prev: ref.Prev) -> Any:
    flat = [j for p in prev for j in p] or [0]
    return tb.Sweep(np.cumsum([0, *map(len, prev)]), flat, ref.last_of(prev))


def shape(rng: random.Random, low: int, high: int) -> list[list[int]]:
    """An arm's nodes, each beside one to three earlier ones."""
    n = rng.randint(low, high)
    return [[], *(sorted(rng.sample(range(i), min(i, rng.choice([1, 1, 1, 2, 3])))) for i in range(1, n))]


def lifts(rng: random.Random, nodes: int, classes: int, none: float) -> np.ndarray:
    """What each class of card adds to each node: nothing in class 0 or at the root, and nothing `none` of times."""
    out = np.zeros((classes, nodes))
    for c in range(1, classes):
        for i in range(1, nodes):
            out[c, i] = 0.0 if rng.random() < none else rng.uniform(0, 90)
    return out


def toy_arm(rng: random.Random, letter: str, classes: int, hard: bool, generation: bool) -> ref.ToyArm:
    prev = shape(rng, 5 if letter == "B" else 3, 6)
    n = len(prev)
    socket = -1 if letter == "G" else rng.randint(1, n - 1)
    most = 0.04 if letter == "Y" else 300.0
    base = np.array([0.0, *(0.0 if i == socket else rng.uniform(most / 5, most) for i in range(1, n))])
    from_root = np.array([rng.random() < 0.5 for _ in range(n)])  # no node is reached by both cards
    up = [0.0, *(rng.uniform(0.1, 0.5) for _ in range(classes - 1))]
    amounts, mark = [0] * n, [0] * n
    if letter == "G":
        amounts = [0, *(rng.randint(1, 4) for _ in range(1, n))]
    elif letter == "B":  # a member's three cooldown nodes
        for i in rng.sample([i for i in range(1, n) if i != socket], 3):
            amounts[i] = 1
    if letter == "G" and generation:
        for bit, i in enumerate(rng.sample(range(1, n), min(n - 1, rng.randint(0, 3)))):
            mark[i] = 1 << bit
            base[i] *= rng.choice([0, 1])
    root = np.array([base * from_root * x for x in up])
    own = np.array([base * ~from_root * x * (letter != "G") for x in up])
    skill = None
    if letter == "R":
        more = np.array([0.0, *(0.0 if i == socket else rng.uniform(0, 0.08) for i in range(1, n))])
        skill = (
            more,
            np.array([more * from_root * x for x in up]),
            np.array([more * ~from_root * x for x in up]),
        )
    points = [0, *(rng.randint(1, 3) for _ in range(1, n))]
    must = [0, *(int(hard and rng.random() < 0.12) for _ in range(1, n))]
    return ref.ToyArm(letter, prev, socket, points, amounts, base, root, own, must, mark, skill)


def toy_team(seed: int, boards: int = 3, units: int | None = None) -> ref.ToyTeam:
    """A team of one to `boards` small boards: some with a red arm, with nodes that must be bought or with nodes
    that raise the members of a generation."""
    rng = random.Random(seed)
    count, classes, hard, groups = (
        rng.randint(1, boards),
        rng.randint(2, 3),
        rng.random() < 0.2,
        rng.randint(0, 2),
    )
    letters = [rng.choice(["GBY", "GB", "GY", "G", "GB", "G"]) for _ in range(count)]
    if rng.random() < 0.6:  # the leader's
        letters[0] = rng.choice(["GR", "GYR", "GBR"] if count < 3 else ["GR", "GYR"])
    letters.sort(key=lambda s: s == "G")  # the boards with another arm go first
    blue = [i for i, s in enumerate(letters) if "B" in s]
    arms = [[toy_arm(rng, a, classes, hard, groups > 0) for a in s] for s in letters]
    vectors = 4 ** len(blue)
    red = any("R" in s for s in letters)
    marks = []
    for _ in arms:
        bits = [[GROUP_STEP * rng.randint(0, 18) for _ in range(groups)] for _ in range(3)]
        marks.append(
            [[sum(bits[b][g] for b in range(3) if m >> b & 1) for g in range(groups)] for m in range(8)]
        )
    return ref.ToyTeam(
        boards=arms,
        budgets=[rng.randint(4, 12) for _ in arms],
        digit=[blue.index(i) if i in blue else -1 for i in range(count)],
        stock=[0, *(rng.randint(1, 2) for _ in range(classes - 1))],
        units=rng.randint(3, 14) if units is None else units,
        p0=4000.0,
        cap=0.1,
        w=np.array([1 + 0.01 * i + rng.uniform(0, 0.03) for i in range(vectors)]),
        slope=np.array([rng.uniform(0.2, 0.6) if red else 0.0 for _ in range(vectors)]),
        groups=marks if groups else None,
        group_cap=GROUP_CAP,
        group_worth=tuple(rng.uniform(0.15, 3.8) for _ in range(groups)),
    )


def built(toy: ref.ToyTeam) -> tuple[Any, list[dict[str, Any]]]:
    """The kernel's team, and per board its arms by letter."""
    team, arms = tb.Team(), []
    team.nb, team.nc, team.ng = len(toy.boards), len(toy.stock), len(toy.group_worth)
    team.digits, team.armed = max(toy.digit) + 1, sum(len(b) > 1 for b in toy.boards)
    team.units, team.cap = toy.units, toy.cap
    team.p0 = team.p_real = toy.p0
    team.group_step, team.group_cap = GROUP_STEP, toy.group_cap
    team.stock[: team.nc] = toy.stock
    team.group_worth[: team.ng] = toy.group_worth
    for b, board in enumerate(toy.boards):
        held: dict[str, Any] = {}
        for a in board:
            top = sum(a.points)
            if a.letter == "G":
                held["G"] = tb.Green(sweep(a.prev), top, a.points, a.amounts, a.base, a.root, a.mark, a.must)
                continue
            given = (a.points, a.amounts, a.base, a.root, a.own, a.must)
            held[a.letter] = tb.Arm(sweep(a.prev), top, a.socket, *given)
            if a.skill is not None:
                held[a.letter].more(*a.skill)
        to = team.b[b]
        to.budget, to.digit, to.green = toy.budgets[b], toy.digit[b], held["G"].handle
        for j, letter in enumerate(LETTERS):
            to.arm[j] = held[letter].handle if letter in held else None
        if toy.groups is not None:
            for m in range(8):
                to.group[m][: team.ng] = toy.groups[b][m]
        arms.append(held)
    team.w, team.slope = toy.w.ctypes.data, toy.slope.ctypes.data
    team.held = arms, toy.w, toy.slope  # what it points to
    return team, arms


def begin(toy: ref.ToyTeam) -> list[int]:
    return [2 if d >= 0 else 0 for d in toy.digit]


def read_again(toy: ref.ToyTeam, arms: Sequence[dict[str, Any]], plan: Any) -> float:
    """What the nodes of a plan are worth, bought by the reference's rules: AssertionError when one is broken."""
    power = bonus = skill = 0.0
    units, counts, marks, used = 0, [], [], [0] * len(toy.stock)
    for b, board in enumerate(toy.boards):
        root, points, count, mark = plan.cls[b][0], 0, 0, 0
        used[root] += 1
        for a in board:
            if a.letter == "G":
                bits, c = arms[b]["G"].nodes(root, plan.entry[b]), 0
                held = [i for i in range(len(a.prev)) if bits >> i & 1]
            else:
                j = LETTERS.index(a.letter) + 1
                c = plan.cls[b][j]
                used[c] += 1
                asked = plan.k[b] if a.letter == "B" else 0
                held = np.flatnonzero(arms[b][a.letter].nodes(root, c, asked, plan.p[b][j])).tolist()
            assert tuple(held) in set(ref.connected_sets(a.prev)), "a node that does not reach the root"
            assert all(m != ref.MUST or i in held for i, m in enumerate(a.must)), "a node that must be bought"
            assert not c or a.socket in held or not a.adds(c), "a card in a socket not bought"
            p, amount, mk, worth, more = a.given(held, root, c)
            points, skill = points + p, skill + more
            if a.letter == "Y":
                bonus += worth
            else:
                power += worth
            if a.letter == "G":
                units, mark = units + amount, mk
            else:
                count += amount
        assert points <= toy.budgets[b], "points"
        counts.append(count)
        marks.append(mark)
    assert units <= toy.units, "units"
    assert all(u <= s for u, s in zip(used[1:], toy.stock[1:], strict=True)), "cards"
    return toy.product(power, bonus, skill, marks, counts)


def dealt(toy: ref.ToyTeam, rng: random.Random) -> tuple[list[dict[str, int]], list[int]] | None:
    """Cards and cooldown nodes every board can hold, drawn; None when the draw leaves a board without any."""
    left, cards, counts = [99, *toy.stock[1:]], [], []
    for board, budget in zip(toy.boards, toy.budgets, strict=True):
        one = {}
        for name in ("root", *(a.letter for a in board if a.letter != "G")):
            c = rng.randrange(len(left))
            c = c if left[c] > 0 and rng.random() < 0.6 else 0
            left[c] -= 1
            one[name] = c
        ways = ref.toy_ways(board, budget, len(left), one)
        if not ways:
            return None
        cards.append(one)
        counts.append(rng.choice(sorted({way[1] for way in ways})))
    return cards, counts


def place(toy: ref.ToyTeam, counts: Sequence[int]) -> int:
    """Where W of those cooldown nodes is: the board of digit 0 is the slowest, in base 4."""
    at = 0
    for d in range(max(toy.digit) + 1):
        at = 4 * at + counts[toy.digit.index(d)]
    return at


def as_kernel(cards: Sequence[dict[str, int]]) -> list[list[int]]:
    return [[one["root"], *(one.get(letter, 0) for letter in LETTERS)] for one in cards]
