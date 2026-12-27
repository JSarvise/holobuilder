"""Event cutoffs: the prediction model (`cutoffs_view.predict`), the route
`GET /api/event/cutoffs`, and the local poller (`cutoffs_poller`).

No network and NO files written (`test_no_writes.py` walks this file too): the store is an
in-memory dict swapped in for `cutoffs_view.list_chapters` / `read_chapter`, and the poller's
runner is a stub. The disk round trip (append -> read back) is tested on the recon side,
`tools/refresh/test_event_cutoffs.py`.
"""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.request

import cutoffs_view as cv
import pytest
from hbweb import config

H = 3_600_000
START = 1_000 * H
END = START + 50 * H


# ------------------------------------------------------------------ predict (pure)
def test_no_reads_no_prediction():
    assert cv.predict([], start=START, end=END, now=START + H) is None


def test_single_read_is_average_pace_with_no_band():
    p = cv.predict([(START + 10 * H, 100_000)], start=START, end=END, now=START + 10 * H)
    assert p["method"] == "pace"
    assert p["final"] == 500_000  # 10 k/h kept for the remaining 40 h
    assert p["band"] == [] and p["confidence"] == "low"
    assert p["points"][0] == [START + 10 * H, 100_000]
    assert p["points"][-1] == [END, 500_000]


def test_two_paces_give_mean_and_band():
    # average pace 100k/10h = 10k/h; recent pace (h4 -> h10) = (100k-20k)/6h
    series = [(START + 4 * H, 20_000), (START + 10 * H, 100_000)]
    p = cv.predict(series, start=START, end=END, now=START + 10 * H)
    recent = 100_000 + 80_000 / 6 * 40
    avg = 500_000
    assert p["low"] == avg and p["high"] == round(recent)
    assert p["final"] == round((avg + recent) / 2)
    assert p["band"] and p["band"][-1] == [END, avg, round(recent)]
    assert p["confidence"] == "rough"


def test_recent_pace_ignores_reads_older_than_the_window_or_too_close():
    series = [(START + 1 * H, 5_000), (START + 40 * H - 600_000, 390_000), (START + 40 * H, 400_000)]
    p = cv.predict(series, start=START, end=END, now=START + 40 * H)
    # h1 is outside the 12 h window and the other read is 10 min back: only the average pace
    assert p["inputs"]["rate_recent_per_hour"] is None and p["band"] == []


def test_after_the_end_the_last_read_is_final():
    p = cv.predict([(END, 777)], start=START, end=END, now=END + H)
    assert p["method"] == "final" and p["final"] == 777


def test_template_scales_from_past_curves():
    # two past chapters: 25 % and 40 % of the final was in at the half-way point
    t1 = ([0.0, 0.5, 1.0], [0.0, 0.25, 1.0])
    t2 = ([0.0, 0.5, 1.0], [0.0, 0.40, 1.0])
    p = cv.predict([(START + 25 * H, 100_000)], start=START, end=END, now=START + 25 * H, templates=[t1, t2])
    assert p["method"] == "template"
    assert p["low"] == 250_000 and p["high"] == 400_000
    assert p["final"] == 325_000 and p["points"][-1] == [END, 325_000]
    assert p["band"][-1] == [END, 250_000, 400_000]


def test_normalised_curve_needs_a_finished_series():
    s = [(START + 10 * H, 50), (END, 200)]
    assert cv.normalised_curve(s, START, END) == ([0.0, 0.2, 1.0], [0.0, 0.25, 1.0])
    assert cv.normalised_curve([(START + 10 * H, 50)], START, END) is None


def test_a_curve_first_read_late_is_no_template():
    """A chapter first read at 73 % of its length can fit a = 2.28 where the full record gives
    1.04, forecasting Top 500 at 40.3 M against 3.9 M -- so a late-starting curve is no template."""
    assert cv.normalised_curve([(START + 37 * H, 80), (END, 100)], START, END) is None


def test_load_grades_joins_master_and_lang():
    g = cv.load_grades(
        [{"id": "g-x", "data": {"id": "g-x", "nameLangId": "la-g-x", "color1": "A", "color2": "B"}}],
        [{"id": "la-g-x", "data": {"id": "la-g-x", "text": "Dream"}}],
    )
    assert g == {"g-x": {"name": "Dream", "color1": "A", "color2": "B"}}


