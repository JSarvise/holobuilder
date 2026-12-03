"""Highlight on the Event goal: a random whole song of the chapter's
Event Bonus holomems, a 170 s song's length bonus, ranked on the MEAN score
over the pool's charts. The pool, the request, the leaf context and the Event Pt."""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import chart_check
import event_mode as em
import pytest
from hbweb import basis, config, songs

from hbuilder.domain import marathon as mar


def _event():
    rows = (
        mar.MarathonBonusRow(permil=200, character_id="chr-00007"),
        mar.MarathonBonusRow(permil=200, character_id="chr-03007"),
        # a card row and a rarity row name no holomem of the pool
        mar.MarathonBonusRow(permil=500, character_id="chr-09999", card_id="card-09999-5-x"),
        mar.MarathonBonusRow(permil=100, rarity=5, bloom=5),
    )
    return mar.MarathonEvent(name="normal-008-chapter-1", rows_by_channel={mar.LIVE_CHANNEL: rows})


MUSIC = [
    {"id": "m0001", "characterIds": ["chr-00007"]},  # solo of a holomem
    {"id": "m0002", "characterIds": ["chr-01000", "chr-03007"]},  # group with one of them
    {"id": "m0003", "characterIds": ["chr-01000"]},  # nobody of the event
    {"id": "m0004", "characterIds": ["chr-09999"]},  # a CARD row's holomem only
    {"id": "m0005", "characterIds": ["chr-00007"]},  # no chart on disk
    {"id": "m0006"},  # no singers listed
]


def test_event_holomems_are_the_character_only_live_rows():
    assert em.event_holomems(_event()) == ["chr-00007", "chr-03007"]


def test_pool_takes_every_song_a_holomem_sings_and_nothing_else():
    pool, skipped = em.highlight_pool(
        ["chr-00007", "chr-03007"], MUSIC, charted={"m0001", "m0002", "m0003", "m0004"}
    )
    assert pool == ["m0001", "m0002"]  # the group song is in; m0003/m0004/m0006 out
    assert skipped == ["m0005"]  # a pool song without a chart is named


def test_pool_without_chart_listing_keeps_every_pool_song():
    pool, skipped = em.highlight_pool(["chr-00007"], MUSIC, charted=None)
    assert pool == ["m0001", "m0005"] and skipped == []


def test_pool_of_the_real_open_event_is_the_holomems_songs():
    """On the refreshed dumps: every pool song has an event holomem among its singers and
    every song with one is in the pool (or skipped for want of a chart)."""
    try:
        _raw, event, _k = em.load_event_bundle(config.EVENT_BONUS_PATH)
    except (OSError, ValueError, mar.SchemaError):
        pytest.skip("no event on disk")
    music = songs.music_rows()
    charted = set(songs.chart_note_counts("EXPERT") or ())
    hol = set(em.event_holomems(event))
    pool, skipped = em.highlight_pool(sorted(hol), music, charted)
    assert pool, "the open chapter's holomems sing no charted song"
    sings = {d["id"] for d in music if hol & set(d.get("characterIds") or ())}
    assert set(pool) | set(skipped) == sings
    assert set(pool) <= charted and not set(skipped) & charted


@dataclasses.dataclass(frozen=True)
class _Ctx:
    charts: tuple = ()
    board_per_chart: bool = False
    chart_draw: tuple | None = None


def test_the_leaf_scores_exactly_the_pool_charts_a_board_per_chart():
    library = [SimpleNamespace(music_id=m) for m in ("m0001", "m0002", "m0003")]
    ctx, charts, lost = em.highlight_context(_Ctx(charts=("solo",)), library, ["m0002", "m0001", "m0009"])
    assert [c.music_id for c in charts] == ["m0002", "m0001"]
    assert ctx.charts == charts and ctx.board_per_chart is True
    assert lost == ["m0009"]  # the non-pool m0003 never enters
    assert ctx.chart_draw is None  # no event song: the plain mean


