"""The Holowork lineup MILP (`holowork_plan.assign`) against every lineup enumerated, both scored
by the page's own scorer (`hbweb.holowork._score`)."""

from __future__ import annotations

import dataclasses
import itertools
import os
import random
import subprocess
import sys

import pytest
from hbweb import holowork as route

from hbuilder.domain import holowork as hw

holowork_plan = pytest.importorskip("holowork_plan")
pytest.importorskip("highspy")

SINGING_RED = "work-slot-1-grp-advent-facility-lv01-rank_03-item-skill_tree_leader"
SINGING_BLUE = "work-slot-1-grp-advent-facility-lv01-rank_03-item-skill_tree_card"
RECORDING_GREEN = "work-slot-3-grp-advent-facility-lv01-rank_03-item-skill_tree_allmember"
RECORDING_YELLOW = "work-slot-3-grp-advent-facility-lv01-rank_03-item-skill_tree_content"
GAMING = "work-slot-2-grp-advent-facility-lv01-rank_03-item-card_level_up"


def _work(wid: str, group: str, rewards: list[tuple[str, int]], prime: tuple[str, ...] = ()) -> dict:
    return {
        "data": {
            "id": wid,
            "difficulty": 3,
            "requiredMinutes": 480,
            "bonusCharacterIds": list(prime),
            "characterBonusCoefficientPermilUp": 100,
            "workEvaluationRankGroupId": group,
            "obtainableRewards": [{"resourceId": i, "quantity": str(q)} for i, q in rewards],
        }
    }


def _cubes(colour_item: str, cube: tuple[int, int], hexa: tuple[int, int]) -> list[tuple[str, int]]:
    return [
        (f"{colour_item}-1", cube[0]),
        (f"{colour_item}-1", cube[1]),
        (f"{colour_item}-2", hexa[0]),
        (f"{colour_item}-2", hexa[1]),
    ]


OFFERS = hw.parse_offers(
    [
        _work(SINGING_RED, "sing", _cubes("item-skill_tree_leader", (6, 19), (0, 1))),
        _work(SINGING_BLUE, "sing", _cubes("item-skill_tree_card", (6, 19), (0, 1))),
        _work(RECORDING_GREEN, "rec", _cubes("item-skill_tree_allmember", (7, 23), (0, 2))),
        _work(RECORDING_YELLOW, "rec", _cubes("item-skill_tree_content", (7, 23), (0, 2))),
        _work(GAMING, "game", [("item-card_level_up", 1000), ("item-card_level_up", 3000)]),
    ]
)
THRESHOLDS = {
    "sing": {"D": 0, "C": 41500, "B": 46500, "A": 54000, "S": 64000},
    "rec": {"D": 0, "C": 54000, "B": 68500, "A": 85000, "S": 105000},
    "game": {"D": 0, "C": 41500, "B": 46500, "A": 54000, "S": 64000},
}


def _value(offer: hw.Offer, team: list[str], power, bonus, weights) -> float:
    if not team:
        return 0.0
    doc: dict = {}
    members = [{"chr": c, "power": power[c], "prime": c in offer.bonus_characters} for c in team]
    route._score(doc, offer, members, THRESHOLDS, bonus, weights, {})
    return hw.objective_value({r["item"]: r["quantity"] for r in doc["rewards"]}, weights)


def _total(plan, slots, power, bonus, weights, milestone, offers=OFFERS) -> float:
    placed = [c for team in plan.values() for c in team]
    return sum(_value(offers[w], plan[n], power, bonus, weights) for n, w in slots) + sum(
        milestone.get(c, 0.0) for c in placed
    )


def _solved(slots, power, bonus, weights, milestone, offers=OFFERS) -> dict[int, list[str]]:
    problems = [
        route._problem(
            n,
            offers[w],
            dict(power),
            THRESHOLDS[offers[w].rank_group],
            weights,
            bonus,
            prime=frozenset(offers[w].bonus_characters),
            prime_permil=offers[w].bonus_permil,
        )
        for n, w in slots
    ]
    plan = holowork_plan.assign(problems, milestone)
    assert plan is not None
    return plan


def _enumerated(slots, power, bonus, weights, milestone, offers=OFFERS) -> float:
    best = 0.0
    names = list(power)
    for where in itertools.product(range(len(slots) + 1), repeat=len(names)):
        plan = {
            n: [c for c, k in zip(names, where, strict=True) if k == i + 1] for i, (n, _w) in enumerate(slots)
        }
        if any(len(t) > hw.MAX_MEMBERS for t in plan.values()):
            continue
        best = max(best, _total(plan, slots, power, bonus, weights, milestone, offers))
    return best


# the same offers with Prime Members: P and Q in Singing, A and Q in Recording
PRIME_OFFERS = hw.parse_offers(
    [
        _work(SINGING_RED, "sing", _cubes("item-skill_tree_leader", (6, 19), (0, 1)), ("P", "Q")),
        _work(SINGING_BLUE, "sing", _cubes("item-skill_tree_card", (6, 19), (0, 1)), ("P", "Q")),
        _work(RECORDING_GREEN, "rec", _cubes("item-skill_tree_allmember", (7, 23), (0, 2)), ("A", "Q")),
        _work(GAMING, "game", [("item-card_level_up", 1000), ("item-card_level_up", 3000)], ("P",)),
    ]
)


