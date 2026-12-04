"""Challenge Live's tables and rules, on synthetic towers: nothing assumes the game's own."""

from __future__ import annotations

import pytest

from hbuilder.domain import live_tower as lt

REWARD = {"resourceType": "ResourceType_RESOURCE_TYPE_ITEM", "resourceId": "item-x", "quantity": "40"}


def _row(tower: str, number: int, target: int, **data) -> dict:
    return {
        "data": {
            "liveTowerId": tower,
            "number": number,
            "musicIds": ["m1", "m2"],
            "clearScore": str(target),
            **data,
        }
    }


def _tower(*stages: tuple[int, int, bool]) -> lt.Tower:
    rows = [_row("t", n, score, isSkipDisabled=must) for n, score, must in stages]
    return lt.load_towers([{"data": {"id": "t"}}], rows)[0]


def test_any_number_of_towers_and_stages_in_the_games_order():
    towers = lt.load_towers(
        [
            {
                "data": {
                    "id": "b",
                    "priority": 2,
                    "type": "LiveTowerType_LIVE_TOWER_TYPE_EVENT",
                    "endTime": "9",
                }
            },
            {"data": {"id": "a", "priority": 1}},
            {"data": {"id": "empty"}},
        ],
        [_row("b", 2, 20), _row("a", 1, 5, clearRewards=[REWARD]), _row("b", 1, 10)],
    )
    assert [t.id for t in towers] == ["a", "b"]
    assert [s.number for s in towers[1].stages] == [1, 2]
    assert (towers[1].kind, towers[1].end_ms, towers[0].end_ms) == ("EVENT", 9, 0)
    assert towers[0].stages[0].rewards == (lt.Reward("ITEM", "item-x", 40),)


def test_the_bonus_adds_up_by_card_and_the_unit_bonus_rounds_down():
    stage = lt.load_towers(
        [{"data": {"id": "t"}}],
        [_row("t", 1, 1, bonusCharacterIds=["chr-1", "chr-2"], bonusCharacterScoreUpPermilUp=200)],
    )[0].stages[0]
    assert stage.team_permil(["chr-1", "chr-1", "chr-2", "chr-3", "chr-4"]) == 600
    assert stage.team_permil(["chr-3"] * 5) == 0
    # the game's own screen: 1,441,992 "+576,796" with two bonus members at 20 %
    assert lt.unit_bonus(1_441_992, 400) == 576_796


@pytest.mark.parametrize(("unit", "grade"), [(99, None), (100, "B"), (199, "B"), (200, "A"), (300, "S")])
def test_the_unit_gate_admits_the_exact_threshold(unit, grade):
    stage = lt.Stage("t", 1, ("m1",), 1, unit_s=300, unit_a=200, unit_b=100)
    assert stage.unit_grade(unit) == grade
    assert stage.can_start(unit) is (grade is not None)


def test_a_stage_without_a_threshold_asks_for_nothing():
    stage = lt.Stage("t", 1, ("m1",), 1)
    assert stage.can_start(0)
    assert stage.unit_grade(10**9) is None


def test_skip_rules():
    tower = _tower((1, 10, False), (2, 20, False), (3, 30, True), (4, 5, False))
    first = tower.stage(1)
    assert first is not None
    for rule in (lt.no_skips, lt.skips_by_target):
        assert rule(tower, first, 9) is None
        assert rule(tower, first, 10) == 1
    assert lt.no_skips(tower, first, 10**9) == 1
    assert lt.skips_by_target(tower, first, 20) == 2
    # never past a stage that must be played, even one whose target the score reaches
    assert lt.skips_by_target(tower, first, 10**9) == 2


def test_progress_is_the_achievements_own_count_of_that_tower():
    name = "mission-achievement-common-absolute_live_tower_stage_clear_count-"
    missions = [
        {"mission_id": f"{name}t-0001", "progress": 50},
        {"mission_id": f"{name}t-0002", "progress": 79},
        {"mission_id": f"{name}t2-0001", "progress": 3},
        {"mission_id": "mission-other", "progress": 500},
    ]
    assert lt.cleared_stage(missions, "t") == 79
    assert lt.cleared_stage(missions, "t2") == 3
    assert lt.cleared_stage(missions, "t3") is None


def test_next_stage():
    tower = _tower((1, 10, False), (2, 20, False))
    assert [s.number if (s := lt.next_stage(tower, n)) else None for n in (0, 1, 2)] == [1, 2, None]
