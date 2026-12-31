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


def _row(difficulty: str, boards: str, chance: float, leader: str, *, song: str = "m1", able: bool = True):
    return {
        "song": song,
        "difficulty": difficulty,
        "level": {"EXPERT": 24, "HARD": 18, "NORMAL": 12, "EASY": 4}[difficulty],
        "leader": leader,
        "members": ["a", "b"],
        "assumptions": {"boards": boards},
        "tower": {
            "chance": chance,
            "class": "likely" if able else "ineligible",
            "can_start": able,
            "unit": {"total": 100 if able else 10},
            "score": {"p10": 1, "floor": 1, "expected": 1, "max": 2},
        },
    }


def _answer() -> dict[str, Any]:
    """A stage's answer whose search planned m1 EXPERT and left HARD, NORMAL and EASY without a plan:
    HARD with a row on the boards as they are, NORMAL and EASY with none."""
    charts = [
        {"difficulty": "EXPERT", "level": 24, "searched": True, "planned": True},
        {"difficulty": "HARD", "level": 18, "searched": True, "planned": False},
        {"difficulty": "NORMAL", "level": 12, "searched": False, "planned": False},
        {"difficulty": "EASY", "level": 4, "searched": False, "planned": False},
    ]
    return {
        "songs": [{"song": "m1", "charts": charts}],
        "ranking": [_row("EXPERT", "plan", 0.99, "1"), _row("HARD", "as_is", 0.03, "2")],
        "other_charts": [],
    }


def test_a_chart_left_without_a_plan_is_searched_alone_and_its_rows_join_the_answer():
    answer = _answer()
    assert run(
        ["unplanned", answer, "m1/HARD"], ["unplanned", answer, "m1/EXPERT"], ["unplanned", answer, "m9/HARD"]
    ) == [True, False, False]
    # its answer carries a row of another chart too: only the chart's own join
    got = {"ranking": [_row("HARD", "plan", 0.976, "3")], "other_charts": [_row("EXPERT", "plan", 0.5, "4")]}
    (first,) = run(["withChart", answer, "m1/HARD", got, False])
    assert first["songs"] == answer["songs"] and first["charted"] == {"m1/HARD": got["ranking"]}
    (done,) = run(["withChart", first, "m1/HARD", got, True])
    assert done["songs"][0]["charts"][1] == {
        "difficulty": "HARD",
        "level": 18,
        "searched": True,
        "planned": True,
    }
    assert done["songs"][0]["charts"][0] == answer["songs"][0]["charts"][0]
    # a second chart searched after it: the first's rows stay
    easy = {"ranking": [_row("EASY", "plan", 0.9, "5"), _row("HARD", "plan", 0.1, "6")]}
    (both,) = run(["withChart", done, "m1/EASY", easy, True])
    assert both["charted"] == {"m1/HARD": got["ranking"], "m1/EASY": easy["ranking"][:1]}
    rows, hard, normal = run(
        ["rowsOf", both, "safest", 0.8], ["unplanned", both, "m1/HARD"], ["unplanned", both, "m1/NORMAL"]
    )
    # the answer's rows stay as they were, each chart's added once
    assert [r["leader"] for r in rows] == ["1", "3", "5", "2"] and (hard, normal) == (False, True)
    # a search that stops leaves the chart as it was, still to be searched
    (back,) = run(["withChart", first, "m1/HARD", None, False])
    assert back["charted"] == {} and run(["unplanned", back, "m1/HARD"]) == [True]


def test_a_chart_whose_search_fails_stays_to_be_searched_and_one_with_no_team_is_searched():
    answer = _answer()
    failed, empty = run(
        [
            "withChart",
            answer,
            "m1/NORMAL",
            {"ranking": [], "failed": ["the board could not be planned"]},
            True,
        ],
        ["withChart", answer, "m1/NORMAL", {"ranking": [], "failed": []}, True],
    )
    assert "m1/NORMAL" not in failed["charted"] and failed["songs"] == answer["songs"]
    assert run(["unplanned", failed, "m1/NORMAL"]) == [True]
    assert empty["charted"] == {"m1/NORMAL": []} and empty["songs"][0]["charts"][2]["planned"] is True
    assert run(["unplanned", empty, "m1/NORMAL"]) == [False]