def test_the_pool_draw_gives_the_event_songs_half_of_it():
    """The chapter's event songs among the pool: the leaf weights its charts with them
    (`RefineContext.chart_draw`), and the payload's weights add up to 1."""
    library = [SimpleNamespace(music_id=m) for m in ("m0001", "m0002", "m0003")]
    ctx, charts, _lost = em.highlight_context(
        _Ctx(), library, ["m0001", "m0002", "m0003"], event_songs=["m0002", "m9999"]
    )
    assert ctx.chart_draw == (mar.HIGHLIGHT_EVENT_SHARE, (False, True, False))
    assert em.pool_weights(["m0001", "m0002", "m0003"], ["m0002"]) == [0.25, 0.5, 0.25]
    assert em.pool_weights(["m0001", "m0003"], ["m0002"]) == [0.5, 0.5]  # uniform
    # every song an event song: the uniform draw
    ctx, _c, _l = em.highlight_context(_Ctx(), library, ["m0002"], event_songs=["m0002"])
    assert ctx.chart_draw is None


def test_the_pools_other_charts_follow_its_own_and_share_their_draw():
    """`highlight_context` with the pool songs' other charts: they come after the pool's own, so a
    sample's indices stay the same, and a chart carries its song's flag; whether the draw is
    weighted is the pool's own matter."""
    library = [SimpleNamespace(music_id=m) for m in ("m0001", "m0002", "m0003")]
    hard = SimpleNamespace(music_id="m0002", difficulty="HARD")
    pool = ["m0001", "m0002", "m0003"]
    ctx, charts, _lost = em.highlight_context(_Ctx(), library, pool, ["m0002"], [hard])
    assert charts == tuple(library) and ctx.charts == (*library, hard)
    assert ctx.chart_draw == (mar.HIGHLIGHT_EVENT_SHARE, (False, True, False, True))
    # the song on HARD keeps its half of the draw
    flags = ctx.chart_draw[1]
    assert mar.highlight_weights([flags[k] for k in (0, 3, 2)]) == [0.25, 0.5, 0.25]
    ctx, _charts, _lost = em.highlight_context(_Ctx(), library, pool, [], [hard])
    assert ctx.chart_draw is None


def test_a_team_plays_each_pool_song_at_its_better_chart_whatever_the_gain():
    """`chart_check.best_charts`, on one team's exact figures: any gain counts, for the pool's mean adds
    the songs up; a tie, and a song with no other chart scored, stay. `worth_scoring` only screens: a
    song some team comes within the probe's gap of is scored for every team."""
    other_at = {0: 3, 2: 4}
    assert chart_check.best_charts(3, other_at, {0: 100.0, 1: 90.0, 2: 100.0, 3: 100.01, 4: 100.0}) == (
        3,
        1,
        2,
    )
    assert chart_check.best_charts(3, {}, {0: 100.0, 1: 90.0, 2: 100.0}) == (0, 1, 2)
    gate = chart_check.CHART_PROBE_GATE
    teams = [
        {0: 100.0, 3: 90.0, 2: 100.0, 4: 90.0},
        {0: 100.0, 3: 100.0 * gate, 2: 100.0, 4: 100.0 * gate - 0.1},
    ]
    assert chart_check.worth_scoring(other_at, teams) == {0: 3}
    assert chart_check.worth_scoring(other_at, []) == {}


def _hl_chart(music_id, difficulty="EXPERT"):
    return SimpleNamespace(
        music_id=music_id,
        difficulty=difficulty,
        difficulty_level=26 if difficulty == "EXPERT" else 18,
        singers=("chr-00007",),
        singer_type="solo",
        notes=[0] * 100,
    )