def test_a_weaker_prime_member_is_worth_more_than_a_stronger_holomem():
    """Singing reaches S at 64,000: A and P sum 59,000, raised by P's ten percent to 64,901 (the
    float32 factor is a hair over 1.1). With the bonus on P's card alone (61,900) they would
    reach A. A and B (60,000) reach A only."""
    power = {"A": 30_000, "B": 30_000, "P": 29_000, "C": 25_000}
    bonus = {c: {"cube": 0} for c in power}
    weights = hw.parse_weights("red:1,green:1")
    no_prime = {**PRIME_OFFERS, RECORDING_GREEN: OFFERS[RECORDING_GREEN]}
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    plan = _solved(slots, power, bonus, weights, {}, no_prime)
    assert "P" in plan[1] and len(plan[1]) == 2
    doc: dict = {}
    members = [{"chr": c, "power": power[c], "prime": c == "P"} for c in plan[1]]
    route._score(doc, no_prime[SINGING_RED], members, THRESHOLDS, bonus, weights, {})
    assert (doc["power"], doc["rank"]) == (64_901, "S")
    got = _total(plan, slots, power, bonus, weights, {}, no_prime)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, {}, no_prime), abs=1e-9)


@pytest.mark.parametrize("seed", range(16))
def test_the_lineups_with_prime_members_match_the_enumeration(seed):
    rng = random.Random(500 + seed)
    names = "ABCDPQ"[: rng.choice((5, 6))] + "PQ"[: rng.choice((0, 1, 2))]
    names = "".join(dict.fromkeys(names))
    power = {c: rng.randrange(12_000, 46_000) for c in names}
    bonus = {c: {"cube": rng.choice((0, 0, 40, 80, 120, 200))} for c in names}
    weights = rng.choice([hw.parse_weights("red:1,green:1"), hw.parse_weights("green:2,red:1")])
    slots = rng.choice(
        [
            [(1, SINGING_RED), (3, RECORDING_GREEN)],
            [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)],
        ]
    )
    milestone = {c: rng.choice((0.0, 0.0, 0.5)) for c in names}
    plan = _solved(slots, power, bonus, weights, milestone, PRIME_OFFERS)
    used = [c for team in plan.values() for c in team]
    assert len(used) == len(set(used)) and all(len(t) <= hw.MAX_MEMBERS for t in plan.values())
    got = _total(plan, slots, power, bonus, weights, milestone, PRIME_OFFERS)
    want = _enumerated(slots, power, bonus, weights, milestone, PRIME_OFFERS)
    assert got == pytest.approx(want, abs=1e-9)


def test_a_sum_a_hair_below_a_threshold_is_not_counted_at_its_rank():
    """A and B, Prime in Recording, sum 57,082.498 against the 57,082.498046875 Recording's B
    needs with two Prime Members: within HiGHS's feasibility tolerance, but a team power of
    68,499 against 68,500. Counted at B, AB / CD pays 24 Cubes; the best lineups, 27."""
    offers = hw.parse_offers(
        [
            _work(SINGING_RED, "sing", _cubes("item-skill_tree_leader", (6, 19), (0, 1))),
            _work(RECORDING_GREEN, "rec", _cubes("item-skill_tree_allmember", (7, 23), (0, 2)), ("A", "B")),
        ]
    )
    power = {c: p * (1 + 846 / 10000) for c, p in zip("ABCD", (25_649, 26_981, 23_660, 24_105), strict=True)}
    assert hw.team_power([power["A"], power["B"]], 2, 100) == 68_499
    bonus = {c: {"cube": 0} for c in power}
    weights = hw.parse_weights("red:1,green:1")
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    plan = _solved(slots, power, bonus, weights, {}, offers)
    got = _total(plan, slots, power, bonus, weights, {}, offers)
    want = _enumerated(slots, power, bonus, weights, {}, offers)
    assert sorted(plan[3]) != ["A", "B"]
    assert got == pytest.approx(want, abs=1e-9)
    assert want == pytest.approx(27.002, abs=1e-9)  # 27 Cubes and 2 Hexas worth a thousandth each


def test_eight_lineups_a_hair_below_s_keep_their_a():
    """Eight holomems of equal power: every five of them sum 104,999.0039, 0.00000025 below the
    least sum that reaches S (105,000), within HiGHS's tolerance. The plan raises S's row and
    keeps a lineup at A instead of rejecting all 56 one by one."""
    one = hw.approximate_card_work_power((6_353, 6_353, 6_354), (4_361, 4_361, 4_362), 63, 561)
    power = dict.fromkeys("ABCDEFGH", one)
    assert hw.team_power([one] * 5) == 104_999
    bonus = {c: {"cube": 0} for c in power}
    weights = hw.parse_weights("green:1")
    slots = [(3, RECORDING_GREEN)]
    plan = _solved(slots, power, bonus, weights, {})
    assert len(plan[3]) == 5
    assert hw.rank_of(hw.team_power([one] * 5), THRESHOLDS["rec"]) == "A"
    got = _total(plan, slots, power, bonus, weights, {})
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, {}), abs=1e-9)


