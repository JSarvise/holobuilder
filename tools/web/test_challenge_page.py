"""What the Challenge Live page works out by itself (`static/cl-math.js`): the player's place in the
tower, the stretch to a goal and the storeys it draws, for towers of any length."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

MODULE = Path(__file__).resolve().parent / "static" / "cl-math.js"
RUN = """
import { readFileSync } from 'node:fs';
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
const calls = JSON.parse(process.argv[2]);
console.log(JSON.stringify(calls.map(([f, ...a]) => { const r = m[f](...a); return r === undefined ? null : r; })));
"""


def run(*calls: list[Any]) -> list[Any]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own arithmetic cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", RUN, str(MODULE), json.dumps(calls)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def stage(
    number: int, target: int = 0, must: bool = False, unit: int = 0, rewards: Any = ()
) -> dict[str, Any]:
    return {
        "number": number,
        "must_play": must,
        "clear_score": target,
        "unit": {"b": unit},
        "rewards": [{"kind": k, "id": i, "quantity": q} for k, i, q in rewards],
    }


def test_the_next_stage_is_the_first_above_the_last_cleared_one():
    tower = [stage(n) for n in (2, 4, 9)]
    got = run(["nextStage", tower, 0], ["nextStage", tower, 4], ["nextStage", tower, 9], ["nextStage", [], 0])
    assert [s and s["number"] for s in got] == [2, 9, None, None]


def test_a_hand_correction_lasts_until_the_account_says_something_new():
    fix = {"cleared": 12, "account": 10}
    got = run(
        ["clearedOf", 10, fix],
        ["clearedOf", 13, fix],
        ["clearedOf", 10, None],
        ["clearedOf", None, None],
        ["clearedOf", None, {"cleared": 3, "account": None}],
        ["clearedOf", 5, {"cleared": "7", "account": 5}],
    )
    assert got == [
        {"cleared": 12, "corrected": True},
        {"cleared": 13, "corrected": False},
        {"cleared": 10, "corrected": False},
        {"cleared": None, "corrected": False},
        {"cleared": 3, "corrected": True},
        {"cleared": 5, "corrected": False},
    ]


def test_the_stretch_adds_up_what_lies_between_the_next_stage_and_the_goal():
    tower = [
        stage(1, 90, must=True, rewards=[("ITEM", "a", 100)]),
        stage(2, 50, unit=7, rewards=[("ITEM", "a", 2), ("GOLD", "a", 1)]),
        stage(3, 80, must=True, unit=9, rewards=[("ITEM", "a", 3)]),
        stage(4, 60, unit=4),
        stage(5, 99, must=True),
    ]
    way, done, whole = run(["stretch", tower, 1, 4], ["stretch", tower, 4, 4], ["stretch", tower, None, 5])
    assert [s["number"] for s in way["stages"]] == [2, 3, 4]
    assert [s["number"] for s in way["must"]] == [3]
    assert (way["target"]["number"], way["unit"]["number"]) == (3, 3)
    assert way["rewards"] == [
        {"kind": "ITEM", "id": "a", "quantity": 5},
        {"kind": "GOLD", "id": "a", "quantity": 1},
    ]
    assert done is None
    assert len(whole["stages"]) == 5


@pytest.mark.parametrize("count", [1, 30, 100, 400])
def test_a_tower_of_any_length_draws_the_storeys_around_the_eye_only(count):
    last = count - 1
    low, middle, high, over = run(
        ["drawn", 0, count, 6, 7],
        ["drawn", last / 2, count, 6, 7],
        ["drawn", last, count, 6, 7],
        ["drawn", last + 0.4, count, 6, 7],
    )
    for lo, hi in (low, middle, high, over):
        assert 0 <= lo <= hi <= last
        assert hi - lo <= 14
    assert low[0] == 0
    assert high[1] == over[1] == last


def test_the_stretch_to_plan_follows_the_next_stage_until_the_player_chooses():
    list_ = [{"number": n} for n in range(1, 31)]

    def ends(next_, **kept):
        got = run(["rangeOf", list_, {"number": next_} if next_ else None, kept, 10])[0]
        return got["from"], got["to"]

    assert ends(8) == (8, 18)
    assert ends(25) == (25, 30)
    # a start of their own, under what they have cleared too, and an end
    assert ends(8, **{"from": 3, "to": 6}) == (3, 6)
    # an end already passed is no end any more
    assert ends(8, to=7) == (8, 18)
    assert ends(8, to=8) == (8, 8)
    # the whole tower cleared, and stages this tower does not have
    assert ends(None) == (30, 30)
    assert ends(8, **{"from": 90, "to": 99}) == (8, 18)
    assert run(["rangeOf", [], None, {}, 10]) == [None]


@pytest.mark.parametrize("count", [1, 5, 30, 400])
def test_the_strip_holds_the_stretch_and_room_to_pull_its_end(count):
    for f, t in (
        (0, 0),
        (0, count - 1),
        (count // 2, min(count - 1, count // 2 + 10)),
        (count - 1, count - 1),
    ):
        lo, hi = run(["stripOf", count, f, t])[0]
        assert 0 <= lo <= f <= t <= hi <= count - 1
        assert hi > t or t == count - 1
        assert lo < f or f == 0


def test_a_long_jump_flies_over_its_last_stages_only():
    assert run(["takeOff", 0, 399, 14], ["takeOff", 399, 10, 14], ["takeOff", 5, 9, 14]) == [385, 24, 5]


def test_the_ring_of_covers_turns_by_the_short_side():
    assert run(*[["around", i, 0, 5] for i in range(5)]) == [0, 1, 2, -2, -1]
    assert run(["around", 0, 4, 5], ["around", 0, -1, 4], ["around", 2, 0, 4]) == [1, 1, 2]


def row(chance, cls="possible", expected=0, top=0, **cost):
    return {
        "cost": cost,
        "tower": {
            "chance": chance,
            "class": cls,
            "score": {"floor": 0, "p10": 0, "expected": expected, "max": top},
        },
    }


def test_the_accepted_chance_only_tells_likely_from_possible():
    rows = [{"class": c, "chance": p} for c, p in (("likely", 0.92), ("possible", 0.81), ("certain", 1.0))]
    assert run(*[["classOf", r, 0.95] for r in rows]) == ["possible", "possible", "certain"]
    assert run(*[["classOf", r, 0.8] for r in rows]) == ["likely", "likely", "certain"]
    assert run(
        ["classOf", {"class": "ineligible", "chance": 1}, 0.5],
        ["classOf", {"class": "impossible", "chance": 0}, 0],
    ) == [
        "ineligible",
        "impossible",
    ]


def test_the_cheapest_team_that_is_safe_enough_comes_first_and_then_the_others_by_their_cost():
    rows = [
        row(0.99, expected=1, resets=9),
        row(0.50, expected=2),
        row(0.93, expected=3, resets=0, materials={"a": 4}),
        row(0.91, expected=4, resets=0, materials={"a": 1, "b": 2}),
        row(0.70, expected=5),
    ]

    def order(sort, least):
        return [r["tower"]["score"]["expected"] for r in run(["ranked", rows, sort, least])[0]]

    assert order("cheapest", 0.9) == [4, 3, 1, 5, 2]
    assert order("cheapest", 0.95) == [1, 5, 2, 4, 3]
    assert order("expected", 0.9) == [5, 4, 3, 2, 1]
    assert order("safest", 0.9) == [1, 3, 4, 5, 2]


def test_another_order_finds_the_rows_the_ranking_had_no_room_for():
    def team(members, boards, **kw):
        told = {"song": "m", "difficulty": "HARD", "leader": "L", "members": members}
        return {**told, "assumptions": {"boards": boards}, **row(0.99, **kw)}

    free = team(["a", "b"], "as_is", expected=1, top=5)
    payload = {
        "ranking": [free],
        "other_charts": [],
        # the planned team, and the free one again in the slot order of its Max
        "other_orders": [
            team(["a", "b"], "plan", expected=9, top=9, resets=2),
            team(["b", "a"], "as_is", top=6),
        ],
    }

    def tops(sort):
        return [r["tower"]["score"]["max"] for r in run(["rowsOf", payload, sort, 0.9])[0]]

    assert tops("cheapest") == [5, 9]
    assert tops("max") == [9, 6]
    assert run(["rowsOf", {"ranking": [free]}, "cheapest", 0.9]) == [[free]]


def test_chances_that_read_the_same_are_told_apart_by_the_low_runs():
    rows = [row(0.9999981, expected=1), row(0.9999999, expected=2), row(0.998, expected=3)]
    for r, low in zip(rows, (900, 700, 950), strict=True):
        r["tower"]["score"]["p10"] = low
    assert [r["tower"]["score"]["expected"] for r in run(["ranked", rows, "safest", 0.9])[0]] == [1, 2, 3]


def test_teams_that_cannot_start_come_by_what_they_lack():
    def unable(expected, total):
        r = row(0, "ineligible", expected)
        r["tower"]["unit"] = {"base": total, "bonus": 0, "total": total, "need": 1500}
        return r

    rows = [unable(2, 1260), unable(1, 1400)]
    order, short = run(["ranked", rows, "cheapest", 0.9], ["shortOf", {}, rows])
    assert [r["tower"]["score"]["expected"] for r in order] == [1, 2]
    assert short == 100
    searched = {"unit_search": {"need": 1500, "best": 1460, "able": 0}}
    planned = {"unit_search": {**searched["unit_search"], "planned": [{"best": 1470}, {"best": 1300}]}}
    assert run(["shortOf", searched, rows], ["shortOf", planned, rows], ["shortOf", {}, [row(0.5)]]) == [
        40,
        30,
        None,
    ]


def test_the_charts_of_an_answer_are_each_shown_with_their_first_team():
    rows = [
        {"song": s, "difficulty": d, "level": level, "leader": leader}
        for s, d, level, leader in (
            ("b", "HARD", 18, "1"),
            ("a", "EXPERT", 24, "2"),
            ("b", "EXPERT", 26, "3"),
            ("b", "HARD", 18, "4"),
        )
    ]
    assert [r["leader"] for r in run(["chartsOf", rows, ["a", "b"]])[0]] == ["2", "3", "1"]


def test_the_margin_never_says_more_than_there_is():
    assert run(["margin", 146.9, 100], ["margin", 88.4, 100], ["margin", 99.9, 100], ["margin", 5, 0]) == [
        46,
        -11,
        0,
        None,
    ]


def test_a_chance_is_drawn_whole_or_empty_only_when_it_is():
    chances = [1, 0.99999, 0.934, 0.5, 0.0001, 0]
    assert run(*[["lights", p] for p in chances]) == [100, 99, 93, 50, 1, 0]
    assert run(*[["percent", p] for p in chances]) == ["100%", ">99.9%", "93.4%", "50%", "<0.1%", "0%"]


def test_the_scores_and_the_target_share_one_axis():
    inside, outside, single = run(
        ["onAxis", {"floor": 100, "max": 200, "target": 150}],
        ["onAxis", {"floor": 100, "max": 200, "target": 400}],
        ["onAxis", {"floor": 5, "max": 5, "target": 5}],
    )
    assert inside["target"] == pytest.approx(50)
    assert 0 < outside["floor"] < outside["max"] < outside["target"] < 100
    assert single["floor"] == single["target"] == pytest.approx(50)


def test_the_route_that_accepts_less_comes_after_those_asked_for_and_says_so():
    short, whole = {"names": ["Furthest reached"], "reaches": 4}, {"names": ["Safest"], "reaches": 9}
    assert run(
        ["routesOf", {"routes": [short], "risk_alternative": whole}],
        ["routesOf", {"routes": [short]}],
        ["routesOf", {}],
    ) == [[short, {"names": ["Lower chance"], "reaches": 9, "under": True}], [short], []]


def test_a_route_is_compared_by_its_plays_and_its_best_figures():
    finish = [0, 0, 0.05, 0.4, 0.89, 0.95]
    assert run(["playsFor", finish, 0.1], ["playsFor", finish, 0.9], ["playsFor", finish, 0.99]) == [
        3,
        5,
        None,
    ]
    # the best of a column is marked, and nothing is when every route has the same
    assert run(
        ["bestOf", [3, 1, 1]], ["bestOf", [0.9, 0.97], False], ["bestOf", [2, 2]], ["bestOf", [4, None, 6]]
    ) == [
        [False, True, True],
        [False, True],
        [False, False],
        [True, False, False],
    ]


def test_a_skipped_stage_belongs_to_the_play_that_clears_it():
    steps = [{"stage": 80, "clears": [80]}, {"stage": 81, "clears": [81, 82, 83]}, {"stage": 84}]
    assert run(*[["stepOf", steps, n] for n in (80, 82, 83, 84, 85)]) == [0, 1, 1, 2, -1]