class _PoolWorkers:
    """A `RefinePool` whose teams are worth, on each chart, what `worth(chart)` says, plus the id of
    their leader in millionths (an order among teams). `calls` keeps the charts each batch is on."""

    calls: list = []
    worth = staticmethod(lambda chart: 100.0)

    def __init__(self, ctx, **_kw):
        self.ctx = ctx

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def _value(self, team, k):
        return self.worth(self.ctx.charts[k]) + int(team.leader.id.split("-")[1]) / 1e6

    def batch_score(self, teams, chart_indices=None, refine_activation=None, ceiling=False, max_order=False):
        self.calls.append((None if chart_indices is None else tuple(chart_indices), refine_activation))
        on = range(len(self.ctx.charts)) if chart_indices is None else chart_indices
        return [sum(self._value(t, k) for k in on) / len(on) for t in teams]

    def batch_score_per_chart(self, teams, chart_indices):
        return [[self._value(t, k) for k in chart_indices] for t in teams]

    def batch_both(self, teams, chart_indices, refine, planned, max_order=False):
        self.calls.append((tuple(chart_indices), tuple(refine)))
        return [(sum(self._value(t, k) for k in on) / len(on), 0.0) for t, on in zip(teams, chart_indices)]


def test_each_team_plays_its_own_charts_of_a_pool(monkeypatch):
    """`play_pool`: the other charts come in their own order, with songs that have none between them;
    each is held against its own song's chart, team by team, and the row's score is the draw's mean over
    the charts it plays."""
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    charts = [_hl_chart(m) for m in ("m0001", "m0002", "m0003", "m0004")]
    others = [_hl_chart(m, "HARD") for m in ("m0003", "m0001", "m0004")]
    flags = (True, False, False, False, False, True, False)  # m0001 is the event song: half of the draw
    ctx = SimpleNamespace(charts=(*charts, *others), chart_draw=(mar.HIGHLIGHT_EVENT_SHARE, flags))
    reps = [SimpleNamespace(id=f"card-0000{k}-5-x") for k in range(7)]
    # team 0 gains 0.2 % on m0001 HARD and loses 0.2 % on m0003's; team 6 the other way round; m0004's
    # HARD is far below both
    hard = {("m0001", 0): 1.002, ("m0003", 0): 0.998, ("m0001", 6): 0.998, ("m0003", 6): 1.002}
    seen = []

    class Pool:
        def __init__(self):
            self.ctx = ctx

        def batch_score_per_chart(self, teams, asked):
            seen.append((len(teams), list(asked)))
            who = [int(t.leader.id.split("-")[1]) for t in teams]
            value = lambda c, w: 1000.0 * (hard.get((c.music_id, w), 0.9) if c.difficulty == "HARD" else 1)  # noqa: E731
            return [[value(ctx.charts[k], w) for k in asked] for w in who]

    rows = [{"leader": reps[k], "members": (1, 2, 3, 4, 5), "score": 0.0} for k in (0, 6)]
    em.play_pool(rows, reps, Pool(), charts, others)
    assert [r["played"] for r in rows] == [(5, 1, 2, 3), (0, 1, 4, 3)]
    assert rows[0]["score"] == pytest.approx(0.5 * 1002 + 0.5 * 1000)
    assert rows[1]["score"] == pytest.approx(1000 + 2 / 6)
    # the screen asks for both charts of every song with two; then m0004's HARD is left out
    assert seen == [(2, [0, 2, 3, 4, 5, 6]), (2, [0, 1, 2, 3, 4, 5])]


