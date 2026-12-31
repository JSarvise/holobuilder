"""Event Points mode (`event_mode.py` + the `/api/event*` routes).

No network and no writes: the search runs on a stubbed scorer over a synthetic
pool, the routes on a temporary marathon_bonus.json and a stubbed catalogue.

    python -m pytest tools/web/test_event_mode.py
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import random
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import chart_check
import event_mode as em
import plan_cut
import pytest
import search_steps
from hbweb import config, event, jobs

from hbuilder.domain import marathon as mar

TYPES = ("Cute", "Cool", "Pure", "Happy")


# --- the L estimate (the game's current song-length formula) ------------------------
@pytest.mark.parametrize(
    "seconds,boosts,expected",
    [
        (123, 3, 1310),  # Shallow Shadow +31 %, read off the game
        (166, 2, 1480),  # KANADE 1480, read off the game (both formulas)
        (166, 3, 1480),
        (166, 1, 1520),  # 1 boost +300 permil; none at 4+
        (166, 4, 1400),
        (50, 3, 1000),  # <= 50 s: no bonus
        (30, 1, 1000),
        (51, 4, 1010),  # the bonus is whole percents, rounded up
    ],
)
def test_length_estimate_matches_the_measured_points(seconds, boosts, expected):
    assert em.length_permil_estimate(seconds, boosts) == expected


def test_the_pre_update_fit_no_longer_applies():
    """Kyun Kyun MIKO (144 s, 2 boosts) gives 1390 under the current formula; the game's
    earlier formula (free 90 s, 100/190 %/s) gave 1350 there and would predict 1210 for
    Shallow Shadow, where the screen shows +31 % (1310)."""
    assert em.length_permil_estimate(144, 2) == 1390
    assert em.length_permil_estimate(123, 3) != 1210


def test_length_estimate_is_none_without_seconds():
    assert em.length_permil_estimate(None, 3) is None


# --- request validation --------------------------------------------------------
def test_body_defaults():
    opts = em.parse_event_body({"song": "m0342"})
    assert opts == {
        "objective": "event_points",
        "rank": "expected",
        "song": "m0342",
        "boosts": 3,
        "holopass": True,
        "workers": None,
        "top": 10,
        "event": None,
        "certify": False,
        "assumptions": None,
        "filters": {},
        "platform": "mobile",
        "auto": False,
        "multi": False,
        "room_others": None,
        "basis": "account",
    }


def test_sort_by_max_is_for_event_song_score():
    """`rank: "max"` (Sort by Max) ranks by Max on Event Song Score, solo or Multi Live (the Max
    of the MULTI SCORE contribution), of one song or a Highlight pool (the mean of each song's
    Max); not on Event Points, which stay by the expected score."""
    for body in (
        {"song": "m0342", "objective": "event_song", "rank": "max"},
        {"song": "m0342", "objective": "event_song", "rank": "max", "multi": True},
        {"song": "highlight", "objective": "event_song", "rank": "max", "multi": True},
    ):
        assert em.parse_event_body(body)["rank"] == "max", body
    for body in (
        {"song": "m0342", "objective": "event_points", "rank": "max"},
        {"song": "m0342", "objective": "event_points", "rank": "max", "multi": True},
        {"song": "highlight", "objective": "event_points", "rank": "max"},
        {"song": "m0342", "objective": "event_song"},
    ):
        assert em.parse_event_body(body)["rank"] == "expected", body


def test_body_takes_the_maxed_account_basis_without_account_levers():
    # Maxed account applies to Event Points and Event Song Score too
    assert em.parse_event_body({"song": "m0342", "basis": "maxed"})["basis"] == "maxed"
    with pytest.raises(em.EventRequestError):
        em.parse_event_body({"song": "m0342", "basis": "maxed", "assumptions": {"boards": "plan"}})
    with pytest.raises(em.EventRequestError):
        em.parse_event_body({"song": "m0342", "basis": "everything"})


def test_body_carries_how_the_run_is_played():
    # the page's Platform and Auto must reach the event searches, or every run is ranked
    # as manual on mobile
    opts = em.parse_event_body({"song": "m0342", "platform": "PC", "auto": True})
    assert (opts["platform"], opts["auto"]) == ("pc", True)
    assert em.parse_event_body({"song": "m0342", "auto": "yes"})["auto"] is False


def test_body_takes_the_score_searchs_levers_and_pins():
    opts = em.parse_event_body(
        {
            "song": "m0342",
            "assumptions": {"level": "max", "boards": "plan"},
            "leader_member": "Aki Rosenthal",
            "require": ["c1"],
            "exclude": [],
        }
    )
    assert opts["assumptions"] == {"level": "max", "boards": "plan"}
    assert opts["filters"] == {"leader_member": "Aki Rosenthal", "require": ["c1"]}


@pytest.mark.parametrize(
    "body",
    [
        {"song": "m0342", "objective": "score"},
        {"song": "m0342", "objective": "max_points"},
        {"song": "m0342", "boosts": 0},
        {"song": "m0342", "boosts": 11},
        {"song": "m0342", "boosts": "3"},
        {"song": "m0342", "boosts": True},
        {"song": "m0342", "holopass": "yes"},
        {"song": "m0342", "workers": 0},
        {"objective": "event_points"},
        {"song": "m0342", "assumptions": {"boards": "rebuilt"}},
        {"song": "m0342", "assumptions": {"level": 99}},
        {"song": "m0342", "assumptions": "max"},
    ],
)
def test_bad_bodies_raise(body):
    with pytest.raises(em.EventRequestError):
        em.parse_event_body(body)


# --- the search on a stubbed leaf -------------------------------------------------
def _pool(n: int = 11, seed: int = 7):
    rng = random.Random(seed)
    return [
        SimpleNamespace(
            id=f"card-{i:05d}-5-uniq-0000-00",
            member=f"Chr{i}",
            costume_name=f"Outfit{i}",
            rarity="5★",
            type=rng.choice(TYPES),
            generations=frozenset({f"g{i % 3}"}),
            strength=rng.uniform(0.6, 1.4),
        )
        for i in range(n)
    ]


def _scorer(cards):
    def score(leader, sets):
        lead = 1.0 + 0.05 * (int(leader.id.split("-")[1]) % 4)
        return [round(1_000_000 * lead * sum(cards[i].strength for i in s) / 5.0) for s in sets]

    return score


def _bonus(n: int):
    # live bonus on a few weak-ish cards so the event answer differs from the score answer;
    # song bonus on two cards of different size (MAX, not sum)
    live = {0: 300, 3: 600, 5: 370, 8: 150}
    song = {3: 100, 8: 50}
    return [(live.get(i, 0), song.get(i, 0)) for i in range(n)]


def _brute(cards, leaders, score, bonus, objective):
    best = None
    for leader in leaders:
        sets = [
            s for s in itertools.combinations(range(len(cards)), 5) if len({cards[i].member for i in s}) == 5
        ]
        for s, raw in zip(sets, score(leader, sets)):
            e = sum(bonus[i][0] for i in s)
            p = max(bonus[i][1] for i in s)
            value = mar.event_objective(raw, objective=objective, live_permil=e, song_permil=p)
            if best is None or value > best[0]:
                best = (value, leader.id, s, raw, e, p)
    return best


@pytest.mark.parametrize(
    "engine,options",
    [
        ("joint", {"initial_sets": 200, "step": 100}),
        ("two_stage", {"initial": 200, "step": 100}),
    ],
)
@pytest.mark.parametrize("objective", ["event_points", "event_song"])
def test_search_ranks_by_the_objective_and_finds_the_true_best(objective, engine, options):
    cards = _pool()
    score = _scorer(cards)
    bonus = _bonus(len(cards))
    found = em.search_event(
        reps=cards,
        leaders=cards,
        score=score,
        bonus=bonus,
        objective=objective,
        base_leader=cards[1],
        top=5,
        search_options=options,
        engine=engine,
    )
    rows = found["rows"]
    values = [r["objective"] for r in rows]
    assert values == sorted(values, reverse=True)
    for r in rows:
        e = sum(bonus[i][0] for i in r["members"])  # the leader adds nothing
        p = max(bonus[i][1] for i in r["members"])  # MAX, not a sum
        assert (r["live_permil"], r["song_permil"]) == (e, p)
        assert r["objective"] == pytest.approx(
            mar.event_objective(r["score"], objective=objective, live_permil=e, song_permil=p)
        )
    best = _brute(cards, cards, score, bonus, objective)
    assert rows[0]["objective"] == pytest.approx(best[0])
    assert found["bound"]["certified"] is True
    assert found["bound"]["objective"] == objective
    assert ("e_min" in found["bound"]) == (objective == "event_points")


def test_the_search_hands_on_the_best_row_of_more_sets_and_each_leaders_best_value():
    """`set_rows`: a row of each of the best sets of members, its best leader's, beside the rows a search
    without it gives; `leader_best`: no row of a leader is worth more."""
    cards = _pool()
    ask = dict(
        reps=cards,
        leaders=cards,
        score=_scorer(cards),
        bonus=_bonus(len(cards)),
        objective="event_points",
        base_leader=cards[1],
        top=5,
        search_options={"initial_sets": 200, "step": 100},
        certify=False,
    )
    plain, wide = em.search_event(**ask), em.search_event(**ask, set_rows=60)
    key = lambda r: (r["leader"].id, r["members"])  # noqa: E731
    had, rows = {key(r) for r in plain["rows"]}, wide["rows"]
    assert had < {key(r) for r in rows}
    assert len({r["members"] for r in rows}) == 60 > len({r["members"] for r in plain["rows"]})
    more = [r["members"] for r in rows if key(r) not in had]
    assert len(more) == len(set(more)) and not set(more) & {r["members"] for r in plain["rows"]}
    assert set(wide["handed"]) == had and wide["handed"] == plain["handed"]
    assert wide["best_score"] == plain["best_score"]
    assert wide["leader_best"] == plain["leader_best"] and set(wide["leader_best"]) == {c.id for c in cards}
    assert all(r["objective"] <= wide["leader_best"][r["leader"].id] + 1e-9 for r in rows)
    assert rows[0]["objective"] == pytest.approx(max(wide["leader_best"].values()))


def test_the_teams_held_between_ties_are_the_ones_a_shorter_search_hands_on():
    """Every team worth the same: the search cuts by position and members, its rows are then ordered by
    score. The teams held under a reset cap are the short search's, not the best scored of a longer one."""
    cards = _pool(8)
    ask = dict(
        reps=cards,
        leaders=cards[:1],
        score=lambda _leader, sets: [2_250_000.0 if 7 in s else 1_980_000.0 for s in sets],
        bonus=[(100, 0)] * 7 + [(0, 0)],
        objective="event_points",
        base_leader=cards[0],
        search_options={"initial_sets": 200, "step": 100},
        certify=False,
    )
    key = lambda r: (r["leader"].id, r["members"])  # noqa: E731
    short = em.search_event(**ask, top=20)
    wide = em.search_event(**ask, top=em.HIGHLIGHT_RESCORE, set_rows=em.HIGHLIGHT_SETS)
    assert len({r["objective"] for r in wide["rows"]}) == 1 and len(wide["rows"]) > 20
    # (the rows alone, in their order, start with others)
    assert {key(r) for r in wide["rows"][:20]} != {key(r) for r in short["rows"]}
    held = em._plain_picks(wide["rows"], wide["handed"], [], set(), 20)
    assert [key(r) for r in held] == [key(r) for r in short["rows"]]


def test_the_rows_that_choose_the_charts_are_the_searchs_own():
    """Another set's row worth as much as the head stays behind the search's own rows."""
    cards = _pool(10)
    ask = dict(
        reps=cards,
        leaders=cards[:3],
        score=lambda c, sets: [2_250_000.0 if 9 in s and c is cards[2] else 1_980_000.0 for s in sets],
        bonus=[(100, 0)] * 9 + [(0, 0)],
        objective="event_points",
        base_leader=cards[0],
        top=em.HIGHLIGHT_RESCORE,
        search_options={"initial_sets": 300, "step": 100},
        certify=False,
    )
    short, wide = em.search_event(**ask), em.search_event(**ask, set_rows=em.HIGHLIGHT_SETS)
    assert len(wide["rows"]) > len(short["rows"])
    key = lambda r: (r["leader"].id, r["members"])  # noqa: E731
    rows = [key(r) for r in em._own_first(wide["rows"], wide["handed"])]
    assert (
        rows[: len(short["rows"])]
        == [key(r) for r in short["rows"]]
        != [key(r) for r in wide["rows"][: len(short["rows"])]]
    )
    assert sorted(rows) == sorted(key(r) for r in wide["rows"])


def test_event_song_takes_the_max_not_the_sum():
    cards = _pool()
    bonus = _bonus(len(cards))
    members = (2, 3, 4, 6, 8)  # song bonus 100 and 50 -> P = 100, not 150
    r = {
        "leader": cards[0],
        "members": members,
        "score": 1_000_000.0,
        "live_permil": sum(bonus[i][0] for i in members),
        "song_permil": max(bonus[i][1] for i in members),
        "objective": 0.0,
        "source": "event_search",
    }
    out = em.row_payload(
        1,
        r,
        reps=cards,
        bonus_of=lambda c: bonus[cards.index(c)],
        card_state=lambda _i: {},
        boosts=3,
        length_permil=1480,
        holopass=True,
    )
    assert out["song_permil"] == 100
    assert out["event_song_score"] == mar.event_song_score(1_000_000, 100) == 1_100_000


def test_row_numbers_match_marathon_and_the_leader_does_not_count():
    cards = _pool()
    bonus = _bonus(len(cards))
    members = (1, 2, 4, 6, 7)
    leader = cards[3]  # the strongest live bonus, as leader: worth nothing
    raw = 1_234_567.4
    e = sum(bonus[i][0] for i in members)
    r = {
        "leader": leader,
        "members": members,
        "score": raw,
        "live_permil": e,
        "song_permil": 0,
        "objective": 0.0,
        "source": "event_search",
    }
    out = em.row_payload(
        1,
        r,
        reps=cards,
        bonus_of=lambda c: bonus[cards.index(c)],
        card_state=lambda _i: {"level": 60, "bloom": 2},
        boosts=3,
        length_permil=1480,
        holopass=True,
    )
    assert out["live_permil"] == e == 0
    assert out["leader"]["live_permil"] == 600 and out["leader"]["counts"] is False
    assert all(m["counts"] for m in out["members"])
    assert out["event_points"] == mar.event_points(1_234_567, e, boosts=3, length_permil=1480, holopass=True)
    assert out["event_points_base"] == mar.event_points_base(1_234_567, e)
    for key in (
        "id",
        "member",
        "costume_name",
        "chr",
        "type",
        "rarity",
        "level",
        "bloom",
        "owned",
        "live_permil",
        "song_permil",
    ):
        assert key in out["leader"] and key in out["members"][0]
    assert out["leader"]["rarity"] == 5 and out["leader"]["chr"] == "chr-00003"


def test_sets_above_counts_only_legal_sets_over_the_threshold():
    hol = ["A", "B", "C", "D", "E", "F", "A"]
    values = [400, 400, 0, 0, 0, 0, 400]
    sets, overflow = em.sets_above(values, hol, 500, use_max=False, limit=1000)
    assert not overflow
    assert all(sum(values[i] for i in s) > 500 for s in sets)
    assert all(len({hol[i] for i in s}) == 5 for s in sets)
    assert len(sets) == 2 * 4  # (0 or 6) with 1, plus 3 of the 4 plain cards
    assert em.sets_above(values, hol, -1, use_max=False, limit=10) == ([], True)


# --- the job ------------------------------------------------------------------------
def _drain(job):
    events = []
    while True:
        ev = job.events.get(timeout=10)
        events.append(ev)
        if ev["type"] == "end":
            return events


GROUP = "marathon_event-normal-009-chapter-01"
EVENT_RAW = {
    "current_group_ids": [f"live_marathon_score_bonus-{GROUP}", f"music_score_bonus-{GROUP}"],
    "live_fetched_at": 1.0,
    "groups": [
        {
            "group_id": f"live_marathon_score_bonus-{GROUP}",
            "kind": "live",
            "rows": [
                {"character_id": "chr-00001", "permil": 300},
                {"card_id": "card-00001-5-uniq-0001-00", "permil": 300},
                {"rarity": 4, "bloom": 2, "permil": 70},
            ],
        },
        {
            "group_id": f"music_score_bonus-{GROUP}",
            "kind": "music",
            "rows": [{"music_id": "m0001", "card_id": "card-00001-5-uniq-0001-00", "permil": 100}],
        },
    ],
}