def test_a_chart_searched_alone_with_teams_lost_to_a_failure_keeps_its_rows_and_can_be_searched_again():
    answer = _answer()
    got = {"ranking": [_row("NORMAL", "plan", 0.9, "3")], "failed": ["x: RuntimeError"], "partial": 1}
    (part,) = run(["withChart", answer, "m1/NORMAL", got, True])
    chart = part["songs"][0]["charts"][2]
    assert part["charted"] == {"m1/NORMAL": got["ranking"]} and chart["status"] == "failed"
    rows = run(["rowsOf", part, "safest", 0.8])[0]
    (chip,) = [c for c in run(["chipsOf", part, rows, ["m1"]])[0] if c["key"] == "m1/NORMAL"]
    assert chip["searchable"] and chip["status"] == "failed" and not chip["unplanned"]
    # searched again without a failure: whole, and not searched a third time
    (whole,) = run(["withChart", part, "m1/NORMAL", {"ranking": got["ranking"]}, True])
    assert whole["songs"][0]["charts"][2]["status"] == "complete"
    (chip,) = [c for c in run(["chipsOf", whole, rows, ["m1"]])[0] if c["key"] == "m1/NORMAL"]
    assert not chip["searchable"]


def test_rows_that_cannot_start_are_listed_only_while_none_can():
    answer = _answer()
    unable = {"ranking": [_row("HARD", "plan", 0.99, "3", able=False)]}
    (stage_able,) = run(["withChart", answer, "m1/HARD", unable, True])
    assert [r["leader"] for r in run(["rowsOf", stage_able, "expected", 0.8])[0]] == ["1", "2"]
    alone = {**answer, "ranking": [_row("EXPERT", "plan", 0.0, "1", able=False)]}
    able = {"ranking": [_row("HARD", "plan", 0.5, "3")]}
    (now_able,) = run(["withChart", alone, "m1/HARD", able, True])
    assert [r["leader"] for r in run(["rowsOf", now_able, "safest", 0.8])[0]] == ["3"]


def test_every_chart_left_without_a_plan_is_offered_with_or_without_rows():
    answer = _answer()
    answer["songs"].append(
        {"song": "m2", "charts": [{"difficulty": "EXPERT", "level": 24, "searched": True, "planned": True}]}
    )
    rows = run(["rowsOf", answer, "safest", 0.8])[0]
    chips = run(["chipsOf", answer, rows, ["m1", "m2"]])[0]
    # m2 EXPERT, planned with no row, has nothing to show or press
    assert [(c["key"], c["row"] and c["row"]["leader"], c["unplanned"]) for c in chips] == [
        ("m1/EXPERT", "1", False),
        ("m1/HARD", "2", True),
        ("m1/NORMAL", None, True),
        ("m1/EASY", None, True),
    ]
    (searched,) = run(["withChart", answer, "m1/NORMAL", {"ranking": []}, True])
    chips = run(["chipsOf", searched, run(["rowsOf", searched, "safest", 0.8])[0], ["m1", "m2"]])[0]
    assert [(c["key"], c["row"], c["unplanned"]) for c in chips if c["key"] == "m1/NORMAL"] == [
        ("m1/NORMAL", None, False)
    ]


def test_a_floor_is_cut_down_never_rounded_up():
    assert run(
        ["floorText", 0.18481624],
        ["floorText", 0.04951043],
        ["floorText", 0.9996],
        ["floorText", 0.500501],
        ["floorText", 0.0002],
        ["floorText", 1],
    ) == ["18.4%", "4.9%", "99.9%", "50%", None, "100%"]


def test_a_charts_figure_is_its_likeliest_row_so_a_search_alone_never_lowers_it():
    """A planned row a hair less likely but ahead by Safest (a higher p10) does not draw the chart under the
    floor its row on the boards as they are showed; the order of the rows stays."""
    answer = _answer()
    now = answer["ranking"][1]
    now["tower"]["chance"] = 0.500501
    planned = _row("HARD", "plan", 0.500499, "3")
    planned["tower"]["score"]["p10"] = 11
    (done,) = run(["withChart", answer, "m1/HARD", {"ranking": [planned]}, True])
    rows = run(["rowsOf", done, "safest", 0.8])[0]
    assert [r["leader"] for r in rows if r["difficulty"] == "HARD"] == ["3", "2"]
    (chips,) = run(["chipsOf", done, rows, ["m1"]])
    assert [c["row"]["tower"]["chance"] for c in chips if c["key"] == "m1/HARD"] == [0.500501]