@pytest.mark.parametrize("pool_check", [True, False])
def test_a_small_pool_with_a_song_on_hard_is_searched_scored_and_served_on_it(monkeypatch, pool_check):
    """The whole run on a pool under the sample's size: HIGHLIGHT_RESCORE teams are handed on (not the
    head a one-song search shows), scored and refined on the charts played, and the answer's pool
    names them. Without the check every song stays on its own chart, as before."""
    import threading

    import leaf_inputs
    import ondemand

    import hbuilder.domain.team as team_mod
    from hbuilder.solver import members_first, parallel_refine

    songs = [f"m000{k}" for k in range(1, 6)]
    hard = _hl_chart("m0003", "HARD")

    class Library:
        def at(self, _difficulty):
            return [_hl_chart(m) for m in songs]

        def contender(self, music_id, _difficulty, _max_level):
            return hard if music_id == "m0003" else None

    cards = [
        SimpleNamespace(id=f"card-0000{k}-5-x", member=f"M{k}", costume_name="c", type="t", rarity="5")
        for k in range(1, 8)
    ]
    built = {
        "ctx": _Ctx(),
        "proxy": cards[0],
        "chart": _hl_chart("m0001"),
        "reps": cards,
        "by_id": {c.id: c for c in cards},
        "dominated": [],
    }
    asked = {}

    def search_event(**kw):
        asked["top"] = kw["top"]
        rows = [
            {
                "leader": leader,
                "members": (0, 1, 2, 3, 4),
                "score": 100.0,
                "live_permil": 0,
                "song_permil": 0,
                "objective": 1.0,
                "source": "event_search",
                "status": "searched",
            }
            for leader in cards[5:]
        ]
        return {"rows": rows, "best_score": 100.0, "bound": {}, "stats": {"event_search": {}}}

    _PoolWorkers.calls = []
    monkeypatch.setattr(_PoolWorkers, "worth", staticmethod(lambda c: 110.0 if c is hard else 100.0))
    monkeypatch.setattr(leaf_inputs, "leaf_inputs", lambda *_a: built)
    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    monkeypatch.setattr(leaf_inputs, "chart_library", lambda _path: Library())
    monkeypatch.setattr(ondemand, "with_play", lambda ctx, _play: ctx)
    monkeypatch.setattr(ondemand, "shared_pool", lambda _workers: None)
    monkeypatch.setattr(parallel_refine, "RefinePool", _PoolWorkers)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(
        members_first,
        "score_sets",
        lambda leader, reps, sets, batch: batch(
            [SimpleNamespace(leader=leader, members=tuple(reps[i] for i in s)) for s in sets]
        ),
    )
    monkeypatch.setattr(mar, "card_bonus_table", lambda *_a, **_kw: ((0, 0),))
    monkeypatch.setattr(em, "search_event", search_event)
    opts = {
        **em.parse_event_body({"song": "highlight", "basis": "maxed", "top": 5}),
        "difficulty": "EXPERT",
        "max_level": None,
        "pool_check": pool_check,
    }
    out = em.run_account_search(
        opts,
        emit=lambda _ev: None,
        cancel=threading.Event(),
        event=_event(),
        collection={},
        song_info={
            "music_rows": [{"id": m, "characterIds": ["chr-00007"]} for m in songs],
            "charted": set(songs),
            "titles": {},
            "singers": {},
        },
        workers=1,
    )
    played = [(s["music_id"], s["difficulty"]) for s in out["highlight"]["pool"]]
    assert [m for m, _d in played] == songs
    # the pool names each song's own chart, and the other one a served row plays it at
    assert {d for _m, d in played} == {"EXPERT"}
    assert [s.get("other") for s in out["highlight"]["pool"]] == [
        {"difficulty": "HARD", "level": 18} if pool_check and m == "m0003" else None for m in songs
    ]
    assert [r.get("pool_charts") for r in out["rows"]] == [{"m0003": "HARD"} if pool_check else None] * 2
    # the pool's mean: four songs at 100 and m0003 at 110, or five at 100
    assert [r["score"] for r in out["rows"]] == [102 if pool_check else 100] * 2
    assert asked["top"] == (em.HIGHLIGHT_RESCORE if pool_check else 5)
    # the refinement: each row on the charts it plays, and on the songs' own; without the check, on all
    mine, own = (0, 1, 5, 3, 4), (0, 1, 2, 3, 4)
    assert _PoolWorkers.calls[-1] == (((mine, mine, own, own), (1, 1, 1, 1)) if pool_check else (None, True))