def _in_memory_event(monkeypatch):
    """No file on disk (test_no_writes forbids writing one): the bundle loader is
    replaced by the in-memory parse of EVENT_RAW, and the path made to look present."""
    monkeypatch.setattr(em, "load_event_bundle", lambda _path, key=None: em.bundle_from_raw(EVENT_RAW, key))
    monkeypatch.setattr(config, "EVENT_BONUS_PATH", Path(__file__))


def test_bundle_picks_the_newest_open_event():
    raw = dict(
        EVENT_RAW,
        current_group_ids=EVENT_RAW["current_group_ids"]
        + ["live_marathon_score_bonus-marathon_event-normal-002-chapter-01"],
    )
    _raw, event, keys = em.bundle_from_raw(raw)
    assert keys == ["marathon_event-normal-002-chapter-01", GROUP]
    assert event.name == GROUP and len(event.rows_for("live")) == 3
    with pytest.raises(mar.SchemaError):
        em.bundle_from_raw({"current_group_ids": [], "groups": []})


def test_job_emits_plan_result_end(tmp_path, monkeypatch):
    _in_memory_event(monkeypatch)
    monkeypatch.setattr(config, "COLLECTION_PATH", tmp_path / "none.json")
    seen = {}

    def runner(opts, *, emit, cancel, event, collection, song_info, workers):
        seen.update(event=event.name, song_info=song_info)
        emit({"type": "stage", "stage": "build", "state": "done"})
        return {"rows": [], "objective": opts["objective"]}

    job = jobs.Job(job_id="t1")
    jobs.run_event_job(
        job,
        {
            "objective": "event_points",
            "song": "m0001",
            "boosts": 3,
            "holopass": True,
            "top": 5,
            "difficulty": "EXPERT",
            "workers": 1,
            "event": None,
        },
        runner=runner,
    )
    types = [e["type"] for e in _drain(job)]
    assert types == ["plan", "stage", "result", "end"]
    assert seen["event"] == "marathon_event-normal-009-chapter-01"


def test_job_reports_a_cancel(monkeypatch):
    _in_memory_event(monkeypatch)

    def runner(opts, **_kw):
        raise em.EventCancelled()

    job = jobs.Job(job_id="t2")
    jobs.run_event_job(job, {"song": "m0001", "objective": "event_points", "event": None}, runner=runner)
    assert [e["type"] for e in _drain(job)] == ["plan", "cancelled", "end"]


# --- the song's other chart (`jobs._check_chart`) -------------------------------------
CONTENDER = {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}
TEAM = ("card-L", ["card-1", "card-2", "card-3", "card-4", "card-5"])
OTHER = ("card-M", ["card-1", "card-2", "card-3", "card-4", "card-6"])


def _chart_row(team, value, **figures):
    """A served row as the check reads it: whole cards, the continuous `objective`, and the
    points the player gets (the value itself unless given)."""
    leader, members = team
    return {
        "rank": 1,
        "leader": {"id": leader},
        "members": [{"id": m} for m in members],
        "objective": value,
        "event_song_score": value,
        "event_points": value,
        "live_permil": 0,
        **figures,
    }


class _Charts:
    """`run_account_search` for the job: the EXPERT answer, HARD's rows, and HARD's probe (a search
    pinned to a leader and five members). `calls` keeps each request."""

    def __init__(self, expert, hard, probe, *, fail=None, **payload):
        self.expert, self.hard, self.probe = expert, hard, probe
        self.fail, self.payload, self.calls = fail, payload, []

    def __call__(self, opts, *, emit, cancel, event, collection, song_info, workers, **kw):
        pinned = len(opts["filters"].get("require") or ()) == 5
        self.calls.append((opts["difficulty"], "probe" if pinned else "search", opts, kw))
        emit({"type": "stage", "stage": "build", "state": "done"})
        if opts["difficulty"] == "EXPERT":
            rows = self.expert
        else:
            if self.fail:
                raise self.fail
            rows = self.probe if pinned else self.hard
        return {
            "objective": opts["objective"],
            "difficulty": opts["difficulty"],
            "rows": rows,
            **{k: dict(v) if isinstance(v, dict) else v for k, v in self.payload.items()},
        }


def _chart_job(monkeypatch, tmp_path, run, **kw):
    _in_memory_event(monkeypatch)
    monkeypatch.setattr(config, "COLLECTION_PATH", tmp_path / "none.json")
    job = jobs.Job(job_id="chart")
    opts = {
        "objective": "event_song",
        "rank": "expected",
        "song": "m0001",
        "boosts": 3,
        "holopass": True,
        "top": 5,
        "difficulty": "EXPERT",
        "workers": 1,
        "event": None,
        "filters": {"exclude": ["card-9"], "no_leader_overlap": True, "leader_member": "Someone"},
        "contender": CONTENDER,
        **kw,
    }
    jobs.run_event_job(job, opts, runner=run)
    return _drain(job)


def test_an_event_song_s_answer_comes_first_then_hard_when_it_wins(monkeypatch, tmp_path):
    """One song with a contender: `result` (the picked chart's answer, its stages told), then
    `chart` with HARD's whole answer when its #1 is worth the minimum more, then `end`. HARD is
    searched with the same request and the same pins; its probe is pinned to the #1 team, keeps
    the other filters and asks for no row detail."""
    run = _Charts(
        [_chart_row(TEAM, 1_000_000)], [_chart_row(OTHER, 1_020_000)], [_chart_row(TEAM, 1_010_000)]
    )
    events = _chart_job(monkeypatch, tmp_path, run)
    assert [e["type"] for e in events] == ["plan", "stage", "result", "chart", "end"]
    assert events[2]["payload"]["difficulty"] == "EXPERT"
    chart = events[3]
    assert chart["check"]["wins"] and chart["check"]["gain"] == pytest.approx(0.02)
    assert (chart["check"]["level"], chart["check"]["other_level"]) == (26, 18)
    assert chart["payload"]["difficulty"] == "HARD" and chart["payload"]["chart_check"] == chart["check"]
    assert chart["elapsed_ms"] >= events[2]["elapsed_ms"]
    assert [c[:2] for c in run.calls] == [("EXPERT", "search"), ("HARD", "probe"), ("HARD", "search")]
    _d, _k, probe, how = run.calls[1]
    assert probe["filters"] == {
        "leader_card": "card-L",
        "require": tuple(TEAM[1]),
        "exclude": ("card-9",),
        "no_leader_overlap": True,
    }
    assert probe["top"] == 1 and how == {"detail_rows": 0}
    _d, _k, full, how = run.calls[2]
    assert full["top"] == 5 and how == {}  # the whole search a page on HARD would run
    assert full["filters"] == {
        "leader_member": "Someone",
        "exclude": ("card-9",),
        "no_leader_overlap": True,
    }


def test_of_several_other_charts_an_event_search_tries_the_one_its_team_is_worth_most_on(
    monkeypatch, tmp_path
):
    """In Multi Live the answer says what its first teams are worth on the song's other charts
    (`others_quick`, not sent to the page): only the best one is probed and searched. Without it the
    team is probed on each."""
    several = {
        "other": "HARD",
        "levels": {"EXPERT": 26, "HARD": 18, "NORMAL": 12},
        "others": ["HARD", "NORMAL"],
    }
    rows = [_chart_row(TEAM, 100.0)], [_chart_row(OTHER, 102.0)], [_chart_row(TEAM, 101.0)]
    told = _Charts(*rows, others_quick={"HARD": 98.0, "NORMAL": 99.0})
    events = _chart_job(monkeypatch, tmp_path, told, contender=several)
    assert "others_quick" not in events[2]["payload"]
    assert (events[-2]["check"]["other"], events[-2]["check"]["other_level"]) == ("NORMAL", 12)
    assert events[-2]["check"]["wins"] and events[-2]["payload"]["difficulty"] == "NORMAL"
    assert [c[:2] for c in told.calls] == [("EXPERT", "search"), ("NORMAL", "probe"), ("NORMAL", "search")]
    each = _Charts(*rows)
    chart = _chart_job(monkeypatch, tmp_path, each, contender=several)[-2]
    assert chart["check"]["other"] == "HARD"  # a tie: the first of them
    assert [c[:2] for c in each.calls][1:] == [("HARD", "probe"), ("NORMAL", "probe"), ("HARD", "search")]


def test_a_team_that_cannot_be_scored_on_the_other_charts_never_costs_the_answer(monkeypatch):
    import chart_check
    import leaf_inputs

    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    library = SimpleNamespace(get=lambda song, difficulty: f"{song}/{difficulty}")
    monkeypatch.setattr(leaf_inputs, "chart_library", lambda _path: library)
    asked = []
    monkeypatch.setattr(chart_check, "quick_figures", lambda *a: asked.append(a[:4]) or [3.0, 4.0])
    opts = {"song": "m0001", "rank": "max", "contender": {"other": "HARD", "others": ["HARD", "EASY"]}}
    row = {"leader": "L", "members": (2, 0)}
    rows = [row, {**row, "leader": "M"}] * chart_check.QUICK_TEAMS
    event = [(0, 0)] * 3, "event_song", {}
    assert em._others_quick(opts, {"ctx": "leaf"}, rows, ["a", "b", "c"], *event) == {
        "HARD": 3.0,
        "EASY": 4.0,
    }
    teams = [("L", ("c", "a")), ("M", ("c", "a"))] * (chart_check.QUICK_TEAMS // 2)
    assert asked == [("leaf", teams, ["m0001/HARD", "m0001/EASY"], True)]
    assert em._others_quick({**opts, "contender": CONTENDER}, {}, rows, [], *event) == {} and len(asked) == 1
    assert em._others_quick(opts, {}, rows, ["a", "b", "c"], *event) == {}  # no leaf to score on


@dataclasses.dataclass
class _QuickLeaf:
    charts: tuple = ()


def _quick_pool(monkeypatch, table):
    """`parallel_refine.RefinePool` on which team t is worth `table[t][chart]`, (its expectation, its Max)."""
    from hbuilder.solver import parallel_refine

    class Pool:
        def __init__(self, ctx, workers):
            assert workers == 1
            self.charts = ctx.charts

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def batch_score_per_chart(self, teams, *, ceiling, max_order):
            assert ceiling == max_order
            return [[table[t][c][int(ceiling)] for c in self.charts] for t in teams]

    monkeypatch.setattr(parallel_refine, "RefinePool", Pool)


def test_the_quick_look_takes_each_charts_best_team_by_the_figure_asked(monkeypatch):
    """`chart_check.quick_figures`: the best of the teams on each chart, by the expectation or the Max; or
    by what the list ranks by at that score, when each team has a bonus of its own."""
    table = {
        "A": {"HARD": (10.0, 70.0), "EASY": (30.0, 50.0)},
        "B": {"HARD": (20.0, 60.0), "EASY": (15.0, 80.0)},
    }
    _quick_pool(monkeypatch, table)
    look = _QuickLeaf(("EXPERT",)), ["A", "B"], ["HARD", "EASY"]
    assert chart_check.quick_figures(*look, False) == [20.0, 30.0]
    assert chart_check.quick_figures(*look, True) == [70.0, 80.0]
    assert chart_check.quick_figures(*look, False, lambda k, score: score * (3 if k else 1)) == [60.0, 45.0]


def test_an_events_quick_look_ranks_the_charts_by_its_own_objective(monkeypatch):
    """Event Points: a team without a bonus has the higher score, and the bonus team the most points; the
    chart named is the one worth most of them, as the list is ranked (`_worth`)."""
    import leaf_inputs

    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: leader)
    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    monkeypatch.setattr(
        leaf_inputs, "chart_library", lambda _path: SimpleNamespace(get=lambda _song, difficulty: difficulty)
    )
    plain, bonus = {"HARD": (3e6, 0.0), "EASY": (2.9e6, 0.0)}, {"HARD": (2.5e6, 0.0), "EASY": (2.6e6, 0.0)}
    _quick_pool(monkeypatch, {"plain": plain, "bonus": bonus})
    opts = {"song": "m0001", "rank": "expected", "contender": {"others": ["HARD", "EASY"]}}
    rows = [{"leader": "bonus", "members": (1,)}, {"leader": "plain", "members": (0,)}]
    room = {"multi_divisor": 75_000, "room_rest": 0.0}
    got = em._others_quick(
        opts, {"ctx": _QuickLeaf()}, rows, ["a", "b"], [(0, 0), (500, 0)], "event_points", room
    )
    assert got == {
        d: mar.event_objective(bonus[d][0], objective="event_points", live_permil=500, **room)
        for d in ("HARD", "EASY")
    }
    assert max(got, key=got.__getitem__) == "EASY" and plain["HARD"] > plain["EASY"]


def test_hard_below_the_gate_is_not_searched_and_a_small_gain_does_not_win(monkeypatch, tmp_path):
    first = [_chart_row(TEAM, 1_000_000)]
    far = _Charts(first, [_chart_row(OTHER, 2_000_000)], [_chart_row(TEAM, 980_000)])
    chart = _chart_job(monkeypatch, tmp_path, far)[-2]
    assert chart["payload"] is None and not chart["check"]["searched"]
    assert chart["check"]["gain"] == pytest.approx(-0.02)  # the same team on both charts
    assert [c[:2] for c in far.calls] == [("EXPERT", "search"), ("HARD", "probe")]

    loses = _Charts(first, [_chart_row(OTHER, 999_999)], [_chart_row(TEAM, 990_000)])
    chart = _chart_job(monkeypatch, tmp_path, loses)[-2]
    assert chart["check"]["searched"] and not chart["check"]["better"] and chart["payload"] is None

    # +0.3 %: HARD's answer is sent, and the page offers it without changing to it
    small = _Charts(first, [_chart_row(OTHER, 1_003_000)], [_chart_row(TEAM, 990_000)])
    chart = _chart_job(monkeypatch, tmp_path, small)[-2]
    assert chart["check"]["better"] and not chart["check"]["wins"]
    assert chart["payload"]["difficulty"] == "HARD"


def test_a_probe_above_hards_own_search_leads_its_rows(monkeypatch, tmp_path):
    hard = [_chart_row(OTHER, 1_006_000), _chart_row(TEAM, 1_001_000, rank=2)]
    run = _Charts([_chart_row(TEAM, 1_000_000)], hard, [_chart_row(TEAM, 1_010_000)])
    chart = _chart_job(monkeypatch, tmp_path, run)[-2]
    rows = chart["payload"]["rows"]
    assert [(r["rank"], r["leader"]["id"], r["objective"]) for r in rows] == [
        (1, "card-L", 1_010_000),
        (2, "card-M", 1_006_000),
    ]
    assert chart["check"]["gain"] == pytest.approx(0.01)


def test_the_two_charts_are_compared_on_the_whole_points_the_player_gets(monkeypatch, tmp_path):
    """Event Points count whole points per Live, so one step of the base is about 0.2 %: the gate
    reads the continuous value the search ranks by, the decision the Event Pt."""
    expert = [_chart_row(TEAM, 457.2, event_points=21_984)]
    probe = [_chart_row(TEAM, 457.9, event_points=21_984)]
    kw = {"objective": "event_points"}
    # +0.17 % on the ranked value, no whole point more: nothing to offer
    flat = _Charts(expert, [_chart_row(OTHER, 458.0, event_points=21_984)], probe)
    chart = _chart_job(monkeypatch, tmp_path, flat, **kw)[-2]
    assert chart["check"]["searched"] and not chart["check"]["better"] and chart["payload"] is None
    # +0.48 % on the ranked value, +0.66 % for the player: it wins
    step = _Charts(expert, [_chart_row(OTHER, 459.4, event_points=22_128)], probe)
    chart = _chart_job(monkeypatch, tmp_path, step, **kw)[-2]
    assert chart["check"]["wins"] and chart["check"]["gain"] == pytest.approx(22_128 / 21_984 - 1)
    # an unknown song length gives no Event Pt: its base decides
    base = _Charts(
        [_chart_row(TEAM, 457.2, event_points=None, event_points_base=458)],
        [_chart_row(OTHER, 462.0, event_points=None, event_points_base=462)],
        [_chart_row(TEAM, 458.0, event_points=None, event_points_base=458)],
    )
    chart = _chart_job(monkeypatch, tmp_path, base, **kw)[-2]
    assert chart["check"]["gain"] == pytest.approx(462 / 458 - 1)


