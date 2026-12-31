"""The Holomem Rating goal's song selection and account figures (`rating_mode.py`)."""

from __future__ import annotations

import dataclasses
import itertools
import json
from types import SimpleNamespace

import plan_cut
import pytest
import rating_mode as R

from hbuilder.domain import rating
from hbuilder.domain.song_chart import ChartNote, SongChart


def _fake(monkeypatch, songs, charts, names=None):
    from hbweb import songs as songs_mod

    monkeypatch.setattr(R, "music_songs", lambda: {s.music_id: s for s in songs})
    monkeypatch.setattr(R, "chart_table", lambda: charts)
    monkeypatch.setattr(R, "holomem_names", lambda: names or {"chr-1": "One", "chr-2": "Two"})
    monkeypatch.setattr(
        songs_mod, "song_labels", lambda: ({s.music_id: s.music_id.upper() for s in songs}, {})
    )


def _chart(level, notes=1000, coef=4, k=10000, hidden=0):
    return SongChart(
        music_id="m1",
        difficulty="EXPERT",
        difficulty_level=level,
        live_score_coefficient_permil=coef,
        notes=tuple(ChartNote(time=0.1 * n, perfect_permil=1000) for n in range(notes)),
        special_cues=(10.0, 20.0, 30.0, 40.0, 50.0),
        hidden_points=hidden,
        score_coefficient_permyriad=k,
    )


def test_song_pool_picks_the_hardest_chart_within_reach(monkeypatch):
    songs = [
        rating.RatingSong("m1", ("chr-1",), "solo", True),
        rating.RatingSong("m2", ("chr-1", "chr-2"), "group", True),
        rating.RatingSong("m3", ("chr-1", "chr-2", "chr-3"), "all", False),  # all-member: never
        rating.RatingSong("m4", ("chr-1",), "solo", True),  # not owned
        rating.RatingSong("m5", ("chr-1",), "solo", True),  # every chart above the level
    ]
    charts = {
        "m1": {"HARD": _chart(18), "EXPERT": _chart(27)},
        "m2": {"HARD": _chart(19), "EXPERT": _chart(29)},
        "m3": {"EXPERT": _chart(26)},
        "m4": {"EXPERT": _chart(25)},
        "m5": {"EXPERT": _chart(31)},
    }
    _fake(monkeypatch, songs, charts)
    doc = {
        "owned_songs": ["m1", "m2", "m3", "m5"],
        "records": {
            "chr-1": {
                "m1": {
                    "HARD": {"score": 2_000_000, "rating": 400},
                    "EXPERT": {"score": 900_000, "rating": 180},
                }
            }
        },
    }
    pool, skipped = R.song_pool("chr-1", max_level=28, owned_only=True, doc=doc, now_ms=10)
    assert [(s["music_id"], s["difficulty"]) for s in pool] == [("m1", "EXPERT"), ("m2", "HARD")]
    assert pool[0]["current"] == {"rating": 400, "score": 2_000_000, "difficulty": "HARD"}
    why = {s["music_id"]: s["why"] for s in skipped}
    assert set(why) == {"m4", "m5"}
    assert "own" in why["m4"] and "level 28" in why["m5"]
    # every song, owned or not
    pool, _ = R.song_pool("chr-1", max_level=40, owned_only=False, doc=doc, now_ms=10)
    assert {s["music_id"] for s in pool} == {"m1", "m2", "m4", "m5"}


HOUR = 3_600_000


def _read(when_ms):
    import datetime

    return datetime.datetime.fromtimestamp(when_ms / 1000, datetime.UTC).isoformat()


def test_a_song_too_new_for_the_last_read_is_offered_not_called_unowned(monkeypatch):
    """The list of owned songs is the last read's: an event's song comes hours or days after its
    release, so one out since the day before that read, or after it, may be the account's by now."""
    read = 1_800_000_000_000
    released = {"m1": read - 400 * HOUR, "m2": read - 6 * HOUR, "m3": read + 2 * HOUR, "m4": read - 25 * HOUR}
    songs = [
        dataclasses.replace(rating.RatingSong(m, ("chr-1",), "solo", True), start_ms=at)
        for m, at in released.items()
    ]
    _fake(monkeypatch, songs, {m: {"EXPERT": _chart(25)} for m in released})
    doc = {"_captured_at": _read(read), "owned_songs": ["m1"], "records": {}}
    now = read + 5 * HOUR
    pool, skipped = R.song_pool("chr-1", max_level=40, owned_only=True, doc=doc, now_ms=now)
    assert {s["music_id"]: s["owned"] for s in pool} == {"m1": True, "m2": None, "m3": None}
    assert [(s["music_id"], s["why"]) for s in skipped] == [("m4", "not owned at your last Refresh")]
    # a Refresh that lists it settles it; one that does not, a day after the release, does too
    later = {**doc, "_captured_at": _read(read + 40 * HOUR), "owned_songs": ["m1", "m2"]}
    pool, skipped = R.song_pool("chr-1", max_level=40, owned_only=True, doc=later, now_ms=read + 41 * HOUR)
    assert {s["music_id"]: s["owned"] for s in pool} == {"m1": True, "m2": True}
    assert [s["music_id"] for s in skipped] == ["m3", "m4"]
    # records that do not say when they were read filter by their list alone
    undated = {k: v for k, v in doc.items() if k != "_captured_at"}
    pool, _ = R.song_pool("chr-1", max_level=40, owned_only=True, doc=undated, now_ms=now)
    assert [s["music_id"] for s in pool] == ["m1"]


def test_the_status_follows_the_files_without_a_restart(monkeypatch, tmp_path):

    path = tmp_path / "holomem_rating.json"
    songs = [rating.RatingSong(m, ("chr-1",), "solo", True) for m in ("m1", "m2")]
    _fake(monkeypatch, songs, {m: {"EXPERT": _chart(25)} for m in ("m1", "m2")})
    monkeypatch.setattr(R, "RATING_PATH", path)
    record = {"chr-1": {"m2": {"EXPERT": {"score": 2_000_000, "rating": 400}}}}
    path.write_text(json.dumps({"owned_songs": ["m1"], "records": {}}), "utf-8")
    before = R.status("chr-1", max_level=40)
    path.write_text(json.dumps({"owned_songs": ["m1", "m2"], "records": record}), "utf-8")
    after = R.status("chr-1", max_level=40)
    assert [s["music_id"] for s in before["songs"]] == ["m1"] and before["rating"] == 0
    assert [s["music_id"] for s in after["songs"]] == ["m1", "m2"] and after["rating"] == 400


def _order(monkeypatch, **charts):
    """The holomem's songs in `song_pool`'s order, one EXPERT chart each."""
    _fake(
        monkeypatch,
        [rating.RatingSong(m, ("chr-1",), "solo", True) for m in charts],
        {m: {"EXPERT": c} for m, c in charts.items()},
    )
    doc = {"owned_songs": list(charts), "records": {}}
    pool, _ = R.song_pool("chr-1", max_level=40, owned_only=True, doc=doc, now_ms=10)
    return [s["music_id"] for s in pool]


def test_songs_ordered_by_what_their_chart_pays(monkeypatch):
    """A higher level raises every note, and more notes the mean combo bonus."""
    assert _order(monkeypatch, m1=_chart(25), m2=_chart(27)) == ["m2", "m1"]
    assert _order(monkeypatch, m1=_chart(27, 600), m2=_chart(27, 1200)) == ["m2", "m1"]


def test_the_chart_factor_k_reorders_the_songs(monkeypatch):
    """`MusicDifficultyChart` field 7 multiplies every note: a lower level with K above 1
    can out-value a higher one, and K below 1 lowers a chart."""
    assert _order(monkeypatch, m1=_chart(27), m2=_chart(26)) == ["m1", "m2"]
    assert _order(monkeypatch, m1=_chart(27), m2=_chart(26, k=11000)) == ["m2", "m1"]
    assert _order(monkeypatch, m1=_chart(27, k=9519), m2=_chart(26)) == ["m2", "m1"]