def test_the_whole_pools_detail_reads_the_chart_an_entry_names(monkeypatch):
    """`row_detail._pool_songs`: "<music>/HARD" is that song's HARD chart, never its own one, and a
    chart that is not there leaves the song out; the others are the pool's."""
    import leaf_inputs
    import row_detail

    class Library:
        def __init__(self, path):
            self.path = path

        def at(self, difficulty):
            assert self.path == difficulty
            return [_hl_chart(m) for m in ("m0001", "m0002", "m0003")]

        def up_to(self, _level):
            return [_hl_chart(m) for m in ("m0001", "m0002")]

        def get(self, music_id, difficulty):
            return _hl_chart(music_id, difficulty) if music_id == "m0002" else None

    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    monkeypatch.setattr(leaf_inputs, "chart_library", Library)
    for level in (None, 27):
        songs, charts = row_detail._pool_songs(["m0001", "m0002/HARD", "m0003/HARD"], "EXPERT", level)
        assert songs == ["m0001", "m0002", "m0003"]
        assert {m: c.difficulty for m, c in charts.items()} == {"m0001": "EXPERT", "m0002": "HARD"}
    songs, charts = row_detail._pool_songs(["m0001", "m0002"], "EXPERT", None)
    assert {m: charts[m].difficulty for m in songs} == {"m0001": "EXPERT", "m0002": "EXPERT"}


def test_the_team_file_signs_the_chart_a_pool_song_is_played_at(monkeypatch):
    import hbteam
    import leaf_inputs

    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    monkeypatch.setattr(
        leaf_inputs, "chart_digests", lambda path, d: {m: f"{path}:{d}:{m}" for m in ("m0001", "m0002")}
    )
    info = hbteam.game_info({"difficulty": "EXPERT", "pool": ["m0001", "m0002/HARD"]})
    assert info["charts"] == {"m0001": "EXPERT:EXPERT:m0001", "m0002/HARD": "HARD:HARD:m0002"}


def test_a_pool_without_readable_other_charts_is_scored_on_its_own(monkeypatch):
    import leaf_inputs

    def missing(_path):
        raise OSError("charts_all.json")

    monkeypatch.setattr(leaf_inputs, "chart_library", missing)
    assert em.pool_contenders([SimpleNamespace(music_id="m0001", difficulty="EXPERT")], 30) == []

    class Library:
        def contender(self, music_id, difficulty, max_level):
            assert (difficulty, max_level) == ("EXPERT", 30)
            return f"{music_id}/HARD" if music_id == "m0002" else None

    monkeypatch.setattr(leaf_inputs, "chart_library", lambda _path: Library())
    pool = [SimpleNamespace(music_id=m, difficulty="EXPERT") for m in ("m0001", "m0002")]
    assert em.pool_contenders(pool, 30) == ["m0002/HARD"]


def test_a_refined_row_keeps_the_charts_of_its_higher_value(monkeypatch):
    """A row that plays a song at its other chart is refined on both sets: the choice is the one that
    holds on the board the row is served on."""
    import hbuilder.domain.team as team_mod

    monkeypatch.setattr(team_mod, "Team", lambda leader, members: (leader, members))
    own, swapped = (0, 1), (0, 3)
    worth = {("A", swapped): 2.0, ("A", own): 2.5, ("B", swapped): 3.0, ("B", own): 2.5, ("C", own): 1.5}

    class Pool:
        def batch_both(self, teams, charts, refine, planned):
            assert set(refine) == {1} and set(planned) == {None}
            return [(worth[(t[0], on)], 9.0) for t, on in zip(teams, charts)]

    rows = [
        {"leader": leader, "members": (0,), "score": 1.0, "objective": 1.0, "played": on}
        for leader, on in (("A", swapped), ("B", swapped), ("C", own))
    ]
    reps = [SimpleNamespace(id="c0")]
    out = em._refine_rows(rows, reps, [(0, 0)], "event_song", Pool(), 3, own_charts=own)
    assert [(r["leader"], r["score"], r["played"]) for r in out] == [
        ("B", 3.0, swapped),
        ("A", 2.5, own),
        ("C", 1.5, own),
    ]