def _points_row(team, score, live):
    base = mar.event_points_base(round(score), live)
    return _chart_row(
        team,
        mar.event_objective(score, objective="event_points", live_permil=live),
        live_permil=live,
        event_points_base=base,
        event_points=mar.event_points(None, None, base=base, boosts=1, length_permil=1000, holopass=False),
    )


def test_the_other_charts_teams_are_ordered_by_the_points_the_player_gets(monkeypatch, tmp_path):
    """The #1 team, scored on HARD, joins HARD's own rows: which one leads, and whether HARD wins, is
    decided on whole Event Pt, not on the ranking's value without ceilings (here the #1 team's is a
    hair higher and its points lower, and taking it as HARD's best would halve the gain)."""
    here = _points_row(TEAM, 2_685_000, 0)
    again, best = _points_row(TEAM, 2_700_000.4, 0), _points_row(OTHER, 2_485_714.55, 50)
    assert again["objective"] > best["objective"] and again["event_points"] < best["event_points"]
    for hard in ([best], [best, again]):
        run = _Charts([here], hard, [again])
        chart = _chart_job(monkeypatch, tmp_path, run, objective="event_points")[-2]
        rows = chart["payload"]["rows"]
        assert [(r["rank"], r["event_points"]) for r in rows] == [(1, 2408), (2, 2400)]
        assert chart["check"]["wins"] and chart["check"]["gain"] == pytest.approx(2408 / 2392 - 1)
    # the other way round: its value is lower and its points are the most, so it leads
    run = _Charts([here], [again], [best])
    rows = _chart_job(monkeypatch, tmp_path, run, objective="event_points")[-2]["payload"]["rows"]
    assert [r["event_points"] for r in rows] == [2408, 2400]
    # a row the list has no room for stays out of it
    low = _points_row(TEAM, 2_655_000, 0)
    run = _Charts([here], [best], [low])
    rows = _chart_job(monkeypatch, tmp_path, run, objective="event_points", top=1)[-2]["payload"]["rows"]
    assert [r["event_points"] for r in rows] == [2408]


def test_event_song_score_rows_are_served_in_the_order_of_the_score_they_show():
    """The score is rounded before its bonus, and the result up: two rows a point apart can cross."""
    plain = {"score": 2_200_001.0, "song_max": 2_900_000.0, "song_permil": 0}
    lifted = {"score": 2_000_000.6, "song_max": 2_600_000.0, "song_permil": 100}
    for r in (plain, lifted):
        r["objective"] = mar.event_objective(r["score"], objective="event_song", song_permil=r["song_permil"])
    rows = [plain, lifted]
    assert plain["objective"] > lifted["objective"]
    em.order_by_shown_song_score(rows, by_max=False)
    assert rows == [lifted, plain]
    em.order_by_shown_song_score(rows, by_max=True)
    assert rows == [plain, lifted]


def test_reward_options_can_change_the_chart_switch_at_one_base_point(monkeypatch, tmp_path):
    # A 51-second song has L=1010. The step from base 199 to 200 straddles the 0.5% switch.
    def row(team, base):
        return _chart_row(
            team,
            base,
            event_points_base=base,
            event_points=mar.event_points(None, None, base=base, boosts=3, holopass=True, length_permil=1010),
        )

    expert, hard = [row(TEAM, 199)], [row(OTHER, 200)]
    run = _Charts(expert, hard, hard, seconds_song=51, length_permil=1010, boosts=3, holopass=True)
    assert em.parse_event_body({"song": "m0001", "point_options": True})["point_options"]
    events = _chart_job(monkeypatch, tmp_path, run, objective="event_points", point_options=True)
    answer = next(e["payload"] for e in events if e["type"] == "result")
    chart = next(e for e in events if e["type"] == "chart")
    assert len(run.calls) == 3 and not chart["check"]["wins"]
    assert len(answer["point_options"]) == 20
    for opts, verdict in zip(answer["point_options"], chart["check"]["point_verdicts"], strict=True):
        expert_pt, hard_pt = [
            mar.event_points(
                None, None, base=base, boosts=opts["boosts"], holopass=opts["holopass"], length_permil=1010
            )
            for base in (199, 200)
        ]
        assert opts["points"] == [expert_pt]
        assert verdict == chart_check.gained(expert_pt, hard_pt)
    assert [v["wins"] for v in chart["check"]["point_verdicts"][14:16]] == [False, True]


@pytest.mark.parametrize("searched", [True, False])
def test_the_chart_that_loses_has_its_gain_at_every_reward_option_too(monkeypatch, tmp_path, searched):
    """The picked chart gives more: no payload, and the gain at each boost count and HoloPass, in
    whole Event Pt, whether the other chart was searched or only the #1 team was scored there (then
    on that team's Event Pt, not on the continuous value the gate reads)."""

    def row(team, value, base):
        points = mar.event_points(None, None, base=base, boosts=3, holopass=True, length_permil=1010)
        return _chart_row(team, value, event_points_base=base, event_points=points)

    base = 198 if searched else 190
    run = _Charts(
        [row(TEAM, 200.4, 200)],
        [row(OTHER, 198.3, 198)],
        [row(TEAM, base + 0.2, base)],
        seconds_song=51,
        length_permil=1010,
        boosts=3,
        holopass=True,
    )
    events = _chart_job(monkeypatch, tmp_path, run, objective="event_points", point_options=True)
    answer = next(e["payload"] for e in events if e["type"] == "result")
    chart = next(e for e in events if e["type"] == "chart")
    check = chart["check"]
    assert chart["payload"] is None and check["searched"] is searched and not check["better"]
    assert len(run.calls) == (3 if searched else 2)
    assert len(check["point_verdicts"]) == 20
    for opts, verdict in zip(answer["point_options"], check["point_verdicts"], strict=True):
        then = mar.event_points(
            None, None, base=base, boosts=opts["boosts"], holopass=opts["holopass"], length_permil=1010
        )
        assert verdict == chart_check.gained(opts["points"][0], then) and verdict["gain"] < 0
        if (opts["boosts"], opts["holopass"]) == (3, True):
            assert verdict["gain"] == check["gain"]
    assert len({v["gain"] for v in check["point_verdicts"]}) > 1


def test_every_reward_option_is_judged_on_the_chart_the_check_chose(monkeypatch, tmp_path):
    """Several other charts probed: each reward setting's verdict is of the one told, not of the first."""

    def row(team, base):
        points = mar.event_points(None, None, base=base, boosts=3, holopass=True, length_permil=1010)
        return _chart_row(team, base, event_points_base=base, event_points=points)

    class Run(_Charts):
        def __call__(self, opts, **kw):
            self.hard = self.probe = [row(OTHER, {"HARD": 190, "EASY": 210}.get(opts["difficulty"], 0))]
            return super().__call__(opts, **kw)

    run = Run([row(TEAM, 200)], [], [], seconds_song=51, length_permil=1010, boosts=3, holopass=True)
    several = {"other": "HARD", "levels": {}, "others": ["HARD", "EASY"]}
    kw = {"objective": "event_points", "point_options": True, "contender": several}
    check = _chart_job(monkeypatch, tmp_path, run, **kw)[-2]["check"]
    assert check["other"] == "EASY" and check["wins"]
    assert len(check["point_verdicts"]) == 20 and all(v["wins"] for v in check["point_verdicts"])


def test_highlight_point_options_use_its_boost_dependent_length():
    options = em.point_options([199, 200, None], em.HIGHLIGHT_SECONDS)
    assert [options[i]["length_permil"] for i in (0, 2, 4, 6, 18)] == [1540, 1500, 1500, 1420, 1420]
    for opt in options:
        assert opt["points"] == [
            mar.event_points(
                None,
                None,
                base=base,
                boosts=opt["boosts"],
                holopass=opt["holopass"],
                length_permil=opt["length_permil"],
            )
            for base in (199, 200)
        ] + [None]
    assert all(opt["points"] == [None] for opt in em.point_options([199], None))


def test_by_max_the_charts_are_compared_on_the_max_event_song_score(monkeypatch, tmp_path):
    expert = [_chart_row(TEAM, 2_000_000, event_song_score=1_000_000, event_song_score_max=2_000_000)]
    hard = [_chart_row(OTHER, 2_040_000, event_song_score=900_000, event_song_score_max=2_040_000)]
    probe = [_chart_row(TEAM, 2_000_000, event_song_score=900_000, event_song_score_max=2_000_000)]
    run = _Charts(expert, hard, probe)
    chart = _chart_job(monkeypatch, tmp_path, run, rank="max")[-2]
    assert chart["check"]["objective"] == "max" and chart["check"]["wins"]
    assert chart["check"]["gain"] == pytest.approx(0.02)
    assert all(c[2]["rank"] == "max" for c in run.calls)


def test_multi_event_points_value_both_charts_in_the_first_answers_room(monkeypatch, tmp_path):
    """Event Points in Multi Live: the other players' MULTI SCORE is the first answer's on HARD too
    (it is four times the best row's contribution otherwise, another room per chart), and the
    charts are compared on the Event Pt of a Live in that room."""
    room = {"fever_weight": 0.25, "divisor": 75_000, "others": 12_000_000, "others_typed": False}
    expert = [_chart_row(TEAM, 600.0, song_est_solo=3_000_000.0, multi_score=3_400_000.0, live_permil=500)]
    hard = [_chart_row(OTHER, 605.0, song_est_solo=3_060_000.0, multi_score=3_500_000.0, live_permil=500)]
    run = _Charts(
        expert, hard, hard, multi_points=room, seconds_song=166, boosts=3, length_permil=1480, holopass=True
    )
    kw = {"objective": "event_points", "multi": True, "room_others": None, "point_options": True}
    chart = _chart_job(monkeypatch, tmp_path, run, **kw)[-2]
    assert [c[2].get("room_others") for c in run.calls] == [None, 12_000_000, 12_000_000]
    points = [
        mar.event_points(
            own, 500, boosts=3, length_permil=1480, holopass=True, multi_score=share + 12_000_000
        )
        for own, share in ((3_000_000, 3_400_000), (3_060_000, 3_500_000))
    ]
    assert chart["check"]["gain"] == pytest.approx(points[1] / points[0] - 1)
    for opt, verdict in zip(chart["payload"]["point_options"], chart["check"]["point_verdicts"], strict=True):
        expert_pt, hard_pt = [
            mar.event_points(
                own,
                500,
                boosts=opt["boosts"],
                holopass=opt["holopass"],
                length_permil=opt["length_permil"],
                multi_score=share + room["others"],
            )
            for own, share in ((3_000_000, 3_400_000), (3_060_000, 3_500_000))
        ]
        assert verdict == chart_check.gained(expert_pt, hard_pt)
    # the room stays the search's own in HARD's answer, not one the player typed
    assert chart["payload"]["multi_points"]["others_typed"] is False


def test_a_failed_or_cancelled_hard_check_leaves_the_answer(monkeypatch, tmp_path):
    broken = _Charts([_chart_row(TEAM, 1.0)], [], [], fail=RuntimeError("bad chart"))
    events = _chart_job(monkeypatch, tmp_path, broken)
    assert [e["type"] for e in events][-3:] == ["result", "chart", "end"]
    assert events[-2]["payload"] is None
    assert events[-2]["check"] == {"other": "HARD", "error": "bad chart"}

    cancelled = _Charts([_chart_row(TEAM, 1.0)], [], [], fail=em.EventCancelled())
    events = _chart_job(monkeypatch, tmp_path, cancelled)
    assert [e["type"] for e in events][-3:] == ["result", "cancelled", "end"]

    alone = _Charts([_chart_row(TEAM, 1.0)], [], [])
    events = _chart_job(monkeypatch, tmp_path, alone, contender=None)
    assert [e["type"] for e in events][-2:] == ["result", "end"] and len(alone.calls) == 1


def test_a_gain_is_stated_shown_and_called_an_estimate_by_one_rule():
    big, small, none = (chart_check.gained(800, other) for other in (804, 803, 800))
    assert (big["better"], big["wins"], big["estimate"]) == (True, True, False)
    assert (small["better"], small["wins"], small["estimate"]) == (True, False, True)
    assert (none["better"], none["wins"], none["estimate"]) == (False, False, False)
    assert small["gain"] == pytest.approx(0.00375)