def test_a_chart_with_many_invisible_points_is_not_put_first_for_its_k(monkeypatch):
    """The slides' invisible points take their share of the divisor: a chart with K 1.1 and as
    many of them as m0726's pays less than a plain one."""
    assert _order(monkeypatch, m1=_chart(27), m2=_chart(27, k=11000, hidden=1300)) == ["m1", "m2"]


def _songs_asked_for_none(monkeypatch, charts, **body):
    """The songs a run that names none searches (`hbweb.rating.parse_run`), its charts these."""
    from hbweb import rating as route
    from hbweb import search

    from hbuilder.domain.song_chart import ChartLibrary

    _fake(monkeypatch, [rating.RatingSong(m, ("chr-1",), "solo", True) for m in charts], charts)
    monkeypatch.setattr(R, "rating_doc", lambda: {"owned_songs": list(charts), "records": {}})
    library = ChartLibrary(
        {
            f"{m}/{d}": dataclasses.replace(c, music_id=m, difficulty=d)
            for m, by in charts.items()
            for d, c in by.items()
        }
    )
    monkeypatch.setattr(search, "_charts_all", lambda: library)
    return route.parse_run({"holomem": "chr-1", "max_level": 30, **body})["songs"]


def _hard_above_expert():
    """Five plain songs, and m6: its EXPERT pays less than theirs and its HARD more."""
    charts = {f"m{k}": {"HARD": _chart(18, 500), "EXPERT": _chart(27)} for k in range(1, 6)}
    charts["m6"] = {"HARD": _chart(20, k=11000), "EXPERT": _chart(28, k=11000, hidden=1300)}
    hard, expert, plain = (
        c.team_free_base() for c in (charts["m6"]["HARD"], charts["m6"]["EXPERT"], charts["m1"]["EXPERT"])
    )
    assert expert < plain < hard
    return charts


@pytest.mark.parametrize("mode", ["each", "one"])
def test_a_song_whose_hard_pays_more_is_searched_for_it(monkeypatch, mode):
    """The search plays a song's other chart too, so the order counts the better of the two: the
    song goes in at its hardest chart, with its HARD as the chart to try."""
    charts = _hard_above_expert()
    first = _songs_asked_for_none(monkeypatch, charts, mode=mode)
    assert len(first) == len(charts)
    assert (first[0]["music_id"], first[0]["difficulty"], first[0]["level"]) == ("m6", "EXPERT", 28)
    assert first[0]["contender"] == {"difficulty": "HARD", "level": 20}
    assert first[0]["scale"] == round(charts["m6"]["HARD"].team_free_base(), 5)
    # a run that does not try the other charts is ordered without them
    unchecked = _songs_asked_for_none(monkeypatch, charts, mode=mode, chart_check=False)
    assert "m6" not in [s["music_id"] for s in unchecked[: R.SEARCHED]]


def test_a_chart_above_the_level_does_not_raise_its_song(monkeypatch):
    """The order counts only the charts within the level: neither an EXPERT above it, nor a HARD
    above it when the song is played lower."""
    charts = {
        "m1": {"NORMAL": _chart(9), "HARD": _chart(20), "EXPERT": _chart(28, k=12000)},
        "m2": {"NORMAL": _chart(10), "HARD": _chart(19, k=11000), "EXPERT": _chart(29, k=8000)},
    }

    def picks(max_level):
        songs = _songs_asked_for_none(monkeypatch, charts, max_level=max_level)
        return [(s["music_id"], s["difficulty"], s["scale"], "contender" in s) for s in songs]

    def base(music_id, difficulty):
        return round(charts[music_id][difficulty].team_free_base(), 5)

    assert picks(28)[0] == ("m1", "EXPERT", base("m1", "EXPERT"), False)
    assert picks(27) == [
        ("m2", "HARD", base("m2", "HARD"), False),
        ("m1", "HARD", base("m1", "HARD"), False),
    ]
    assert picks(15) == [
        ("m2", "NORMAL", base("m2", "NORMAL"), False),
        ("m1", "NORMAL", base("m1", "NORMAL"), False),
    ]


def test_the_chart_table_is_the_searches_library(monkeypatch):
    import leaf_inputs

    from hbuilder.domain.song_chart import ChartLibrary
    from hbuilder.errors import MissingInput

    chart = _chart(27, k=9519)
    monkeypatch.setattr(leaf_inputs, "chart_library", lambda path: ChartLibrary({"m1/EXPERT": chart}))
    assert R.chart_table() == {"m1": {"EXPERT": chart}}

    def missing(path):
        raise MissingInput("no charts")

    monkeypatch.setattr(leaf_inputs, "chart_library", missing)
    assert R.chart_table() == {}


def test_next_border():
    borders = [
        {"rank": 1, "rating": 1700},
        {"rank": 10, "rating": 1620},
        {"rank": 100, "rating": 1490},
        {"rank": 1000, "rating": 1300},
    ]
    assert R.next_border(borders, 57, 1450) == {"rank": 10, "rating": 1620, "gap": 170}
    assert R.next_border(borders, None, 1200) == {"rank": 1000, "rating": 1300, "gap": 100}
    assert R.next_border(borders, 1, 1750) is None
    assert R.next_border([], 57, 1450) is None


def test_predicted_keeps_records_and_marks_new_songs():
    current = {"m1": {"rating": 435}, "m2": {"rating": 521}, "m3": {"rating": 440}}
    p = R.predicted(current, {"m4": 600, "m2": 500})
    assert p["now"] == 1396 and p["after"] == 1561 and p["gain"] == 165
    assert p["top"] == [
        {"music_id": "m4", "rating": 600, "new": True},
        {"music_id": "m2", "rating": 521, "new": False},
        {"music_id": "m3", "rating": 440, "new": False},
    ]


class _Engine:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.released = 0

    def search(self, song, filters, **kw):
        self.calls.append((song, kw["objective"]))
        return {"ranking": self.rows[song], "seconds": 1.0}

    def release(self):
        self.released += 1


def test_each_song_rates_each_songs_best_team_by_its_max():
    rows = {
        "m1": [{"leader": "L", "members": ["a"], "best": 2_000_000.0, "song_max": 2_500_000.0}],
        "m2": [{"leader": "L", "members": ["b"], "best": 1_000_000.0, "song_max": 1_100_000.0}],
    }
    eng = _Engine(rows)
    events = []
    opts = {
        "songs": [{"music_id": "m1", "difficulty": "EXPERT"}, {"music_id": "m2", "difficulty": "HARD"}],
        "current": {"m2": {"rating": 300}},
        "objective": "max",
        "teams": 1,
        "filters": None,
    }
    out = R.run_each_song(opts, engine_for=lambda d: eng, emit=events.append)
    assert eng.released == 2
    assert sorted(eng.calls) == [("m1", "max"), ("m2", "max")]
    assert [s["rating"] for s in out["songs"]] == [500, 220]
    assert out["songs"][1]["gain"] == 0  # 220 is below the record of 300
    assert out["predicted"]["after"] == 800
    # grouped by difficulty (one engine each), EXPERT before HARD
    assert [e["song"]["music_id"] for e in events if e["type"] == "song"] == ["m1", "m2"]


class _MergedEngine:
    def __init__(self, rows):
        self.rows = rows
        self.released = 0

    def search_merged(self, filters, **kw):
        return {"rows": self.rows}

    def release(self):
        self.released += 1


