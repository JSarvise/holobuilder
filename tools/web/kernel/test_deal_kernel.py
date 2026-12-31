"""The compiled Connect deal many charts share (`connect.deal`, injected as `common_deal.DEAL_KERNEL`)
against the Python it stands for (`common_deal.bisected`): the same cards in the same sockets, in the
order the Python's dict has them, and the same value, bound, lifts and rooms to the last bit.

The random problems are made to tie: a few distinct values, lifts and shares, groups of several
equal cards, rooms already full, and lifts whose sum depends on the order it is taken in."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

import hbuilder.domain.common_deal as cd
from hbuilder.domain import board_plan

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
import connect  # noqa: E402

PLAIN = (
    lambda rng: rng.choice((0.0, 0.0, 600.0, 646.7, 650.0)),
    lambda rng: rng.choice((0.0, 0.1, 0.2, 0.3)),
    lambda rng: rng.uniform(0.0, 4000.0),
    lambda rng: 0.0,
)
LIFT = (
    lambda rng: rng.choice((5.0, 10.0, 20.0, 40.0)),
    lambda rng: rng.choice((0.1, 0.2, 0.3)) * rng.choice((1.0, 3.0, 100.0)),
    lambda rng: rng.uniform(0.0, 60.0),
)


@pytest.fixture(autouse=True)
def _no_injected_kernels(monkeypatch):
    for module, attr, env in (
        (cd, "DEAL_KERNEL", cd.DEAL_KERNEL_ENV),
        (board_plan, "JOINT_MATCHING", board_plan.JOINT_MATCHING_ENV),
    ):
        monkeypatch.setattr(module, attr, None)
        monkeypatch.setenv(env, "")


def _random_problem(rng: random.Random) -> cd.DealProblem:
    boards = [f"chr-{k:05d}" for k in rng.sample(range(1, 60), rng.randrange(1, 9))]
    rows = [(chr_id, f"S-{k:03d}") for chr_id in sorted(boards) for k in range(1, rng.randrange(1, 5) + 1)]
    if rng.random() < 0.05:
        rows = []
    m = rng.choice((0, 1, 3, 6, 9))
    groups = tuple(
        (((0, j),), 500, tuple(f"card-{j}-{u}" for u in range(rng.choice((1, 1, 2, 5))))) for j in range(m)
    )
    plain, lift = rng.choice(PLAIN), rng.choice(LIFT)
    share = rng.choice((lambda: rng.choice((0.1, 0.3, 0.15)), lambda: rng.uniform(0.0, 1.0)))
    yellow = rng.choice((0.0, 0.3, 0.9))

    def ups() -> dict[str, float]:
        scopes = [s for s in rng.sample(cd.SCOPES, 3) if rng.random() < yellow]
        return {s: lift(rng) for s in scopes}

    contexts = []
    for _ in range(rng.choice((0, 1, 2, 5, 12))):
        # a scope with its cast, a song of everyone, or a cast alone, which pays its solo and group yellows
        scope = rng.choice(("solo", "group", "all", ""))
        singers = [] if scope == "all" else rng.sample(boards, rng.randrange(0, len(boards) + 1))
        contexts.append(cd.DealContext(frozenset(singers), scope, 0.0 if rng.random() < 0.1 else share()))
    bought = [(c, s) for c in boards for s in cd.SCOPES if rng.random() < 0.6]
    rng.shuffle(bought)
    held = [card for _o, _p, ids in groups for card in ids]
    rng.shuffle(held)
    own = rng.choice((0.0, 0.4, 1.0))
    incumbent = {
        row: held.pop() if held and rng.random() < 0.9 else "card-gone" for row in rows if rng.random() < own
    }
    pins = {(boards[0], "S-009"): "card-pinned"} if rng.random() < 0.2 else {}
    return cd.DealProblem(
        rows=tuple(rows),
        groups=groups,
        plain=tuple(tuple(plain(rng) for _ in range(m)) for _ in rows),
        lift=tuple(tuple(ups() for _ in range(m)) for _ in rows),
        covered=tuple(tuple(("Y-001",) for _ in range(m)) for _ in rows),
        base={key: rng.choice((0.0, 5.0, 33.3, 55.0, 80.0, 100.0)) for key in bought},
        contexts=tuple(contexts),
        unit=rng.choice((0.7, 1.1, 3.3, 41.0)),
        incumbent=incumbent,
        pinned=pins,
    )


def _bits(answer) -> tuple:
    matched, worth, bound, lifts, rooms, rounds = answer
    floats = [float(v).hex() for v in (worth, bound, *lifts, *rooms)]
    return list(matched.items()), floats, rounds


def test_random_problems_full_of_ties_give_the_same_deal():
    rng = random.Random(20261229)
    seen = {"cards": 0, "bisected": 0, "polished": 0, "reordered": 0}
    for _ in range(3000):
        problem = _random_problem(rng)
        for rounds in (1, cd.DEAL_ROUNDS):
            want, got = cd.bisected(problem, rounds), connect.deal(problem, rounds)
            assert got is not None and _bits(got) == _bits(want), problem
        matched = want[0]
        seen["cards"] += bool(matched)
        seen["bisected"] += want[5] > 2
        seen["reordered"] += list(matched) != sorted(matched)
        seen["polished"] += matched != cd.bisected(problem, 1)[0]
    assert all(count > 100 for count in seen.values()), seen


def test_the_deal_named_is_the_same(monkeypatch):
    rng = random.Random(4)
    problems = [_random_problem(rng) for _ in range(200)]
    want = [cd.solve(problem) for problem in problems]
    monkeypatch.setattr(cd, "DEAL_KERNEL", connect.deal)
    monkeypatch.setattr(cd, "bisected", None)  # the kernel answers every one
    assert [cd.solve(problem) for problem in problems] == want


def test_more_card_groups_than_the_matching_takes_are_dealt_by_the_python(monkeypatch):
    m = 256
    problem = cd.DealProblem(
        rows=(("chr-00001", "S-001"),),
        groups=tuple((((0, j),), 500, (f"card-{j}",)) for j in range(m)),
        plain=(tuple(float(j) for j in range(m)),),
        lift=(({},) * m,),
        covered=(((),) * m,),
        base={},
        contexts=(),
        unit=1.0,
        incumbent={},
    )
    assert connect.deal(problem, 1) is None
    monkeypatch.setattr(cd, "DEAL_KERNEL", connect.deal)
    assert cd.solve(problem).deal == {("chr-00001", "S-001"): "card-255"}


def test_a_spawned_process_finds_the_kernel_by_the_environment():
    code = (
        "import hbuilder.domain.common_deal as cd\n"
        "cd.bisected = None\n"
        "problem = cd.DealProblem((), (), (), (), (), {}, (), 1.0, {})\n"
        "print(cd.solve(problem).worth)"
    )
    env = dict(os.environ, PYTHONPATH=str(REPO / "src"))
    env[cd.DEAL_KERNEL_ENV] = f"{HERE / 'connect.py'}:deal"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "0.0", (out.stdout, out.stderr)


def test_enable_injects_it():
    from support import kernels

    with kernels.put_back():
        assert connect.enable()
        assert cd.DEAL_KERNEL is connect.deal
        assert os.environ[cd.DEAL_KERNEL_ENV].endswith("connect.py:deal")