# --- HTTP ---------------------------------------------------------------------------
def _get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def _post(url: str, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_event_points_route_takes_the_room_multi_score(web_base):
    """The page's Multi Live box: the player types the room's MULTI SCORE and reads the
    Event Pt (checked against real multi Lives, `marathon.event_points_base`)."""
    # a relay event's Live (Shallow Shadow, relay-003): the room term's divisor is 75000 there
    play = {
        "score": 1_469_887,
        "live_permil": 1110,
        "boosts": 3,
        "length_permil": 1310,
        "holopass": True,
        "event": "marathon_event-relay-003-chapter-02",
    }
    status, doc = _post(web_base + "/api/event/points", {**play, "multi_score": 5_143_567})
    assert status == 200 and doc["event_points"] == 38_043 and doc["multi"] is True
    status, solo = _post(web_base + "/api/event/points", play)
    assert status == 200 and solo["multi"] is False and solo["event_points"] < 38_043
    status, doc = _post(web_base + "/api/event/points", {**play, "multi_score": -5})
    assert status == 400 and "multi_score" in doc["error"]


def test_event_route_is_503_without_the_bonus_file(web_base, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVENT_BONUS_PATH", tmp_path / "missing.json")
    status, doc = _get(web_base + "/api/event")
    assert status == 503 and doc["available"] is False and "marathon_bonus.json" in doc["error"]
    status, doc = _post(web_base + "/api/event/run", {"song": "m0342"})
    assert status == 503


def test_event_route_shape(web_base, tmp_path, monkeypatch):
    _in_memory_event(monkeypatch)
    monkeypatch.setattr(config, "EVENT_META_PATH", tmp_path / "no_meta.json")
    card = lambda cid, member, rarity: SimpleNamespace(  # noqa: E731
        id=cid, member=member, costume_name="X", rarity=rarity, type="Cute", generations=frozenset()
    )
    cards = (
        card("card-00001-5-uniq-0001-00", "One", "5★"),
        card("card-00002-4-cmmn-0000-00", "Two", "4★"),
        card("card-00003-3-nrml-0000-00", "Three", "3★"),
    )
    monkeypatch.setattr(event, "load_inputs", lambda *a, **k: (cards, cards, None, None))
    collection = {
        "cards": {
            "card-00001-5-uniq-0001-00": {"level": 80, "bloom": 1},
            "card-00002-4-cmmn-0000-00": {"level": 60, "bloom": 2},
            "card-00003-3-nrml-0000-00": {"level": 40, "bloom": 2},
        }
    }
    real_read = config.read_json
    monkeypatch.setattr(
        config, "read_json", lambda path: collection if path == config.COLLECTION_PATH else real_read(path)
    )
    status, doc = _get(web_base + "/api/event")
    assert status == 200
    assert doc["event"] == {
        "key": "marathon_event-normal-009-chapter-01",
        "title": None,
        "kind_label": None,
        "starts_at": None,
        "ends_at": None,
        "art": None,
        "logo": None,
        "chapter": "01",
    }
    assert doc["live"]["holomems"] == [{"character_id": "chr-00001", "name": "One", "permil": 300}]
    assert [c["id"] for c in doc["live"]["cards"]] == ["card-00001-5-uniq-0001-00"]
    assert doc["live"]["rarity_bloom"] == {"4": {"2": 70}}
    assert doc["music"][0]["music_id"] == "m0001" and doc["music"][0]["permil"] == 100
    mine = doc["owned_bonus_cards"]
    # One: holomem 300 + card 300; Two: 4★ bloom 2 -> 70; Three: 3★ has no row
    assert [(c["id"], c["live_permil"], c["song_permil"]) for c in mine] == [
        ("card-00001-5-uniq-0001-00", 600, 100),
        ("card-00002-4-cmmn-0000-00", 70, 0),
    ]
    assert mine[0]["level"] == 80 and mine[0]["rarity"] == 5 and mine[0]["owned"] is True
    assert mine[0]["chr"] == "chr-00001" and mine[0]["type"] == "Cute"


@pytest.mark.parametrize(
    "body,needle",
    [
        ({"song": "m0342", "objective": "nope"}, "objective"),
        ({"song": "m0342", "boosts": 0}, "boosts"),
        ({"song": "m0342", "boosts": 11}, "boosts"),
        ({"song": "m0342", "difficulty": "insane"}, "difficulty"),
        ({"boosts": 3}, "song"),
    ],
)
def test_event_run_rejects_bad_bodies(web_base, body, needle):
    status, doc = _post(web_base + "/api/event/run", body)
    assert status == 400, doc
    assert needle in doc["error"]


def test_event_run_names_the_other_chart_for_one_song_only(web_base, monkeypatch):
    """`contender` as the Score search states it: one song's other chart within the level; not on a
    Highlight pool, a proof (`certify`) or when the body turns the check off."""
    from hbweb import event, search

    _in_memory_event(monkeypatch)
    asked, weights = [], []

    def contender(song, difficulty, body, fever):
        asked.append((song, difficulty, body.get("max_level")))
        weights.append(fever)
        return None if body.get("chart_check") is False else CONTENDER

    monkeypatch.setattr(search, "contender_of", contender)
    monkeypatch.setattr(event.basis, "parse_difficulty", lambda *_a: "EXPERT")
    monkeypatch.setattr(event.jobs, "launch", lambda *_a: jobs.Job(job_id="x"))

    def opts(**body):
        status, doc = _post(web_base + "/api/event/run", {"song": "m0001", "max_level": 27, **body})
        assert status == 202, doc
        return doc["opts"]

    got = opts()
    assert got["contender"] == CONTENDER and got["max_level"] is None
    assert opts(chart_check=False)["contender"] is None
    assert asked == [("m0001", "EXPERT", 27), ("m0001", "EXPERT", 27)]
    assert opts(certify=True)["contender"] is None
    pool = opts(song="highlight")
    assert pool["contender"] is None and pool["pool_check"] is True
    # a pool's other charts are tried within a level the request states, and not when it says so
    assert opts(song="highlight", max_level=None)["pool_check"] is False
    assert opts(song="highlight", chart_check=False)["pool_check"] is False
    assert got["pool_check"] is False
    assert len(asked) == 2
    # the weight the run ranks with: none in solo, the whole bonus, or the event's own for its points
    points = {"objective": "event_points", "multi": True}
    opts(multi=True, objective="event_song")
    opts(**points, event="marathon_event-normal-010-chapter-01")
    opts(**points, event="marathon_event-relay-004-chapter-01")
    assert weights == [0.0, 0.0, 1.5, 0.3, 0.25]


def test_event_songs_route(web_base):
    status, doc = _get(web_base + "/api/event/songs?boosts=0")
    assert status == 400
    status, doc = _get(web_base + "/api/event/songs?difficulty=insane")
    assert status == 400
    status, doc = _get(web_base + "/api/event/songs?boosts=3")
    assert status == 200 and doc["length_multiplier_estimated"] is True
    lengths = [s["length_permil"] or 0 for s in doc["songs"]]
    assert lengths == sorted(lengths, reverse=True)


def test_event_page_is_served(web_base):
    if not (config.STATIC_DIR / "event.html").is_file():
        pytest.skip("static/event.html is not on disk yet")
    with urllib.request.urlopen(web_base + "/event", timeout=30) as response:
        assert response.status == 200
        assert response.headers["Content-Type"].startswith("text/html")


# --- the event's title, kind, times and banner (event_art.py -> event_meta.json) ----------
META = {
    "events": [
        {
            "event_id": "marathon_event-normal-009",
            "kind_label": "Point Rally Event",
            "starts_at": "2026-10-15T03:00:00+00:00",
            "ends_at": "2026-10-17T10:59:59+00:00",
            "title": "Neon Sunshine Festival",
            "chapters": [
                {
                    "id": GROUP,
                    "number": 1,
                    "ends_at": "2026-10-17T10:59:59+00:00",
                    "title": "Neon Sunshine Festival",
                }
            ],
            "art": {"banner": "test_event_mode.py", "logo": "missing_logo.webp"},
        }
    ]
}


def test_event_meta_fields_fill_from_the_meta_file():
    here = Path(__file__).resolve().parent
    got = em.event_meta_fields(META, GROUP, here)
    assert got == {
        "title": "Neon Sunshine Festival",
        "kind_label": "Point Rally Event",
        "starts_at": "2026-10-15T03:00:00+00:00",
        "ends_at": "2026-10-17T10:59:59+00:00",
        # a file on disk -> a URL; a file that is not -> null
        "art": "/eventart/test_event_mode.py",
        "logo": None,
    }


def test_event_meta_fields_are_null_without_a_source():
    nulls = dict.fromkeys(em.EVENT_META_KEYS)
    assert em.event_meta_fields(None, GROUP, None) == nulls
    assert em.event_meta_fields({"events": []}, GROUP, None) == nulls
    other = {"events": [dict(META["events"][0], event_id="marathon_event-normal-010", chapters=[])]}
    assert em.event_meta_fields(other, GROUP, None) == nulls
    # title and times survive without an art dir; art does not
    got = em.event_meta_fields(META, GROUP, None)
    assert got["title"] == "Neon Sunshine Festival" and got["art"] is None


def _get_raw(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_eventart_route_404s_on_missing_and_bad_names(web_base, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVENT_ART_DIR", tmp_path)
    assert _get_raw(web_base + "/eventart/marathon_event-normal-009.webp")[0] == 404
    assert _get_raw(web_base + "/eventart/..%2Fsecret.webp")[0] == 404
    assert _get_raw(web_base + "/eventart/x.png")[0] == 404


def test_eventart_route_serves_the_refreshed_banner(web_base):
    files = sorted(config.EVENT_ART_DIR.glob("*.webp")) if config.EVENT_ART_DIR.is_dir() else []
    if not files:
        pytest.skip("no event art on disk (event_art.py has not run)")
    status, body = _get_raw(web_base + "/eventart/" + files[0].name)
    assert status == 200 and body[:4] == b"RIFF"
    status, small = _get_raw(web_base + "/eventart/" + files[0].name + "?w=200")
    assert status == 200 and small[:4] == b"RIFF"


def test_a_spotlight_event_defaults_to_the_chapter_open_now():
    """A relay event (relay-003) lists all four chapters at once; the default is the one
    whose window holds now (chapter i starts when chapter i-1 ends), not the newest key."""
    from hbuilder.domain import marathon as mar

    meta = {
        "events": [
            {
                "starts_at": "2026-10-19T11:00:00+00:00",
                "chapters": [
                    {"id": "e-chapter-02", "number": 2, "ends_at": "2026-10-23T10:59:59+00:00"},
                    {"id": "e-chapter-01", "number": 1, "ends_at": "2026-10-21T10:59:59+00:00"},
                ],
            }
        ]
    }
    w = em.chapter_windows(meta)
    assert w["e-chapter-01"][1] + 1000 == w["e-chapter-02"][0]
    keys = ["e-chapter-01", "e-chapter-02"]
    day1 = w["e-chapter-01"][0] + 3600_000
    assert mar.pick_chapter(keys, w, day1) == "e-chapter-01"
    assert mar.pick_chapter(keys, w, w["e-chapter-02"][0] + 1) == "e-chapter-02"
    assert mar.pick_chapter(keys, w, w["e-chapter-02"][1] + 10**9) == "e-chapter-02"  # ended: the latest
    assert mar.pick_chapter(keys) == "e-chapter-02"  # no times: as before


# --- the rows whose boards are planned within the materials ------------------------------
def _to_plan(monkeypatch, rows, plain, refined, *, first=2, singers=(), objective="event_song", bonus=None):
    """`_rows_to_plan` of `rows` (`(members, lens score)`), planning `first` of each order."""
    import plan_cut

    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    monkeypatch.setattr(plan_cut, "SEARCHED", plan_cut.Cut(first, singers=1))
    reps = [SimpleNamespace(id=f"c{i}") for i in range(10)]

    class Pool:
        def batch_score(self, teams, chart_indices, refine_activation=None):
            assert (chart_indices, refine_activation) == ([0], True)
            return [refined.get(leader.id, 0.0) for leader, _members in teams]

    rows = [
        {"leader": SimpleNamespace(id=who), "members": members, "score": score}
        for who, members, score in rows
    ]
    plain = {(r["leader"].id, r["members"]): plain[r["leader"].id] for r in rows}
    args = (rows, plain, reps, bonus or [(0, 0)] * 10, objective, Pool(), frozenset(singers))
    return [r["leader"].id for r in em._rows_to_plan(*args)]


LOW_SET, HIGH_SET = (0, 1, 2, 3, 4), (5, 6, 7, 8, 9)
FIVE_LEADERS = tuple(f"card-0000{k}-5-x" for k in range(1, 6))


def test_the_rows_planned_are_the_best_by_the_lens_and_by_the_plain_score(monkeypatch):
    """As the Score search: a team only one of the two orders would plan is planned too, once, those by the
    lens first."""
    a, b, c, d, e = FIVE_LEADERS
    rows = [
        (a, LOW_SET, 200.0),
        (b, LOW_SET, 190.0),
        (c, LOW_SET, 180.0),
        (d, LOW_SET, 170.0),
        (e, LOW_SET, 160.0),
    ]
    plain = {a: 150.0, b: 140.0, c: 160.0, d: 155.0, e: 100.0}
    assert _to_plan(monkeypatch, rows, plain, {}) == [a, b, c, d]
    # the activation refinement moves a team in both orders, and never lowers one
    assert _to_plan(monkeypatch, rows, plain, {e: 300.0, a: 1.0}) == [e, a, c]
    # the best led by a singer of the song below each pick
    assert _to_plan(monkeypatch, rows, plain, {}, first=1, singers=["chr-00005"]) == [a, e, c]


def test_the_rows_planned_are_ranked_by_the_objective(monkeypatch):
    a, b, *_ = FIVE_LEADERS
    rows, plain = [(a, LOW_SET, 2_000_000.0), (b, HIGH_SET, 1_900_000.0)], {a: 2_000_000.0, b: 1_900_000.0}
    bonus = [(100, 0)] * 5 + [(300, 0)] * 5  # b's members carry more event bonus
    how = {"objective": "event_points", "bonus": bonus, "first": 1}
    assert _to_plan(monkeypatch, rows, plain, {}, **how) == [b]


def test_refined_rows_keep_the_better_score_and_rerank_by_the_objective(monkeypatch):
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    # boards planned with no wallet limit: the best rows get the activation refinement for
    # the song (as the Score search does); a row keeps the better of its two scores, is
    # marked `refined` when the refinement won, and the head is re-ranked by the objective
    reps = [SimpleNamespace(id=f"c{i}") for i in range(10)]
    bonus = [(0, 0)] * 10  # objective = the score itself
    leader = SimpleNamespace(id="L")
    rows = [
        dict(leader=leader, members=(0, 1, 2, 3, 4), score=2_000_000.0, objective=2_000_000.0),
        dict(leader=leader, members=(5, 6, 7, 8, 9), score=1_900_000.0, objective=1_900_000.0),
        dict(leader=leader, members=(0, 1, 2, 3, 5), score=1_800_000.0, objective=1_800_000.0),
    ]
    refined = {(0, 1, 2, 3, 4): 1_950_000.0, (5, 6, 7, 8, 9): 2_100_000.0}

    class Pool:
        def batch_score_and_ceiling(self, teams, charts, level):
            return [(level == 1 and refined[tuple(int(m.id[1:]) for m in t[1])], 0.0) for t in teams]

    ask = dict(room=None, with_max=False, boards=None)
    out = em._refined_rows(rows, reps, bonus, "event_song", Pool(), 2, shown=0, **ask)
    assert [r["members"] for r in out] == [(5, 6, 7, 8, 9), (0, 1, 2, 3, 4), (0, 1, 2, 3, 5)]
    assert out[0]["score"] == 2_100_000.0 and out[0]["refined"] is True
    assert out[1]["score"] == 2_000_000.0 and not out[1].get("refined")  # never lowered
    assert out[2] is rows[2]  # outside the head

    # one song: the rows near the best (`plan_cut.COUNTED`) get the frequency node
    # counts too (level 2), each kept when it is higher
    asked = []

    class Counted(Pool):
        def batch_score_and_ceiling(self, teams, charts, level):
            if level != 2:
                return super().batch_score_and_ceiling(teams, charts, level)
            asked.extend(tuple(int(m.id[1:]) for m in t[1]) for t in teams)
            return [(2_130_000.0, 3_000_000.0) for _t in teams]

    out = em._refined_rows(rows, reps, bonus, "event_song", Counted(), 2, shown=0, **ask)
    assert asked == [(5, 6, 7, 8, 9)]  # 2.0 M is 4.8 % below
    assert (out[0]["score"], out[0]["objective"], out[0]["refined"]) == (2_130_000.0, 2_130_000.0, 2)
    assert out[1]["score"] == 2_000_000.0

    # ... and the rows shown, however far below the best: the 2nd shown (4.8 % below) is served
    # on its level-2 board and ranked by it
    asked.clear()

    class Lifted(Pool):
        def batch_score_and_ceiling(self, teams, charts, level):
            if level != 2:
                return super().batch_score_and_ceiling(teams, charts, level)
            got = {(5, 6, 7, 8, 9): 2_100_000.0, (0, 1, 2, 3, 4): 2_150_000.0}
            asked.extend(tuple(int(m.id[1:]) for m in t[1]) for t in teams)
            return [(got[tuple(int(m.id[1:]) for m in t[1])], 0.0) for t in teams]

    out = em._refined_rows(rows, reps, bonus, "event_song", Lifted(), 2, shown=2, **ask)
    assert sorted(asked) == [(0, 1, 2, 3, 4), (5, 6, 7, 8, 9)]
    assert [r["members"] for r in out] == [(0, 1, 2, 3, 4), (5, 6, 7, 8, 9), (0, 1, 2, 3, 5)]
    assert (out[0]["score"], out[0]["refined"]) == (2_150_000.0, 2)


def test_a_shorter_event_list_is_the_first_rows_of_a_longer_one_after_level_2(monkeypatch):
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    # 20 teams; the 6th (1.939 M) is 5.4 % below the best and 3.05 % below the 5th (2.0 M), outside
    # both level-2 margins of a request for 5 rows, and its level-2 board (2.001 M) beats the 5th.
    # Level 2 is chosen for the rows of the longest list the page shows, whatever `top` asks, so
    # 5, 10 and 20 rows are prefixes of one order and the 6th is served 5th in all three
    plain = [2_050_000.0, 2_040_000.0, 2_030_000.0, 2_020_000.0, 2_000_000.0, 1_939_000.0] + [
        1_800_000.0
    ] * 14
    reps = [SimpleNamespace(id=f"c{i}") for i in range(20)]
    bonus = [(0, 0)] * 20  # objective = the score itself
    leader = SimpleNamespace(id="L")
    rows = [dict(leader=leader, members=(k,), score=v, objective=v) for k, v in enumerate(plain)]

    class Pool:
        def batch_score_and_ceiling(self, teams, charts, level):
            ks = [int(t[1][0].id[1:]) for t in teams]
            if level == 2:
                return [(2_001_000.0 if k == 5 else plain[k], 0.0) for k in ks]
            assert level == 1
            return [(plain[k], 0.0) for k in ks]

    def served(top):
        ask = dict(room=None, with_max=False, boards=None)
        shown = em.level_2_rows(top)
        out = em._refined_rows(rows, reps, bonus, "event_song", Pool(), max(top, 100), shown=shown, **ask)
        return [(r["members"][0], r["score"]) for r in out[:top]]

    longest = served(20)
    assert longest[:6] == [
        (0, 2_050_000.0),
        (1, 2_040_000.0),
        (2, 2_030_000.0),
        (3, 2_020_000.0),
        (5, 2_001_000.0),
        (4, 2_000_000.0),
    ]
    for top in (5, 10):
        assert served(top) == longest[:top]


@pytest.mark.parametrize("objective", ["event_points", "event_song"])
def test_the_certified_bound_keeps_the_pins(objective):
    # the bound must respect the pins: otherwise its best -- without the required card,
    # or with the leader's holomem among the members -- would be served #1 and marked
    # "Checked"
    cards = _pool()
    score = _scorer(cards)
    bonus = _bonus(len(cards))
    free = em.search_event(
        reps=cards,
        leaders=cards,
        score=score,
        bonus=bonus,
        objective=objective,
        base_leader=cards[1],
        top=5,
        engine="joint",
        search_options={"initial_sets": 200, "step": 100},
    )
    pin = next(i for i in range(len(cards)) if i not in free["rows"][0]["members"])

    def allowed(li, s):
        return all(cards[j].member != cards[li].member for j in s)

    found = em.search_event(
        reps=cards,
        leaders=cards,
        score=score,
        bonus=bonus,
        objective=objective,
        base_leader=cards[1],
        top=5,
        engine="joint",
        search_options={"initial_sets": 200, "step": 100, "require": [pin], "allowed": allowed},
    )
    assert found["bound"]["certified"] is True
    for r in found["rows"]:
        assert pin in r["members"]
        assert all(cards[j].member != r["leader"].member for j in r["members"])


# --- every served row's Max (Event Song Score, sort by Max) -------------------
def test_row_ceilings_score_each_row_on_its_served_board(monkeypatch):
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    reps = [SimpleNamespace(id=f"c{i}") for i in range(10)]
    leader = SimpleNamespace(id="L")
    rows = [
        dict(leader=leader, members=(0, 1, 2, 3, 4), score=2.0, refined=True),
        dict(leader=leader, members=(5, 6, 7, 8, 9), score=1.0),
        dict(leader=leader, members=(0, 1, 2, 3, 5), score=0.5),
    ]
    seen = {}

    class Pool:
        def batch_ceiling(self, teams, chart_indices, refine, planned):
            seen.update(charts=list(chart_indices), refine=list(refine), planned=list(planned))
            return [10.0 * (k + 1) for k in range(len(teams))]

    # developed boards: every row, at the refinement level it was served at
    em.row_ceilings(rows, reps, Pool(), None, max_order=False)
    assert seen == {"charts": [0], "refine": [1, 0, 0], "planned": [None, None, None]}
    assert [r["song_max"] for r in rows] == [10.0, 20.0, 30.0]
    # re-planned boards: each row on its own plan; a row without one keeps what it had
    for r in rows:
        r.pop("song_max")
    plan = ({"chr-1": {}}, {})
    em.row_ceilings(rows, reps, Pool(), {id(rows[1]): plan}, max_order=False)
    assert seen["planned"] == [plan] and seen["refine"] == [0]
    assert "song_max" not in rows[0] and rows[1]["song_max"] == 10.0 and "song_max" not in rows[2]


def test_row_payload_serves_the_max_event_song_score():
    cards = _pool()
    bonus = _bonus(len(cards))
    members = (2, 3, 4, 6, 8)
    base = {
        "leader": cards[0],
        "members": members,
        "score": 1_000_000.0,
        "live_permil": 0,
        "song_permil": 100,
        "objective": 0.0,
        "source": "event_search",
    }
    kw = dict(
        reps=cards,
        bonus_of=lambda c: bonus[cards.index(c)],
        card_state=lambda _i: {},
        boosts=3,
        length_permil=1480,
        holopass=False,
    )
    out = em.row_payload(1, dict(base, song_max=1_234_567.6), **kw)
    assert out["song_max"] == 1_234_567.6
    assert out["event_song_score_max"] == mar.event_song_score(1_234_568, 100) == 1_358_025
    assert out["event_song_score"] == 1_100_000  # the expected one unchanged
    plain = em.row_payload(1, base, **kw)
    assert "song_max" not in plain and "event_song_score_max" not in plain


def test_a_multi_event_points_row_shows_the_points_of_the_room_it_is_ranked_in():
    """Event Points in Multi Live rank on the fever-weighted score in a room (the other players'
    MULTI SCORE `room_rest`); the Event Pt served are that Live's, on the row's own score and
    contribution, and a solo Live's on the score without FEVER come beside them."""
    cards = _pool()
    bonus = _bonus(len(cards))
    row = {
        "leader": cards[0],
        "members": (2, 3, 4, 6, 8),
        "score": 2_400_000.0,
        "song_solo": 2_200_000.4,
        "multi_score": 3_000_000.0,
        "live_permil": 350,
        "song_permil": 0,
        "objective": 0.0,
        "source": "event_search",
    }
    kw = dict(
        reps=cards,
        bonus_of=lambda c: bonus[cards.index(c)],
        card_state=lambda _i: {},
        boosts=3,
        length_permil=1230,
        holopass=True,
        room={"multi_divisor": 75_000, "room_rest": 12_000_000.0},
    )
    out = em.row_payload(1, row, **kw)
    assert out["event_points"] == mar.event_points(
        2_200_000, 350, boosts=3, length_permil=1230, holopass=True, multi_score=15_000_000, divisor=75_000
    )
    assert out["event_points_base"] == mar.event_points_base(2_200_000, 350, 15_000_000, 75_000)
    assert out["event_points_solo"] == mar.event_points(
        2_200_000, 350, boosts=3, length_permil=1230, holopass=True
    )
    assert out["event_points_solo_base"] == mar.event_points_base(2_200_000, 350)
    assert out["song_est_solo"] == 2_200_000.4 and out["multi_score"] == 3_000_000.0
    # the chart check reads the same figure the row shows
    payload = {
        "objective": "event_points",
        "multi_points": {"others": 12_000_000, "divisor": 75_000},
        "boosts": 3,
        "length_permil": 1230,
        "holopass": True,
    }
    assert em.played_figure(payload, out, "expected") == out["event_points"]
    # without its split a row has no points to show
    bare = {k: v for k, v in row.items() if k not in ("song_solo", "multi_score")}
    assert em.row_payload(1, bare, **kw)["event_points"] is None
    # solo: no solo-only fields, the figure on the row's own score
    plain = em.row_payload(1, row, **{**kw, "room": {}})
    assert plain["event_points_base"] == mar.event_points_base(2_400_000, 350)
    assert "event_points_solo" not in plain


def _ep_row(solo, multi, live, objective):
    return {
        "song_solo": solo,
        "multi_score": multi,
        "live_permil": live,
        "objective": objective,
        "score": 0.0,
    }


def test_multi_event_points_rows_are_served_in_the_order_of_the_points_they_show():
    """A Highlight Event Points search in Multi Live (normal event, 3 Live Boosts, HoloPass): two
    rows, each its own score without FEVER, MULTI SCORE contribution and Event Bonus. Without a
    room named, a row's value is the player's own part of the room (the others' MULTI SCORE 0):
    the search's objective and the Event Pt shown agree, and the figure never grows down the list
    (a row's Diff vs #1 is never positive). With the room taken as four times the best row's
    contribution, its 17.8 M multiplied by the larger Event Bonus put the other row first."""
    room = {"multi_divisor": 60_000, "room_rest": 0.0}
    lamy = _ep_row(3_398_200.0, 4_460_048.0, 2_200, 0.0)
    koyori = _ep_row(3_588_931.0, 4_744_149.0, 2_120, 0.0)
    for r in (lamy, koyori):
        # the search's value: V = S + c F, c = 0.3 on a normal event
        fever = (r["multi_score"] - r["song_solo"]) / mar.FEVER_BONUS_COEFFICIENT
        v = r["song_solo"] + mar.multi_points_fever_weight(60_000) * fever
        r["objective"] = mar.event_objective(
            v, objective="event_points", live_permil=r["live_permil"], multi_divisor=60_000, room_rest=0.0
        )
    rows = [lamy, koyori]
    rows.sort(key=lambda r: -r["objective"])
    assert rows == [koyori, lamy]
    em.order_by_shown_points(rows, room)
    assert rows == [koyori, lamy]
    shown = [em.shown_points_base(r, room) for r in rows]
    assert shown == [
        mar.event_points_base(3_588_931, 2_120, 4_744_149, 60_000),
        mar.event_points_base(3_398_200, 2_200, 4_460_048, 60_000),
    ]
    assert shown[0] > shown[1]
    points = [
        mar.event_points(None, None, base=b, boosts=3, length_permil=1500, holopass=True) for b in shown
    ]
    assert points == sorted(points, reverse=True)
    estimated = {"multi_divisor": 60_000, "room_rest": 4 * 4_460_048.0}
    assert em.shown_points_base(lamy, estimated) > em.shown_points_base(koyori, estimated)


def test_rows_are_ordered_by_the_whole_points_and_ties_by_the_objective():
    """Rows whose objective crosses the figure they show (each part of the split rounded) follow the
    figure; equal figures keep the objective's order; a row without its split goes last."""
    room = {"multi_divisor": 75_000, "room_rest": 12_000_000.0}
    low = _ep_row(3_000_000.0, 3_400_000.0, 500, 9.0)
    high = _ep_row(3_000_000.0, 3_500_000.0, 500, 8.0)
    tie_a = _ep_row(3_000_000.0, 3_400_000.0, 500, 7.0)
    bare = {"live_permil": 900, "objective": 99.0, "score": 0.0}
    rows = [bare, low, tie_a, high]
    em.order_by_shown_points(rows, room)
    assert rows == [high, low, tie_a, bare]
    shown = [em.shown_points_base(r, room) for r in rows[:3]]
    assert shown == sorted(shown, reverse=True)


def test_multi_point_options_carry_the_solo_figures_too():
    options = em.point_options([2_000, None], em.HIGHLIGHT_SECONDS, solo=[1_100, None])
    for opt in options:
        assert opt["points_solo"] == [
            mar.event_points(
                None,
                None,
                base=1_100,
                boosts=opt["boosts"],
                length_permil=opt["length_permil"],
                holopass=opt["holopass"],
            ),
            None,
        ]
    assert all("points_solo" not in opt for opt in em.point_options([2_000], em.HIGHLIGHT_SECONDS))


@pytest.mark.parametrize("refined", [False, True])
def test_every_served_row_max_is_the_ceiling_on_its_board(refined):
    """On a real leaf: each row's Max is at least its expectation on the same board, and its
    Event Song Score is marathon's formula on it."""
    import dataclasses

    from test_parallel_refine import _context

    from hbuilder.solver.parallel_refine import RefinePool

    ctx, teams = _context()
    with RefinePool(dataclasses.replace(ctx, refine_activation=False), workers=1) as pool:
        reps = list(ctx.cards)
        at = {c.id: k for k, c in enumerate(reps)}
        rows = [
            {
                "leader": t.leader,
                "members": tuple(at[m.id] for m in t.members),
                "refined": refined,
                "song_permil": 150,
            }
            for t in teams[:3]
        ]
        expected = pool.batch_score(teams[:3], refine_activation=refined)
        em.row_ceilings(rows, reps, pool, None, max_order=False)
    for r, e in zip(rows, expected):
        assert r["song_max"] >= e
        out = em.row_payload(
            1,
            dict(r, score=e, live_permil=0, objective=0.0, source="event_search"),
            reps=reps,
            bonus_of=lambda _c: (0, 0),
            card_state=lambda _i: {},
            boosts=1,
            length_permil=None,
            holopass=False,
        )
        assert out["event_song_score_max"] == mar.event_song_score(round(r["song_max"]), 150)
        assert out["event_song_score_max"] >= out["event_song_score"]


# --- the rows shown are the first rows of a longer list --------------------------
@pytest.mark.parametrize("objective", ["event_points", "event_song"])
def test_the_rows_handed_on_do_not_depend_on_the_rows_shown(objective):
    """search_event hands on the same head for every `top` up to SEARCH_HEAD (the page's 20): the
    refinement and a ranking by Max reorder it after the search, so a head cut to the rows shown
    would make a shorter list another answer, not the first rows of a longer one."""
    cards = _pool()
    score = _scorer(cards)
    bonus = _bonus(len(cards))

    def rows(top):
        found = em.search_event(
            reps=cards,
            leaders=cards,
            score=score,
            bonus=bonus,
            objective=objective,
            base_leader=cards[1],
            top=top,
            engine="joint",
            certify=False,
            search_options={"initial_sets": 200, "step": 100},
        )
        return [(r["leader"].id, r["members"], r["objective"]) for r in found["rows"]]

    five = rows(5)
    assert len(five) >= plan_cut.SEARCH_HEAD.first
    assert rows(1) == five == rows(plan_cut.SEARCH_HEAD.first)


def test_a_multi_split_runs_at_the_level_each_row_was_served_at(monkeypatch):
    """`row_split` develops each row at its own refinement level, as `row_ceilings` does: a Max
    search serves level-2 boards, so its MULTI SCORE contribution and Max are read there."""
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    reps = [SimpleNamespace(id=f"c{i}") for i in range(10)]
    leader = SimpleNamespace(id="L")
    rows = [
        dict(leader=leader, members=(0, 1, 2, 3, 4), refined=2),
        dict(leader=leader, members=(5, 6, 7, 8, 9), refined=True),
        dict(leader=leader, members=(0, 1, 2, 3, 5)),
    ]
    seen = {}

    class Pool:
        def batch_split(self, teams, charts, refine, planned, max_order):
            seen["refine"], seen["max_order"] = list(refine), max_order
            return [(3.0, 4.0, 2.0)] * len(teams)

    em.row_split(rows, reps, Pool(), [0], 1.5, max_order=False)
    assert seen["refine"] == [2, 1, 0] and seen["max_order"] is False
    assert rows[0]["song_max"] == 4.0 and rows[0]["multi_score"] == 2.0 + 1.5 * (3.0 - 2.0) / 1.5


def _max_rows_fixture(monkeypatch):
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    reps = [SimpleNamespace(id=f"c{i}") for i in range(10)]
    leader = SimpleNamespace(id="L")
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 3, 6), (0, 1, 2, 3, 7), (0, 1, 2, 3, 8)]
    # in expected order; the fourth carries the highest Max, the second and fifth tie
    maxima = {sets[0]: 120.0, sets[1]: 115.0, sets[2]: 110.0, sets[3]: 130.0, sets[4]: 115.0}
    rows = [
        dict(leader=leader, members=s, score=100.0 - k, objective=100.0 - k, live_permil=0, song_permil=0)
        for k, s in enumerate(sets)
    ]
    asked: list = []

    class Pool:
        def batch_ceiling(self, teams, charts, refine, planned):
            asked.append(len(teams))
            return [maxima[tuple(int(m.id[1:]) for m in t[1])] for t in teams]

        def batch_both(self, teams, charts, refine, planned, max_order):
            # ranked by Max: the Max at the slot order best for it, the expectation there too
            assert max_order
            asked.append(len(teams))
            return [(50.0, maxima[tuple(int(m.id[1:]) for m in t[1])]) for t in teams]

    return reps, rows, Pool(), asked


@pytest.mark.parametrize("top", [1, 2, 5])
def test_a_ranking_by_max_takes_every_rows_max_before_the_cut(monkeypatch, top):
    """Ranked by Max, every row whose Max is not known yet gets it before the cut to the rows shown,
    at the slot order best for the Max (its expectation read there too): a row below them by its
    expectation ranks first by its Max, and a shorter list is the first rows of a longer one (a
    tie keeps the expected order)."""
    reps, rows, pool, asked = _max_rows_fixture(monkeypatch)
    plans = {id(r): ({"chr-1": {}}, {}) for r in rows}
    out = em.rows_by_max(
        rows, reps, pool, top=top, rank_max=True, rerank=True, planned=plans, objective="event_song"
    )
    assert asked == [5]
    assert [r["members"][-1] for r in out] == [7, 4, 5, 8, 6]
    assert [r["objective"] for r in out] == [130.0, 120.0, 115.0, 115.0, 110.0]
    assert all(r["score"] == 50.0 for r in out)
    assert em.rows_on_own_plan(rows, top, True, True) == rows


def test_a_ranking_by_expected_takes_the_max_of_the_rows_shown_only(monkeypatch):
    reps, rows, pool, asked = _max_rows_fixture(monkeypatch)
    out = em.rows_by_max(
        rows, reps, pool, top=2, rank_max=False, rerank=False, planned=None, objective="event_song"
    )
    assert asked == [2]
    assert [r["members"] for r in out] == [r["members"] for r in rows]
    assert [r.get("song_max") for r in out] == [120.0, 115.0, None, None, None]
    assert em.rows_on_own_plan(rows, 2, False, True) == rows[: max(em.DETAIL_ROWS, 2)]
    assert em.rows_on_own_plan(rows, 4, False, False) == rows[: em.DETAIL_ROWS]


@dataclasses.dataclass
class _Leaf:
    board_state: object = None
    bench_characters: object = None
    socket_bench: bool = False
    board_state_slots: bool = False


def test_a_replanned_rows_detail_is_read_on_the_cards_its_plan_states():
    """A row re-planned within the materials opens on its own plan, scored as the row was: a
    plan that states its Connect cards keeps them (never dealt again by the detail's leaf), a
    plan that states none is dealt by the leaf, bench sockets with the team's."""
    built = {"ctx": _Leaf(), "by_id": {}}
    assert em.detail_inputs(built, None) is built
    dealt = ({"chr-1": {"nodes": ["S-001"], "slots": {"S-001": "card-x"}, "dealt": True}}, {"chr-2": {}})
    on = em.detail_inputs(built, dealt)
    assert on["by_id"] is built["by_id"]
    assert on["ctx"].board_state is dealt[0] and on["ctx"].bench_characters is dealt[1]
    assert on["ctx"].board_state_slots and not on["ctx"].socket_bench
    plain = ({"chr-1": {"nodes": ["S-001"], "slots": {}}}, {})
    on = em.detail_inputs(built, plain)
    assert on["ctx"].socket_bench and not on["ctx"].board_state_slots


def test_every_replanned_row_comes_with_the_plan_it_is_served_on(monkeypatch):
    """`_replan_rows` answers each row with the plan it was scored on; a team without a plan is
    dropped with its reason."""
    import materials_plan
    import ondemand

    def card(i):
        return SimpleNamespace(id=f"card-0000{i}-5-a", member=f"m{i}")

    reps = [card(i) for i in range(4)]
    rows = [{"leader": reps[i], "members": (3,), "score": 1.0} for i in range(3)]
    plans = {i: ({"team": i}, {"bench": i}, {"whole": i}) for i in range(3)}
    held = {0: (("stamp",), plans[0], False), 1: None, 2: (("stamp",), plans[2], True)}

    def run_funnels(pool, funnels, cancel):
        for task, (k, *_rest) in funnels[0].start():
            planned = (100.0 + k, {}, None) if held[k] else (None, None, "no plan")
            funnels[0].more(task, (k, *planned, held[k]))

    monkeypatch.setattr(materials_plan, "judged_opts", lambda *a, **k: {"objective": "expected"})
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *a: None)
    monkeypatch.setattr(materials_plan, "remember", lambda *a: None)
    monkeypatch.setattr(materials_plan, "run_funnels", run_funnels)
    monkeypatch.setattr("hbuilder.domain.team.Team", SimpleNamespace)
    monkeypatch.setattr(em, "_aggregate", lambda bonus, members: (0, 0))
    served: dict = {}
    got, failed = em._replan_rows(
        rows,
        reps,
        None,
        "event_song",
        "m0405",
        SimpleNamespace(plan_opts=lambda objective: {}),
        SimpleNamespace(ctx=None),
        lambda: None,
        plan_objective="expected",
        plans=served,
    )
    assert [r["score"] for r in got] == [102.0, 100.0]
    assert [served[id(r)] for r in got] == [plans[2], plans[0]]
    assert [r["plan_optimal"] for r in got] == [False, True]
    assert failed == ["m1: no plan"]
    # and none at all is its own error, not any KeyError (`run_account_search`)
    held.update(dict.fromkeys(held))
    with pytest.raises(ondemand.Unplanned, match="no team could be planned under these board options"):
        em._replan_rows(
            rows,
            reps,
            None,
            "event_song",
            "m0405",
            SimpleNamespace(plan_opts=lambda objective: {}),
            SimpleNamespace(ctx=None),
            lambda: None,
            plan_objective="expected",
        )


@pytest.mark.parametrize("by, screened", [("expected", False), ("max", False), ("max", True)])
def test_the_teams_planned_beside_are_served_with_the_others(monkeypatch, by, screened):
    """`_replan_rows`'s `beside`: a row planned already is not planned again, and a new one is served on its
    own plan. Of the screen's teams one far below the best gets no plan."""
    import materials_plan
    import plan_cut
    import search_steps

    reps = [SimpleNamespace(id=f"card-0000{i}-5-a", member=f"m{i}") for i in range(5)]
    rows = [
        {"leader": reps[i], "members": (4,), "score": 100.0 - i, "objective": 100.0 - i} for i in range(2)
    ]
    new = [
        {"leader": reps[i], "members": (4,), "score": v, "objective": v} for i, v in ((2, 99.5), (3, 10.0))
    ]
    planned: list = []

    def plan(item, _local):
        k, leader, *_rest = item
        planned.append(leader)
        value = {reps[0].id: 90.0, reps[1].id: 95.0, reps[2].id: 97.0, reps[3].id: 20.0}[leader]
        return k, value, {}, None, (("s",), ({}, {}, {"of": leader}), False)

    monkeypatch.setattr(materials_plan, "judged_opts", lambda *a, **k: {"objective": by, "max_resets": None})
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *a: None)
    monkeypatch.setattr(materials_plan, "remember", lambda *a: None)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda *a: False)
    monkeypatch.setattr(materials_plan, "plan_and_score", plan)
    monkeypatch.setattr("plan_cut.BESIDE_SCREENED", plan_cut.Cut(2, 0.02, 1))
    monkeypatch.setattr(search_steps, "give_max", lambda *a, **k: None)
    monkeypatch.setattr("hbuilder.domain.team.Team", SimpleNamespace)
    monkeypatch.setattr(em, "_aggregate", lambda bonus, members: (0, 0))
    served: dict = {}
    got, failed = em._replan_rows(
        rows,
        reps,
        None,
        "event_song",
        "m0405",
        SimpleNamespace(plan_opts=lambda objective: {}),
        # one worker: this process
        SimpleNamespace(
            ctx=None, _pool=None, _by_id=None, _tree_for=None, _budget_for=None, new_generation=lambda: 1
        ),
        lambda: None,
        plan_objective=by,
        plans=served,
        beside=lambda: [rows[0], *new, rows[1]],
        screened=screened,
    )
    order = [2, 1, 0] if screened else [2, 1, 0, 3]
    assert [r["leader"].id for r in got] == [reps[i].id for i in order]
    assert [served[id(r)][2]["of"] for r in got] == [reps[i].id for i in order]
    assert sorted(planned) == sorted(reps[i].id for i in order) and not failed