@pytest.mark.parametrize("seed", [*range(10), 15, 114])
def test_lineups_a_hair_either_side_of_a_threshold_match_the_enumeration(seed):
    """Cards whose sums fall within a ten-millionth to a ten-thousandth of a rank's least sum,
    either side: what HiGHS lets through its tolerance is corrected without losing a lineup
    that does reach the rank."""
    rng = random.Random(seed)
    names = "ABCDEFG"[: rng.choice((5, 6, 7))]
    offers = rng.choice([OFFERS, PRIME_OFFERS])
    least = hw.least_sum_for(rng.choice([68_500, 85_000, 105_000, 54_000, 64_000, 46_500]), 0, 0)
    base = least / rng.choice((2, 3, 4, 5))
    power = {
        c: base
        + rng.choice((-1, 0, 1)) * rng.choice((1e-7, 3e-7, 1e-6, 1e-4))
        + rng.choice((0, 0, 0, 7.5, -3.25))
        for c in names
    }
    bonus = {c: {"cube": rng.choice((0, 0, 40, 80))} for c in names}
    weights = rng.choice([hw.parse_weights("red:1,green:1"), hw.parse_weights("green:2,red:1")])
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    plan = _solved(slots, power, bonus, weights, {}, offers)
    got = _total(plan, slots, power, bonus, weights, {}, offers)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, {}, offers), abs=1e-9)


def test_the_rounded_up_bonus_counts_as_the_page_counts_it():
    """Singing red and Recording green, weights 1 and 1: AC / BDEF gives 56 Cubes, the best
    lineups 57 (each item is rounded up after the bonus, so the bonus is not linear)."""
    power = {"A": 42869, "B": 43527, "C": 30896, "D": 23024, "E": 22856, "F": 37650}
    permil = {"A": 0, "B": 200, "C": 0, "D": 160, "E": 120, "F": 120}
    bonus = {c: {"cube": b} for c, b in permil.items()}
    weights = hw.parse_weights("red:1,green:1")
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    old = {1: ["A", "C"], 3: ["B", "F", "D", "E"]}
    assert _total(old, slots, power, bonus, weights, {}) == pytest.approx(56.005)
    best = _enumerated(slots, power, bonus, weights, {})
    assert best == pytest.approx(57.005)
    plan = _solved(slots, power, bonus, weights, {})
    assert _total(plan, slots, power, bonus, weights, {}) == pytest.approx(best, abs=1e-9)


@pytest.mark.parametrize("scale", [1e-7, 1e-3, 1.0, 1e4])
def test_the_scale_of_the_weights_does_not_change_the_lineups(scale):
    """The counterexample's weights times `scale` keep the same order of preferences: the
    lineups still pay 57 Cubes and 5 Hexas."""
    power = {"A": 42869, "B": 43527, "C": 30896, "D": 23024, "E": 22856, "F": 37650}
    permil = {"A": 0, "B": 200, "C": 0, "D": 160, "E": 120, "F": 120}
    bonus = {c: {"cube": b} for c, b in permil.items()}
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    plan = _solved(slots, power, bonus, {"red": scale, "green": scale}, {})
    assert _total(plan, slots, power, bonus, hw.parse_weights("red:1,green:1"), {}) == pytest.approx(57.005)


def test_a_large_term_every_lineup_shares_does_not_hide_a_small_one():
    """One holomem, a finished-works prize of 10,000,000 units wherever it goes, and half a unit
    more in slot 1: it works in slot 1, though slot 2 would give it the higher rank."""
    one_item = [holowork_plan.Item(0.5, dict.fromkeys(hw.RANKS, 4), False)]
    low = {"D": 0, "C": 10, "B": 20, "A": 30, "S": 40}
    high = {"D": 0, "C": 100, "B": 200, "A": 300, "S": 400}
    problems = [
        holowork_plan.SlotProblem(slot=1, power={"a": 50}, thresholds=high, items=one_item, bonus={}),
        holowork_plan.SlotProblem(slot=2, power={"a": 50}, thresholds=low, items=[], bonus={}),
    ]
    assert holowork_plan.assign(problems, {"a": 10_000_000.0}) == {1: ["a"], 2: []}
    assert holowork_plan.assign(problems, {"a": 1.0}) == {1: ["a"], 2: []}


def _two_slots(first: tuple[float, int], second: tuple[float, int]) -> list:
    """One holomem of 40,000 power: rank D in slot 1, rank C in slot 2 (the tie-break's pick);
    each slot pays (units, pieces) at every rank, no bonus raises it."""
    in_d = {"D": 0, "C": 50_000, "B": 60_000, "A": 70_000, "S": 80_000}
    in_c = {"D": 0, "C": 30_000, "B": 60_000, "A": 70_000, "S": 80_000}
    return [
        holowork_plan.SlotProblem(
            slot=1,
            power={"a": 40_000},
            thresholds=in_d,
            items=[holowork_plan.Item(first[0], dict.fromkeys(hw.RANKS, 4 * first[1]), False)],
            bonus={},
        ),
        holowork_plan.SlotProblem(
            slot=2,
            power={"a": 40_000},
            thresholds=in_c,
            items=[holowork_plan.Item(second[0], dict.fromkeys(hw.RANKS, 4 * second[1]), False)],
            bonus={},
        ),
    ]


@pytest.mark.parametrize("weight", [1.0, 1e-7])
def test_the_tie_break_never_gives_up_two_units_of_the_objective(weight):
    """6 x 116,666,667 = 700,000,002 in slot 1 against 7 x 100,000,000 = 700,000,000 in slot 2,
    where the holomem would rank higher: it works in slot 1."""
    problems = _two_slots((116_666_667 * weight, 6), (100_000_000 * weight, 7))
    assert holowork_plan.assign(problems) == {1: ["a"], 2: []}


@pytest.mark.parametrize("weight", [1.0, 1e-7])
def test_a_shared_prize_of_ten_million_does_not_hide_half_a_unit_between_two_rewards(weight):
    """A finished-works prize of 10,000,000 wherever the holomem goes, 2,000.5 in slot 1 and
    2,000 in slot 2: slot 1."""
    problems = _two_slots((2_000.5 * weight, 1), (2_000 * weight, 1))
    assert holowork_plan.assign(problems, {"a": 10_000_000 * weight}) == {1: ["a"], 2: []}