@pytest.mark.parametrize("options", [{}, {"one_board": True}, {"one_board": False}])
def test_one_chart_uses_its_own_board_for_every_board_option(options):
    calls = []
    eng = _MergedEngine([])

    def engine_for(keys, cast):
        calls.append((keys, cast))
        return eng

    opts = {
        "holomem": "chr-1",
        "songs": [{"music_id": "m1", "difficulty": "HARD"}],
        "filters": None,
        "objective": "max",
    }
    R.run_one_team({**opts, **options}, engine_for=engine_for, emit=lambda e: None)
    assert calls == [(("m1/HARD",), None)]
    assert eng.released == 1


def test_one_team_says_what_each_song_adds_to_the_rating():
    """One team: each song's `gain` is what it alone adds to the holomem's rating (her three
    best songs), as "A team per song" reports it, not the distance above her record."""
    current = {"m1": {"rating": 33}, "m2": {"rating": 510}, "m3": {"rating": 572}, "m4": {"rating": 540}}
    rows = [
        {
            "leader": "L",
            "members": ["a"],
            "charts": [{"key": "m1/EXPERT", "rating": 580}, {"key": "m2/EXPERT", "rating": 500}],
        }
    ]
    opts = {
        "songs": [{"music_id": "m1", "difficulty": "EXPERT"}, {"music_id": "m2", "difficulty": "EXPERT"}],
        "current": current,
        "objective": "max",
        "one_board": False,
        "filters": None,
    }
    eng = _MergedEngine(rows)
    out = R.run_one_team(opts, engine_for=lambda keys, cast: eng, emit=lambda e: None)
    assert eng.released == 1
    m1, m2 = out["rows"][0]["charts"]
    # top three 572 + 540 + 510 = 1622; 580 pushes 510 out: +70, not 580 - 33 = 547
    assert (m1["current_rating"], m1["gain"]) == (33, 70)
    # 500 is below her record on m2 and below her top three: nothing
    assert m2["gain"] == 0


@dataclasses.dataclass(frozen=True)
class _Filters:
    leader_card: str = ""
    require: tuple = ()


class _ChartEngine:
    """`search` answers by (difficulty, pinned?): a list of (leader, members, max) rows."""

    def __init__(self, book, diff, calls):
        self.book, self.diff, self.calls = book, diff, calls

    def search(self, song, filters, **kw):
        pinned = bool(filters.require)
        self.calls.append((song, self.diff, pinned))
        rows = self.book[(song, self.diff, pinned)]
        return {
            "ranking": [
                {"leader": L, "members": list(m), "best": v * 0.95, "song_max": v} for L, m, v in rows
            ]
        }

    def served_value(self, song, leader, members, assumptions=None, objective="max", cancel=None):
        """A maxed engine's direct Max of one team (`("direct")` in the book), else None: the
        check then searches pinned to the team."""
        got = self.book.get((song, self.diff, "direct"))
        if got is not None:
            self.calls.append((song, self.diff, "direct"))
        return got

    def release(self):
        pass


def _run_checked(book, songs, current=None):
    calls, events = [], []
    opts = {"songs": songs, "current": current or {}, "objective": "max", "teams": 1, "filters": _Filters()}
    out = R.run_each_song(opts, engine_for=lambda d: _ChartEngine(book, d, calls), emit=events.append)
    return out, calls, events


def test_a_songs_other_chart_replaces_it_when_it_rates_higher():
    """Rating each: after the nominal pass, a song with a contender is probed there with its #1
    team, searched in full when the probe passes the gate, and sent again on the other chart
    when that chart's #1 rates higher, with its own difficulty and level."""
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 18},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # rating 960
        ("m1", "HARD", True): [("L", ("a",), 5_082_031)],  # the probe: 1017
        ("m1", "HARD", False): [("L", ("b",), 5_096_933)],  # 1020
    }
    out, calls, events = _run_checked(book, [song])
    s = out["songs"][0]
    assert (s["difficulty"], s["level"], s["rating"]) == ("HARD", 18, 1020)
    assert s["rows"][0]["members"] == ["b"]
    assert s["chart_check"] == {
        "difficulty": "EXPERT",
        "level": 26,
        "other": "HARD",
        "other_level": 18,
        "rating": 960,
        "searched": True,
        "better": True,
        "wins": True,
        "estimate": False,
        "gain": 1020 / 960 - 1.0,
        "probe_rating": 1017,
        "other_rating": 1020,
    }
    # the nominal chart's answer is kept for the page to go back to
    back = s["other_chart"]
    assert (back["difficulty"], back["level"], back["rating"]) == ("EXPERT", 26, 960)
    assert back["rows"][0]["members"] == ["a"] and "other_chart" not in back
    assert calls == [("m1", "EXPERT", False), ("m1", "HARD", True), ("m1", "HARD", False)]
    sent = [e["song"]["difficulty"] for e in events if e["type"] == "song"]
    assert sent == ["EXPERT", "HARD"]
    assert out["predicted"]["after"] == 1020


@pytest.mark.parametrize("other", [4_020_000, 4_000_001])
def test_any_higher_rating_moves_the_song_and_its_own_chart_is_kept(other):
    """A holomem's rating adds her songs up, so a song counts at HARD from one rating point more (800 ->
    801 as much as 800 -> 804): the one-song page's minimum has no say. A gain under it is called an
    estimate; the prediction counts what is shown, and EXPERT's whole answer is kept to go back to."""
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 18},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_000_000)],  # 800
        ("m1", "HARD", "direct"): 4_000_000,
        ("m1", "HARD", False): [("L", ("b",), other)],
    }
    out, _calls, events = _run_checked(book, [song], {"m2": {"rating": 500}})
    s = out["songs"][0]
    assert (s["difficulty"], s["other_chart"]["difficulty"]) == ("HARD", "EXPERT")
    assert (s["rating"], s["other_chart"]["rating"]) == (801 if other == 4_000_001 else 804, 800)
    assert s["chart_check"]["better"] and s["chart_check"]["wins"]
    assert s["chart_check"]["estimate"] is (other == 4_000_001)
    assert [e["song"]["difficulty"] for e in events if e["type"] == "song"] == ["EXPERT", "HARD"]
    assert out["predicted"]["after"] == 500 + s["rating"]
    assert out["current_ratings"] == {"m2": 500}


class _Chart:
    singers = ("chr-1",)


class _ScreeningEngine:
    """An engine with the team screen: `values` {(song, difficulty): what the screen says of its
    one team}, `served` what the plans make of it, `unplanned` the error its plans end in."""

    def __init__(self, diff, values, served, calls, unplanned):
        self.diff, self.values, self.served = diff, values, served
        self.calls, self.unplanned = calls, unplanned

    def screen(self, charts, filters, *, assumptions, objective, keep, cancel, told):
        self.calls.append(("screen", self.diff, tuple(charts), keep))
        if self.values is None:
            return None
        for key in charts:
            told(key)
        return {k: [(self.values[k], "L", ("a",))] for k in charts}

    def screen_first(self, charts, filters, *, assumptions, expected=False, keep, cancel, told):
        self.calls.append(("first", expected, assumptions.max_resets if assumptions else None, keep))
        if self.values is None:
            return None
        return {k: [(self.values[k], "L", ("a",))] for k in charts}

    def search_many(self, songs, filters, *, proposed=None, progress=None, **kw):
        self.calls.append(("plans" if proposed else "search", self.diff, tuple(songs)))
        for m in songs if proposed else ():
            if (m, self.diff) in self.unplanned:
                raise self.unplanned[m, self.diff]("no plan within the materials")
        for k, m in enumerate(songs):
            progress({"phase": "search", "done": k, "total": len(songs), "song": m})
        progress({"phase": "plans", "done": 1, "total": 1})
        rows = {m: self.served[m, self.diff] for m in songs}
        return [
            {"ranking": [{"leader": "L", "members": ["a"], "best": v * 0.9, "song_max": v}]}
            for v in rows.values()
        ]

    def served_value(self, song, leader, members, *_a, **_kw):
        self.calls.append(("probe", self.diff, song))
        return 1.0

    def release(self):
        self.calls.append(("release", self.diff))