EVENT_ROW = (
    "card-04003-5-uniq-0044-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00028-5-uniq-0023-00",
        "card-00031-5-uniq-0105-00",
        "card-04003-5-uniq-0044-00",
        "card-04013-4-cmmn-0000-00",
    ),
)


def test_a_row_on_a_plan_dealt_by_the_exact_score_opens_as_it_is_listed():
    """List = detail on a re-planned event row: a team planned within the wallet as the search
    plans it (its Connect cards chosen by the exact score, `connect_exact`), then opened as the
    event's detail opens it. Real data (the account's cards, boards and wallet); SKIPS without."""
    pytest.importorskip("highspy")
    import materials_plan
    import ondemand
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    leader, members = EVENT_ROW
    a = ondemand.parse_assumptions(
        {
            "level": "account",
            "bloom": "account",
            "keep_higher": False,
            "sp_training": "account",
            "all_invited": False,
            "no_refund": False,
            "branches": "GBRY",
            "targets": [],
            "boards": "plan",
            "max_points": False,
            "infinite": False,
            "max_resets": None,
            "reset_min_gain": 0.01,
        }
    )
    try:
        built = row_detail._leaf_inputs("account", "m0405", "EXPERT", a, ("mobile", False))
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"account inputs absent: {exc}")
    by_id = built["by_id"]
    if any(c not in by_id for c in (leader, *members)):
        pytest.skip("the team is not in this account's pool")
    with RefinePool(built["ctx"], workers=1) as pool:
        opts = materials_plan.first_opts(
            materials_plan.judged_opts(a.plan_opts("expected"), a, "EXPERT", built["ctx"])
        )
        _k, score, state, reason, held = materials_plan.plan_and_score(
            (0, leader, members, materials_plan.chart_song("m0405", "EXPERT"), None, opts),
            (pool.ctx, by_id, pool._tree_for, pool._budget_for, None),
        )
    assert reason is None and state is not None
    if not any(v.get("dealt") for v in state.values()):
        pytest.skip("the exact deal keeps the leaf's own cards for this team")
    row = {"score": round(score)}
    whole = held[1][2]
    em.add_row_detail(
        row,
        em.detail_inputs(built, (state, held[1][1])),
        by_id[leader],
        [by_id[m] for m in members],
        whole_plan=whole,
        max_order=False,
    )
    assert "detail_error" not in row
    assert row["detail_matches"], (row["score"], row.get("song_max"))
    # the detail shows the cards the plan states, socket by socket: the team's ...
    for chr_id, entry in state.items():
        assert row["board_state"][chr_id]["slots"] == entry["slots"]
    # ... and the bench's, each card in one socket of the account
    for chr_id, cards in row["bench_slots"].items():
        assert chr_id not in state
        assert cards == {s: c for s, c in (whole.get(chr_id, {}).get("slots") or {}).items() if c}
    shown = [c for v in row["board_state"].values() for c in v["slots"].values() if c]
    shown += [c for v in row["bench_slots"].values() for c in v.values()]
    assert shown and len(shown) == len(set(shown))


