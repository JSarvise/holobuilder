"""The compiled board planner (`planfast`) against its reference (`board_plan_fast`): the same
sequence of nodes put on and taken off the boards, the same constructions with the same
objectives, on boards with cycles, materials the wallet lacks, reset caps, nodes of the account
to give up and random boards."""

from __future__ import annotations

import random
import shutil
import sys
from pathlib import Path

import pytest

REFRESH = Path(__file__).resolve().parents[2] / "refresh"
for folder in (str(REFRESH), str(Path(__file__).resolve().parent)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import board_plan_fast as fast  # noqa: E402
import test_board_plan_fast as cases  # noqa: E402
import tree_optimise as to  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the planner's core")
ROOT = to.ROOT


def _same(plan, depth: str, warm=None, tables=None) -> list:
    ours: list = []
    theirs: list = []
    found, _evals = fast._constructions(plan, tables, warm, depth, ours)
    got = fast._native(plan, tables, warm, depth, theirs)
    assert got is not None, "the core declined the plan"
    assert theirs == ours, fast._first_difference(ours, theirs, found, got)
    assert got == found, fast._first_difference(ours, theirs, found, got)
    return found


def _random_plan(seed: int):
    rng = random.Random(seed)
    currencies = list(to.CURRENCIES)
    graphs, owned, points = {}, {}, {}
    values, prices = {}, {}
    names = [f"{kind}-{k:03d}" for kind in "GBRY" for k in range(1, 9)]
    for n in names:
        values[n] = rng.choice([0.0, 0.0, 1.0, 2.5, 4.0, 7.0, 7.0, 12.0])
        prices[n] = {"points": rng.choice([1, 1, 2, 3, 5])}
        if rng.random() < 0.6:
            prices[n][rng.choice(currencies[:3])] = rng.choice([5, 10, 10, 20])
    for b in range(4):
        cid = f"chr-{b + 1}"
        mine = rng.sample(names, rng.randint(8, len(names)))
        half: dict = {ROOT: [mine[0]]}
        for k, n in enumerate(mine[1:], 1):
            half.setdefault(rng.choice([ROOT, *mine[:k]]), []).append(n)
        for _extra in range(rng.randint(0, 4)):
            a, c = rng.sample(mine, 2)
            half.setdefault(a, []).append(c)
        graphs[cid] = half
        # what the account holds: a connected piece from the root
        have, edge = [], [m for m in half[ROOT]]
        for _k in range(rng.randint(0, 6)):
            if not edge:
                break
            n = edge.pop(rng.randrange(len(edge)))
            if n in have:
                continue
            have.append(n)
            edge.extend(half.get(n, ()))
        owned[cid] = have
        points[cid] = rng.randint(3, 14)
    wallet = dict.fromkeys(currencies, 0) | {c: rng.choice([0, 10, 30, 60]) for c in currencies[:3]}
    return cases._plan(
        graphs,
        values,
        points,
        prices,
        owned,
        wallet=wallet if rng.random() < 0.8 else None,
        max_resets=rng.choice([None, None, None, 0, 2]),
        team=("chr-1", "chr-2"),
    )


@pytest.mark.parametrize("depth", fast.DEPTHS)
def test_the_core_follows_the_reference_on_the_reference_s_own_cases(depth):
    prices = cases.PRICES
    plans = [
        cases._plan(cases.CYCLE, cases.VALUES, {"chr-1": 3}, prices, {"chr-1": ["R-001", "R-002", "R-003"]}),
        cases._plan(
            cases.CYCLE,
            cases.VALUES,
            {"chr-1": 3},
            prices,
            {"chr-1": ["R-001", "R-002", "R-003"]},
            max_resets=0,
        ),
        cases._plan(cases.CYCLE, cases.VALUES, {"chr-1": 2}, prices, {"chr-1": []}),
    ]
    graph = {
        "chr-1": {
            ROOT: ["R-001", "R-005"],
            "R-001": ["R-002"],
            "R-002": ["R-003"],
            "R-003": ["R-004", "R-005"],
        }
    }
    values = {"R-001": 1.0, "R-002": 1.0, "R-003": 0.0, "R-004": 10.0, "R-005": 0.0}
    plans.append(
        cases._plan(
            graph, values, {"chr-1": 3}, {n: {"points": 1} for n in values}, {"chr-1": ["R-001", "R-002"]}
        )
    )
    for plan in plans:
        assert _same(plan, depth)


@pytest.mark.parametrize("depth", fast.DEPTHS)
def test_the_core_follows_the_reference_where_a_plan_settles(depth):
    """The reference's own settling cases, one for each move: the same puts, and (but for a
    screening plan, which is not settled) the settled plan first."""
    for name, (plan, tables, start, end, _moves) in cases.settle_cases().items():
        found = _same(plan, depth, warm={"chr-1": {"nodes": sorted(start)}}, tables=tables)
        assert found, name
        if depth != "screen":
            assert found[0][1] == "settled" and set(found[0][2]["chr-1"]["nodes"]) == end, name


def _random_start(plan, rng) -> dict:
    """A plan to start from: on each board a connected piece from the root within its points,
    all of them within the wallet, bought with no eye for what the account holds."""
    left = dict(plan.wallet) if plan.wallet is not None else None
    warm = {}
    # the nodes each board's model has (a bench board holds its green ones alone)
    for cid, board in fast._static(plan).boards.items():
        have, spent = [ROOT], 0
        for _step in range(rng.randint(0, 10)):
            edge = sorted(
                {m for n in have for m in board["adj"][n] if m not in have and m not in board["fix0"]}
            )
            if not edge:
                break
            n = rng.choice(edge)
            points, costs = board["pts"][n], board["mats"][n]
            if spent + points > board["budget"]:
                continue
            if left is not None and any(left[c] < q for c, q in costs.items()):
                continue
            have.append(n)
            spent += points
            if left is not None:
                for c, q in costs.items():
                    left[c] -= q
        warm[cid] = {"nodes": sorted(have)}
    return warm


def test_the_core_follows_the_reference_on_random_plans_to_settle():
    """Random boards whose team boards have Act levels, each solved from random plans: the
    core's puts are the reference's through every settling move, and every move is kept on some
    of them (the comparison is not of two planners that both do nothing)."""
    kept: dict = {}
    for seed in range(120):
        rng = random.Random(1000 + seed)
        plan = _random_plan(seed)
        plan.max_resets = None
        # every blue node is an Act node: four cooldown nodes and four rate nodes of one rate
        plan.act_kind = {f"B-{k:03d}": "Act.CD" if k < 5 else "Act.Prob" for k in range(1, 9)}
        plan.act_value = {f"B-{k:03d}": 50 for k in range(5, 9)}
        tables = {
            cid: {(k, s): float(rng.choice([0, 3, 8, 20])) for k in range(5) for s in range(0, 250, 50)}
            for cid in plan.team_chars
        }
        for depth in ("quick", "plan"):
            for _start in range(3):
                plan.clock.pop("fast_settled", None)
                _same(plan, depth, warm=_random_start(plan, rng), tables=tables)
                for move, count in plan.clock.get("fast_settled", {}).items():
                    kept[move] = kept.get(move, 0) + count
    assert set(kept) == {"acts", "back", "trade", "pay"}, kept


@pytest.mark.parametrize("seed", range(40))
def test_the_core_follows_the_reference_on_random_boards(seed):
    plan = _random_plan(seed)
    for depth in fast.DEPTHS:
        found = _same(plan, depth)
        if found and depth != "screen":
            # ... and from another plan of the same call (a warm start)
            _same(plan, depth, warm=found[0][2])


def _searched(plan, tables, warm, tries: int) -> list:
    """The constructions with the best one bought again in part, reference and core alike."""
    import planfast

    ours: list = []
    theirs: list = []
    found, _evals = fast._constructions(plan, tables, warm, "quick", ours, tries, 5)
    packed = fast._packed(plan)
    assert packed is not None
    got = planfast.found(packed, tables, "quick", warm, tries=tries, seed=5, trace=theirs)
    assert theirs == ours, fast._first_difference(ours, theirs, found, got)
    assert got == found, fast._first_difference(ours, theirs, found, got)
    return found


def test_the_core_buys_a_plan_again_in_part_as_the_reference_does():
    """Random boards, with and without Act levels, from the planner's own constructions and from a
    random plan: the same puts through every try, never a lower objective than without them, and
    a higher one on some (the comparison is not of two searches that both keep nothing)."""
    kept = valid = 0
    for seed in range(60):
        rng = random.Random(3000 + seed)
        plan = _random_plan(seed)
        tables = None
        if seed % 2:
            plan.max_resets = None
            plan.act_kind = {f"B-{k:03d}": "Act.CD" if k < 5 else "Act.Prob" for k in range(1, 9)}
            plan.act_value = {f"B-{k:03d}": 50 for k in range(5, 9)}
            tables = {
                cid: {(k, s): float(rng.choice([0, 3, 8, 20])) for k in range(5) for s in range(0, 250, 50)}
                for cid in plan.team_chars
            }
        for warm in (None, _random_start(plan, rng)):
            plain, _evals = fast._constructions(plan, tables, warm, "quick")
            found = _searched(plan, tables, warm, 12)
            assert bool(found) == bool(plain)
            if found:
                assert found[0][0] >= plain[0][0]
                kept += any(kind == "searched" for _v, kind, _b in found)
                # (an account may hold more than its points or the wallet pay for: such a start is not valid)
                if not fast.violations(plan, tables, plain[0][2]):
                    valid += 1
                    assert not fast.violations(plan, tables, found[0][2])
    assert kept >= 10 and valid >= 30


def test_inputs_with_other_values_pack_as_they_would_from_the_start():
    """`Packed.revalued` against a fresh `Packed` of the same values: the request of every solve,
    byte for byte, a node a board may not hold included."""
    import copy

    import planfast

    changed = 0
    for seed in range(20):
        rng = random.Random(seed)
        plan = _random_plan(seed)
        green = [n for n in plan.values if n[0] == "G"]
        plan.grouping_terms = {
            "gen": {
                "slope": 2.0,
                "amounts": {
                    (c, n): float(rng.choice([50, 150]))
                    for c in plan.all_chars
                    for n in green
                    if n in plan.graphs[c]
                },
            }
        }
        base = fast._static(plan)
        packed = planfast.Packed(base, plan.wallet, plan.max_resets, set(plan.team_chars))
        other = copy.copy(base)
        other.caps = [(3.5, 400.0)] * len(base.caps)
        other.boards = {}
        ban = None
        for cid, b in base.boards.items():
            coef = {n: rng.choice([0.0, -1.0, 1e-12, 5.0, 11.0]) for n in b["coef"]}
            capn = {n: [(i, a * 2.65) for i, a in terms] for n, terms in b["capn"].items()}
            other.boards[cid] = {
                **b,
                "coef": coef,
                "capn": capn,
                "worthy": {n for n, v in coef.items() if v > 1e-9}
                | set(capn)
                | set(b["cds"])
                | set(b["probs"]),
            }
            free = sorted(n for n in coef if n not in b["fix0"] and n not in b["fix1"])
            if ban is None and free:
                ban = (cid, free[0])
        fresh = planfast.Packed(other, plan.wallet, plan.max_resets, set(plan.team_chars))
        assert packed.revalued(other).request(None, "quick") == fresh.request(None, "quick")
        assert packed.request(None, "quick") != fresh.request(None, "quick")
        if ban is not None:
            cid, n = ban
            other.boards[cid] = {**other.boards[cid], "fix0": other.boards[cid]["fix0"] | {n}}
            fresh = planfast.Packed(other, plan.wallet, plan.max_resets, set(plan.team_chars))
            assert packed.revalued(other, without=ban).request(None, "quick") == fresh.request(None, "quick")
            changed += 1
    assert changed