@pytest.mark.parametrize("scale", [1e-6, 1e5])
@pytest.mark.parametrize("seed", range(6))
def test_the_lineups_match_the_enumeration_at_other_scales(seed, scale):
    rng = random.Random(1000 + seed)
    names = "ABCDEF"[: rng.choice((5, 6))]
    power = {c: rng.randrange(12_000, 46_000) for c in names}
    bonus = {c: {"cube": rng.choice((0, 0, 40, 80, 120, 160, 200, 280))} for c in names}
    weights = {k: v * scale for k, v in hw.parse_weights("green:2,red:1").items()}
    slots = [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)]
    milestone = {c: rng.choice((0.0, 0.0, 0.5, 2.0)) * scale for c in names}
    plan = _solved(slots, power, bonus, weights, milestone)
    got = _total(plan, slots, power, bonus, weights, milestone)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, milestone), rel=1e-12, abs=0)


@pytest.mark.parametrize("seed", range(24))
def test_the_lineups_match_the_enumeration(seed):
    rng = random.Random(seed)
    names = "ABCDEFG"[: rng.choice((5, 6, 7))]
    power = {c: rng.randrange(12_000, 46_000) for c in names}
    bonus = {c: {"cube": rng.choice((0, 0, 40, 80, 120, 160, 200, 280))} for c in names}
    weights = rng.choice(
        [
            hw.parse_weights("red:1,green:1"),
            hw.parse_weights("green:2,red:1"),
            hw.parse_weights("green"),
            hw.parse_weights("red:1,green:0.3"),
            hw.parse_weights("yellow:1,blue:3"),
        ]
    )
    slots = rng.choice(
        [
            [(1, SINGING_RED), (3, RECORDING_GREEN)],
            [(1, SINGING_BLUE), (3, RECORDING_YELLOW)],
            [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)],
        ]
    )
    milestone = {c: rng.choice((0.0, 0.0, 0.5, 2.0)) for c in names}
    plan = _solved(slots, power, bonus, weights, milestone)
    used = [c for team in plan.values() for c in team]
    assert len(used) == len(set(used)) and all(len(t) <= hw.MAX_MEMBERS for t in plan.values())
    got = _total(plan, slots, power, bonus, weights, milestone)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, milestone), abs=1e-9)


@pytest.mark.parametrize("seed", range(12))
def test_the_lineups_match_the_enumeration_with_the_pages_cube_priority(seed):
    """The page's priority weighs its colours 8, 4, 2 and 1 (each place twice the next), so a
    blue Hexa (a thousandth of a Cube) at 1 meets a green Cube at 8."""
    rng = random.Random(2000 + seed)
    names = "ABCDEFG"[: rng.choice((5, 6, 7))]
    power = {c: rng.randrange(12_000, 46_000) for c in names}
    bonus = {c: {"cube": rng.choice((0, 0, 40, 80, 120, 160, 200, 280))} for c in names}
    weights = hw.parse_weights(
        rng.choice(["green:8,yellow:4,red:2,blue:1", "red:8,blue:4,green:2,yellow:1", "green:8,red:4"])
    )
    slots = rng.choice(
        [
            [(1, SINGING_RED), (3, RECORDING_GREEN)],
            [(1, SINGING_BLUE), (3, RECORDING_YELLOW)],
            [(1, SINGING_BLUE), (2, GAMING), (3, RECORDING_GREEN)],
        ]
    )
    milestone = {c: rng.choice((0.0, 0.0, 0.5, 2.0)) * 8 for c in names}
    plan = _solved(slots, power, bonus, weights, milestone)
    got = _total(plan, slots, power, bonus, weights, milestone)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, milestone), abs=1e-9)


LADDER = "green:8,yellow:4,red:2,blue:1"
# Gaming harder than Singing, so a lineup that reaches S in one does not in the other
HARD_GAME = {**THRESHOLDS, "game": {"D": 0, "C": 60_000, "B": 65_000, "A": 70_000, "S": 80_000}}


def _fifth(slots, power, bonus, weights, *, only=None, guarded=True, milestone=None, kept=None):
    """The lineups with the fifth place: Gaming pays its Lesson Pt as Cube equivalents. `only`
    gives a slot its own holomems; `guarded=False` drops the guard of the colours above the last."""
    cubes = route.cube_equivalents(OFFERS)
    problems = []
    for n, w in slots:
        sp = route._problem(
            n,
            OFFERS[w],
            dict((only or {}).get(n, power)),
            HARD_GAME[OFFERS[w].rank_group],
            weights,
            bonus,
            cubes,
        )
        if not guarded:
            sp = dataclasses.replace(sp, items=[dataclasses.replace(it, guarded=False) for it in sp.items])
        problems.append(sp)
    plan = holowork_plan.assign(problems, milestone, kept)
    assert plan is not None
    return plan


def _paid(plan, slots, power, bonus, weights) -> dict[str, int]:
    out: dict[str, int] = {}
    for n, w in slots:
        if plan[n]:
            doc: dict = {}
            members = [{"chr": c, "power": power[c]} for c in plan[n]]
            route._score(doc, OFFERS[w], members, HARD_GAME, bonus, weights, {})
            for r in doc["rewards"]:
                out[r["item"]] = out.get(r["item"], 0) + r["quantity"]
    return out