def _score_sets(leader, reps, sets, batch):
    """`members_first.score_sets`, each team a leader and its members alone."""
    return batch([SimpleNamespace(leader=leader, members=tuple(reps[i] for i in s)) for s in sets])


# --- the count lens (`ondemand.ranks_by_lens`) ----------------------------------------
PLAN = {"boards": "plan"}


@pytest.mark.parametrize(
    "body,lens",
    [
        ({"basis": "maxed"}, True),
        ({"basis": "maxed", "objective": "event_points"}, True),
        ({"basis": "maxed", "multi": True}, True),
        ({"assumptions": {**PLAN, "infinite": True}}, True),
        # the account with no levers stated: each team's boards planned on its real points
        ({}, True),
        # boards as they are: no count to choose; within the materials: the exact plan chooses them
        ({"assumptions": {"boards": "as_is"}}, False),
        # within the materials each team's plain value comes with it, for the plain order's picks
        ({"assumptions": PLAN}, True),
        ({"assumptions": {**PLAN, "infinite": True, "max_resets": 5}}, True),
        ({"assumptions": PLAN, "rank": "max"}, True),
        # the Max of the plain develop; a bound proved on it
        ({"basis": "maxed", "rank": "max"}, False),
        ({"basis": "maxed", "certify": True}, False),
    ],
)
def test_a_song_on_boards_planned_from_scratch_is_searched_by_the_count_lens(monkeypatch, body, lens):
    """As the Score search, and only there: the lens orders the search, the count screen picks the
    teams to refine, and each of them goes on at its plain value. Boards within the materials: the teams to
    plan are picked by the lens and by the plain value, among all those searched."""
    import threading

    import leaf_inputs
    import ondemand

    import hbuilder.domain.team as team_mod
    from hbuilder.solver import members_first, parallel_refine

    cards = [SimpleNamespace(id=f"card-0000{k}-5-x", member=f"M{k}", type="t") for k in range(1, 8)]
    chart = SimpleNamespace(music_id="m0001", singers=(), notes=[0] * 100)
    built = {"ctx": SimpleNamespace(chart_draw=None), "proxy": cards[0], "chart": chart, "reps": cards}
    built |= {"by_id": {c.id: c for c in cards}, "dominated": []}
    modes: list = []

    class Pool:
        workers = 1

        def __init__(self, _ctx, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def batch_score(self, teams, chart_indices=None, refine_activation=None, ceiling=False, max_order=0):
            modes.append("max" if ceiling else refine_activation)
            if refine_activation == "screen_both":
                # the plain value and the count screen; the second team's screen is the best
                return [(100.0, 101.0), (90.0, 110.0)]
            if refine_activation == "lens_both":
                return [(100.0, 109.0)] * len(teams)
            return [109.0 if refine_activation == "lens" else 100.0] * len(teams)

    class Searched(Exception):
        pass

    def search_event(**kw):
        members = (0, 1, 2, 3, 4)
        modes.clear()  # the warm-up is scored plain in every case
        value = kw["score"](cards[5], [members])[0]
        wide = ondemand.COUNTS_FUNNEL if lens else search_steps.MAX_BOARDS_HEAD if by_max else 10
        assert kw["top"] == (sys.maxsize if replan else wide)
        # the search ranks by the lens; the plain order it tries every leader in too is the plain value
        assert ("also" in kw["search_options"]) is replan
        if replan:
            leader = ondemand.matching_leaders(cards, ondemand.Filters()).index(cards[5])
            assert value == 109.0 and kw["search_options"]["also"](leader, members) == 100.0
        row = {"members": members, "score": value, "objective": value, "live_permil": 0, "song_permil": 0}
        return {"rows": [{**row, "leader": c} for c in cards[5:]], "best_score": value, "bound": {}}

    def stop(rows, plain=None, *_a, **_kw):
        if replan:
            assert plain == {(cards[5].id, (0, 1, 2, 3, 4)): 100.0}
        raise Searched([(r["leader"].id, r["score"]) for r in rows])

    monkeypatch.setattr(leaf_inputs, "leaf_inputs", lambda *_a: built)
    monkeypatch.setattr(leaf_inputs, "_namespace", lambda *_a: None)
    monkeypatch.setattr(leaf_inputs, "build_account", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "build_inputs", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "with_play", lambda ctx, _play: ctx)
    monkeypatch.setattr(ondemand, "shared_pool", lambda _workers: None)
    # by Max too, the search where the team screen does not answer
    monkeypatch.setattr(ondemand, "screen_covers", lambda *_a: False)
    monkeypatch.setattr(parallel_refine, "RefinePool", Pool)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(members_first, "score_sets", _score_sets)
    monkeypatch.setattr(mar, "card_bonus_table", lambda *_a, **_kw: ((0, 0),))
    monkeypatch.setattr(em, "search_event", search_event)
    for after in ("_refined_rows", "_rows_to_plan", "_max_rows", "rows_by_max"):
        monkeypatch.setattr(em, after, stop)
    opts = em.parse_event_body({"song": "m0001", "objective": "event_song", **body})
    by_max = body.get("rank") == "max"
    given = opts["assumptions"]
    replan = given is not None and ondemand.parse_assumptions(given).replan
    with pytest.raises(Searched) as at:
        em.run_account_search(
            {**opts, "difficulty": "EXPERT"},
            emit=lambda _ev: None,
            cancel=threading.Event(),
            event=mar.MarathonEvent(name="normal-010", rows_by_channel={}),
            collection={},
            song_info={},
            workers=1,
        )
    if replan:
        assert modes == ["lens_both"]
        assert [value for _leader, value in at.value.args[0]] == [109.0, 109.0]
        return
    assert modes == (["lens", "screen_both"] if lens else ["max" if by_max else None])
    if lens:
        assert [value for _leader, value in at.value.args[0]] == [100.0, 90.0]  # never the lens
    else:
        assert [value for _leader, value in at.value.args[0]] == [100.0, 100.0]


def test_the_teams_served_before_are_refined_beside_the_search_s_own(monkeypatch):
    """`_lens_rows` with teams served before: the search's own rows are the ones it alone would refine, and
    first; then those served before that the lens values at least as its weakest, each at its plain value."""
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr("search_steps.REFINE_HEAD", 2)
    reps = [SimpleNamespace(id=f"c{i}") for i in range(8)]
    bonus = [(0, 0)] * 8

    def row(last: int, score: float, source: str):
        leader = SimpleNamespace(id="L")
        return em._found_row(leader, (0, 1, 2, 3, last), score, bonus, "event_song", {}, source)

    class Pool:
        def batch_score(self, teams, chart_indices, refine_activation):
            # each team's plain value is 10 a card's place, the counts add nothing
            return [(10.0 * int(t.members[-1].id[1:]),) * 2 for t in teams]

    rows = [row(4, 100.0, "search"), row(5, 90.0, "search")]
    extra = [row(6, 89.0, "served"), row(7, 95.0, "served")]
    alone, own = em._lens_rows(rows, [], reps, bonus, "event_song", Pool())
    assert [(r["members"][-1], r["score"]) for r in alone] == [(5, 50.0), (4, 40.0)] and own == 2
    both, own = em._lens_rows(rows, extra, reps, bonus, "event_song", Pool())
    assert both[:own] == alone
    assert [(r["members"][-1], r["score"], r["source"]) for r in both[own:]] == [(7, 70.0, "served")]


def test_the_lens_funnel_picks_by_the_event_objective(monkeypatch):
    """`_lens_rows`: the bonus a team carries counts in who is refined, not only in who is shown."""
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr("search_steps.REFINE_HEAD", 2)
    reps = [SimpleNamespace(id=f"c{i}") for i in range(6)]
    bonus = [(0, 0)] * 5 + [(0, 100)]  # the sixth card: +10 % Event Song Score
    leader = SimpleNamespace(id="L")
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 4, 5)]
    rows = [{"leader": leader, "members": s, "score": 1.0, "objective": 1.0, "song_permil": 0} for s in sets]

    class Pool:
        def batch_score(self, teams, chart_indices, refine_activation):
            assert (chart_indices, refine_activation) == ([0], "screen_both")
            return [(1000.0, 1050.0), (900.0, 1000.0), (940.0, 960.0)]

    out, own = em._lens_rows(rows, [], reps, bonus, "event_song", Pool())
    assert own == len(out)
    # on the score alone the first team would be refined, and the third left out
    assert [(r["members"], r["score"]) for r in out] == [(sets[2], 940.0), (sets[1], 900.0)]
    assert [r["objective"] for r in out] == pytest.approx([1034.0, 990.0])