def _screened(monkeypatch, values, served, *, unplanned: dict | None = None, **more):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    monkeypatch.setattr(
        R, "chart_table", lambda: {m: {"EXPERT": _Chart(), "HARD": _Chart()} for m in ("m1", "m2")}
    )
    calls, events = [], []
    songs = [
        {
            "music_id": m,
            "difficulty": "EXPERT",
            "level": 26,
            "contender": {"difficulty": "HARD", "level": 20},
        }
        for m in ("m1", "m2")
    ]
    opts = {
        "songs": songs,
        "current": {},
        "objective": "max",
        "basis": "maxed",
        "teams": 1,
        "filters": _Filters(),
        **more,
    }
    out = R.run_each_song(
        opts,
        engine_for=lambda d: _ScreeningEngine(d, values, served, calls, unplanned or {}),
        emit=events.append,
    )
    return out, calls, events


SERVED = {("m1", "EXPERT"): 4e6, ("m2", "EXPERT"): 4e6, ("m1", "HARD"): 4.1e6, ("m2", "HARD"): 3e6}


def test_the_screen_names_the_teams_of_every_song_on_both_charts(monkeypatch):
    """Every chart is screened at once, no team is searched or probed, and only the other charts that
    can rate higher by the screen are planned."""
    out, calls, events = _screened(monkeypatch, SERVED, SERVED)
    both = (("m1", "EXPERT"), ("m1", "HARD"), ("m2", "EXPERT"), ("m2", "HARD"))
    assert calls == [
        (
            "screen",
            "EXPERT",
            both,
            3,
        ),  # one row shown, as the first of three: how many more to plan is the engine's
        ("release", "EXPERT"),
        ("plans", "EXPERT", ("m1", "m2")),
        ("release", "EXPERT"),
        ("plans", "HARD", ("m1",)),
        ("release", "HARD"),
    ]
    assert [(s["difficulty"], s["rating"]) for s in out["songs"]] == [("HARD", 820), ("EXPERT", 800)]
    # each song is told once, as the screen reaches it, then the plans, then the other charts
    seen = [(e["stage"], e.get("sub"), e.get("song")) for e in events if e["type"] == "progress"]
    assert seen == [
        ("songs", None, "m1"),
        ("songs", None, "m2"),
        ("songs", "materials", None),
        ("charts", "search", "m1"),
        ("charts", "materials", None),
        ("charts", None, "m1"),
        ("charts", None, "m2"),
    ]


def test_the_other_chart_is_planned_when_the_screen_leaves_it_within_its_error(monkeypatch):
    """The screen is not exact: a chart it leaves just below still gets its plans; one further below
    does not."""
    for short, planned in ((R.chart_check.SCREENED_GAP / 2, True), (R.chart_check.SCREENED_GAP * 2, False)):
        values = {**SERVED, ("m1", "HARD"): 4e6 * (1 - short)}
        _out, calls, _events = _screened(monkeypatch, values, SERVED)
        assert (("plans", "HARD", ("m1",)) in calls) is planned


def test_a_team_without_a_plan_sends_its_songs_to_the_search(monkeypatch, capsys):
    import ondemand

    out, calls, _events = _screened(
        monkeypatch, SERVED, SERVED, unplanned={("m2", "EXPERT"): ondemand.Unplanned}
    )
    at = calls.index(("plans", "EXPERT", ("m1", "m2")))
    assert calls[at + 1] == ("search", "EXPERT", ("m1", "m2"))
    assert calls.count(("release", "EXPERT")) == 2  # one for the screen, one for the songs
    assert [s["rating"] for s in out["songs"]] == [820, 800]
    assert "without the team screen" in capsys.readouterr().err


def test_an_error_in_the_plans_of_the_screens_teams_is_not_taken_for_no_plan(monkeypatch):
    with pytest.raises(KeyError, match="no plan within the materials"):
        _screened(monkeypatch, SERVED, SERVED, unplanned={("m2", "EXPERT"): KeyError})


def test_a_run_the_screen_does_not_cover_goes_as_before(monkeypatch):
    """By the expected score on the maxed account the screen is not even asked; asked and with no answer
    (no kernel, a card it cannot read), the engine searches and the other charts are probed."""
    _out, calls, _events = _screened(monkeypatch, SERVED, SERVED, objective="expected")
    assert [c[0] for c in calls[:2]] == ["search", "release"]
    assert [c[1:] for c in calls if c[0] == "probe"] == [("HARD", "m1"), ("HARD", "m2")]
    _out, calls, _events = _screened(monkeypatch, None, SERVED)
    assert [c[0] for c in calls[:4]] == ["screen", "release", "search", "release"]
    assert [c[1:] for c in calls if c[0] == "probe"] == [("HARD", "m1"), ("HARD", "m2")]