def test_a_slot_without_cubes_reaches_s_for_one_cube_of_the_last_colour():
    """Gaming reaches S with n, A without; n's cube node adds one Blue Cube in Singing (19 to 20,
    rounded up). Gaming's rise from A to S (500 Lesson Pt of 3,000, a Cube equivalent of 21 at
    half Blue's weight) is worth more than that Blue Cube: n goes to Gaming. Without the fifth
    place it stays in Singing. Recording (its own holomems) keeps its 23 Green Cubes."""
    recording = {f"r{k}": 21_000 for k in range(5)}
    power = {"a": 64_000, "n": 10_000, "g": 72_000}
    everyone = {**power, **recording}
    bonus = {c: {"cube": 40 if c == "n" else 0} for c in everyone}
    weights = hw.parse_weights(LADDER)
    slots = [(1, SINGING_BLUE), (2, GAMING), (3, RECORDING_GREEN)]
    only = {1: power, 2: power, 3: recording}
    plan = _fifth(slots, power, bonus, weights, only=only)
    assert plan == {1: ["a"], 2: ["g", "n"], 3: sorted(recording)}
    without = {1: ["a", "n"], 2: ["g"], 3: sorted(recording)}
    got = _paid(plan, slots, everyone, bonus, weights)
    was = _paid(without, slots, everyone, bonus, weights)
    assert got["item-skill_tree_card-1"] == was["item-skill_tree_card-1"] - 1 == 19
    assert got["item-skill_tree_allmember-1"] == was["item-skill_tree_allmember-1"] == 23
    assert got["item-skill_tree_allmember-2"] == was["item-skill_tree_allmember-2"]
    assert got["item-card_level_up"] == 3000 and was["item-card_level_up"] == 2500
    # without the fifth place, Gaming pays nothing the objective values: n stays in Singing
    cubes_only = [
        route._problem(n, OFFERS[w], dict(only[n]), HARD_GAME[OFFERS[w].rank_group], weights, bonus)
        for n, w in slots
    ]
    assert holowork_plan.assign(cubes_only) == without


def test_the_fifth_place_never_takes_a_cube_of_a_colour_above_the_last():
    """n's cube node adds one Red Cube in Singing; in Gaming it lifts g from B to S, worth 3.5
    at half Blue's weight, more than that Red Cube's 2. Red is above Blue, the last colour on:
    n stays in Singing, and without the guard it would go. With Singing in Blue, or with Red the
    last colour on, n goes to Gaming."""
    power = {"a": 64_000, "n": 17_000, "g": 65_000}
    bonus = {c: {"cube": 40 if c == "n" else 0} for c in power}
    red = [(1, SINGING_RED), (2, GAMING)]
    plan = _fifth(red, power, bonus, hw.parse_weights(LADDER))
    assert plan == {1: ["a", "n"], 2: ["g"]}
    assert _paid(plan, red, power, bonus, hw.parse_weights(LADDER))["item-skill_tree_leader-1"] == 20
    unguarded = _fifth(red, power, bonus, hw.parse_weights(LADDER), guarded=False)
    assert (
        "n" in unguarded[2]
        and _paid(unguarded, red, power, bonus, hw.parse_weights(LADDER))["item-skill_tree_leader-1"] == 19
    )
    blue = [(1, SINGING_BLUE), (2, GAMING)]
    for slots, weights in ((blue, LADDER), (red, "green:8,red:4")):
        traded = _fifth(slots, power, bonus, hw.parse_weights(weights))
        assert "n" in traded[2] and len(traded[1]) == 1, weights
        assert _paid(traded, slots, power, bonus, hw.parse_weights(weights))["item-card_level_up"] == 3000


def test_the_fifth_place_never_takes_an_achievement_share_of_a_colour_above_the_last():
    """Five holomems of 16,000 take Gaming to S; with m (10,000) in place of one, A. m's share
    of a Green achievement prize (1 unit) is worth less than Gaming's rise to S (1.75): unguarded,
    m is left out; guarded, it keeps its place and Gaming stays at A."""
    power = {**{f"p{k}": 16_000 for k in range(5)}, "m": 10_000}
    bonus = {c: {"cube": 0} for c in power}
    weights = hw.parse_weights(LADDER)
    share = {"m": 1.0}
    assert "m" not in _fifth([(2, GAMING)], power, bonus, weights, milestone=share)[2]
    plan = _fifth([(2, GAMING)], power, bonus, weights, milestone=share, kept={"green": share})
    assert "m" in plan[2] and _paid(plan, [(2, GAMING)], power, bonus, weights)["item-card_level_up"] == 2500


REVIEW = "red:8,green:4,yellow:2,blue:1"


def _plain(slots, power, bonus, weights, milestone=None):
    """The lineups without the fifth place: only cubes and achievements count."""
    problems = [
        route._problem(n, OFFERS[w], dict(power), HARD_GAME[OFFERS[w].rank_group], weights, bonus)
        for n, w in slots
    ]
    plan = holowork_plan.assign(problems, milestone)
    assert plan is not None
    return plan


def _guarded_cubes(paid: dict[str, int]) -> dict[str, int]:
    return {k: v for k, v in paid.items() if "skill_tree_card" not in k and "card_level_up" not in k}


