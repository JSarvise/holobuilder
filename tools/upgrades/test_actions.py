"""Independent selections, action state and Holomem Rating totals."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from hbuilder import paths
from upgrades import report
from upgrades.run import incomplete_event, parse_objectives
from upgrades.test_scenarios import _planned_result

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

from hbweb import upgrades as route  # noqa: E402

from upgrades import member_rating  # noqa: E402


@pytest.mark.parametrize(
    ("spec", "key"),
    [
        ("m0342:HARD", "m0342/HARD/expected"),
        ("general", "every/EXPERT/expected"),
        ("rating:chr-00023", "rating/chr-00023/max"),
        ("rating:chr-00023:expected", "rating/chr-00023/expected"),
    ],
)
def test_one_selection(spec, key):
    selection = route.objectives_of(spec)
    assert [o["key"] for o in selection] == [key]
    assert parse_objectives(key.replace("/", ":")) == selection


@pytest.mark.parametrize("spec", ["rating", "rating:1234", "rating:chr-00023,max", "rating:chr-00023:best"])
def test_rating_requires_a_single_holomem(spec):
    with pytest.raises(route.BadRequest):
        route.objectives_of(spec)


def test_post_passes_only_the_rating_request_to_the_engine(monkeypatch):
    seen = []
    replies = []
    body = {"objectives": "rating:chr-00023", "max_level": 25}
    handler = SimpleNamespace(body_or_empty=lambda: body, reply_json=lambda *args: replies.append(args))

    def launch(runner, opts, name):
        seen.append(opts)
        return SimpleNamespace(job_id="job")

    monkeypatch.setattr(route, "_RUNNING", {})
    monkeypatch.setattr(route.cache, "key", lambda *args: "key")
    monkeypatch.setattr(route.jobs, "launch", launch)
    monkeypatch.setattr(route.songs, "parse_max_level", lambda _: 25)
    route.start(handler)
    assert replies == [(200, {"job_id": "job", "key": "key"})]
    assert seen[0]["objectives"] == "rating:chr-00023:max"
    assert seen[0]["options"]["max_level"] == 25
    monkeypatch.setattr(route, "team_of", lambda _: {"leader": "a"})
    route.start(handler)
    assert replies[-1][0] == 400
    assert len(seen) == 1


def test_confirming_replaces_both_scores_and_uses_actual_departures():
    evaluate, data, _ = _planned_result(include_leader=True)
    obj = parse_objectives("m0342")[0]
    key = obj["key"]
    base = data["bases"][key]
    raw = {"provisional": True, "leader_plan": False, "difficulties": {"EXPERT": data}}
    base["wallet"] = False
    provisional = report.evaluate(raw, [obj], 0.001, {})["objectives"][key]["actions"]["new:x"]
    assert provisional["status"] == "provisional"
    assert provisional["leader"] == report.UNCHECKED
    assert (provisional["before_points"], provisional["after_points"]) == (98, 122)
    assert provisional["role"] == "leader_member"
    assert provisional["replaces"] == {"leader": "lead", "members": ["e"], "connect": None}
    base["wallet"] = True
    row = evaluate()["actions"]["new:x"]
    assert (row["status"], row["unit"], row["role"]) == ("confirmed", "score", "member")
    assert (row["before_points"], row["after_points"], row["gain_points"]) == (100, 111, 11)
    assert row["gain_with_power_up_pct"] == 11
    assert row["replaces"] == {"leader": None, "members": ["e"], "connect": None}


def test_no_swap_names_only_real_connect_or_power():
    evaluate, data, scr = _planned_result(member=95, control=101)
    row = evaluate()["actions"]["new:x"]
    assert row["role"] == "power_up" and row["gain_points"] == 1
    key = next(iter(data["bases"]))
    data["plan"]["cards"][key]["new:x"][-1][-1] = 106
    scr["plan_details"]["lead/a/b/c/d/e"] = {"connect": {"holomem": "chr-00001", "displaced": "old"}}
    donor = evaluate()["actions"]["new:x"]
    assert donor["role"] == "connect"
    assert donor["replaces"] == {"leader": None, "members": [], "connect": "old"}


def test_partial_response_keeps_good_prices_without_a_fallback_price():
    obj = _planned_result()[0]()
    obj["actions"]["new:y"] = {"kind": "new", "card": "y", "error": "missing plan", "gain_points": 99}
    evaluation = {"objectives": {"k": obj}, "actions": {"new:x": {"kind": "new", "card": "x"}}}
    event = incomplete_event({"base": {"today_points": 98}, "evaluation": evaluation}, ["missing plan"])
    assert event["type"] == "error" and event["incomplete"]
    assert event["payload"]["base"] == {"today_points": 98}
    rows = event["payload"]["evaluation"]["objectives"]["k"]["actions"]
    assert rows["new:x"]["status"] == "confirmed"
    assert rows["new:y"] == {"card": "y", "kind": "new", "status": "unconfirmed", "error": "missing plan"}


def test_rating_credits_a_song_once_keeps_records_and_can_change_the_top_three(monkeypatch):
    objective = route.objectives_of("rating:chr-00023")[0]
    mode = member_rating.rating_mode
    monkeypatch.setattr(mode, "holomem_names", lambda: {"chr-00023": "Leader"})
    monkeypatch.setattr(
        mode, "rating_doc", lambda: {"records": {"chr-00023": {"record": {"HARD": {"rating": 20}}}}}
    )
    monkeypatch.setattr(
        mode, "song_pool", lambda *a, **k: ([dict(music_id=x, difficulty="EXPERT") for x in "abc"], [])
    )
    monkeypatch.setattr(
        member_rating,
        "_contender",
        lambda s, level: {"contender": {"difficulty": "HARD"}} if s["music_id"] == "c" else {},
    )
    events = []
    rating = member_rating.Rating(objective, {}, events.append)
    assert [c["leader_member"] for c in rating.charts] == ["Leader"] * 4
    sample = _planned_result()[0]()["actions"]["new:x"]
    for state in ("provisional", "confirmed"):
        for i, (chart, old, new) in enumerate(
            zip(rating.charts, [50000, 45000, 40000, 40000], [50000, 45000, 45000, 50001], strict=True)
        ):
            action = dict(sample, before_points=old, after_points=new, status=state, power_up_pct=0)
            partial = {
                "objectives": {chart["key"]: {"actions": {"new:x": action}}},
                "actions": {"new:x": {"card": "x"}},
            }
            rating.progress({"card": "new:x", state: partial})
            if i < 3:
                assert state not in events[-1]
        row = events[-1][state]["objectives"][objective["key"]]["actions"]["new:x"]
        assert row["status"] == state and row["unit"] == "rating"
        assert (row["before_points"], row["after_points"], row["gain_points"]) == (39, 41, 2)
        assert row["featured_song"] == "c" and len(row["songs"]) == 3
        assert row["songs"][-1]["difficulty"] == "HARD"
        assert rating.gains == {"new:x": 2}


def test_a_song_that_cannot_count_says_its_figure_is_the_least(monkeypatch):
    """Its teams are planned only as far as counting asks. One of the three that count, and one the
    action brings among them, are worked out; an estimate is no least of anything."""
    charts = [dict(key=s, song=s, difficulty="EXPERT") for s in "abcde"]
    before = dict(a=50000, b=45000, c=40000, d=35000, e=30000)
    after = dict(before, d=45000, e=35000)
    sample = _planned_result()[0]()["actions"]["new:x"]

    def least(checked):
        inputs = {
            s: {
                "actions": {
                    "n": dict(sample, before_points=before[s], after_points=after[s], checked=checked)
                }
            }
            for s in before
        }
        return [r["song"] for r in member_rating._song_rows(charts, inputs, "n") if r["least"]]

    assert least("plan") == ["e"]
    assert least("opening") == []