def _asked(monkeypatch, *, values: dict | None | str = "by song", songs: int = 7, **more):
    """`(songs searched, whether the screen's teams come with them, what the screen was asked)`: seven
    songs of hers, the last the best by the screen and only on its other chart."""
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    ids = [f"m{k}" for k in range(1, songs + 1)]
    monkeypatch.setattr(R, "chart_table", lambda: {m: {"EXPERT": _Chart(), "HARD": _Chart()} for m in ids})
    if values == "by song":
        values = {(m, d): 1e6 + k for k, m in enumerate(ids) for d in ("EXPERT", "HARD")}
        values[ids[-1], "EXPERT"] = 1.0
    calls: list = []
    hers = [{"music_id": m, "difficulty": "EXPERT", "level": 26} for m in ids]
    for s in hers:
        s["contender"] = {"difficulty": "HARD", "level": 20}
    plan = {"basis": "account", "objective": "expected", "teams": 3, "filters": _Filters(), "mode": "each"}
    opts = {**plan, "songs": hers, "picked": False, **more}
    got, teams = R.songs_to_search(
        opts, lambda d: _ScreeningEngine(d, values, {}, calls, {}), lambda _e: None, None
    )
    assert [c for c in calls if c[0] == "release"] == [("release", "EXPERT")] * (len(calls) // 2)
    return [s["music_id"] for s in got], teams is not None, [c for c in calls if c[0] != "release"]


def _plan(**more):
    import ondemand

    return ondemand.Assumptions(boards="plan", **more)


ALL, FIRST = [f"m{k}" for k in range(1, 8)], [f"m{k}" for k in range(1, 6)]
BY_SCREEN = ["m3", "m4", "m5", "m6", "m7"]


def test_every_song_is_searched_where_the_screens_teams_are_planned(monkeypatch):
    free = _asked(monkeypatch, assumptions=_plan())
    assert free == (ALL, True, [("first", True, None, plan_cut.SCREENED_MORE.first)])
    songs, teams, calls = _asked(monkeypatch, assumptions=_plan(), objective="max")
    assert (songs, teams) == (ALL, True) and [c[0] for c in calls] == ["screen"]


def test_elsewhere_the_first_songs_by_the_screen_are_searched_whole(monkeypatch):
    """The same ones for every such run: each song's best chart by the Max with the resets free, its
    other chart as well. They keep the order they came in, which decides the song one team's common
    boards are planned for: the screen choosing the same songs changes nothing."""
    order = [("first", False, None, 1)]
    a = _plan(max_resets=20)
    assert _asked(monkeypatch, assumptions=a) == (BY_SCREEN, False, order)
    assert _asked(monkeypatch, assumptions=a, objective="max") == (BY_SCREEN, False, order)
    assert _asked(monkeypatch, assumptions=a, mode="one") == (BY_SCREEN, False, order)
    assert _asked(monkeypatch, assumptions=_plan(), mode="one", objective="max") == (BY_SCREEN, False, order)
    # with no more songs than those, there is nothing to choose
    assert _asked(monkeypatch, assumptions=a, songs=5) == (FIRST, False, [])


def test_without_the_screen_the_first_songs_by_their_charts_are_searched(monkeypatch):
    """What was not compared is not asked; a screen with no answer (no kernel, a card it cannot read)
    is asked once, whichever way it was asked."""
    assert _asked(monkeypatch, assumptions=_plan(no_refund=True)) == (FIRST, False, [])
    for more in ({"assumptions": _plan()}, {"assumptions": _plan(max_resets=20)}):
        songs, teams, calls = _asked(monkeypatch, values=None, **more)
        assert (songs, teams, len(calls)) == (FIRST, False, 1)
    monkeypatch.setattr(R, "chart_table", dict)
    songs = [{"music_id": m, "difficulty": "EXPERT"} for m in ALL]
    got = R.songs_to_search({"songs": songs, "picked": False, "objective": "max"}, None, None, None)
    assert got == (songs[:5], None)


def test_the_songs_ticked_by_hand_are_the_ones_searched(monkeypatch):
    """All of them, in their order, whatever the screen would say; it still names their teams."""
    a = _plan(max_resets=20)
    assert _asked(monkeypatch, assumptions=a, picked=True) == (ALL, False, [])
    assert _asked(monkeypatch, assumptions=_plan(no_refund=True), picked=True) == (ALL, False, [])
    assert _asked(monkeypatch, assumptions=_plan(), picked=True)[:2] == (ALL, True)


def test_the_number_told_beforehand_is_the_number_searched(monkeypatch):
    """`searched`, what the page asks before a run, against what the run then does, with the screen and
    without it."""
    plans = [_plan(), _plan(max_resets=20), _plan(no_refund=True), _plan(max_resets=20, infinite=True), None]
    for a, mode, objective, picked, songs in itertools.product(
        plans, ("each", "one"), ("max", "expected"), (False, True), (5, 7)
    ):
        more = {"assumptions": a, "mode": mode, "objective": objective, "picked": picked, "songs": songs}
        for screen in (True, False):
            how = {} if screen else {"values": None}
            got, _teams, _calls = _asked(monkeypatch, **how, **more)
            opts = {**more, "basis": "account", "teams": 3, "songs": [{}] * songs}
            assert R.searched(opts, screen) == len(got), (more, screen)


def test_the_page_is_told_how_many_songs_a_run_searches(monkeypatch, tmp_path):
    """`POST /api/rating/songs`: the run's own options read, nothing searched. Without the screen's
    kernel, or with a card it cannot read, it is the first five; one of the maxed account's cards counts
    against the account only when it holds it."""
    import ondemand  # noqa: F401  (finds the planner's folder)
    import team_expected
    import team_screen
    from hbweb import about, config
    from hbweb import rating as route

    said: list = []
    body: dict = {"holomem": "chr-1", "owned_only": False, "chart_check": False}
    h = SimpleNamespace(read_json_body=lambda: body, reply_json=lambda code, doc: said.append((code, doc)))
    songs = [{"music_id": m, "difficulty": "EXPERT", "level": 26} for m in ALL]
    monkeypatch.setattr(R, "song_pool", lambda *_a, **_k: (songs, []))
    monkeypatch.setattr(R, "rating_doc", lambda: None)
    monkeypatch.setattr(R, "holomem_names", lambda: {"chr-1": "Sora"})
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)

    def told(**more) -> int:
        body.update(more)
        route.count_songs(h)
        code, doc = said.pop()
        assert (code, doc.get("songs")) == (200, 7), doc
        return doc["searched"]

    ids = [c["id"] for c in json.loads(config.CARDS_PATH.read_text("utf-8"))["cards"][:2]]
    monkeypatch.setattr(config, "OWNED_PATH", tmp_path / "owned.json")
    monkeypatch.setattr(about, "screens_teams", lambda: True)
    free = {"boards": "plan"}
    assert told(assumptions=free) == 7 and told(assumptions={**free, "max_resets": 10}) == 5
    assert told(assumptions=free, mode="one") == 5
    monkeypatch.setattr(team_screen, "reads", lambda cards: ids[0] not in {c.id for c in cards})
    for held, count in ((ids[1], 7), (ids[0], 5)):
        config.OWNED_PATH.write_text(json.dumps({"schema_version": "2", "owned": [held]}), "utf-8")
        assert told(assumptions=free, mode="each") == count
    monkeypatch.setattr(team_screen, "reads", lambda _cards: True)
    monkeypatch.setattr(team_expected, "reads", lambda _cards: False)  # the rates count by the expected score
    assert told(assumptions=free, objective="expected") == 5 and told(objective="max") == 7
    monkeypatch.setattr(team_expected, "reads", lambda _cards: True)
    assert told(objective="expected") == 7
    monkeypatch.setattr(about, "screens_teams", lambda: False)
    assert told(assumptions=free) == 5
    body["mode"] = "neither"
    route.count_songs(h)
    assert said == [(400, {"error": "mode must be each or one"})]


def test_a_run_names_the_songs_it_goes_on_with(monkeypatch):
    _out, _calls, events = _screened(monkeypatch, SERVED, SERVED)
    kinds = [e["type"] for e in events]
    assert [e["songs"] for e in events if e["type"] == "songs"] == [["m1", "m2"]]
    # after the screen has looked at them and before the first answer
    assert kinds.index("songs") == 2 and kinds.index("song") > 2


def test_a_probe_below_the_gate_costs_no_full_search():
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 22},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_000_000)],
        ("m1", "HARD", True): [("L", ("a",), 4_000_000 / (1 + R.chart_check.RATING_MAX_GAP) - 1)],
    }
    out, calls, events = _run_checked(book, [song])
    s = out["songs"][0]
    assert s["difficulty"] == "EXPERT" and s["chart_check"]["searched"] is False
    assert ("m1", "HARD", False) not in calls
    assert [e["song"]["difficulty"] for e in events if e["type"] == "song"] == ["EXPERT"]


def test_a_tie_keeps_the_nominal_chart_and_no_contender_no_check():
    tie = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 22},
    }
    plain = {"music_id": "m2", "difficulty": "EXPERT", "level": 27}
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_000_000)],  # 800
        ("m1", "HARD", True): [("L", ("a",), 3_999_000)],
        ("m1", "HARD", False): [("L", ("b",), 4_000_000)],  # 800 as well
        ("m2", "EXPERT", False): [("L", ("c",), 3_000_000)],
    }
    out, calls, _events = _run_checked(book, [tie, plain])
    a, b = out["songs"]
    assert a["difficulty"] == "EXPERT" and a["chart_check"]["searched"] and not a["chart_check"]["wins"]
    assert "chart_check" not in b and all(c[0] != "m2" or c[1] == "EXPERT" for c in calls)


def test_a_direct_probe_costs_no_pinned_search():
    """Where a search serves the plain develop (objective Max, maxed), the nominal #1 is scored on
    the other chart directly; a full search that beats it is served as it is."""
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 18},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m1", "HARD", "direct"): 5_082_031,  # 1017
        ("m1", "HARD", False): [("L", ("b",), 5_096_933)],  # 1020
    }
    out, calls, _events = _run_checked(book, [song])
    s = out["songs"][0]
    assert (s["difficulty"], s["rating"], s["rows"][0]["members"]) == ("HARD", 1020, ["b"])
    assert s["chart_check"]["probe_rating"] == 1017
    assert calls == [("m1", "EXPERT", False), ("m1", "HARD", "direct"), ("m1", "HARD", False)]