def test_the_fifth_place_keeps_a_plan_when_the_first_is_feasible():
    """Five holomems for Red Singing, Gaming and Green Recording: the plan without the fifth place
    exists, so the plan with it exists too. It keeps every Red and Green Cube and Gaming works:
    B and C are a tie between Gaming and Recording (both at D in either), and a working slot
    ranks above an empty one."""
    power = dict(zip("ABCDE", (25_000, 13_000, 21_000, 29_000, 12_000)))
    bonus = {c: {"cube": x} for c, x in zip(power, (200, 0, 0, 200, 80))}
    weights = hw.parse_weights(REVIEW)
    slots = [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)]
    base = _plain(slots, power, bonus, weights)
    plan = _fifth(slots, power, bonus, weights)
    assert base[1] == plan[1] == ["D", "A", "E"]
    for got in (base, plan):
        assert sorted(got[2] + got[3]) == ["B", "C"] and len(got[2]) == len(got[3]) == 1
    assert _guarded_cubes(_paid(plan, slots, power, bonus, weights)) == _guarded_cubes(
        _paid(base, slots, power, bonus, weights)
    )


def test_the_fifth_place_never_trades_cubes_between_colours_above_the_last():
    """Red Singing and Green Recording share six holomems. A plan that gives Red one Cube more
    and Green two fewer weighs the same as the first plan once Gaming's fifth place is added; it
    is still refused: no material of a colour above the last pays less than without the fifth
    place."""
    power = dict(zip("ABCDEF", (36_000, 41_000, 27_000, 38_000, 43_000, 17_000)))
    bonus = {c: {"cube": x} for c, x in zip(power, (80, 40, 200, 160, 40, 0))}
    weights = hw.parse_weights(REVIEW)
    slots = [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)]
    base = _guarded_cubes(_paid(_plain(slots, power, bonus, weights), slots, power, bonus, weights))
    got = _guarded_cubes(_paid(_fifth(slots, power, bonus, weights), slots, power, bonus, weights))
    assert all(got.get(k, 0) >= v for k, v in base.items()), (got, base)


CHAT = "work-slot-4-grp-advent-facility-lv01-rank_03-item-card_limit_break-attribute_1"
CHAT_OFFER = hw.parse_offers(
    [
        _work(
            CHAT,
            "chat",
            [("item-card_limit_break-attribute_1-1", 2), ("item-card_limit_break-attribute_1-1", 8)],
        )
    ]
)[CHAT]
CHAT_RANKS = {"D": 0, "C": 41_500, "B": 50_500, "A": 64_000, "S": 73_500}


def test_the_fifth_place_counts_the_node_bonus_of_what_it_pays():
    """Gaming and Casual Chat, four holomems; only n carries a Lesson Pt node (+20%). Gaming with
    a and n pays 3,000 Lesson Pt at A, as much as at S with a and s; Chat with b and s reaches S
    (8). Counting the bonus, the fifth place keeps that plan: Chat does not drop to A for a rank
    Gaming pays nothing for."""
    power = {"a": 60_000, "b": 58_000, "s": 20_000, "n": 10_000}
    bonus = {c: {"lesson": 200 if c == "n" else 0} for c in power}
    weights = hw.parse_weights(LADDER)
    offers = {2: OFFERS[GAMING], 4: CHAT_OFFER}
    ranks = {2: HARD_GAME["game"], 4: CHAT_RANKS}
    cubes = route.cube_equivalents(OFFERS)
    problems = [route._problem(n, o, dict(power), ranks[n], weights, bonus, cubes) for n, o in offers.items()]
    plan = holowork_plan.assign(problems)
    assert plan is not None
    paid = {}
    for n, o in offers.items():
        doc: dict = {}
        route._score(
            doc,
            o,
            [{"chr": c, "power": power[c]} for c in plan[n]],
            {"game": ranks[2], "chat": CHAT_RANKS},
            bonus,
            weights,
            {},
        )
        paid[n] = (doc["rank"], sum(r["quantity"] for r in doc["rewards"]))
    assert paid == {2: ("A", 3000), 4: ("S", 8)}, plan


def _plan_paid(slots, bonus, weights, ranks=None, milestone=None, kept=None):
    """The lineups with the fifth place for `slots` (`(slot, offer, {holomem: power})`) and what
    each slot pays as the page scores it: `{slot: (rank, {item: quantity})}`."""
    cubes = route.cube_equivalents(OFFERS)
    ranks = ranks or {}
    thr = {**HARD_GAME, **{o.rank_group: r for o, r in ranks.values()}}
    problems = [route._problem(n, o, dict(p), thr[o.rank_group], weights, bonus, cubes) for n, o, p in slots]
    plan = holowork_plan.assign(problems, milestone, kept)
    assert plan is not None
    paid = {}
    for n, o, p in slots:
        doc: dict = {}
        if plan[n]:
            route._score(doc, o, [{"chr": c, "power": p[c]} for c in plan[n]], thr, bonus, weights, {})
        got: dict[str, int] = {}
        for r in doc.get("rewards", []):
            got[r["item"]] = got.get(r["item"], 0) + r["quantity"]
        paid[n] = (doc.get("rank"), got)
    return plan, paid