# ------------------------------------------------------------------ in-memory store
META = {
    "chapter_id": "ch-1",
    "event_id": "ev",
    "event_name": "Point Rally",
    "start_time": START,
    "end_time": END,
    "chapter_end_time": END,
    "reveal_time": END + 9 * H,
    "tiers": {
        "points": [{"end_rank": 500, "grade_id": "g-dream"}, {"end_rank": 50000, "grade_id": "g-bronze"}],
        "total": [],
        "music": {},
    },
}
RECS = [
    {
        "captured_at": START + 4 * H,
        "region": "us",
        "chapter_id": "ch-1",
        "kind": "points",
        "borders": [{"rank": 500, "score": 20_000}],
        "self": None,
    },
    {
        "captured_at": START + 10 * H,
        "region": "us",
        "chapter_id": "ch-1",
        "kind": "points",
        "borders": [{"rank": 500, "score": 100_000}],
        "self": {"rank": 1385, "score": 4_000, "out_of_range": False},
    },
]


@pytest.fixture
def store(monkeypatch):
    data = {"us": ([META], {"ch-1": RECS})}

    def list_chapters(_store, region):
        return list(data.get(region, ([], {}))[0])

    def read_chapter(_store, region, cid):
        metas, recs = data.get(region, ([], {}))
        return next((m for m in metas if m["chapter_id"] == cid), None), list(recs.get(cid, []))

    monkeypatch.setattr(cv, "list_chapters", list_chapters)
    monkeypatch.setattr(cv, "read_chapter", read_chapter)


def test_build_view_shape(store):
    v = cv.build_view(
        config.CUTOFFS_STORE_DIR,
        "us",
        now=START + 11 * H,
        grades={"g-dream": {"name": "Dream", "color1": "1", "color2": "2"}},
    )
    assert v["available"] and v["chapter_id"] == "ch-1" and v["kind"] == "points"
    assert v["regions"] == {"us": True, "as": False, "jp": False}
    assert v["snapshots"] == 2 and v["self"]["rank"] == 1385
    dream, bronze = v["tiers"]
    assert dream["grade_name"] == "Dream" and dream["score"] == 100_000
    assert dream["previous"]["score"] == 20_000 and dream["rate_per_hour"] == 13_333
    assert dream["prediction"]["method"] == "pace"
    # a tier the server returned no border for (fewer players than the rank) stays empty
    assert bronze["score"] is None and bronze["filled"] is False and bronze["prediction"] is None


def test_build_view_without_data_raises_lookup(store):
    with pytest.raises(LookupError):
        cv.build_view(config.CUTOFFS_STORE_DIR, "jp", now=START)


# ------------------------------------------------------------------ routes
@pytest.fixture
def web_base(serve_web):
    with serve_web() as base:
        yield base