TEAMS = Path(__file__).resolve().parent / "static" / "cl-teams.js"


def test_a_partial_chart_keeps_distinct_purchases_and_uses_its_verified_chance():
    initial = _answer()
    initial["songs"][0]["charts"][0].update(planned=True, status="searching", best_unit=1_800_000)
    initial["songs"][0]["charts"][1].update(planned=False, status="pending")
    first = initial["ranking"][0]
    first["plan_id"] = "a"
    winner = {**first, "plan_id": "b", "tower": {**first["tower"], "chance": 0.999}}
    initial["chart_bests"] = [winner]
    (rows,) = run(["rowsOf", initial, "safest", 0.9])
    assert {r.get("plan_id") for r in rows if r["difficulty"] == "EXPERT"} == {"a", "b"}
    (chips,) = run(["chipsOf", initial, rows, ["m1"]])
    assert chips[0]["row"]["plan_id"] == "b" and chips[0]["searchable"] and not chips[0]["unplanned"]
    assert chips[0]["bestUnit"] == 1_800_000
    assert chips[1]["unplanned"] and chips[1]["searchable"]
    initial["songs"][0]["charts"][0]["status"] = "cancelled"
    (cancelled,) = run(["chipsOf", initial, rows, ["m1"]])
    assert cancelled[0]["status"] == "cancelled" and cancelled[0]["row"]["plan_id"] == "b"
    (done,) = run(["withChart", initial, "m1/EXPERT", {"ranking": [winner]}, True])
    assert done["songs"][0]["charts"][0]["status"] == "complete"


DRAW = r"""
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const [math, teams, payload, key] = process.argv.slice(1);
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(math, 'utf8')));
const src = readFileSync(teams, 'utf8').replace(/^import .*$/gm, '').replace(/^export /gm, '');
const draw = vm.runInNewContext(src + '\nchartsHTML', { ...m, esc: String, encodeURIComponent });
const p = JSON.parse(payload), songs = p.songs.map(s => s.song);
const html = draw(m.rowsOf(p, 'safest', 0.8), { stage: { songs, clear_score: 80 }, min: 0.8, songOf: () => null, on: null, payload: p });
const button = html.split('<button ').find(b => b.includes(`data-chart="${key}"`));
console.log(JSON.stringify(button.match(/<b class="n">(.+?)<\/b>/)[1]));
"""


def _drawn(payload: dict[str, Any], key: str) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own drawing cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", DRAW, str(MODULE), str(TEAMS), json.dumps(payload), key],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.parametrize(
    ("chance", "drawn"), [(0.18481624, "≥ 18.4%"), (0.04951043, "≥ 4.9%"), (0.9996, "≥ 99.9%"), (0.0002, "?")]
)
def test_a_chart_left_without_a_plan_draws_its_floor_cut_down(chance, drawn):
    answer = _answer()
    answer["ranking"][1]["tower"]["chance"] = chance
    assert _drawn(answer, "m1/HARD") == drawn