def test_a_holomem_a_protected_slot_can_spare_goes_to_the_empty_slot():
    """a and b take Singing to S on their own; n, Prime in Singing, adds only power there. Gaming
    is free: n goes there (D, 1,200 Lesson Pt with its node), Singing keeps S and its Red Cubes.
    With c and d in Gaming too, n still goes: S and 3,600."""
    weights = hw.parse_weights(LADDER)
    bonus = {c: {"lesson": 200 if c == "n" else 0} for c in "abncd"}
    sing = {"a": 32_000, "b": 32_000, "n": 13_200}
    game = {"a": 32_000, "b": 32_000, "n": 12_000}
    plan, paid = _plan_paid([(1, OFFERS[SINGING_RED], sing), (2, OFFERS[GAMING], game)], bonus, weights)
    assert plan == {1: ["a", "b"], 2: ["n"]}
    assert paid[1] == ("S", {"item-skill_tree_leader-1": 19, "item-skill_tree_leader-2": 1})
    assert paid[2] == ("D", {"item-card_level_up": 1200})
    more = {"c": 40_000, "d": 40_000}
    plan, paid = _plan_paid(
        [(1, OFFERS[SINGING_RED], {**sing, **more}), (2, OFFERS[GAMING], {**game, **more})], bonus, weights
    )
    assert plan == {1: ["a", "b"], 2: ["c", "d", "n"]}
    assert paid[1][0] == "S" and paid[1][1]["item-skill_tree_leader-1"] == 19
    assert paid[2] == ("S", {"item-card_level_up": 3600})


def test_a_protected_slot_swaps_a_member_when_it_keeps_its_rank_and_cubes():
    """p and r are Prime in Singing, so the plan without the fifth place puts both there and q in
    Gaming. q and r keep Singing at S with the same Red Cubes, and p's Lesson Pt node is worth
    200 more in Gaming: p and q swap."""
    weights = hw.parse_weights(LADDER)
    bonus = {c: {"lesson": 200 if c == "p" else 0} for c in "pqr"}
    sing = {"p": 33_000, "q": 32_000, "r": 33_000}
    game = {"p": 30_000, "q": 32_000, "r": 30_000}
    plan, paid = _plan_paid([(1, OFFERS[SINGING_RED], sing), (2, OFFERS[GAMING], game)], bonus, weights)
    assert sorted(plan[1]) == ["q", "r"] and plan[2] == ["p"]
    assert paid[1] == ("S", {"item-skill_tree_leader-1": 19, "item-skill_tree_leader-2": 1})
    assert paid[2] == ("D", {"item-card_level_up": 1200})


def test_the_fifth_place_counts_what_the_page_pays_after_rounding_up():
    """Gaming and Casual Chat, four holomems of 40,000. Before rounding up, Chat pays 9.92 with
    B and C and 9.60 with C and D: both pay 10. A and D in Gaming pay 90 Lesson Pt more than A
    and B: AD / BC, 3,690 and 10."""
    weights = hw.parse_weights(LADDER)
    nodes = {"A": (200, 0), "B": (0, 40), "C": (0, 160), "D": (30, 80)}
    bonus = {c: {"lesson": lesson, "training": training} for c, (lesson, training) in nodes.items()}
    power = dict.fromkeys(nodes, 40_000)
    plan, paid = _plan_paid(
        [(2, OFFERS[GAMING], power), (4, CHAT_OFFER, power)],
        bonus,
        weights,
        ranks={4: (CHAT_OFFER, CHAT_RANKS)},
    )
    assert paid[2] == ("S", {"item-card_level_up": 3690})
    assert paid[4] == ("S", {"item-card_limit_break-attribute_1-1": 10})