def test_an_event_request_names_what_its_values_depend_on_but_its_pins():
    """Its served teams are held by it, the basis first (`ServedTeams.refreshed`), and by the pins and the
    chart's difficulty apart."""
    event_ = SimpleNamespace(name="ev")
    opts = {"basis": "maxed", "objective": "event_song", "rank": "max", "song": "m0001", "boosts": 3}
    request = em.served_request(opts, event_)
    assert request[0] == "maxed"
    pinned = {**opts, "filters": {"leader_card": "c0"}, "top": 5, "difficulty": "HARD"}
    assert em.served_request(pinned, event_) == request
    for other in ({"song": "m0002"}, {"rank": "expected"}, {"basis": "account"}, {"boosts": 0}):
        assert em.served_request({**opts, **other}, event_) != request
    assert em.served_request(opts, SimpleNamespace(name="another")) != request


def test_no_two_requests_that_differ_in_a_value_share_their_served_teams(monkeypatch):
    """Every part of a one-song request its values depend on, Score's and Event's, one at a time: each is
    another key. What a request of an event states is one of these parts, or named here as left out."""
    import materials_plan
    import ondemand
    from test_screen_coverage import ASSUMPTIONS

    monkeypatch.setattr(materials_plan, "_read", lambda _name: {})  # an account with no boards opened

    def score(basis="account", play=None, song="m0001", a=None, by_max=False):
        eng = object.__new__(ondemand.Engine)
        eng.basis, eng.play = basis, ondemand.parse_play(play or {})
        return eng._request(song, a, SimpleNamespace(by_max=by_max))

    levers = [ondemand.Assumptions(**{"boards": "plan", name: v}) for name, (v, _on) in ASSUMPTIONS.items()]
    formation = {"permil": 50, "chr_ids": ["chr-00001"]}
    plays = [{"platform": "pc"}, {"auto": True}, {"multi": True}, {"power_up": 100}, {"formation": formation}]
    asked = [score(), score(basis="maxed"), score(song="m0002"), score(by_max=True)]
    asked += [score(play=p) for p in plays] + [score(a=a) for a in (ondemand.Assumptions(), *levers)]
    assert len(set(asked)) == len(asked) - 1  # the lever that is the boards as they are, stated twice

    ev = SimpleNamespace(name="ev")
    at = em.parse_event_body({"song": "m0001", "objective": "event_points", "multi": True})
    others = {
        "objective": "event_song",
        "rank": "max",
        "song": "m0002",
        "boosts": 1,
        "holopass": False,
        "point_options": True,
        "basis": "maxed",
        "event": "another",
        "assumptions": {"boards": "plan"},
        "platform": "pc",
        "auto": True,
        "power_up": 100,
        "multi": False,
        "room_others": 5,
        "max_level": 30,
    }
    assert set(at) <= set(others) | {"workers", "top", "certify", "filters"}
    keys = [em.served_request(at, ev), em.served_request(at, SimpleNamespace(name="another"))]
    keys += [em.served_request({**at, k: v}, ev) for k, v in others.items()]
    assert len(set(keys)) == len(keys)


def _by_max(monkeypatch, climb=lambda *a, **kw: {"ranking": []}):
    """`em._max_rows` on eight cards, two leading, a team's value 1000 a leader's place and the sum of its
    positions, its best board (level 1) 5 above: `(serve(own sets of a leader, head, **kw), scored)`, `scored`
    every team valued by the search's own score, and `pair(row)`."""
    import joint_search

    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(joint_search, "climb", climb)
    reps = [SimpleNamespace(id=f"c{k}", member=f"h{k}") for k in range(8)]
    leaders, bonus, scored = reps[:2], [(0, 0)] * 8, []

    def value(li, s):
        return 1000.0 * (1 + li) + sum(s)

    def score(leader, sets):
        scored.extend((leaders.index(leader), tuple(s)) for s in sets)
        return [value(leaders.index(leader), s) for s in sets]

    class Pool:
        def batch_board_levels(self, teams, chart, max_order=False):
            # plain, level 1, level 2: (expectation, Max); level 1 is the best board
            raw = [value(leaders.index(t.leader), [reps.index(m) for m in t.members]) for t in teams]
            return [((v - 10, v), (v - 5, v + 5), (v - 20, v - 1)) for v in raw]

    def serve(li, sets, head, **kw):
        rows = [
            {"leader": leaders[li], "members": s, "score": value(li, s), "objective": value(li, s)}
            for s in sets
        ]
        return em._max_rows(rows, reps, leaders, bonus, "event_song", Pool(), score, head, **kw)

    return serve, scored, lambda r: (leaders.index(r["leader"]), tuple(r["members"]))


@pytest.mark.parametrize("finds", [True, False])
def test_an_event_search_by_max_serves_the_teams_a_climb_from_its_best_rows_finds(monkeypatch, finds):
    """Teams a climb finds, one of them above the weakest row shown, get their best boards and join the rows in
    order; without one the rows stay as they are."""
    new, starts = (1, (0, 1, 2, 3, 7)), []

    def climb(cards, leaders_, score_pairs, start, **kw):
        starts.append(list(start))
        pairs = [*start, new, (0, (0, 1, 2, 3, 4))] if finds else list(start)
        return {"ranking": sorted(((v, *p) for v, p in zip(score_pairs(pairs), pairs)), reverse=True)}

    serve, _scored, pair = _by_max(monkeypatch, climb)
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 3, 6)]
    out = serve(1, sets, 3, climb=True)
    assert starts == [[(1, (0, 1, 2, 3, 6)), (1, (0, 1, 2, 3, 5)), (1, (0, 1, 2, 3, 4))]]
    if finds:
        # leader 0's team is worth less than the weakest row: left out
        assert pair(out[0]) == new and len(out) == 4
        assert out[0]["song_max"] == 2000.0 + 13 + 5 and out[0]["refined"] is True
    assert [pair(r) for r in out if r.get("source") is None] == starts[0]
    assert (len(out) == 4) is finds


def test_an_event_climb_by_max_does_not_score_again_what_the_search_scored(monkeypatch):
    """`scored`, the search's raw scores: the climb's values are the same with them, each team's its own, and
    only the teams they lack are scored."""
    new, climbed = (1, (0, 1, 2, 3, 7)), []

    def climb(cards, leaders_, score_pairs, start, **kw):
        climbed.append([(v, *p) for v, p in zip(score_pairs([*start, new]), [*start, new])])
        return {"ranking": climbed[-1]}

    serve, sent, _pair = _by_max(monkeypatch, climb)
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 3, 6)]
    alone = serve(1, sets, 3, climb=True)
    assert sorted(sent) == sorted([(1, s) for s in sets] + [new])
    sent.clear()
    known = {(f"c{li}", s): 1000.0 * (1 + li) + sum(s) for li in (0, 1) for s in sets}
    assert serve(1, sets, 3, climb=True, scored=known) == alone
    assert sent == [new]
    assert climbed[1] == climbed[0] and len({v for v, *_team in climbed[0]}) == 4


def test_an_event_search_by_max_serves_the_teams_held_before_beside_its_rows(monkeypatch):
    """The teams served before (`extra`) that are worth by the search's value at least the weakest row get their
    best boards and join the rows, the best first and at most as many as the head; every row keeps its value."""
    serve, _scored, pair = _by_max(monkeypatch)
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5)]
    before = [(pair(r), r["objective"]) for r in serve(0, sets, 2)]
    held = [(1, (0, 1, 2, 3, 7)), (0, (1, 2, 3, 4, 6)), (0, (0, 1, 2, 3, 4))]
    out = serve(0, sets, 2, extra=held)
    teams = [pair(r) for r in out]
    # leader 1's team tops the rows on its best board; (1, 2, 3, 4, 6) joins below; nothing twice
    assert teams[0] == (1, (0, 1, 2, 3, 7)) and out[0]["song_max"] == 2000.0 + 13 + 5
    assert sorted(teams) == sorted([(0, (0, 1, 2, 3, 4)), (0, (0, 1, 2, 3, 5)), *held[:2]])
    assert [(pair(r), r["objective"]) for r in out if r.get("source") != "served"] == before
    # rows worth 1015 and 1016 by the search: a held team worth 1010 stays out; of three held teams
    # above, the best two join (as many as the head)
    held = [(0, (0, 1, 2, 3, 4)), (1, (0, 1, 2, 3, 5)), (1, (0, 1, 2, 3, 7)), (1, (0, 1, 2, 3, 6))]
    out = serve(0, [(1, 2, 3, 4, 5), (1, 2, 3, 4, 6)], 2, extra=held)
    assert sorted(pair(r) for r in out) == sorted(
        [(0, (1, 2, 3, 4, 5)), (0, (1, 2, 3, 4, 6)), held[2], held[3]]
    )


def test_the_teams_an_event_search_adds_by_max_are_scored_once_and_served_on_their_best_boards(monkeypatch):
    """The held teams and those the climb finds are scored once by the search's value (to choose
    them), then served on their best boards: each added row's expectation, Max and objective are
    those of its best board, and the search's own rows are unchanged."""
    found = (1, (0, 1, 2, 3, 6))

    def climb(cards, leaders_, score_pairs, start, **kw):
        pairs = [*start, found]
        return {"ranking": sorted(((v, *p) for v, p in zip(score_pairs(pairs), pairs)), reverse=True)}

    serve, scored, pair = _by_max(monkeypatch, climb)
    sets = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5)]
    before = serve(0, sets, 2)
    out = serve(0, sets, 2, extra=[(1, (0, 1, 2, 3, 7))], climb=True)
    # every team scored at most once
    assert scored and len(scored) == len(set(scored))
    got = {pair(r): r for r in out}
    for team, source in (((1, (0, 1, 2, 3, 7)), "served"), (found, "climb")):
        v = 2000.0 + sum(team[1])
        r = got[team]
        assert (r["score"], r["song_max"], r["refined"], r["source"]) == (v - 5, v + 5, True, source)
        assert r["objective"] == v + 5
    assert [r for r in out if r.get("source") is None] == before