SEARCH = Path(__file__).resolve().parent / "static" / "cl-search.js"
PRESS = r"""
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const [math, search, answer, got] = process.argv.slice(1);
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(math, 'utf8')));
const noop = () => {};
class El {
  constructor() { this.events = {}; this.parentElement = {}; this.firstElementChild = {}; this.classList = { remove: noop, toggle: noop }; }
  addEventListener(k, f) { this.events[k] = f; } append(el) { el.parentElement = this; }
  click(sel, dataset) { this.events.click({ target: { closest: s => (s === sel ? { dataset } : null) } }); }
  replaceChildren() {} prepend() {} contains() { return false; } getBoundingClientRect() { return { top: 0 }; }
}
const els = new Map(), byId = id => { if (!els.has(id)) els.set(id, new El()); return els.get(id); };
let shown = null, strip = null;
const jobs = [];
const env = { ...m, inOrder: m.rowsOf, byId, document: { activeElement: { dataset: {} }, createElement: () => new El(), addEventListener: noop },
  getJSON: async () => ({}), sheetFrom: async () => {}, loadStates: async () => false, effective: () => ({}), NO_POWER_UPS: {}, cleanPowerUps: noop, RESET_GAIN: { resetgain: "0", resetsfree: true }, storedOptions: o => o || {}, powerUpOf: () => null, powerUpBody: () => ({}), forgetAssumed: noop, assumptionsOf: () => ({ boards: 'plan' }),
  leaderOpts: () => ({}), toast: noop, bindOptions: () => ({ wire: noop, show: noop, check: noop, count: () => 0, blocked: () => false }),
  closeOnBackdrop: noop, wireCardDialog: noop, wirePopovers: noop, progressCard: () => ({ el: new El(), stop: noop, done: noop, update: noop }),
  startRun: (type, body, on) => { const j = { type, on, stop: noop }; jobs.push(j); return j; },
  fmt: String, esc: String, accountIs() {}, accountMoved: () => false, accountNote: () => '', partialNote: () => '', detailHTML: () => '', leftOut: () => '', listHTML: () => '', wireDetail: noop, wakeFigure: noop,
  chartsHTML: (rows, opts) => { strip = opts; return ''; }, teamHTML: r => { shown = r.leader; return ''; }, clearTimeout, console };
const mount = vm.runInNewContext(readFileSync(search, 'utf8').replace(/^import .*$/gm, '').replace(/^export /gm, '') + '\nmountSearch', env);
const stage = { number: 94, songs: ['m1'], rewards: [] }, tower = { id: 't', stages: [stage] };
const plan = { bar: () => null, go: noop, busy: () => false, moved: noop };
const s = mount({ songs: { m1: { charts: [] } }, towers: [tower], jobs: ['run', 'chart'] }, { saved: {}, save: noop, at: () => ({ stage, tower, song: 'm1' }), climb: noop, view: noop, plan });
await new Promise(r => setImmediate(r));
s.paint();
byId('bar').events.submit({ preventDefault: noop });
jobs.at(-1).on.done(JSON.parse(answer));
byId('teams').click('[data-row]', { row: '1' });
const before = shown;
byId('teams').click('[data-chart]', { chart: 'm1/NORMAL' });
jobs.at(-1).on.done(JSON.parse(got));
console.log(JSON.stringify({ before, after: shown, on: strip.on }));
"""


@pytest.mark.parametrize("planned", [False, True])
def test_a_chart_searched_alone_whose_rows_cannot_be_listed_leaves_the_choice_as_it_was(planned):
    """Its search brings only rows that cannot start beside rows that can: none is listed, so the team
    and the chart chosen stay, and the chart is not chosen."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own controller cannot be run here")
    answer = _answer()
    answer["songs"][0]["charts"][2].update(planned=planned, status="complete" if planned else "cancelled")
    unable = _row("NORMAL", "plan", 0.99, "9", able=False)
    out = subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            PRESS,
            str(MODULE),
            str(SEARCH),
            json.dumps(answer),
            json.dumps({"ranking": [unable]}),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    assert json.loads(out.stdout) == {"before": "2", "after": "2", "on": None}


AGAIN = (
    PRESS.split("byId('teams').click('[data-row]'")[0]
    .replace("toast: noop", "toast: m => said.push(m)")
    .replace("const jobs = [];", "const jobs = [], said = [];")
    .replace(
        "chartsHTML: (rows, opts) => { strip = opts;",
        "chartsHTML: (rows, opts) => { strip = opts; strip.rows = rows;",
    )
    + r"""