def test_the_other_charts_number_one_is_the_better_of_its_search_and_the_probe():
    """A full search can settle below a team already scored there: the probe's team is then
    the other chart's #1, with its own row (a direct probe has none: searched pinned for it)."""
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 18},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m1", "HARD", "direct"): 4_880_000,  # 976
        ("m1", "HARD", True): [("L", ("a",), 4_880_000)],
        ("m1", "HARD", False): [("L", ("b",), 4_845_000)],  # 969
    }
    out, calls, _events = _run_checked(book, [song])
    s = out["songs"][0]
    assert (s["difficulty"], s["rating"], s["rows"][0]["members"]) == ("HARD", 976, ["a"])
    assert s["chart_check"]["other_rating"] == 976 and s["chart_check"]["wins"]
    assert calls[-1] == ("m1", "HARD", True)


def test_the_gate_is_the_nominal_ratings_border_not_its_value():
    """Another chart changes a song only above the nominal #1's rating border (ceil to 5,000):
    a probe within the gap of the nominal value but not of that border earns no full search."""
    song = {
        "music_id": "m1",
        "difficulty": "EXPERT",
        "level": 26,
        "contender": {"difficulty": "HARD", "level": 22},
    }
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_000_001)],  # 801: the border is 4,005,000
        ("m1", "HARD", "direct"): 3_955_000,  # x 1.0125 = 4,004,437: above the value, below the border
    }
    out, calls, _events = _run_checked(book, [song])
    assert out["songs"][0]["chart_check"]["searched"] is False
    assert ("m1", "HARD", False) not in calls


class _OtherChartEngine:
    """An engine of one difficulty for "One team"'s other-chart try: `direct[leader]` is the
    team's directly scored figure, `pinned[leader]` its row from a search pinned to it."""

    def __init__(self, direct, pinned, calls):
        self.direct, self.pinned, self.calls = direct, pinned, calls

    def served_value(self, song, leader, members, assumptions=None, objective="max", cancel=None):
        self.calls.append(("direct", song, leader, objective))
        return self.direct.get(leader)

    def search(self, song, filters, **kw):
        self.calls.append(("pinned", song, filters.leader_card, kw["objective"]))
        e, m = self.pinned[filters.leader_card]
        return {
            "ranking": [
                {
                    "leader": filters.leader_card,
                    "members": list(filters.require),
                    "best": e,
                    "song_max": m,
                    "refined": 2,
                }
            ]
        }

    def release(self):
        pass


def _one_team_rows():
    # two teams on m1 (EXPERT 26, its HARD 18 a contender) and m2 (no contender), by Max
    def row(leader, m1, m2):
        return {
            "leader": leader,
            "members": [leader.lower()],
            "charts": [
                {
                    "key": "m1/EXPERT",
                    "expected": m1 * 0.9,
                    "max": m1,
                    "rating": rating.song_rating(m1),
                    "refined": True,
                },
                {
                    "key": "m2/EXPERT",
                    "expected": m2 * 0.9,
                    "max": m2,
                    "rating": rating.song_rating(m2),
                    "refined": True,
                },
            ],
        }

    return [row("A", 4_855_795, 4_961_264), row("B", 4_840_000, 4_955_000)]


def _run_one(rows, direct, pinned, *, one_board=False, songs=None):
    calls = []
    songs = songs or [
        {
            "music_id": "m1",
            "difficulty": "EXPERT",
            "level": 26,
            "contender": {"difficulty": "HARD", "level": 18},
        },
        {"music_id": "m2", "difficulty": "EXPERT", "level": 26},
    ]
    opts = {
        "holomem": "chr-1",
        "songs": songs,
        "current": {},
        "objective": "max",
        "one_board": one_board,
        "teams": 2,
        "filters": _Filters(),
    }
    out = R.run_one_team(
        opts,
        engine_for=lambda keys, cast: _MergedEngine(rows),
        emit=lambda e: None,
        other_engine_for=lambda d: _OtherChartEngine(direct, pinned, calls),
    )
    return out, calls


def test_one_team_plays_a_song_on_its_other_chart_when_the_team_rates_higher(monkeypatch):
    """One team, every song on its own board: each served team is tried on each song's other
    chart; a song it rates higher on there is played there (its pinned row's figures), the row is
    re-rated and the rows re-ranked. A team that rates no higher there keeps its nominal chart,
    with no pinned search; a song without a contender is not tried."""
    monkeypatch.setattr(R, "one_board_cast", lambda holomem, types: frozenset({"chr-1"}))
    rows = _one_team_rows()
    # A rates 972 on m1 EXPERT and 950 on its HARD; B 968 there and 1025 on HARD
    out, calls = _run_one(rows, {"A": 4_750_000, "B": 5_122_152}, {"B": (4_698_990, 5_122_152)})
    assert [c for c in calls if c[1] == "m2"] == []
    assert ("pinned", "m1", "A", "max") not in calls and ("pinned", "m1", "B", "max") in calls
    first, second = out["rows"]
    assert first["leader"] == "B" and second["leader"] == "A"
    m1 = first["charts"][0]
    assert (m1["key"], m1["difficulty"], m1["level"], m1["rating"]) == ("m1/HARD", "HARD", 18, 1025)
    assert (m1["max"], m1["expected"], m1["refined"]) == (5_122_152, 4_698_990, 2)
    assert m1["chart_check"] == {
        "difficulty": "EXPERT",
        "level": 26,
        "other": "HARD",
        "other_level": 18,
        "rating": 968,
        "other_rating": 1025,
        "wins": True,
    }
    assert first["rating"] == rating.merged_rating(
        rating.merged_value([5_122_152, 4_955_000], ["m1", "m2"], {})
    )
    assert first["predicted"]["after"] == 1025 + 991
    kept = second["charts"][0]
    assert kept["difficulty"] == "EXPERT" and kept["chart_check"]["wins"] is False
    assert kept["chart_check"]["other_rating"] == 950 and "chart_check" not in second["charts"][1]


@pytest.mark.parametrize("boards", ["as_is", "plan", None])
def test_one_setup_rates_each_songs_other_chart_on_it(monkeypatch, boards):
    """One setup for several songs: each song's other chart (within the level) goes to the same
    engine, with the boards as they are too."""
    monkeypatch.setattr(R, "one_board_cast", lambda holomem, types: frozenset({"chr-1"}))
    asked = []

    def engine_for(keys, cast):
        asked.append(keys)
        return _MergedEngine([{"leader": "L", "members": ["a"], "charts": [{"key": keys[-1], "rating": 5}]}])

    hard = {"difficulty": "HARD", "level": 18}
    songs = [
        {"music_id": "m1", "difficulty": "EXPERT", "level": 26, "title": "One", "contender": hard},
        {"music_id": "m2", "difficulty": "EXPERT", "level": 26},
    ]
    opts = {"holomem": "chr-1", "songs": songs, "objective": "max", "filters": None, "one_board": True}
    if boards:
        opts["assumptions"] = SimpleNamespace(boards=boards)
    out = R.run_one_team(opts, engine_for=engine_for, emit=lambda e: None)
    assert asked == [("m1/EXPERT", "m2/EXPERT", "m1/HARD")]
    # the row names the chart it plays
    played = out["rows"][0]["charts"][0]
    assert (played["music_id"], played["title"], played["difficulty"], played["level"]) == (
        "m1",
        "One",
        "HARD",
        18,
    )


def test_one_team_on_one_shared_board_keeps_the_nominal_charts(monkeypatch):
    """With one board for several songs the other charts are in the board's own engine: none is
    tried apart (no other-chart engine is opened)."""
    monkeypatch.setattr(R, "one_board_cast", lambda holomem, types: frozenset({"chr-1"}))
    out, calls = _run_one(_one_team_rows(), {"B": 5_122_152}, {"B": (1.0, 5_122_152)}, one_board=True)
    assert calls == [] and [r["leader"] for r in out["rows"]] == ["A", "B"]
    assert all("chart_check" not in c for r in out["rows"] for c in r["charts"])