def _guarded_pay(sp, team) -> dict[str, int]:
    """What `team` pays of each guarded item in the slot, counted as the model counts it."""
    if not team:
        return {}
    total = sum(sp.power[c] for c in team)
    ranks = [r for r in hw.RANKS if r in sp.thresholds and total >= sp.thresholds[r]]
    if not ranks:
        return {}
    rank, summed = ranks[-1], sum(sp.bonus.get(c, 0) for c in team)
    out: dict[str, int] = {}
    for it in sp.items:
        if it.guarded:
            q = -(-it.base4[rank] * (1000 + summed) // 4000) if it.bonusable else -(-it.base4[rank] // 4)
            out[it.key] = out.get(it.key, 0) + q
    return out


def _comparison(case: int):
    """Case `case` of 800: `(problems, milestone, guarded shares)`. 0-499: Singing Red, Gaming and
    Green Recording with 5 to 7 holomems; 500-659: the twelve holomems of the achievement case in
    other orders; 660-799: a slot paying Blue and Red with Gaming, Green and Red shares."""
    weights = hw.parse_weights(LADDER)
    cubes = route.cube_equivalents(OFFERS)
    if case < 500:
        rng = random.Random(case)
        names = "ABCDEFG"[: rng.choice((5, 6, 7))]
        power = {c: rng.randrange(12_000, 46_000) for c in names}
        bonus = {
            c: {
                "cube": rng.choice((0, 0, 40, 80, 120, 160, 200, 280)),
                "lesson": rng.choice((0, 0, 100, 200)),
            }
            for c in names
        }
        slots = [(1, SINGING_RED), (2, GAMING), (3, RECORDING_GREEN)]
        problems = [
            route._problem(n, OFFERS[w], dict(power), HARD_GAME[OFFERS[w].rank_group], weights, bonus, cubes)
            for n, w in slots
        ]
        return problems, None, None
    if case < 660:
        import test_holowork_route as r  # noqa: PLC0415 -- the route's offers of the achievement case

        rng = random.Random(case - 500)
        order = list("ABCDEFGHIJKL")
        rng.shuffle(order)
        power = {c: {"K": 12_000, "L": 24_000}.get(c, 14_000) for c in order}
        share = {c: {"J": 4.0, "K": 0.0, "L": 3.2}.get(c, 16.0) for c in order}
        own = route.cube_equivalents({k: r.OFFERS[k] for k in (r.BLUE, r.RED, r.GAMING)})
        problems = [
            route._problem(n, r.OFFERS[key], dict(power), HARD_GAME[g], weights, {"K": {"cube": 200}}, own)
            for n, key, g in [(1, r.BLUE, "sing"), (2, r.GAMING, "game")]
        ]
        return problems, share, {"green": share}
    rng = random.Random(case - 500)
    names = "ABCDEFGHIJKL"
    power = {c: rng.randrange(10, 22) * 1000 for c in names}
    bonus = {c: {"cube": rng.choice([0, 40, 120, 200]), "lesson": rng.choice([0, 100, 200])} for c in names}
    green = {c: 8 / rng.choice([1, 2, 4, 8, 16, 30, 35]) for c in names}
    red = {c: 2 / rng.choice([1, 2, 4, 8, 16, 30, 35]) for c in names}
    sing = route._problem(1, OFFERS[SINGING_BLUE], dict(power), HARD_GAME["sing"], weights, bonus, cubes)
    also = route._problem(1, OFFERS[SINGING_RED], dict(power), HARD_GAME["sing"], weights, bonus, cubes)
    sing = dataclasses.replace(sing, items=[*sing.items, *also.items])
    game = route._problem(2, OFFERS[GAMING], dict(power), HARD_GAME["game"], weights, bonus, cubes)
    return [sing, game], {c: green[c] + red[c] for c in names}, {"green": green, "red": red}


@pytest.mark.parametrize("chunk", range(32))
def test_the_fifth_place_never_loses_a_guarded_material_or_share_in_800_cases(chunk):
    """Against the lineups solved without the fifth place: a plan always, no free slot left empty
    beside an unplaced holomem, and no guarded item nor guarded colour's achievement share below
    them."""
    for case in range(25 * chunk, 25 * chunk + 25):
        problems, milestone, shares = _comparison(case)
        plain = [dataclasses.replace(sp, items=[it for it in sp.items if not it.fifth]) for sp in problems]
        base = holowork_plan.assign(plain, milestone)
        got = holowork_plan.assign(problems, milestone, shares)
        assert base is not None and got is not None, case
        for plan in (base, got):
            placed = {c for t in plan.values() for c in t}
            assert sum(len(t) for t in plan.values()) == len(placed)
            # a free slot is never left empty while a holomem it can take is left out
            assert all(plan[sp.slot] or set(sp.power) <= placed for sp in problems), (case, plan)
        was: dict[str, int] = {}
        now: dict[str, int] = {}
        for sp in problems:
            for k, v in _guarded_pay(sp, base[sp.slot]).items():
                was[k] = was.get(k, 0) + v
            for k, v in _guarded_pay(sp, got[sp.slot]).items():
                now[k] = now.get(k, 0) + v
        assert all(now.get(k, 0) >= v for k, v in was.items()), (case, was, now)
        for colour, units in (shares or {}).items():
            before = sum(units.get(c, 0.0) for t in base.values() for c in t)
            after = sum(units.get(c, 0.0) for t in got.values() for c in t)
            assert after >= before - 1e-9, (case, colour, before, after)


def test_ties_go_to_the_higher_rank_then_more_power():
    """Gaming pays nothing the objective values: it still takes the strongest holomems left."""
    power = {"A": 40_000, "B": 30_000, "C": 20_000}
    bonus = {c: {"cube": 0} for c in power}
    weights = hw.parse_weights("green")
    plan = _solved([(2, GAMING)], power, bonus, weights, {})
    assert plan == {2: ["A", "B", "C"]}


SAME_PROCESS = """
import highspy
import holowork_plan as hp

problem = hp.SlotProblem(
    slot=1,
    power={"a": 50},
    thresholds={"D": 0, "C": 10, "B": 20, "A": 30, "S": 40},
    items=[hp.Item(1.0, {"D": 4, "C": 8, "B": 12, "A": 16, "S": 20}, False)],
    bonus={},
)
assert hp.assign([problem]) == {1: ["a"]}
h = highspy.Highs()
h.setOptionValue("output_flag", False)
h.setOptionValue("threads", 1)
h.addVar(0.0, 1.0)
h.changeColCost(0, -1.0)
print(h.run().name, h.getModelStatus().name)
"""


def test_a_holowork_plan_leaves_the_board_planners_single_thread_highs_able_to_run():
    """HiGHS keeps one thread pool per process, sized by the first solve: the Holowork MILP and
    the board planners share the web server's process, and the board planners ask for one thread."""
    run = subprocess.run(
        [sys.executable, "-c", SAME_PROCESS],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines()[-1].split() == ["kOk", "kOptimal"], run.stdout


@pytest.mark.parametrize("seed", range(12))
def test_unrounded_card_powers_match_the_enumeration(seed):
    """Cards' power is unrounded and the team's is rounded up once: a sum a fraction below a
    threshold reaches it, with and without Prime Members."""
    rng = random.Random(900 + seed)
    names = "ABCDPQ"
    # some sums land within a fraction of a threshold
    power = {c: round(rng.choice((12_800.25, 21_333.4, 31_999.7, 32_000.1)) + rng.random(), 4) for c in names}
    bonus = {c: {"cube": rng.choice((0, 40, 120))} for c in names}
    weights = hw.parse_weights("red:1,green:1")
    slots = [(1, SINGING_RED), (3, RECORDING_GREEN)]
    offers = rng.choice((OFFERS, PRIME_OFFERS))
    plan = _solved(slots, power, bonus, weights, {}, offers)
    got = _total(plan, slots, power, bonus, weights, {}, offers)
    assert got == pytest.approx(_enumerated(slots, power, bonus, weights, {}, offers), abs=1e-9)