const part = JSON.parse(got), leaders = () => strip.rows.filter(r => r.difficulty === 'NORMAL').map(r => r.leader);
const press = () => { byId('teams').click('[data-chart]', { chart: 'm1/NORMAL' }); return jobs.length; };
const first = press(); jobs.at(-1).on.done(part);
const kept = leaders(), again = press();
jobs.at(-1).on.failed('broken');
const stopped = leaders(), third = press();
jobs.at(-1).on.done({ ranking: part.ranking });
const whole = press();
console.log(JSON.stringify({ first, kept, again, stopped, third, whole, said }));
"""
)


def test_a_chart_searched_in_part_says_so_and_a_press_searches_it_again_without_losing_its_rows():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own controller cannot be run here")
    part = {"ranking": [_row("NORMAL", "plan", 0.9, "3")], "failed": ["x: RuntimeError"], "partial": 1}
    out = subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            AGAIN,
            str(MODULE),
            str(SEARCH),
            json.dumps(_answer()),
            json.dumps(part),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    # the answer's search, then one a press while the chart is not whole
    assert [got[k] for k in ("first", "again", "third", "whole")] == [2, 3, 4, 4]
    assert got["kept"] == got["stopped"] == ["3"]
    assert got["said"][0] == "This chart’s search is incomplete. Press the chart to search it again."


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


DIFFICULTY_TOGGLES = r"""
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const [math, search, saved] = process.argv.slice(1);
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(math, 'utf8')));
const noop = () => {};
class El {
  constructor() { this.events = {}; this.parentElement = {}; this.firstElementChild = {}; this.classList = { remove: noop, toggle: noop }; }
  addEventListener(k, f) { this.events[k] = f; } append(el) { el.parentElement = this; }
  click(sel, dataset) { this.events.click({ target: { closest: s => (s === sel ? { dataset } : null) } }); }
  replaceChildren() {} prepend() {} contains() { return false; } getBoundingClientRect() { return { top: 0 }; }
}
const els = new Map(), byId = id => { if (!els.has(id)) els.set(id, new El()); return els.get(id); };
const jobs = [], kept = [];
const env = { ...m, inOrder: m.rowsOf, byId, document: { activeElement: { dataset: {} }, createElement: () => new El(), addEventListener: noop },
  getJSON: async () => ({}), sheetFrom: async () => {}, loadStates: async () => false, effective: () => ({}), NO_POWER_UPS: {}, cleanPowerUps: noop, RESET_GAIN: { resetgain: "0", resetsfree: true }, storedOptions: o => o || {}, powerUpOf: () => null, powerUpBody: () => ({}), forgetAssumed: noop, assumptionsOf: () => ({ boards: 'plan' }),
  leaderOpts: () => ({}), toast: noop, bindOptions: () => ({ wire: noop, show: noop, check: noop, count: () => 0, blocked: () => false, prunePins: noop }),
  closeOnBackdrop: noop, wireCardDialog: noop, wirePopovers: noop, progressCard: () => ({ el: new El(), stop: noop, done: noop, update: noop }),
  startRun: (type, body, on) => { const j = { type, body, on, stop: noop }; jobs.push(j); return j; },
  fmt: String, esc: String, accountIs() {}, accountMoved: () => false, accountNote: () => '', partialNote: () => '', detailHTML: () => '', leftOut: () => '', listHTML: () => '', wireDetail: noop, wakeFigure: noop,
  chartsHTML: () => '', teamHTML: () => '', clearTimeout, console };