class _PlannedEngine(_OtherChartEngine):
    """An account engine of one difficulty: `planned[leader]` is the team re-planned within the
    materials on this chart, `(expected, max, board state)` of one plan."""

    def __init__(self, planned, calls, pinned=None):
        super().__init__({}, pinned or {}, calls)
        self.planned = planned

    def planned_results(self, teams, assumptions, objective, cancel=None):
        # the teams are planned on the other chart for the run's objective, all in one batch
        self.calls.append(("batch", len(teams)))
        out = []
        for song, leader, _members in teams:
            self.calls.append(("planned", song, leader, objective))
            got = self.planned.get(leader)
            out.append(None if got is None else {"expected": got[0], "max": got[1], "board_state": got[2]})
        return out


def test_one_team_takes_the_other_charts_figures_and_board_from_one_plan():
    """With boards re-planned within the materials, a song moved to its other chart takes that
    chart's key, its figures AND its board state from the same plan of the team there; a team
    that cannot be planned there keeps its nominal chart and board."""
    rows = _one_team_rows()
    for r in rows:
        r["board_state"] = [{"chr-1": [f"E-{r['leader']}"]}, {"chr-1": ["m2"]}]
    calls: list = []
    planned = {"B": (2_885_181.0, 5_122_152.0, {"chr-1": ["H-B"]})}
    opts = {
        "holomem": "chr-1",
        "songs": [
            {
                "music_id": "m1",
                "difficulty": "EXPERT",
                "level": 26,
                "contender": {"difficulty": "HARD", "level": 18},
            },
            {"music_id": "m2", "difficulty": "EXPERT", "level": 26},
        ],
        "current": {},
        "objective": "max",
        "one_board": False,
        "teams": 2,
        "filters": _Filters(),
    }
    out = R.run_one_team(
        opts,
        engine_for=lambda keys, cast: _MergedEngine(rows),
        emit=lambda e: None,
        # A cannot be planned on HARD; a search pinned to it would rate it higher, but with no board
        other_engine_for=lambda d: _PlannedEngine(planned, calls, pinned={"A": (4_900_000.0, 5_300_000.0)}),
    )
    first, second = out["rows"]
    m1 = first["charts"][0]
    assert first["leader"] == "B"
    assert (m1["key"], m1["difficulty"], m1["expected"], m1["max"], m1["refined"]) == (
        "m1/HARD",
        "HARD",
        2_885_181.0,
        5_122_152.0,
        False,
    )
    assert first["board_state"] == [{"chr-1": ["H-B"]}, {"chr-1": ["m2"]}]
    assert ("pinned", "m1", "B", "max") not in calls  # one plan, no pinned search
    assert ("planned", "m1", "B", "max") in calls  # planned there for the Max, as ranked
    assert [c for c in calls if c[0] == "batch"] == [("batch", 2)]  # both teams' plans together
    # A: no plan on HARD, so no board to serve there: nominal chart and board
    assert second["charts"][0]["difficulty"] == "EXPERT" and second["board_state"][0] == {"chr-1": ["E-A"]}


@pytest.mark.parametrize("error", ["unfunded", "failed"])
def test_a_team_the_wallet_does_not_fund_on_the_other_chart_stays_where_it_is(error):
    """The search pinned to a team on a song's other chart finds that the wallet funds it no plan
    there: no row, for a row of "One team" and for a song's probe alike. A search that fails says so."""
    import ondemand

    class Engine(_ChartEngine):
        def served_value(self, *_a, **_kw):
            return None

        def search(self, *_a, **_kw):
            raise (ondemand.Unfunded if error == "unfunded" else KeyError)("no team could be planned")

    row = {"leader": "A", "members": ("a",), "charts": [{"music_id": "m1", "rating": 900}]}
    entry = {"music_id": "m1", "contender": {"difficulty": "HARD"}, "rows": [row]}
    opts = {"objective": "max", "filters": _Filters()}
    asks = (
        lambda: R._team_on_other_chart("m1", row, "HARD", opts, lambda d: Engine({}, d, []), None),
        lambda: R._probe(entry, row, opts, lambda d: Engine({}, d, []), None),
    )
    for ask, none in zip(asks, (None, (None, None))):
        if error == "unfunded":
            assert ask() == none
        else:
            with pytest.raises(KeyError, match="no team could be planned"):
                ask()


@pytest.mark.parametrize("found", [5_000_000, 4_500_000])
def test_a_probed_team_left_out_for_want_of_a_plan_is_said_on_its_song(found):
    """The nominal #1 scores more on the other chart than every team of its search, and the search pinned to
    it finds no plan: the run goes on, its song is answered from that search, and it carries the notice of a
    team left out, as the whole answer does."""
    import ondemand

    class Engine(_ChartEngine):
        def search(self, song, filters, **kw):
            if filters.require:
                raise ondemand.Unfunded("no team could be planned")
            return super().search(song, filters, **kw)

    song = {"music_id": "m1", "difficulty": "EXPERT", "contender": {"difficulty": "HARD", "level": 18}}
    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],
        ("m1", "HARD", "direct"): 5_082_031,
        ("m1", "HARD", False): [("L", ("b",), found)],
    }
    opts = {"songs": [song], "current": {}, "objective": "max", "teams": 1, "filters": _Filters()}
    out = R.run_each_song(opts, engine_for=lambda d: Engine(book, d, []), emit=lambda _e: None)
    (s,) = out["songs"]
    assert s["difficulty"] == ("HARD" if found == 5_000_000 else "EXPERT")
    assert s["materials_failed"] == ["L: no plan on HARD for the team scored there"]
    assert (s["partial"], out["partial"], s["chart_check"]["unserved"]) == (1, 1, True)


class _BatchEngine(_ChartEngine):
    """An engine that plans within the materials: `planned_values` answers several teams at
    once (`("planned")` in the book, by song), and `served_value` must not be asked."""

    def planned_values(self, teams, assumptions=None, objective="max", cancel=None):
        self.calls.append((tuple(song for song, _leader, _members in teams), self.diff, "batch"))
        return [self.book.get((song, self.diff, "planned")) for song, _leader, _members in teams]

    def served_value(self, song, leader, members, assumptions=None, objective="max", cancel=None):
        raise AssertionError("a batch engine's probes are planned together")


def test_an_answer_says_when_a_failure_left_teams_out_of_any_of_its_songs():
    """Each song's own answer carries it, and the whole answer their sum: the page has one notice."""
    row = {"leader": "L", "members": ["a"], "best": 2_000_000.0, "song_max": 2_500_000.0}

    class Engine(_Engine):
        def search(self, song, filters, **kw):
            lost = {"partial": 2, "materials_failed": ["x: RuntimeError: broken"] * 2} if song == "m2" else {}
            return {**super().search(song, filters, **kw), **lost}

    def answer(songs):
        opts = {"songs": [{"music_id": m, "difficulty": "EXPERT"} for m in songs], "current": {}}
        opts.update(objective="max", teams=1, filters=None)
        eng = Engine({m: [row] for m in songs})
        return R.run_each_song(opts, engine_for=lambda d: eng, emit=lambda _ev: None)

    whole, lost = answer(["m1"]), answer(["m1", "m2"])
    assert "partial" not in whole and "partial" not in whole["songs"][0]
    assert lost["partial"] == 2 and [s.get("partial") for s in lost["songs"]] == [None, 2]


def test_the_other_charts_probes_are_planned_in_one_batch():
    def song(m):
        return {
            "music_id": m,
            "difficulty": "EXPERT",
            "level": 26,
            "contender": {"difficulty": "HARD", "level": 18},
        }

    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m2", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m1", "HARD", "planned"): 5_082_031,  # 1017: within the gate, searched
        ("m2", "HARD", "planned"): 4_000_000,  # far below: no search
        ("m1", "HARD", False): [("L", ("b",), 5_096_933)],  # 1020
    }
    calls, events = [], []
    opts = {"songs": [song("m1"), song("m2")], "current": {}, "objective": "max", "teams": 1}
    opts["filters"] = _Filters()
    out = R.run_each_song(opts, engine_for=lambda d: _BatchEngine(book, d, calls), emit=events.append)
    first, second = out["songs"]
    assert (first["difficulty"], first["rating"], first["chart_check"]["probe_rating"]) == (
        "HARD",
        1020,
        1017,
    )
    assert (second["difficulty"], second["chart_check"]["searched"]) == ("EXPERT", False)
    assert second["chart_check"]["probe_rating"] == 800
    assert calls == [
        ("m1", "EXPERT", False),
        ("m2", "EXPERT", False),
        (("m1", "m2"), "HARD", "batch"),
        ("m1", "HARD", False),
    ]