def _req(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, method="GET" if body is None else "POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_cutoffs_route_200(web_base, store):
    st, body = _req(web_base + "/api/event/cutoffs?region=us")
    assert st == 200 and body["tiers"][0]["rank"] == 500


def test_cutoffs_route_503_when_nothing_synced(web_base, store):
    st, body = _req(web_base + "/api/event/cutoffs?region=as")
    assert st == 503 and body["available"] is False and "sync" in body["error"]


def test_cutoffs_route_400_on_bad_region(web_base):
    st, body = _req(web_base + "/api/event/cutoffs?region=eu")
    assert st == 400


# ------------------------------------------------------------------ the optional poller
import cutoffs_poller as cp  # noqa: E402


def test_poller_never_uses_the_owner_account():
    assert "--self" not in cp.build_args()
    assert cp.build_args() == ["--region", "all"]


def test_poller_parse_output_and_interval_floor():
    out = "[jp] FAILED: RuntimeError: x\ncutoffs: 2 series point(s) appended, 1 region(s) failed\n"
    assert cp.parse_output(out) == (2, ["jp"])
    assert cp.clamp_interval("5") == 5
    for bad in (0, -3, "x", None):
        with pytest.raises(ValueError):
            cp.clamp_interval(bad)


def _poller(results, lock=None):
    seq = iter(results)

    def runner():
        r = next(seq)
        if isinstance(r, Exception):
            raise r
        return r

    return cp.CutoffsPoller(runner, lock or threading.Lock(), interval_min=5, clock=lambda: 100.0)


def test_poller_backs_off_on_total_failure_and_resets_on_success():
    fail = (
        1,
        "[us] FAILED: x\n[as] FAILED: x\n[jp] FAILED: x\n"
        "cutoffs: 0 series point(s) appended, 3 region(s) failed\n",
    )
    ok = (0, "cutoffs: 3 series point(s) appended, 0 region(s) failed\n")
    p = _poller([fail, fail, RuntimeError("boom"), fail, fail, ok])
    delays = []
    for _ in range(6):
        p.run_cycle()
        delays.append(p.next_delay_min())
    assert delays == [10, 20, 40, 60, 60, 5]
    assert p.last_error is None and p.failures == 0 and p.cycles == 6


def test_poller_partial_failure_keeps_the_interval_and_idle_waits_an_hour():
    partial = (0, "[jp] FAILED: x\ncutoffs: 2 series point(s) appended, 1 region(s) failed\n")
    idle = (0, "[us] no marathon chapter is open\ncutoffs: 0 series point(s) appended, 0 region(s) failed\n")
    p = _poller([partial, idle])
    p.run_cycle()
    assert p.next_delay_min() == 5 and "jp" in p.last_error
    p.run_cycle()
    assert p.next_delay_min() == cp.IDLE_INTERVAL_MIN


def test_poller_skips_while_another_read_holds_the_lock():
    lock = threading.Lock()
    p = _poller([], lock=lock)
    assert lock.acquire(blocking=False)
    try:
        assert p.run_cycle() == {"skipped": True} and p.skipped == 1 and p.cycles == 0
    finally:
        lock.release()


def test_poller_thread_runs_and_stops_cleanly():
    ran = threading.Event()

    def runner():
        ran.set()
        return 0, "cutoffs: 1 series point(s) appended, 0 region(s) failed\n"

    p = cp.CutoffsPoller(runner, threading.Lock(), interval_min=5)
    assert p.status()["enabled"] is False  # off by default
    st = p.configure(enabled=True)
    assert st["enabled"] and st["requests_per_hour"] == 144
    assert ran.wait(5)
    p.stop()
    assert p.status()["running"] is False and p.status()["next_run"] is None


def _dense(fn, n=20):
    """A finished chapter's normalised curve read at n + 1 even points, y = fn(x)."""
    xs = [k / n for k in range(n + 1)]
    return (xs, [fn(x) for x in xs])


def test_template_path_bends_and_without_misses_the_band_is_the_floor():
    """The forecast follows the past chapters' own shape from here (an end sprint bends it up),
    ends on the template's final, and with too few earlier misses on record the band is the
    floor: from nothing now to +-BAND_FLOOR * (time left) at the end."""
    x = 0.25
    tpl = _dense(lambda v: v**1.2)
    now = START + int(50 * H * x)
    p = cv.predict([(now, 100_000)], start=START, end=END, now=now, templates=[tpl])
    assert p["method"] == "template" and p["inputs"]["band_from"] == "floor"
    final = p["final"]
    assert final == pytest.approx(100_000 / cv._interp(*tpl, x), abs=1)
    ys = [q[1] for q in p["points"]]
    steps = [b - a for a, b in zip(ys, ys[1:])]
    assert all(b >= a - 1 for a, b in zip(steps, steps[1:])), "convex: each step gains at least as much"
    assert p["band"][0][1] == p["band"][0][2] == 100_000
    floor = cv.BAND_FLOOR * (1 - x)
    assert p["band"][-1][1] == pytest.approx(final * (1 - floor), abs=1)
    assert p["band"][-1][2] == pytest.approx(final * (1 + floor), abs=1)


def test_the_band_is_how_far_earlier_forecasts_missed():
    tpl = _dense(lambda v: v)
    now = START + 25 * H
    misses = [-0.10] * 2 + [0.0] * 16 + [0.20] * 2  # 20 misses (12 are enough)
    p = cv.predict([(now, 100_000)], start=START, end=END, now=now, templates=[tpl], misses=misses)
    assert p["final"] == 200_000 and p["inputs"]["band_from"] == "misses"
    # the middle 90 % of the 20 sorted misses: from the 2nd to the 19th
    assert p["low"] == round(200_000 * math.exp(-0.10)) and p["high"] == round(200_000 * math.exp(0.20))


def test_a_template_read_with_long_gaps_weighs_less():
    good = _dense(lambda v: v)  # half the final in by the middle
    gappy = ([0.0, 0.9, 1.0], [0.0, 0.9, 1.0])  # a straight line across a 90 % gap
    now = START + 25 * H
    p = cv.predict(
        [(now, 100_000)], start=START, end=END, now=now, templates=[(*good, 1.0), (*gappy, 0.2), (*good, 1.0)]
    )
    assert p["final"] == 200_000  # the two good ones carry the median
    assert cv.max_gap(gappy[0]) == pytest.approx(0.9) and cv.max_gap(good[0]) == pytest.approx(0.05)


def test_a_best_score_ranking_never_gets_a_pace():
    """A Song Score / Total Score border jumps early and flattens: a pace from 0 would overshoot it
    (by an order of magnitude on the chapters on record), so with no template it has no forecast."""
    series = [(START + 4 * H, 2_000_000), (START + 10 * H, 2_400_000)]
    assert cv.predict(series, start=START, end=END, now=START + 10 * H, kind="music:m0001") is None
    assert cv.predict(series, start=START, end=END, now=START + 10 * H, kind="total") is None
    assert cv.predict(series, start=START, end=END, now=START + 10 * H, kind="points")["method"] == "pace"
    assert cv.family("music:m0001") == cv.family("total") == "best" and cv.family("points") == "points"


def test_a_relay_learns_from_relays_when_it_can(monkeypatch):
    def meta(cid, eid, t0):
        return {"chapter_id": cid, "event_id": eid, "start_time": t0, "chapter_end_time": t0 + 10 * H}

    metas = [
        meta("relay-b", "marathon_event-relay-002", 300 * H),
        meta("normal-a", "marathon_event-normal-001", 200 * H),
        meta("relay-a", "marathon_event-relay-001", 100 * H),
    ]
    recs = {
        m["chapter_id"]: [
            {
                "kind": "points",
                "captured_at": m["start_time"] + 2 * H,
                "borders": [{"rank": 500, "score": 10 if "relay" in m["chapter_id"] else 30}],
            },
            {
                "kind": "points",
                "captured_at": m["chapter_end_time"],
                "borders": [{"rank": 500, "score": 100}],
            },
        ]
        for m in metas
    }
    monkeypatch.setattr(cv, "list_chapters", lambda store, region: metas)
    monkeypatch.setattr(cv, "read_chapter", lambda store, region, cid: (None, recs[cid]))
    got = cv.templates_for(None, "us", "points", 500, "relay-b")
    # the one relay before it (read twice: a gap of 80 % of its chapter, so it weighs less)
    assert got == [([0.0, 0.2, 1.0], [0.0, 0.1, 1.0], cv.TEMPLATE_GAP_WEIGHT)]
    assert cv.event_kind("marathon_event-relay-003") == "relay"


def test_history_view_reads_the_tier_from_the_rank_then_the_emblem():
    doc = {
        "events": {
            "marathon_event-normal-007": {
                "title": "Neon",
                "starts_at": "2026-10-15T03:00:00+00:00",
                "chapters": {
                    "c7": {
                        "number": 1,
                        "ranking": "points",
                        "tiers": [
                            {"rank": 1000, "grade_id": "g-diamond"},
                            {"rank": 5000, "grade_id": "g-platinum"},
                        ],
                        "self": {"rank": 2974, "final": True, "captured_at": 9},
                        "final_borders": {
                            "borders": [{"rank": 1000, "score": 2_927_346}, {"rank": 5000, "score": 530_352}]
                        },
                        "event_pt": {"value": 874_103},
                    }
                },
            },
            "marathon_event-normal-001": {"chapters": {"c1": {"emblems": {"points": {"grade": "gold"}}}}},
            "marathon_event-normal-006": {
                "starts_at": "2026-10-07T03:00:00+00:00",
                "chapters": {
                    "c6": {
                        "ranking": "total",
                        "tiers": [{"rank": 500, "grade_id": "g-dream"}],
                        "self": {"rank": None, "out_of_range": True, "final": True},
                    }
                },
            },
        }
    }
    got = cv.history_view(doc, {"g-platinum": {"name": "Platinum", "color1": "A1EFDC"}})
    assert [e["event_id"] for e in got] == [
        "marathon_event-normal-007",
        "marathon_event-normal-006",
        "marathon_event-normal-001",
    ]
    c7 = got[0]["chapters"][0]
    assert c7["rank"] == 2974 and c7["reached"]["grade_name"] == "Platinum" and c7["event_pt"] == 874_103
    assert [b["score"] for b in c7["borders"]] == [2_927_346, 530_352] and c7["borders_final"]
    assert got[1]["chapters"][0]["outside"] and got[1]["chapters"][0]["reached"] is None
    old = got[2]["chapters"][0]
    assert old["from_emblem"] and old["reached"]["grade_id"] == "marathon_ranking_grade-gold"


def test_a_final_event_pt_is_placed_among_the_final_borders():
    import cutoffs_view as cv

    b = [{"rank": 500, "score": 4000}, {"rank": 1000, "score": 2000}, {"rank": 5000, "score": 400}]
    st = cv.standing_from_points(1357, b)
    assert st["best"] == 5000 and st["from_rank"] == 1001 and st["next"] == {"rank": 1000, "need": 643}
    assert (
        cv.standing_from_points(5000, b)["best"] == 500 and cv.standing_from_points(5000, b)["next"] is None
    )
    low = cv.standing_from_points(100, b)
    assert low["outside"] and low["best"] is None and low["from_rank"] == 5001
    assert cv.standing_from_points(2000, b)["best"] == 1000  # equal to a border: reached
    assert cv.standing_from_points(None, b) is None


def test_history_places_the_owner_by_final_pt_and_by_emblem():
    import cutoffs_view as cv

    tiers = [
        {"rank": 500, "grade_id": "g-dream"},
        {"rank": 1000, "grade_id": "g-diamond"},
        {"rank": 5000, "grade_id": "g-platinum"},
    ]
    fb = {
        "borders": [{"rank": 500, "score": 4000}, {"rank": 1000, "score": 2000}, {"rank": 5000, "score": 400}]
    }
    doc = {
        "events": {
            "new": {
                "chapters": {
                    "c": {
                        "number": 1,
                        "ranking": "points",
                        "tiers": tiers,
                        "end_time": 100,
                        "self": {"rank": 800, "final": False, "captured_at": 50},
                        "event_pt": {"value": 1357, "captured_at": 200},
                        "final_borders": fb,
                    }
                }
            },
            "old": {
                "chapters": {
                    "c": {
                        "number": 1,
                        "ranking": "points",
                        "final_borders": fb,
                        "emblems": {"points": {"grade": "diamond"}},
                    }
                }
            },
        }
    }
    for e in doc["events"].values():  # the emblem names grades by their short id
        for c in e["chapters"].values():
            c.get("tiers") and None
    doc["events"]["old"]["chapters"]["c"]["emblems"]["points"]["grade"] = "x"
    view = {e["event_id"]: e for e in cv.history_view(doc)}
    new = view["new"]["chapters"][0]
    assert new["event_pt_final"] and new["standing"]["best"] == 5000  # not the mid-event #800
    assert new["reached"]["grade_id"] == "g-platinum"
    # the emblem's grade id must be one the ladder knows to be placed
    doc["events"]["old"]["chapters"]["c"]["emblems"]["points"]["grade"] = "diamond"
    tiers2 = [dict(t, grade_id="marathon_ranking_grade-" + t["grade_id"][2:]) for t in tiers]
    doc["events"]["new"]["chapters"]["c"]["tiers"] = tiers2
    old = {e["event_id"]: e for e in cv.history_view(doc)}["old"]["chapters"][0]
    assert old["standing"]["best"] == 1000 and old["standing"]["from_rank"] == 501
    assert old["standing"]["score_range"] == [2000, 4000]


def test_own_series_ends_at_the_end_with_the_value_read_after_it():
    # a score cannot move after the end: a read after it is the value at the end
    of_kind = [
        {"captured_at": 1_000, "self": {"score": 50}},
        {"captured_at": 1_030, "self": {"score": 50}},  # same refresh, seconds apart
        {"captured_at": 500_000, "self": {"score": 900}},
        {"captured_at": 9_000_000, "self": {"score": 1_300}},
        {"captured_at": 900, "self": {"score": None}},
    ]
    s = cv.own_series("no-store", "us", None, None, of_kind, "points", start=0, end=1_000_000)
    assert s == [[1_000, 50], [500_000, 900], [1_000_000, 1_300]]


def _chapter(cid, t0, finals, *, step=H):
    """A finished 50-hour chapter whose Top 500 border grows linearly to `finals[0]`
    (reads every `step`), as (meta, records)."""
    meta = dict(
        META,
        chapter_id=cid,
        event_id=f"marathon_event-normal-{cid}",
        start_time=t0,
        end_time=t0 + 50 * H,
        chapter_end_time=t0 + 50 * H,
    )
    recs = [
        {
            "captured_at": t0 + t,
            "kind": "points",
            "borders": [{"rank": 500, "score": finals[0] * t // (50 * H)}],
        }
        for t in range(step, 50 * H + 1, step)
    ]
    return meta, recs


@pytest.fixture
def two_chapters(monkeypatch):
    a = _chapter("001", START - 200 * H, [1_000_000])
    b = _chapter("002", START, [2_000_000])
    data = {m["chapter_id"]: (m, r) for m, r in (a, b)}
    monkeypatch.setattr(cv, "list_chapters", lambda _s, region: [b[0], a[0]] if region == "us" else [])
    monkeypatch.setattr(cv, "read_chapter", lambda _s, region, cid: (data[cid][0], data[cid][1]))
    monkeypatch.setattr(cv, "_CALIBRATION_CACHE", {})
    monkeypatch.setattr(cv, "_SERIES_CACHE", {})
    return a, b


def test_calibration_forecasts_each_chapter_only_from_the_ones_ended_before(two_chapters):
    cal = cv.calibration(config.CUTOFFS_STORE_DIR)
    # chapter 001 had nothing before it: no forecast to miss; 002 learned from 001 (same shape)
    assert {end for _f, _s, end, _m in cal} == {START + 50 * H}
    assert all(f == "points" and abs(m) < 0.03 for f, _s, _e, m in cal)
    assert sorted({s for _f, s, _e, _m in cal}) == list(cv.CALIBRATION_AT)
    assert cv.misses_near(cal, "points", 0.5) and not cv.misses_near(cal, "music:m1", 0.5)
    assert not cv.misses_near(cal, "points", 0.5, before=START)  # 002 had not ended by then


def test_build_view_at_replays_the_chapter_as_it_stood(two_chapters):
    v = cv.build_view(config.CUTOFFS_STORE_DIR, "us", now=START + 99 * H, chapter_id="002", at=START + 20 * H)
    assert v["at"] == START + 20 * H and v["now"] == START + 20 * H and v["ended"] is False
    assert v["snapshots"] == 20 and v["own_points"] is None
    dream = v["tiers"][0]
    assert dream["score"] == 800_000 and dream["series"][-1] == [START + 20 * H, 800_000]
    p = dream["prediction"]
    assert p["method"] == "template" and p["final"] == pytest.approx(2_000_000, rel=0.03)
    # after the end: the final, as always
    v = cv.build_view(config.CUTOFFS_STORE_DIR, "us", now=START + 99 * H, chapter_id="002")
    assert v["ended"] is True and v["tiers"][0]["prediction"]["method"] == "final"


# ------------------------------------------------------------------ the usual final
def _event(cid, start, days, curves, *, songs, kind="normal"):
    """A finished chapter from `{(kind, rank): (final, [(share of the chapter, score), ...])}`."""
    end = start + int(days * 24 * H)
    meta = {
        "chapter_id": cid,
        "event_id": f"marathon_event-{kind}-{cid}",
        "start_time": start,
        "chapter_end_time": end,
        "tiers": {
            "total": [{"end_rank": 5000}],
            "music": {f"m{n}": [{"end_rank": 5000}] for n in range(songs)},
        },
    }
    recs = [
        {"captured_at": start + round(x * (end - start)), "kind": k, "borders": [{"rank": rank, "score": v}]}
        for (k, rank), (final, reads) in curves.items()
        for x, v in [*reads, (1.0, final)]
    ]
    return meta, sorted(recs, key=lambda r: r["captured_at"])


# US Top 5,000, as read: Total Score of two events, and songs, whose border fills later
TOTAL_4_SONGS = [
    (0.0303, 205_974),
    (0.05, 1_571_117),
    (0.07, 2_572_637),
    (0.1, 3_921_884),
    (0.25, 5_789_227),
    (0.5, 6_555_032),
]
TOTAL_3_SONGS = [
    (0.0371, 314_147),
    (0.05, 1_299_632),
    (0.07, 2_222_995),
    (0.1, 3_466_437),
    (0.25, 4_593_897),
    (0.5, 5_052_934),
]
SONGS_A = {
    ("music:m0", 5000): (
        1_844_703,
        [(0.0615, 152_775), (0.1, 1_187_628), (0.25, 1_539_606), (0.5, 1_696_484)],
    ),
    ("music:m1", 5000): (
        1_789_708,
        [(0.061, 166_047), (0.1, 1_178_042), (0.25, 1_510_262), (0.5, 1_649_300)],
    ),
    ("music:m2", 5000): (
        1_825_664,
        [(0.0615, 278_978), (0.1, 1_192_460), (0.25, 1_544_180), (0.5, 1_690_927)],
    ),
}
SONGS_B = {
    ("music:m0", 5000): (1_827_624, [(0.058, 80_825), (0.1, 1_285_289), (0.25, 1_572_399), (0.5, 1_691_675)]),
    ("music:m1", 5000): (
        1_848_416,
        [(0.0609, 178_191), (0.1, 1_300_867), (0.25, 1_596_520), (0.5, 1_719_626)],
    ),
    ("music:m2", 5000): (
        1_845_550,
        [(0.0634, 238_749), (0.1, 1_274_825), (0.25, 1_586_256), (0.5, 1_711_742)],
    ),
}
DAY0 = START - 60 * 24 * H


@pytest.fixture
def score_events(monkeypatch):
    """Two finished Total Score events (4 songs in 6.3 days, 3 in 8.3) and a third, of 4 songs
    and 10.3 days, 5 % in with its Top 5,000 at 2,839,003."""
    a = _event("009", DAY0, 6.33, {("total", 5000): (7_219_322, TOTAL_4_SONGS), **SONGS_A}, songs=4)
    b = _event(
        "011", DAY0 + 30 * 24 * H, 8.33, {("total", 5000): (5_492_223, TOTAL_3_SONGS), **SONGS_B}, songs=3
    )
    live, _ = _event("012", START, 10.33, {}, songs=4)
    span = live["chapter_end_time"] - START
    recs = [
        {"captured_at": START + round(x * span), "kind": "total", "borders": [{"rank": 5000, "score": v}]}
        for x, v in ((0.0244, 413_732), (0.0496, 2_839_003))
    ]
    data = {m["chapter_id"]: (m, r) for m, r in (a, b, (live, recs))}
    monkeypatch.setattr(cv, "list_chapters", lambda _s, r: [live, b[0], a[0]] if r == "us" else [])
    monkeypatch.setattr(cv, "read_chapter", lambda _s, _r, cid: data[cid])
    monkeypatch.setattr(cv, "_CALIBRATION_CACHE", {})
    monkeypatch.setattr(cv, "_SERIES_CACHE", {})
    return recs


def test_a_total_score_five_percent_in_is_forecast_by_its_songs(score_events):
    """A border that has just filled says nothing of its final: read against the songs' curves
    (straight lines before their first read) this one came out at 28.7 M, 6.8 to 75 M. Four
    songs that each end near 1.8 M make ~7.3 M."""
    now = score_events[-1]["captured_at"]
    v = cv.build_view(config.CUTOFFS_STORE_DIR, "us", now=now, chapter_id="012", kind="total")
    p = v["tiers"][0]["prediction"]
    assert 7_000_000 < p["final"] < 7_700_000
    assert 6_000_000 < p["low"] < p["final"] < p["high"] < 8_500_000
    assert p["inputs"]["usual_final"] == round(5_492_223 / 3 * 4)
    assert p["inputs"]["reading_weight"] < 0.05
    assert p["points"][0][1] == 2_839_003 and p["points"][-1][1] == p["final"]


def test_the_reading_takes_over_from_the_usual_final_as_the_border_fills():
    tpl = _dense(lambda x: min(1.0, x**0.25))  # a best score: 71 % in by 25 %, 93 % by 75 %
    weights = []
    for x in (0.1, 0.25, 0.75, 0.95):
        now = START + int(50 * H * x)
        s = [(now, int(1_200_000 * x**0.25))]  # on its way to 1.2 M where 1.0 M is usual
        p = cv.predict(s, start=START, end=END, now=now, templates=[tpl], kind="total", level=1_000_000)
        assert 1_000_000 <= p["final"] <= 1_210_000
        weights.append(p["inputs"]["reading_weight"])
    assert weights == sorted(weights) and weights[0] < 0.2 and weights[-1] > 0.9
    assert p["final"] == pytest.approx(1_200_000, rel=0.02)


def test_a_best_score_template_is_silent_before_its_first_read():
    late = ([0.0, 0.2, 1.0], [0.0, 0.5, 1.0])  # first read at 20 %: before it, a line nobody measured
    now = START + 5 * H
    kw = {"start": START, "end": END, "now": now, "templates": [late], "kind": "total"}
    assert cv.predict([(now, 100_000)], **kw) is None
    p = cv.predict([(now, 100_000)], **kw, level=1_000_000)
    assert p["final"] == 1_000_000 and p["inputs"]["templates"] == 0
    assert (p["low"], p["high"]) == (900_000, 1_100_000)  # the level alone: the whole floor
    # a border already past its usual final: the forecast is never under it
    p = cv.predict([(now, 1_300_000)], **kw, level=1_000_000)
    assert p["final"] >= 1_300_000 and p["low"] >= 1_300_000


def test_usual_final_per_ranking(monkeypatch):
    t = [DAY0 + n * 10 * 24 * H for n in range(6)]
    chapters = [
        _event("a", t[0], 6, {("total", 5000): (3_000, [])}, songs=3),
        _event("b", t[1], 6, {("music:m0", 5000): (900, []), ("music:m1", 5000): (1_100, [])}, songs=2),
        _event(
            "r1",
            t[2],
            2,
            {("points", 5000): (10, []), ("points", 500): (10, []), ("music:m0", 5000): (700, [])},
            songs=1,
            kind="relay",
        ),
        _event("r2", t[3], 2, {("points", 5000): (90, [])}, songs=1, kind="relay"),
        _event("r3", t[4], 2, {("points", 5000): (20, [])}, songs=1, kind="relay"),
    ]
    data = {m["chapter_id"]: (m, r) for m, r in chapters}
    monkeypatch.setattr(cv, "list_chapters", lambda _s, _r: [m for m, _ in chapters])
    monkeypatch.setattr(cv, "read_chapter", lambda _s, _r, cid: data[cid])
    monkeypatch.setattr(cv, "_SERIES_CACHE", {})
    chs = cv._finished_curves(config.CUTOFFS_STORE_DIR, "us")

    def usual(kind, rank, event_kind, songs=4, before=t[5]):
        return cv.usual_final(chs, kind, rank, "now", event_kind, songs, before)

    assert usual("total", 5000, "normal") == 4_000  # 3,000 over 3 songs, now 4
    assert usual("total", 5000, "normal", songs=0) is None
    assert usual("music:m9", 5000, "normal") == 1_000  # the latest normal event's songs
    assert usual("music:m9", 5000, "relay") == 700
    assert usual("points", 5000, "relay") == 20  # the median of the three relays
    assert usual("points", 5000, "normal") is None  # no usual final for those...
    assert usual("points", 500, "relay") is None  # ...nor for a few players' grind
    assert usual("points", 5000, "relay", before=t[3]) == 10  # only what had ended by then
    assert usual("total", 5000, "normal", before=t[0]) is None


def test_each_forecast_is_banded_by_the_misses_of_its_own_sort():
    """An Event Pt event with no usual final is banded by misses of the reading alone; a relay's
    band counts those and its own."""
    cal = [("points", 0.1, 1, 0.5), ("relay", 0.1, 1, 0.2), ("best", 0.1, 1, 0.01)]
    assert cv.misses_near(cal, "points", 0.1) == [0.5]
    assert cv.misses_near(cal, "points", 0.1, level=1_000) == [0.5, 0.2]
    assert cv.misses_near(cal, "total", 0.1, level=1_000) == [0.01]