const mount = vm.runInNewContext(readFileSync(search, 'utf8').replace(/^import .*$/gm, '').replace(/^export /gm, '') + '\nmountSearch', env);
const stage = { number: 94, songs: ['m1'], rewards: [] }, tower = { id: 't', stages: [stage] };
let route = null;
const plan = { bar: () => route, go: noop, busy: () => false, moved: noop };
const charts = [{ difficulty: 'EXPERT', level: 24 }, { difficulty: 'HARD', level: 18 }, { difficulty: 'NORMAL', level: 12 }, { difficulty: 'EASY', level: 4 }];
const s = mount({ songs: { m1: { charts } }, towers: [tower], jobs: ['run'] }, { saved: JSON.parse(saved), save: o => kept.push(o.diffs), at: () => ({ stage, tower, song: 'm1' }), climb: noop, view: noop, plan });
await new Promise(r => setImmediate(r));
s.paint();
const out = { start: s.player().difficulties ?? null, drawn: byId('diffs').innerHTML };
for (const d of ['EASY', 'NORMAL', 'HARD']) byId('diffs').events.click({ target: { closest: () => ({ dataset: { diff: d } }) } });
out.three = kept.at(-1);
byId('diffs').events.click({ target: { closest: () => ({ dataset: { diff: 'EXPERT' } }) } });
out.last = kept.at(-1);
out.lastDrawn = byId('diffs').innerHTML;
// choosing the difficulties starts no search
out.searched = jobs.length;
byId('bar').events.submit({ preventDefault: noop });
out.sent = jobs.length ? jobs.at(-1).body.difficulties ?? null : 'none';
out.kept = kept.at(-1);
out.shownForStage = byId('diffs').parentElement.hidden;
route = { where: new El(), text: 'Plan route', off: false };
s.bar();
out.shownForRoute = !byId('diffs').parentElement.hidden;
out.routePlayer = s.player().difficulties ?? null;
console.log(JSON.stringify(out));
"""


@pytest.mark.parametrize("saved", [{}, {"diffs": ["HARD", "BOGUS"]}, {"diffs": []}])
def test_the_difficulties_start_all_on_are_kept_and_the_last_one_stays(saved):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own controller cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", DIFFICULTY_TOGGLES, str(MODULE), str(SEARCH), json.dumps(saved)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    # The search is always the one on every difficulty: its request never names them.
    assert got["start"] is None and got["sent"] is None and got["routePlayer"] is None
    # Choosing them shows the answer again, with no search; a route plays every one and hides them.
    assert got["searched"] == 0
    assert got["shownForStage"] is False and got["shownForRoute"] is False
    if saved.get("diffs"):
        # A saved choice comes back, cleaned of what the game does not have.
        assert got["drawn"].count('aria-pressed="true"') == 1
        assert 'data-diff="HARD" aria-pressed="true"' in got["drawn"]
    else:
        # Every difficulty is the default.
        assert got["drawn"].count('aria-pressed="true"') == 4
        assert got["three"] == ["EXPERT"]
        # The last difficulty cannot be turned off, and the choice is kept.
        assert got["last"] == ["EXPERT"]
        assert got["lastDrawn"].count('aria-pressed="true"') == 1 and got["lastDrawn"].count("disabled") == 1
        assert got["kept"] == ["EXPERT"]


def _shown_row(difficulty: str, chance: float) -> dict[str, Any]:
    return {
        "song": "m1",
        "difficulty": difficulty,
        "level": 1,
        "tower": {"class": "likely", "chance": chance},
    }


def test_an_answer_shows_the_chosen_difficulties_only():
    payload = {
        "ranking": [_shown_row("EXPERT", 0.9), _shown_row("HARD", 0.8)],
        "other_charts": [_shown_row("EASY", 0.7)],
        "other_orders": [],
        "chart_bests": [_shown_row("HARD", 0.8)],
        "charted": {"m1/EXPERT": [_shown_row("EXPERT", 0.95)], "m1/HARD": []},
        "songs": [
            {"song": "m1", "charts": [{"difficulty": "EXPERT"}, {"difficulty": "HARD"}]},
            {"song": "m2", "charts": [{"difficulty": "EXPERT"}]},
        ],
        "blocked": 3,
        "unit_search": {"need": 1},
    }
    every, hard = run(
        ["visibleOf", payload, ["EASY", "NORMAL", "HARD", "EXPERT"]], ["visibleOf", payload, ["HARD"]]
    )
    assert every == payload
    assert [r["difficulty"] for k in ("ranking", "other_charts", "chart_bests") for r in hard[k]] == [
        "HARD",
        "HARD",
    ]
    assert hard["charted"] == {"m1/HARD": []}
    assert hard["songs"] == [{"song": "m1", "charts": [{"difficulty": "HARD"}]}]
    # counted over every chart: not told while some difficulty is hidden
    assert hard["blocked"] == 0 and hard["unit_search"] is None


def test_what_a_team_lacks_of_the_unit_score_is_of_the_charts_shown():
    # A planned EXPERT board reaches 900 of 1,000; the HARD team shown reaches 850.
    hard = {"song": "m1", "difficulty": "HARD", "level": 1}
    hard["tower"] = {"class": "ineligible", "chance": 0, "unit": {"need": 1000, "total": 850}}
    payload = {
        "ranking": [hard],
        "songs": [{"song": "m1", "charts": [{"difficulty": "EXPERT"}, {"difficulty": "HARD"}]}],
        "unit_search": {"need": 1000, "able": 0, "best": 800, "planned": [{"best": 900, "song": "m1"}]},
    }
    (view,) = run(["visibleOf", payload, ["HARD"]])
    # with every difficulty shown, the planned board counts; with HARD alone, the row shown does
    assert run(["shortOf", payload, [hard]], ["shortOf", view, [hard]]) == [100, 150]