def test_the_highlight_sample_holds_both_groups_by_their_share():
    """The search's sample of a large pool keeps event songs and the rest, half the slots
    each (`highlight_sample`); without event songs it is the plain sample."""
    import two_stage

    charts = [
        SimpleNamespace(music_id=f"m{k:04d}", notes=[0] * (100 + k), singer_type="solo" if k % 3 else "group")
        for k in range(23)
    ]
    events = [c.music_id for c in charts[:6]]
    got = em.highlight_sample(charts, events, 6)
    assert len(got) == 6
    assert sum(c.music_id in events for c in got) == 3
    assert [c.music_id for c in got] == sorted(c.music_id for c in got)  # pool order
    assert em.highlight_sample(charts, [], 6) == two_stage.chart_sample(charts, 6)
    # one event song: it is always in
    got = em.highlight_sample(charts, ["m0010"], 6)
    assert "m0010" in [c.music_id for c in got] and len(got) == 6


@pytest.mark.parametrize("song", ["highlight", "Highlight", " HIGHLIGHT "])
def test_body_takes_highlight(song):
    opts = em.parse_event_body({"song": song})
    assert opts["song"] == em.HIGHLIGHT and opts["objective"] == "event_points"


def test_body_refuses_event_song_score_with_highlight():
    with pytest.raises(
        em.EventRequestError, match="Highlight ranks by Event Points, or by the MULTI SCORE contribution"
    ):
        em.parse_event_body({"song": "highlight", "objective": "event_song"})


def test_highlight_bonus_is_a_170_s_songs_length_bonus():
    # result screens: "Highlight Bonus +42%" at 4 and 10 boosts, +50 % at 3;
    # +54 % at 1 boost is a player's report. 169 s gives the same at every boost count.
    for sec in (em.HIGHLIGHT_SECONDS, 169):
        assert [em.length_permil_estimate(sec, b) for b in (1, 2, 3, 4, 10)] == [1540, 1500, 1500, 1420, 1420]


def test_highlight_event_points_use_the_highlight_bonus_not_the_song_length():
    card = SimpleNamespace(id="card-00007-5-x", member="A", costume_name="c", type="t", rarity="5")
    reps = [card] * 6
    r = {
        "leader": card,
        "members": (0, 1, 2, 3, 4),
        "score": 1_840_400.4,
        "live_permil": 1380,
        "song_permil": 0,
        "objective": 0.0,
        "source": "event_search",
    }
    row = em.row_payload(
        1,
        r,
        reps=reps,
        bonus_of=lambda c: (276, 0),
        card_state=lambda _i: {},
        boosts=3,
        length_permil=em.length_permil_estimate(em.HIGHLIGHT_SECONDS, 3),
        holopass=True,
    )
    assert row["event_points"] == mar.event_points(
        1_840_400, 1380, boosts=3, length_permil=1500, holopass=True
    )
    assert row["event_points"] != mar.event_points(
        1_840_400, 1380, boosts=3, length_permil=1480, holopass=True
    )


def test_mean_over_the_pool_ranks_the_teams():
    """The objective is f(mean score): a team strong on one pool song but weak on the
    rest loses to a steadier team with the same E -- what the search maximises."""
    per_chart = {"steady": [1_500_000, 1_500_000, 1_500_000], "spiky": [2_400_000, 1_000_000, 900_000]}

    def value(name):
        mean = sum(per_chart[name]) / len(per_chart[name])
        return mar.event_objective(mean, objective="event_points", live_permil=1000, song_permil=0)

    assert value("steady") > value("spiky")


def test_event_run_route_takes_highlight_and_refuses_its_song_score(monkeypatch):
    """The route parses Highlight without asking for a chart of a song called 'highlight'."""
    body = {"song": "highlight", "objective": "event_points", "difficulty": "HARD"}
    opts = em.parse_event_body(body)
    assert basis.parse_difficulty(body, "") == "HARD"
    assert json.dumps(opts)  # the job echoes its opts