def test_an_event_search_by_max_holds_its_rows_serves_them_beside_the_next_one_and_climbs_on_the_max(
    monkeypatch,
):
    """`run_account_search` by Max (Maxed): the rows it serves are held for the same request; the
    next search of it is not seeded with them (the search is the one it is alone) but serves them
    beside its own rows (`search_steps.SERVED`, `_max_rows`' extras), and the climb from the
    best rows scores each team's Max."""
    import threading

    import leaf_inputs
    import ondemand

    import hbuilder.domain.team as team_mod
    from hbuilder.solver import members_first, parallel_refine

    monkeypatch.setattr(search_steps, "SERVED", search_steps.ServedTeams())
    cards = [SimpleNamespace(id=f"card-0000{k}-5-x", member=f"M{k}", type="t") for k in range(1, 8)]
    chart = SimpleNamespace(music_id="m0001", singers=(), notes=[0] * 100)
    built = {"ctx": SimpleNamespace(chart_draw=None), "proxy": cards[0], "chart": chart, "reps": cards}
    built |= {"by_id": {c.id: c for c in cards}, "dominated": []}
    modes: list = []

    class Pool:
        workers = 1

        def __init__(self, _ctx, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def batch_score(self, teams, chart_indices=None, refine_activation=None, ceiling=False, max_order=0):
            modes.append("max" if ceiling else refine_activation)
            return [100.0] * len(teams)

    seeds: list = []

    def search_event(**kw):
        seeds.append(list(kw["search_options"].get("seeds") or []))
        members = (0, 1, 2, 3, 4)
        value = kw["score"](cards[5], [members])[0]
        row = {"members": members, "score": value, "objective": value, "live_permil": 0, "song_permil": 0}
        return {"rows": [{**row, "leader": c} for c in cards[5:]], "best_score": value, "bound": {}}

    climbed: list = []
    extras: list = []

    def max_rows(rows, reps, leaders, bonus, objective, pool, score, head, room=None, **kw):
        modes.clear()
        score(leaders[0], [(0, 1, 2, 3, 4)])
        assert kw["climb"]
        climbed.append(list(modes))
        extras.append(list(kw["extra"]))
        return [{**r, "song_max": r["score"]} for r in rows]

    class Served(Exception):
        pass

    def row_payload(*_a, **_kw):
        raise Served

    monkeypatch.setattr(leaf_inputs, "leaf_inputs", lambda *_a: built)
    monkeypatch.setattr(leaf_inputs, "_namespace", lambda *_a: None)
    monkeypatch.setattr(leaf_inputs, "build_account", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "build_inputs", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "with_play", lambda ctx, _play: ctx)
    monkeypatch.setattr(ondemand, "shared_pool", lambda _workers: None)
    # by Max too, the search where the team screen does not answer
    monkeypatch.setattr(ondemand, "screen_covers", lambda *_a: False)
    monkeypatch.setattr(parallel_refine, "RefinePool", Pool)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(members_first, "score_sets", _score_sets)
    monkeypatch.setattr(mar, "card_bonus_table", lambda *_a, **_kw: ((0, 0),))
    monkeypatch.setattr(em, "search_event", search_event)
    monkeypatch.setattr(em, "_max_rows", max_rows)
    monkeypatch.setattr(em, "rows_by_max", lambda rows, *_a, **_kw: rows)
    monkeypatch.setattr(em, "row_payload", row_payload)
    opts = em.parse_event_body({"song": "m0001", "objective": "event_song", "basis": "maxed", "rank": "max"})
    for _ in range(2):
        with pytest.raises(Served):
            em.run_account_search(
                {**opts, "difficulty": "EXPERT"},
                emit=lambda _ev: None,
                cancel=threading.Event(),
                event=mar.MarathonEvent(name="normal-010", rows_by_channel={}),
                collection={},
                song_info={},
                workers=1,
            )
    # the climb scores the Max, both times
    assert climbed == [["max"], ["max"]]
    # no search is seeded; nothing held before the first, and the second serves the two rows the
    # first served beside its own
    leaders = ondemand.matching_leaders(cards, ondemand.Filters())
    assert seeds == [[], []]
    assert extras[0] == []
    assert sorted((leaders[li].id, s) for li, s in extras[1]) == [
        (cards[5].id, (0, 1, 2, 3, 4)),
        (cards[6].id, (0, 1, 2, 3, 4)),
    ]


def _event_job(monkeypatch, **on_screen):
    """`run_account_search` on seven cards, the sixth with an event bonus, up to the first step after
    its teams are chosen (raised as `Chosen`), or with `whole` to the answer: `(run, asked)`, `asked` what
    the team screen was given. `told` receives what the job tells, `pools` each pool's opening and close."""
    import threading

    import leaf_inputs
    import ondemand

    import hbuilder.domain.team as team_mod
    from hbuilder.solver import members_first, parallel_refine

    cards = [SimpleNamespace(id=f"card-0000{k}-5-x", member=f"M{k}", type="t") for k in range(1, 8)]
    chart = SimpleNamespace(music_id="m0001", singers=(), notes=[0] * 100)
    built = {"ctx": SimpleNamespace(chart_draw=None), "proxy": cards[0], "chart": chart, "reps": cards}
    built |= {"by_id": {c.id: c for c in cards}, "dominated": []}
    asked: list = []
    told, pools = on_screen.get("told", []), on_screen.get("pools", [])

    class Pool:
        workers = 1

        def __init__(self, _ctx, **_kw):
            self.ctx = SimpleNamespace(charts=[chart])

        def __enter__(self):
            pools.append("open")
            return self

        def __exit__(self, *_exc):
            pools.append("closed")

        def batch_score(self, teams, refine_activation=None, **_kw):
            plain = [on_screen.get("plain", {}).get(tuple(m.id for m in t.members), 100.0) for t in teams]
            return [(v, 109.0) for v in plain] if refine_activation == "lens_both" else plain

    class Screen:
        def __init__(self, basis, assumptions, play, reps, _pool, _workers):
            self.basis, self.assumptions, self.play, self.reps = basis, assumptions, play, reps

        def screen(self, charts, filters, *, bonus, cancel, **kw):
            asked.append((self.basis, self.play, filters, bonus, kw))
            if on_screen.get("cancelled"):
                raise ondemand.Cancelled()
            return {song: on_screen["teams"] for song in charts} if on_screen.get("teams") else None

    class Chosen(Exception):
        pass

    def search_event(**kw):
        if "given" in on_screen:
            given = kw["search_options"].get("given")
            on_screen["given"].append(given and given())
        kw["score"](cards[5], [(0, 1, 2, 3, 4), *on_screen.get("beside", ())])
        row = {"members": (0, 1, 2, 3, 4), "score": 1.0, "objective": 1.0, "live_permil": 0, "song_permil": 0}
        bound = {"requested": kw["certify"]}
        return {"rows": [{**row, "leader": cards[5]}], "best_score": 1.0, "bound": bound, "stats": {}}

    def stop(rows, *_a, **_kw):
        if on_screen.get("whole"):
            return rows
        raise Chosen(rows)

    def replanned(rows, *_a, plans, **_kw):
        if on_screen.get("planned"):
            plans.update((id(r), ({}, {}, {})) for r in rows)
            return rows, []
        wrong = on_screen.get("wrong")
        if wrong and (rows[0].get("source") == "screen" or on_screen.get("always")):
            raise wrong
        raise Chosen(rows)

    monkeypatch.setattr(leaf_inputs, "leaf_inputs", lambda *_a: built)
    monkeypatch.setattr(leaf_inputs, "_namespace", lambda *_a: None)
    monkeypatch.setattr(leaf_inputs, "build_account", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "build_inputs", lambda *_a, **_kw: built)
    monkeypatch.setattr(ondemand, "with_play", lambda ctx, _play: ctx)
    monkeypatch.setattr(ondemand, "shared_pool", lambda _workers: None)
    monkeypatch.setattr(ondemand, "TeamScreen", Screen)
    monkeypatch.setattr(parallel_refine, "RefinePool", Pool)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(members_first, "score_sets", _score_sets)
    monkeypatch.setattr(
        mar, "card_bonus_table", lambda of, *_a, **_kw: ((0, 100 if of[0] is cards[5] else 0),)
    )
    monkeypatch.setattr(em, "search_event", search_event)
    monkeypatch.setattr(em, "_rows_to_plan", lambda rows, *_a, **_kw: rows)
    monkeypatch.setattr(em, "_replan_rows", replanned)
    monkeypatch.setattr(search_steps, "SERVED", search_steps.ServedTeams())
    monkeypatch.setattr(em, "_lens_rows", lambda rows, *_a, **_kw: (stop(rows), len(rows)))
    for after in ("_refined_rows", "_max_rows", "rows_by_max"):
        monkeypatch.setattr(em, after, stop)
    monkeypatch.setattr(em, "row_payload", lambda *_a, **_kw: {})

    def run(**body):
        opts = em.parse_event_body({"song": "m0001", "objective": "event_song", **body})
        try:
            return em.run_account_search(
                {**opts, "difficulty": "EXPERT"},
                emit=told.append,
                cancel=threading.Event(),
                event=mar.MarathonEvent(name="normal-010", rows_by_channel={}),
                collection={},
                song_info={},
                workers=1,
                detail_rows=0,
            )
        except em.EventCancelled:
            return None
        except Chosen as at:
            return at.args[0]

    return run, asked


WHOLE = {
    "rank": "expected",
    "leader_card": "card-00006-5-x",
    "require": [f"card-0000{k}-5-x" for k in range(1, 6)],
}
ON_SCREEN = [
    (220.0, "card-00007-5-x", tuple(f"card-0000{k}-5-x" for k in (6, 1, 2, 3, 4))),
    (150.0, "card-00001-5-x", tuple(f"card-0000{k}-5-x" for k in (2, 3, 4, 5, 7))),
]


@pytest.mark.parametrize("body", [{"basis": "maxed"}, {"assumptions": PLAN}])
def test_a_song_by_max_takes_its_teams_from_the_scores_screen(monkeypatch, body):
    """Event Song Score by Max: the teams are those of the Score search's screen, the song bonus of the
    event's cards given to it, on one's own boards within the materials and Maxed; no other search."""
    run, asked = _event_job(monkeypatch, teams=ON_SCREEN)
    rows = run(rank="max", require=["card-00002-5-x"], **body)
    ((basis, play, filters, bonus, how),) = asked
    assert basis == body.get("basis", "account") and play == ("mobile", False, 0.0)
    assert how["objective"] == "max" and filters.require == ("card-00002-5-x",)
    assert {card: share for card, share in bonus.items() if share} == {"card-00006-5-x": 0.1}
    assert [(r["leader"].id, r["members"], r["objective"], r["song_permil"], r["source"]) for r in rows] == [
        ("card-00007-5-x", (0, 1, 2, 3, 5), 220.0, 100, "screen"),
        ("card-00001-5-x", (1, 2, 3, 4, 6), 150.0, 0, "screen"),
    ]
    assert [r["score"] for r in rows] == pytest.approx([200.0, 150.0])


@pytest.mark.parametrize(
    "body",
    [
        {"rank": "expected"},
        {"objective": "event_points"},
        {"rank": "max", "certify": True},
        {"rank": "max", "require": [f"card-0000{k}-5-x" for k in range(1, 6)]},
    ],
    ids=["expected", "event-points", "proved", "a-whole-team"],
)
def test_the_event_search_keeps_the_requests_the_screen_is_not_for(monkeypatch, body):
    run, asked = _event_job(monkeypatch, teams=ON_SCREEN)
    rows = run(basis="maxed", **body)
    assert not asked and [r.get("source") for r in rows] == [None]


@pytest.mark.parametrize(
    "body, screened",
    [({"rank": "max"}, True), ({"rank": "max"}, False), ({"rank": "expected"}, False), (WHOLE, False)],
    ids=["the-screen-s", "by-max", "expected", "a-whole-team"],
)
def test_the_plans_are_given_the_teams_beside_of_who_proposed_them(monkeypatch, body, screened):
    """Within the materials: the screen's teams go with the screen's cut, a search's with what `_beside` names for
    the request; a request of a whole team has none."""
    run, _asked = _event_job(monkeypatch, teams=ON_SCREEN if screened else None)
    given: list = []

    def replanned(rows, *_a, beside, screened, **_kw):
        given.append((beside, screened))
        raise KeyError("enough")

    named: list = []
    monkeypatch.setattr(em, "_replan_rows", replanned)
    monkeypatch.setattr(em, "_beside", lambda *a, **kw: named.append((a, kw)) or ["named"])
    with pytest.raises(KeyError):
        run(assumptions=PLAN, no_leader_overlap=True, **body)
    ((beside, by_screen),) = given
    assert by_screen is screened
    if body is WHOLE:
        assert beside is None
    elif screened:
        assert [r["leader"].id for r in beside()] == [team[1] for team in ON_SCREEN] and not named
    else:
        assert beside() == ["named"]
        (((_screen, chart, near, filters, bonus, objective, _cancel), how),) = named
        assert chart.music_id == "m0001" and filters.no_leader_overlap
        assert [r["members"] for r in near] == [(0, 1, 2, 3, 4)] and objective == "event_song"
        assert bonus[5] == (0, 100) and how["by_max"] is (body["rank"] == "max")


AS_IS = {"assumptions": {"boards": "as_is"}}


@pytest.mark.parametrize(
    ("body", "worth"),
    [
        ({}, {"bonus": [0.0, 0.0, 0.0, 0.0, 0.0, 0.1, 0.0]}),
        ({"rank": "max"}, {"bonus": [0.0, 0.0, 0.0, 0.0, 0.0, 0.1, 0.0]}),
        ({"objective": "event_points"}, {"points": (120 * 15_000, [0.0] * 7)}),
    ],
    ids=["expected", "max", "points"],
)
def test_on_boards_as_they_are_the_search_is_given_the_teams_of_their_tables(monkeypatch, body, worth):
    """The teams are proposed for the request: its order, its filters, the bonus of the event's cards."""
    import held_boards

    given: list = []
    asked: list = []
    teams = [(5, (0, 1, 2, 3, 4))]
    monkeypatch.setattr(held_boards, "proposed", lambda *a, **kw: asked.append((a, kw)) or teams)
    run, _screened = _event_job(monkeypatch, given=given)
    run(**AS_IS, **body, require=["card-00002-5-x"], no_leader_overlap=True)
    assert given == [teams]
    (((_leaf, charts, pool, leaders), how),) = asked
    assert list(charts) == [0] and [c.id for c in pool] == [f"card-0000{k}-5-x" for k in range(1, 8)]
    assert leaders and how["by_max"] is (body.get("rank") == "max")
    assert list(how["require"]) == [1] and how["apart"] is True
    assert {k: how.get(k) for k in ("bonus", "points") if k in how} == worth


@pytest.mark.parametrize(
    "body",
    [{**AS_IS, "certify": True}, {"basis": "maxed"}, {"assumptions": PLAN}, {}],
    ids=["proved", "maxed", "planned", "no-levers"],
)
def test_no_other_event_search_is_given_teams(monkeypatch, body):
    """A proof is about the search's own teams, and the tables read no boards but those as they are."""
    import held_boards

    given: list = []
    monkeypatch.setattr(held_boards, "proposed", lambda *_a, **_kw: [(5, (0, 1, 2, 3, 4))])
    run, _screened = _event_job(monkeypatch, given=given)
    run(**body)
    assert given == [None]


@pytest.mark.parametrize(("unplanned", "searches"), [(False, 1), (True, 2)], ids=["none", "unplanned"])
def test_the_event_search_answers_where_the_screen_cannot(monkeypatch, unplanned, searches):
    """The screen covers nothing, or none of its teams has a plan: the event's own search, once, and
    after the first try has closed its pool."""
    import ondemand

    pools: list = []
    how = {"teams": ON_SCREEN, "wrong": ondemand.Unplanned("no plan")} if unplanned else {}
    run, asked = _event_job(monkeypatch, pools=pools, **how)
    rows = run(rank="max", assumptions=PLAN)
    assert len(asked) == 1 and [r.get("source") for r in rows] == [None]
    assert pools == ["open", "closed"] * searches


def test_the_best_score_is_the_highest_of_every_team_scored(monkeypatch):
    """Boards planned within the materials: the search ranks by the lens, whose values are no score, so
    the answer's `best_score` is the highest plain value of all the teams it scored, served or not."""
    beside = [(0, 1, 2, 3, 6), (1, 2, 3, 4, 6)]
    plain = {tuple(f"card-0000{i + 1}-5-x" for i in beside[0]): 123.0}
    run, _asked = _event_job(monkeypatch, whole=True, planned=True, beside=beside, plain=plain)
    got = run(assumptions=PLAN)
    assert got["best_score"] == 123.0 and len(got["rows"]) == 1


@pytest.mark.parametrize("always", [False, True], ids=["another-error", "no-plan-in-its-own-search"])
def test_an_error_of_the_plans_is_the_answer(monkeypatch, always):
    """Any other KeyError ends the search; so do teams with no plan when the event's own search found
    them, under the name the page has always been told."""
    import ondemand

    pools: list = []
    wrong = ondemand.Unplanned("no plan") if always else KeyError("a missing card")
    run, asked = _event_job(monkeypatch, teams=ON_SCREEN, wrong=wrong, always=always, pools=pools)
    with pytest.raises(KeyError) as at:
        run(rank="max", assumptions=PLAN)
    assert at.type is KeyError and at.value.args == wrong.args
    assert len(asked) == 1 and pools == ["open", "closed"] * (2 if always else 1)


def test_an_answer_of_the_screen_offers_no_proof(monkeypatch):
    """`certify`: the screen's teams have no bound, and the answer says so; a proof asked for is run on
    the event's own search, as on every request that is its."""
    run, asked = _event_job(monkeypatch, teams=ON_SCREEN, whole=True)
    got = run(rank="max", basis="maxed")
    assert len(asked) == 1 and got["bound"] is None
    assert got["certify"]["available"] is False and "team screen" in got["certify"]["why"]
    for body in ({"rank": "max", "certify": True}, {"certify": True}, {}):
        got = run(basis="maxed", **body)
        assert got["bound"] == {"requested": "certify" in body}, body
        assert got["certify"] == {"available": True, "why": None}, body
    assert len(asked) == 1


def test_the_teams_that_start_the_workers_are_not_counted(monkeypatch):
    """While the screen works its step has no count, as the Score search's; the event's own search
    counts its own teams."""
    clock = iter(range(0, 10_000, 2))
    monkeypatch.setattr(em, "time", SimpleNamespace(monotonic=lambda: next(clock), perf_counter=lambda: 0.0))
    for teams, counts in ((ON_SCREEN, []), (None, [1])):
        told: list = []
        run, _asked = _event_job(monkeypatch, teams=teams, told=told)
        run(rank="max", basis="maxed")
        assert [ev["evaluated"] for ev in told if ev["type"] == "progress"] == counts
        assert ("event_search", "active") in [(ev.get("stage"), ev.get("state")) for ev in told]


WITHIN = {**PLAN, "reset_min_gain": 0}
NODE = {"chr": "chr-00001", "node": "R-001", "mode": "buy"}


@pytest.mark.parametrize(
    ("body", "takes"),
    [
        ({"basis": "maxed"}, True),
        ({"assumptions": WITHIN}, True),
        ({"assumptions": {**WITHIN, "infinite": True}}, True),
        ({"assumptions": {**WITHIN, "branches": "GB", "targets": [NODE]}}, True),
        ({"assumptions": WITHIN, "auto": True, "platform": "pc"}, True),
        ({"basis": "maxed", "exclude": ["a"], "require": ["b"], "no_leader_overlap": True}, True),
        ({"basis": "maxed", "leader_member": "M1"}, True),
        # within the materials there is nothing to prove
        ({"assumptions": WITHIN, "certify": True}, True),
        ({"basis": "maxed", "certify": True}, False),
        ({"assumptions": {**WITHIN, "max_resets": 6}}, False),
        ({"assumptions": {**WITHIN, "reset_min_gain": 0.01}}, False),
        ({"assumptions": {**WITHIN, "no_refund": True}}, False),
        ({"assumptions": {**WITHIN, "infinite": True, "targets": [NODE]}}, True),
        ({"assumptions": {"boards": "as_is"}}, False),
        ({}, False),
        ({"basis": "maxed", "multi": True}, False),
        ({"basis": "maxed", "rank": "expected"}, False),
        ({"basis": "maxed", "objective": "event_points"}, False),
        ({"basis": "maxed", "song": "highlight"}, False),
        ({"basis": "maxed", "require": ["a", "b", "c", "d", "e"]}, False),
    ],
)
def test_which_requests_take_the_team_screen(monkeypatch, body, takes):
    import ondemand

    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    opts = em.parse_event_body({"song": "m0001", "objective": "event_song", "rank": "max", **body})
    given = opts["assumptions"]
    fever = em.FEVER_BONUS_COEFFICIENT if opts["multi"] else 0.0
    play = (opts["platform"], opts["auto"], fever)
    a = None if given is None else ondemand.parse_assumptions(given)
    assert em.takes_screen(opts, a, play) is takes


def test_a_request_the_screen_does_not_cover_is_not_asked_of_it(monkeypatch):
    run, asked = _event_job(monkeypatch, teams=ON_SCREEN)
    for body in ({}, {"assumptions": {"boards": "as_is"}}, {"assumptions": {**PLAN, "max_resets": 3}}):
        assert [r.get("source") for r in run(rank="max", **body)] == [None], body
    assert not asked


def test_a_cancel_on_the_screen_cancels_the_event_search(monkeypatch):
    run, asked = _event_job(monkeypatch, cancelled=True)
    assert run(rank="max", basis="maxed") is None and len(asked) == 1