def test_the_other_charts_say_their_probes_start_before_the_batch():
    """After the songs, every song's other chart is probed in ONE batch and the charts that earn
    it are searched in full: the progress says the probes of N songs start before the batch
    runs, names each other chart as its full search starts, and then each song as its check is
    settled -- never nothing until every check is done."""

    def song(m):
        return {
            "music_id": m,
            "difficulty": "EXPERT",
            "level": 26,
            "contender": {"difficulty": "HARD", "level": 18},
        }

    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m2", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m1", "HARD", "planned"): 5_082_031,  # 1017: within the gate, searched
        ("m2", "HARD", "planned"): 4_000_000,  # far below: no search
        ("m1", "HARD", False): [("L", ("b",), 5_096_933)],  # 1020
    }
    log: list = []

    def emit(e):
        if e["type"] == "progress" and e["stage"] == "charts":
            log.append(("told", e.get("sub"), e.get("song"), e["done"], e["total"]))

    opts = {"songs": [song("m1"), song("m2")], "current": {}, "objective": "max", "teams": 1}
    opts["filters"] = _Filters()
    R.run_each_song(opts, engine_for=lambda d: _BatchEngine(book, d, log), emit=emit)
    assert log == [
        ("m1", "EXPERT", False),
        ("m2", "EXPERT", False),
        ("told", "probes", None, 0, 2),
        (("m1", "m2"), "HARD", "batch"),
        ("told", "search", "m1", 0, 1),
        ("m1", "HARD", False),
        ("told", None, "m1", 0, 2),
        ("told", None, "m2", 1, 2),
    ]


class _TellingEngine(_ChartEngine):
    """An engine that searches several songs together and says where the batch is, as
    `ondemand.Engine.search_many` does: each song's search, the plans one by one, each answer."""

    def search_many(self, songs, filters, progress=None, **kw):
        told = progress or (lambda ev: None)
        for k, song in enumerate(songs):
            told({"phase": "search", "done": k, "total": len(songs), "song": song})
        for done in (1, 2, 3):
            told({"phase": "plans", "done": done, "total": 3})
        out = []
        for k, song in enumerate(songs):
            told({"phase": "answers", "done": k, "total": len(songs), "song": song})
            out.append(
                {
                    "ranking": [
                        {"leader": L, "members": list(m), "best": v * 0.95, "song_max": v}
                        for L, m, v in self.book[(song, self.diff, False)]
                    ]
                }
            )
        return out


def test_the_progress_of_songs_searched_together_advances_song_by_song():
    """The songs of one engine go through it in one batch, and none is done before its last
    step: the progress names each song as its teams are searched, counts the batch of board
    plans, and names each song again as its answer is put together -- never one event for the
    first song and then nothing until the end. An engine that tells nothing still gets the first
    song's event; the answers are the same either way."""

    def song(m, difficulty="EXPERT"):
        return {"music_id": m, "difficulty": difficulty, "level": 26}

    book = {
        (m, d, False): [("L", ("a",), 4_795_398)]
        for m in ("m1", "m2", "m3", "m4")
        for d in ("EXPERT", "HARD")
    }
    opts = {
        "songs": [song("m1"), song("m2"), song("m3"), song("m4", "HARD")],
        "current": {},
        "objective": "max",
        "teams": 1,
        "filters": _Filters(),
    }
    events: list = []
    told = R.run_each_song(opts, engine_for=lambda d: _TellingEngine(book, d, []), emit=events.append)
    progress = [
        (e.get("sub"), e.get("song"), e["done"], e["total"]) for e in events if e["type"] == "progress"
    ]
    assert progress == [
        (None, "m1", 0, 4),
        (None, "m2", 1, 4),
        (None, "m3", 2, 4),
        ("materials", None, 1, 3),
        ("materials", None, 2, 3),
        ("materials", None, 3, 3),
        ("answers", "m1", 0, 4),
        ("answers", "m2", 1, 4),
        ("answers", "m3", 2, 4),
        # the HARD engine has one song: one search, one event
        (None, "m4", 3, 4),
    ]
    # each song's own event follows the progress of its engine's batch
    kinds = [(e["type"], e.get("song", {}).get("music_id") if e["type"] == "song" else None) for e in events]
    assert [k for k in kinds if k[0] == "song"] == [("song", m) for m in ("m1", "m2", "m3", "m4")]
    assert kinds.index(("song", "m1")) > 8 and kinds[-1] == ("song", "m4")
    quiet: list = []
    silent = R.run_each_song(opts, engine_for=lambda d: _TogetherEngine(book, d, []), emit=quiet.append)
    assert [(e["song"], e["done"]) for e in quiet if e["type"] == "progress"] == [("m1", 0), ("m4", 3)]
    assert silent == told


class _TogetherEngine(_ChartEngine):
    """An engine that searches several songs together (`search_many`): the call is recorded as one."""

    def search_many(self, songs, filters, **kw):
        self.calls.append((tuple(songs), self.diff, "together"))
        return [
            {
                "ranking": [
                    {"leader": L, "members": list(m), "best": v * 0.95, "song_max": v}
                    for L, m, v in self.book[(song, self.diff, False)]
                ]
            }
            for song in songs
        ]


def test_the_songs_of_one_engine_are_searched_together():
    """Every song of a difficulty goes to its engine in ONE call, and so do the other charts that
    earn a full search; the answers are those of one search after another."""

    def song(m):
        return {
            "music_id": m,
            "difficulty": "EXPERT",
            "level": 26,
            "contender": {"difficulty": "HARD", "level": 18},
        }

    book = {
        ("m1", "EXPERT", False): [("L", ("a",), 4_795_398)],  # 960
        ("m2", "EXPERT", False): [("L", ("a",), 4_795_398)],
        ("m3", "EXPERT", False): [("L", ("a",), 4_795_398)],
        ("m1", "HARD", "direct"): 5_082_031,  # 1017: searched
        ("m2", "HARD", "direct"): 5_000_000,  # 1000: searched
        ("m3", "HARD", "direct"): 4_000_000,  # far below the gate
        ("m1", "HARD", False): [("L", ("b",), 5_096_933)],  # 1020
        ("m2", "HARD", False): [("L", ("b",), 4_700_000)],  # 940: the probe's team stays ahead
        ("m2", "HARD", True): [("L", ("a",), 5_000_000)],
    }
    songs = [song("m1"), song("m2"), song("m3")]
    opts = {"songs": songs, "current": {}, "objective": "max", "teams": 1, "filters": _Filters()}

    def run(engine):
        calls: list = []
        out = R.run_each_song(opts, engine_for=lambda d: engine(book, d, calls), emit=lambda e: None)
        return out, calls

    out, calls = run(_TogetherEngine)
    one_by_one, _calls = run(_ChartEngine)
    assert out == one_by_one
    assert [(s["difficulty"], s["rating"]) for s in out["songs"]] == [
        ("HARD", 1020),
        ("HARD", 1000),
        ("EXPERT", 960),
    ]
    assert calls[0] == (("m1", "m2", "m3"), "EXPERT", "together")
    assert (("m1", "m2"), "HARD", "together") in calls
    assert not any(c[2] is False for c in calls)  # no search of one song alone
