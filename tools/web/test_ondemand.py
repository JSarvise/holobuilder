"""The optimiser on demand: `POST /api/search` and its job (`server.run_search_job`)
and the request parsing of `ondemand.py`. No leaf, no pool, no writes: the job
runs on a stub engine. The search itself is held in `test_joint_search.py`.

    python -m pytest tools/web/test_ondemand.py
"""

from __future__ import annotations

import dataclasses
import json
import queue
import subprocess
import sys
import zlib

import chart_check as CC
import ondemand
import plan_cut
import pytest
import search_steps
from hbweb import config, jobs
from plan_cut import Cut

# the account's own files (gitignored): absent on a fresh checkout
_ACCOUNT = all(
    (config.REPO_ROOT / p).exists()
    for p in (
        "data/owned.json",
        "state/collection.json",
        "tools/recon/proxy/dumps/board_state.json",
        "tools/recon/proxy/dumps/holodori/main_Poster.json",
    )
)
needs_account = pytest.mark.skipif(not _ACCOUNT, reason="needs the account's data (gitignored)")


def test_the_optimiser_is_importable_before_anything_puts_the_kernels_on_the_path():
    """`ondemand` imports the joint search, whose screen is loaded from tools/web/kernel. Imported
    first in a fresh interpreter, with only tools/web and src on the path, each finds that
    folder by itself: a test file collected before any other that happened to add it does not
    depend on the order the files are given in."""
    web = config.REPO_ROOT / "tools" / "web"
    for module in ("joint_search", "ondemand"):
        code = (
            f"import sys; sys.path[:0] = [{str(web)!r}, {str(config.REPO_ROOT / 'src')!r}]; "
            f"import {module}; import surrogate"
        )
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
        assert done.returncode == 0, f"{module}: {done.stderr[-600:]}"


def test_songs_searched_together_say_where_the_batch_is(monkeypatch):
    """`Engine.search_many` runs every song's board plans in one batch, so no song is done before
    the last step: it says which song's teams are being searched, counts the plans as they come
    back, and says which song's answer is being put together. The answers are the same with
    and without a listener, in the songs' order; a song with no plans answers at once."""
    from types import SimpleNamespace

    import materials_plan

    def steps(song, filters=None, **kw):
        if song != "plain":
            yield f"plans of {song}"
        return {"song": song}

    ran: list = []

    def run_funnels(pool, funnels, cancel=None, progress=None):
        ran.append(list(funnels))
        for done in (1, 2, 3):
            if progress is not None:
                progress(done, 3)

    monkeypatch.setattr(materials_plan, "run_funnels", run_funnels)
    engine = SimpleNamespace(pool=None, _search_steps=steps)
    songs = ["m1", "plain", "m3"]
    told: list = []
    answers = ondemand.Engine.search_many(engine, songs, None, progress=told.append, objective="expected")
    assert answers == [{"song": s} for s in songs]
    assert told == [
        {"phase": "search", "done": 0, "total": 3, "song": "m1"},
        {"phase": "search", "done": 1, "total": 3, "song": "plain"},
        {"phase": "search", "done": 2, "total": 3, "song": "m3"},
        {"phase": "plans", "done": 1, "total": 3},
        {"phase": "plans", "done": 2, "total": 3},
        {"phase": "plans", "done": 3, "total": 3},
        {"phase": "answers", "done": 0, "total": 2, "song": "m1"},
        {"phase": "answers", "done": 1, "total": 2, "song": "m3"},
    ]
    assert ran == [["plans of m1", "plans of m3"]]
    assert ondemand.Engine.search_many(engine, songs, None, objective="expected") == answers


def _drain(job) -> list[dict]:
    out = []
    while True:
        try:
            out.append(job.events.get_nowait())
        except queue.Empty:
            return out


class _Stub:
    def __init__(self, raise_=None):
        self.raise_ = raise_
        self.calls = []

    def search(self, song, filters, *, emit, cancel, top, objective, screened=False):
        self.calls.append((song, filters, top))
        self.objective, self.screened = objective, screened
        if self.raise_:
            raise self.raise_
        emit(
            {
                "type": "progress",
                "stage": "search",
                "round": 1,
                "evaluated": 10,
                "best_so_far": {"value": 123.0, "metric": "song_est"},
            }
        )
        return {"scope": "song", "song": song, "ranking": [], "on_demand": True}


def _opts(**kw):
    base = {
        "song": "m0342",
        "basis": "account",
        "difficulty": "EXPERT",
        "top": 50,
        "filters": ondemand.Filters(),
        # `search.start_search` always states it
        "objective": "expected",
    }
    base.update(kw)
    return base


def test_job_emits_plan_progress_result_end():
    stub = _Stub()
    job = jobs.Job(job_id="s1")
    jobs.run_search_job(job, _opts(), engine_for=lambda b, d: stub)
    events = _drain(job)
    assert [e["type"] for e in events] == ["plan", "stage", "stage", "stage", "progress", "result", "end"]
    # the account load is its own stage (the page shows "Loading your account"), then the search
    assert [(e["stage"], e["state"]) for e in events[1:4]] == [
        ("build", "active"),
        ("build", "done"),
        ("search", "active"),
    ]
    assert events[4]["best_so_far"]["value"] == 123.0  # JobProgress passes it on
    assert events[5]["payload"]["on_demand"] is True
    assert stub.calls[0][0] == "m0342"


def test_job_reports_cancel_and_a_filter_error_as_events():
    job = jobs.Job(job_id="s2")
    jobs.run_search_job(job, _opts(), engine_for=lambda b, d: _Stub(ondemand.Cancelled()))
    assert [e["type"] for e in _drain(job)] == ["plan", "stage", "stage", "stage", "cancelled", "end"]
    job = jobs.Job(job_id="s3")
    jobs.run_search_job(job, _opts(), engine_for=lambda b, d: _Stub(KeyError("no card matches")))
    events = _drain(job)
    assert [e["type"] for e in events] == ["plan", "stage", "stage", "stage", "error", "end"]
    assert events[4]["message"] == "no card matches"


def test_one_search_reports_its_rounds_with_no_start_count():
    events = []
    rounds = ondemand.SearchRounds(events.append)
    rounds({"round": 0, "pairs": 500, "best": None})
    rounds({"round": 1, "pairs": 1700, "best": 2_100_000.0})
    assert events == [
        {"type": "progress", "stage": "search", "round": 0, "evaluated": 500, "best_so_far": None},
        {
            "type": "progress",
            "stage": "search",
            "round": 1,
            "evaluated": 1700,
            "best_so_far": {"value": 2_100_000.0, "metric": "song_est"},
        },
    ]
    ondemand.SearchRounds(None)({"round": 0, "pairs": 1, "best": None})  # no listener: nothing


def test_merged_searches_say_which_one_runs_and_keep_counting_teams():
    """In general on a maxed account the answer merges two searches; each numbers its rounds
    and its teams from zero. The events name the search (`start` of `starts`) and count the
    teams of both, so the page does not show the same search starting over."""
    events = []
    rounds = ondemand.SearchRounds(events.append, starts=2)
    rounds({"round": 0, "pairs": 400, "best": 3.0})
    rounds({"round": 2, "pairs": 9000, "best": 5.0})
    rounds.next_start()
    rounds({"round": 0, "pairs": 300, "best": 4.0})
    rounds({"round": 1, "pairs": 2500, "best": 4.5})
    assert [(e["start"], e["starts"], e["round"], e["evaluated"]) for e in events] == [
        (1, 2, 0, 400),
        (1, 2, 2, 9000),
        (2, 2, 0, 9300),
        (2, 2, 1, 11500),
    ]
    assert [e["best_so_far"]["value"] for e in events] == [3.0, 5.0, 4.0, 4.5]


def test_parse_filters_reads_lists_and_comma_strings():
    f = ondemand.parse_filters(
        {"leader_member": "Takane Lui", "require": "a,b", "exclude": ["c"], "no_leader_overlap": 1}
    )
    assert f == ondemand.Filters(
        leader_member="Takane Lui", require=("a", "b"), exclude=("c",), no_leader_overlap=True
    )
    assert ondemand.parse_filters({}) == ondemand.Filters()
    assert (
        f.key()
        == ondemand.parse_filters(
            {"leader_member": "Takane Lui", "require": ["b", "a"], "exclude": "c", "no_leader_overlap": True}
        ).key()
    )


# --- the engine on a fake leaf ---------------------------------------------------
import random  # noqa: E402
import shutil  # noqa: E402
import threading  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402


def _fake_engine(n_cards: int = 14, n_charts: int = 9):
    rng = random.Random(3)
    reps = [
        SimpleNamespace(
            id=f"card-{i:05d}-5-uniq-{i:04d}-00",
            member=f"Chr{i % 11}",
            costume_name=f"Outfit{i}",
            type=rng.choice(["Cute", "Cool"]),
            generations=frozenset([rng.choice(["A", "B"])]),
            w=rng.uniform(1, 2),
        )
        for i in range(n_cards)
    ]
    charts = [
        SimpleNamespace(
            music_id=f"m{k:04d}",
            difficulty="EXPERT",
            singers=(),
            singer_type=None,
            notes=[0] * (100 + 10 * k),
        )
        for k in range(n_charts)
    ]
    calls = []

    class Pool:
        # a pool of one worker: a task dispatched to it runs in this process (`materials_plan.
        # dispatch`); the stand-in has no leaf, so a row's setup keeps its own Connect deal
        _pool = None
        ctx = _by_id = _tree_for = _budget_for = None

        def batch_score(
            self, teams, chart_indices=None, refine_activation=None, ceiling=False, max_order=False
        ):
            idx = range(n_charts) if chart_indices is None else chart_indices
            calls.append((len(teams), None if chart_indices is None else tuple(chart_indices)))
            if ceiling:
                # the Max: here the teams the expectation likes least have the highest
                assert max_order
                return [20000.0 - v for v in self.batch_score(teams, chart_indices)]
            out = []
            for t in teams:
                base = sum(m.w for m in t.members) * (1.1 if t.leader.type == "Cute" else 1.0)
                plain = sum(base * 1000 * (1 + 0.01 * k) for k in idx) / len(idx)
                if refine_activation == "screen_both":
                    out.append((plain, plain + 4))  # (plain, its count screen)
                    continue
                if refine_activation == "counts_both":
                    out.append((plain, plain + 6))  # (plain, the counts chosen per chart)
                    continue
                # the search's lens adds 3, the refinement 5, its level 2 (every frequency
                # count) 8, the counts chosen per chart (In general) 6; SEARCH (a multi-chart
                # search's value, the bench's cards where they are) is the plain develop here
                out.append(
                    plain
                    + (
                        8
                        if refine_activation == 2
                        else 3
                        if refine_activation == "lens"
                        else 6
                        if refine_activation == "counts"
                        else 0
                        if refine_activation == "search"
                        else 5
                        if refine_activation
                        else 0
                    )
                )
            return out

        def batch_quick(self, teams, sample, objective):
            # `RefinePool.batch_quick`: each team's quick estimate of that mean, and its first deal
            calls.append((len(teams), "quick"))
            by_max = {"ceiling": True, "max_order": True} if objective == "max" else {}
            return [(v + 6.5, "first deal") for v in self.batch_score(teams, **by_max)]

        def batch_common(self, teams, objective, screen_charts=None, first_deals=None):
            # `RefinePool.batch_common`: each team's mean on every chart on its one common
            # setup (7 above the plain develop here), that setup and its frequency counts
            from hbuilder.solver.common_board import CommonBoard

            calls.append((len(teams), "common"))
            board = CommonBoard.of({"chr-x": ("n1",)}, {("chr-x", "s1"): "card-00000-5-uniq-0000-00"})
            by_max = {"ceiling": True, "max_order": True} if objective == "max" else {}
            values = self.batch_score(teams, **by_max)
            return [(v + 7, board, (("card-00000-5-uniq-0000-00", 2),)) for v in values]

        def batch_rating(self, teams, current, by_max, *, start_cast=None, screen=None):
            # `RefinePool.batch_rating`: each team's setup for the rating, its per-chart scores
            # the plain per-chart develop here
            from hbuilder.domain import rating
            from hbuilder.solver.common_board import CommonBoard, RatingSetup, played_charts

            calls.append((len(teams), "rating"))
            music = [c.music_id for c in charts]
            out = []
            for per in self.batch_score_per_chart(teams):
                played = played_charts(per, music)
                value = rating.merged_value(
                    [per[played[m]] for m in dict.fromkeys(music)], list(played), current
                )
                out.append(
                    RatingSetup(CommonBoard.of({}, {}), (), value, tuple(per), tuple(per), played, 1, 1, 0)
                )
            return out

        def batch_score_and_ceiling(self, teams, chart_indices, refine_activation, max_order=False):
            return [(v, v * 1.05) for v in self.batch_score(teams, chart_indices, refine_activation)]

        def batch_board_levels(self, teams, chart, max_order=False):
            return zip(*(self.batch_score_and_ceiling(teams, (chart,), level) for level in (False, True, 2)))

        def batch_both(self, teams, charts, refine, planned, max_order=False):
            # `(expectation, Max)` of each team on its board, at the order best for the Max
            calls.append((len(teams), "both_max" if max_order else "both"))
            return [(v, v * 1.05) for v in self.batch_score(teams, charts[0] if charts else None)]

        def batch_ceiling(self, teams, chart_indices, refine, planned):
            # the run if every ACTIVE fires: above the expectation, on the same board
            calls.append((len(teams), "ceiling"))
            return [v * 1.05 for v in self.batch_score(teams, chart_indices)]

        def batch_score_per_chart(
            self, teams, chart_indices=None, *, ceiling=False, refine_activation=None, max_order=False
        ):
            calls.append((len(teams), "per_chart"))
            indices = range(n_charts) if chart_indices is None else chart_indices
            return [[sum(m.w for m in t.members) * 1000 * (1 + 0.01 * k) for k in indices] for t in teams]

    eng = object.__new__(ondemand.Engine)
    eng.basis, eng.difficulty, eng.assumptions, eng.levels = "account", "EXPERT", None, None
    eng.mf = SimpleNamespace(gate_of=lambda c: None)
    eng.charts, eng.index = charts, {c.music_id: k for k, c in enumerate(charts)}
    eng.reps, eng.by_id = reps, {c.id: c for c in reps}
    eng.pool, eng.lock, eng.hints, eng.workers = Pool(), threading.Lock(), {}, 2
    eng.started_seconds, eng.closed, eng.key = 0.0, False, "k"
    eng._sample, eng._wide, eng._counts_charts = None, (), None
    eng._leader_factors, eng._factor_full, eng._setups = {}, {}, {}
    eng._others = {}

    def song_figures(rows, objective, cancel, pool=None, charts=None):
        # `Engine._song_figures`: `(expectation, Max)` per chart on the row's setup
        assert all(r["common_board"] is not None for r in rows)
        teams = [
            SimpleNamespace(leader=eng.by_id[r["leader"]], members=[eng.by_id[m] for m in r["members"]])
            for r in rows
        ]
        calls.append((len(teams), "figures"))
        by_max = {"ceiling": True, "max_order": True} if objective == "max" else {}
        return [
            [(v - 9 + k, v + 7 - 4 + k) for k in range(n_charts)] for v in Pool().batch_score(teams, **by_max)
        ]

    eng._song_figures = song_figures
    return eng, calls


def test_shared_board_keeps_the_same_rows_and_seeds_for_a_short_prefix(monkeypatch):
    from itertools import combinations

    from hbuilder.domain import team as team_mod

    def search(pool, leaders, score_pairs, **kw):
        pairs = [(0, members) for members in combinations(range(len(pool)), 5)]
        ranked = sorted(zip(score_pairs(pairs), pairs), key=lambda r: (-r[0], r[1]))
        return {"ranking": [(v, li, s) for v, (li, s) in ranked], "stats": {}}

    monkeypatch.setattr(ondemand.joint_search, "search", search)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    eng, calls = _fake_engine(n_cards=8, n_charts=2)
    eng.board_cast = frozenset({"chr-00000"})
    eng.chart_keys = tuple(f"{c.music_id}/EXPERT" for c in eng.charts)
    filters = ondemand.Filters(leader_card=eng.reps[0].id)
    short = eng.search_merged(filters, top=1, objective="max")
    short_seeds = eng.hints.copy()
    eng.hints.clear()
    long = eng.search_merged(filters, top=10, objective="max")
    assert short["rows"] == long["rows"][:1]
    # every team, once; the second search
    # asks the workers for no team the first one solved (`SETUPS_HELD`)
    asked = [n for n, what in calls if what == "rating"]
    assert asked[0] > 16 and asked[1:] == [0]
    assert short_seeds == eng.hints
    assert len(next(iter(short_seeds.values()))) == ondemand.HINTS
    assert all(r["common_board"] is not None for r in long["rows"])
    # with the boards as they are nothing is solved: the rows are the captured boards', scored
    # as they are, and carry no setup to buy
    as_is = ondemand.parse_assumptions({"boards": "as_is"})
    eng.assumptions = as_is
    calls.clear()
    kept = eng.search_merged(filters, top=3, assumptions=as_is, objective="max")
    assert not any(what == "rating" for _n, what in calls)
    assert kept["rows"] and all("common_board" not in r for r in kept["rows"])


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_a_board_a_song_deals_the_same_head_whatever_the_rows_asked_for(monkeypatch, objective):
    """One team for several songs, each on its own board: only the teams that can be in the longest
    answer get their Connect cards dealt, so a short answer is the first rows of a long one, and the
    row its deal lifts comes first."""
    from itertools import combinations

    import connect_exact

    from hbuilder.domain import team as team_mod

    def search(pool, leaders, score_pairs, **kw):
        pairs = [(0, members) for members in combinations(range(len(pool)), 5)]
        ranked = sorted(zip(score_pairs(pairs), pairs), key=lambda r: (-r[0], r[1]))
        return {"ranking": [(v, li, s) for v, (li, s) in ranked], "stats": {}}

    monkeypatch.setattr(ondemand.joint_search, "search", search)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand, "MERGED_MAX_ROWS", 3)
    monkeypatch.setattr(connect_exact, "RATING_ROWS_EXTRA", 2)
    eng, _calls = _fake_engine(n_cards=9, n_charts=2)
    eng.board_cast = None
    eng.chart_keys = tuple(f"{c.music_id}/EXPERT" for c in eng.charts)
    dealt: list = []

    def boards(teams, chart_indices, objective):
        return [(2, *(1000.0 * sum(m.w for m in t.members) + k for k in (0, 5))) for t in teams]

    def served(teams, chart_indices, objective, cancel=None):
        dealt.append([tuple(m.id for m in t.members) for t in teams])
        plain = boards(teams, chart_indices, objective)
        # the last team of the head has the deal that lifts it past all
        return [*plain[:-1], ("deal-2", plain[0][1] * 2, plain[0][2] * 2)]

    eng._best_boards, eng.served_boards = boards, served
    filters = ondemand.Filters(leader_card=eng.reps[0].id)
    short = eng.search_merged(filters, top=1, objective=objective)
    long = eng.search_merged(filters, top=3, objective=objective)
    assert [len(d) for d in dealt] == [5] * 4 and dealt[0] == dealt[2]
    assert short["rows"] == long["rows"][:1]
    assert tuple(long["rows"][0]["members"]) == dealt[0][-1]


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_one_setup_on_the_boards_as_they_are_plays_each_song_at_its_better_chart(monkeypatch, objective):
    """One setup with the boards as they are: a song with both its difficulties is played at the one
    that scores higher on those boards, so no team's rating is below the one it has without them,
    and the mean that breaks a tie is the played charts' alone."""
    from hbuilder.domain import rating
    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(
        ondemand.joint_search,
        "search",
        lambda pool, leaders, score_pairs, **kw: {"ranking": [(1.0, 0, (0, 1, 2, 3, 4))], "stats": {}},
    )
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    as_is = ondemand.parse_assumptions({"boards": "as_is"})
    figures = {"m0000/EXPERT": 4_000_000.0, "m0001/EXPERT": 3_000_000.0}
    # the first song's HARD scores higher, the second's lower
    both = {**figures, "m0000/HARD": 4_100_000.0, "m0001/HARD": 2_900_000.0}

    def run(scores):
        keys = tuple(scores)
        eng, _calls = _fake_engine(n_cards=5, n_charts=len(keys))
        eng.assumptions, eng.board_cast, eng.chart_keys = as_is, frozenset({"chr-00000"}), keys
        eng.charts = [SimpleNamespace(music_id=k.split("/")[0]) for k in keys]
        values = list(scores.values())
        monkeypatch.setattr(
            type(eng.pool),
            "batch_score_per_chart",
            lambda self, teams, at=None, **kw: [[values[i] for i in at] for _t in teams],
        )
        filters = ondemand.Filters(leader_card=eng.reps[0].id)
        return eng.search_merged(filters, top=1, assumptions=as_is, objective=objective)["rows"][0]

    alone, row = run(figures), run(both)
    assert [c["key"] for c in alone["charts"]] == ["m0000/EXPERT", "m0001/EXPERT"]
    assert [c["key"] for c in row["charts"]] == ["m0000/HARD", "m0001/EXPERT"]
    assert row["rating"] == rating.song_rating(4_100_000) + rating.song_rating(3_000_000) > alone["rating"]
    assert row["best"] == row["song_max"] == (4_100_000 + 3_000_000) / 2


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
def test_engine_song_and_general_payloads(monkeypatch):
    from hbuilder.domain import team as team_mod
    from hbuilder.solver.parallel_refine import chart_mean

    monkeypatch.setattr(ondemand, "GENERAL_SAMPLE", 3)
    monkeypatch.setattr(ondemand, "SAMPLE_TRAIN", 40)
    monkeypatch.setattr(ondemand, "GENERAL_WIDE", 5)
    monkeypatch.setattr(ondemand, "FITTED_SAMPLE", 3)
    # the fake cards are not Card instances; the engine only builds and passes teams
    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )
    eng, calls = _fake_engine()
    eng.basis = "maxed"  # a GENERAL_FITTED basis
    song = eng.search("m0002", objective="expected")
    # every row served is refined once more at level 2 (every frequency count), which here
    # always pays over level 1
    assert song["scope"] == "song" and song["ranking"][0]["refined"] == 2
    assert all(r["refined"] == 2 for r in song["ranking"])
    # every served row of a one-song search carries its ceiling (the page sorts by Max)
    assert all(r["song_max"] is not None and r["song_max"] > r["best"] - 5 for r in song["ranking"])
    assert all(c[1] in ((2,), "ceiling") for c in calls)  # only that chart
    calls.clear()
    gen = eng.search(None, objective="expected")
    assert gen["scope"] == "general" and gen["song"] is None and gen["charts"] == 9
    assert len(gen["sample"]) == 3
    assert any(c[1] is None for c in calls)  # the re-score on every chart
    assert any(
        c[1] not in (None, "per_chart") and len(c[1]) == 5 for c in calls
    )  # the climb, on the wide sample
    assert tuple(gen_sample := eng._wide)[:3] == eng._sample and len(gen_sample) == 5
    # every row carries its figures on every chart (their keys are the answer's) and the average
    # Max, the second one; the first stays the setup's own
    assert gen["chart_keys"] == [f"m{k:04d}/EXPERT" for k in range(9)] and "ranked_by" not in gen
    for r in gen["ranking"]:
        assert [len(v) for v in r["per_chart"].values()] == [9, 9]
        assert r["song_max"] == chart_mean(r["per_chart"]["max"])
    assert all("per_chart" not in r for r in gen["rows"])
    values = [r["best"] for r in gen["ranking"]]
    assert values == sorted(values, reverse=True)
    # the served number is the FULL mean (every chart), not the sample's, on ONE common
    # setup for every chart, which every served row carries (the plain mean beside it)
    by_id = eng.by_id
    top = gen["ranking"][0]
    team = SimpleNamespace(leader=by_id[top["leader"]], members=[by_id[m] for m in top["members"]])
    assert top["best_plain"] == pytest.approx(eng.pool.batch_score([team])[0])
    assert top["best"] == pytest.approx(top["best_plain"] + 7)
    assert all(r["refined"] == "common" for r in gen["ranking"])
    assert all(r["common_board"]["counts"] == {"card-00000-5-uniq-0000-00": 2} for r in gen["ranking"])
    assert top["common_board"]["team"]["chr-x"]["nodes"] == ["n1"]
    # a leader's next teams are served as `ranking` serves them: the same number, the same setup
    by_team = {(r["leader"], tuple(r["members"])): r for r in gen["ranking"]}
    alternatives = [(g["leader"], alt) for g in gen["rows"] for alt in g["alternatives"]]
    assert alternatives
    for leader, alt in alternatives:
        row = by_team[(leader, tuple(alt["members"]))]
        assert (alt["best"], alt["refined"], alt["common_board"]) == (
            row["best"],
            "common",
            row["common_board"],
        )
    assert "one common board for every song" in gen["objective"]
    # the sample was fitted on random teams scored on every chart, once: a second
    # search on the same engine fits nothing; a new engine fits the same sample
    assert any(c[1] == "per_chart" for c in calls)
    calls.clear()
    eng.search(None, objective="expected")
    assert not any(c[1] == "per_chart" for c in calls)
    again, _again_calls = _fake_engine()
    again.basis = "maxed"
    again.search(None, objective="expected")
    assert again._sample == eng._sample
    # any other basis, or a level range: the note-spread sample, nothing fitted, no climb
    for basis, levels in (("account", None), ("maxed", (25, 30))):
        other, other_calls = _fake_engine()
        other.basis, other.levels = basis, levels
        other.search(None, objective="expected")
        assert not any(c[1] == "per_chart" for c in other_calls)
        assert other._wide == () and len(other._sample) == (3 if basis == "account" else 9)


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
def test_in_general_by_the_max_searches_and_ranks_by_the_average_max(monkeypatch):
    """Sort by Max on Every song: every value the search orders by is the Max, the setups are made
    for it, the rows come by their average Max with their expectation at the same slot orders, and
    a search by the expectation after it answers as one on a new engine does."""
    from hbuilder.domain import team as team_mod
    from hbuilder.solver.parallel_refine import chart_mean

    monkeypatch.setattr(ondemand, "GENERAL_SAMPLE", 3)
    monkeypatch.setattr(ondemand, "SAMPLE_TRAIN", 40)
    monkeypatch.setattr(ondemand, "GENERAL_WIDE", 5)
    monkeypatch.setattr(ondemand, "FITTED_SAMPLE", 3)
    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )

    def engine():
        eng, _calls = _fake_engine()
        eng.basis = "maxed"
        return eng

    strip = ("seconds", "timings", "written", "seeded")
    bare = lambda doc: {k: v for k, v in doc.items() if k not in strip}  # noqa: E731
    eng = engine()
    got = eng.search(None, objective="max")
    assert got["ranked_by"] == "max" and got["scope"] == "general"
    assert got["objective"].startswith("mean Max (every Active fires) over every EXPERT chart")
    ranking = got["ranking"]
    tops = [r["song_max"] for r in ranking]
    assert tops == sorted(tops, reverse=True)
    for r in ranking:
        assert r["song_max"] == chart_mean(r["per_chart"]["max"])
        assert r["best"] == chart_mean(r["per_chart"]["expected"])
        assert r["refined"] == "common" and r["common_board"] is not None
    # the other end of the pool: the expectation's teams are not the Max's
    expected = engine().search(None, objective="expected")
    teams = lambda doc: [(r["leader"], tuple(r["members"])) for r in doc["ranking"]]  # noqa: E731
    assert teams(got)[0] not in teams(expected)
    assert all(a.get("song_max") is not None for g in got["rows"] for a in g["alternatives"])
    # asked by the expectation on the same engine: what a new one answers
    assert bare(eng.search(None, objective="expected")) == bare(expected)


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
@pytest.mark.parametrize("objective", ["expected", "max"])
def test_searches_of_one_song_share_what_they_score_and_answer_the_same(monkeypatch, objective):
    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )
    sent: list[int] = []

    def answers(scores):
        eng, _calls = _fake_engine()
        real = type(eng)._search_values if objective == "max" else type(eng.pool).batch_score
        owner, name = (type(eng), "_search_values") if objective == "max" else (type(eng.pool), "batch_score")

        def counted(self, teams, *a, **kw):
            sent[-1] += len(teams)
            return real(self, teams, *a, **kw)

        with monkeypatch.context() as m:
            m.setattr(owner, name, counted)
            out = []
            for effort in ({"max_rounds": 1, "climb_rounds": 1}, None):
                sent.append(0)
                out.append(eng.search("m0002", objective=objective, effort=effort, scores=scores))
        return [{k: v for k, v in doc.items() if k not in ("seconds", "timings", "written")} for doc in out]

    apart, held = answers(None), {}
    together = answers(held)
    assert together == apart
    first, whole, again, rest = sent
    assert again == first and rest < whole and held


def test_a_row_of_the_average_plays_each_song_at_its_better_chart():
    """`Engine._fill_general`: each song at whichever of its two charts the row is worth more on, by the
    objective and whatever the gain; the other charts none of the best rows comes near on are not
    scored on the rest, and a tie keeps the song's own chart."""
    eng = object.__new__(ondemand.Engine)
    eng.charts = [SimpleNamespace(music_id=f"m{k}", difficulty="EXPERT") for k in range(5)]
    others = [SimpleNamespace(music_id=m, difficulty="HARD", difficulty_level=26) for m in ("m1", "m2", "m4")]
    at, pool = {1: (0,), 2: (1,), 4: (2,)}, SimpleNamespace(ctx=SimpleNamespace(charts=others))
    eng._other_charts = lambda clears: (at, pool)
    asked = []

    def figures(some, objective, cancel, other=None, charts=None):
        if other is None:
            return [[(100.0, 200.0)] * 5 for _ in some]
        asked.append((len(some), None if charts is None else tuple(charts)))
        # m1 HARD: better by the expectation for the even rows, by a hair; m2 HARD: far below; m4
        # HARD: a tie by the expectation, better by the Max
        table = [[(100.001 if r["k"] % 2 == 0 else 99.5, 190.0), (80.0, 160.0), (100.0, 201.0)] for r in some]
        return table if charts is None else [[t[c] for c in charts] for t in table]

    eng._song_figures = figures
    rows = [{"k": k} for k in range(10)]
    eng._fill_general(rows, "expected", 30, False, None, None)
    assert asked == [(8, None), (2, (0, 2))]
    assert [r.get("played") for r in rows] == [{"1": "m1/HARD"} if k % 2 == 0 else None for k in range(10)]
    # a moved song: the level of the chart it is played at and its own chart's figures, on the same setup
    assert [r.get("moved") for r in rows] == [
        {"1": {"level": 26, "own": [100.0, 200.0]}} if k % 2 == 0 else None for k in range(10)
    ]
    assert rows[0]["per_chart"]["expected"] == [100.0, 100.001, 100.0, 100.0, 100.0]
    assert rows[0]["best"] == sum(rows[0]["per_chart"]["expected"]) / 5 > 100.0
    assert rows[0]["song_max"] == (200.0 * 4 + 190.0) / 5
    by_max = [{"k": k} for k in range(10)]
    eng._fill_general(by_max, "max", 30, False, None, None)
    assert all(r["played"] == {"4": "m4/HARD"} and r["song_max"] == 200.2 for r in by_max)
    assert all(r["moved"] == {"4": {"level": 26, "own": [100.0, 200.0]}} for r in by_max)
    # no level stated: every song at its own chart, and no other chart asked
    asked.clear()
    plain = [{"k": 0}]
    eng._fill_general(plain, "max", None, False, None, None)
    assert "played" not in plain[0] and "moved" not in plain[0] and not asked


def test_every_song_tries_each_chart_that_comes_near_with_the_engines_fever(monkeypatch):
    """`Engine._other_charts`: the charts tried are chosen with the fever weight the engine scores with,
    several a song in Multi Live; a row plays the one worth most to it, and only the ones a best row comes
    near on are scored on the rest."""
    import leaf_inputs

    asked = []

    class Library:
        def contenders(self, music_id, difficulty, clears, fever):
            asked.append((difficulty, clears, fever))
            names = {"m0": (), "m1": ("NORMAL", "HARD", "EASY")}[music_id] if fever else ()
            return tuple(SimpleNamespace(music_id=music_id, difficulty=d, difficulty_level=9) for d in names)

    class Pool:
        def __init__(self, ctx, **_kw):
            self.ctx = ctx

        def __enter__(self):
            return self

    monkeypatch.setattr(leaf_inputs, "charts_path", lambda difficulty: difficulty)
    monkeypatch.setattr(leaf_inputs, "chart_library", lambda _path: Library())
    monkeypatch.setattr(ondemand, "RefinePool", Pool)

    @dataclasses.dataclass
    class Ctx:
        cfg: object
        charts: tuple = ()

    def engine(fever):
        eng = object.__new__(ondemand.Engine)
        eng.charts = [SimpleNamespace(music_id=m, difficulty="EXPERT") for m in ("m0", "m1")]
        eng.pool = SimpleNamespace(ctx=Ctx(SimpleNamespace(fever_weight=fever)), shared=None)
        eng.lock, eng.workers, eng._others = threading.Lock(), 1, {}
        return eng

    assert engine(0.0)._other_charts(30) == ({}, None)
    assert asked == [("EXPERT", 30, 0.0)] * 2
    eng = engine(1.5)
    assert eng._other_charts(30)[0] == {1: (0, 1, 2)} and asked[-1] == ("EXPERT", 30, 1.5)
    scored = []

    def figures(some, objective, cancel, other=None, charts=None):
        if other is None:
            return [[(100.0, 200.0)] * 2 for _ in some]
        scored.append(charts)
        # NORMAL and EASY above EXPERT, EASY the best for the first row only; HARD far below
        table = [[(101.0, 0.0), (90.0, 0.0), (103.0 if r["k"] == 0 else 100.5, 0.0)] for r in some]
        return table if charts is None else [[t[c] for c in charts] for t in table]

    eng._song_figures = figures
    rows = [{"k": k} for k in range(ondemand.OTHER_CHART_SCREEN + 1)]
    eng._fill_general(rows, "expected", 30, False, None, None)
    assert [r["played"] for r in rows] == [{"1": "m1/EASY"}] + [{"1": "m1/NORMAL"}] * (len(rows) - 1)
    assert [r["best"] for r in rows] == [101.5] + [100.5] * (len(rows) - 1)
    assert scored == [None, [0, 2]]


def test_a_moved_song_with_a_setup_of_its_own_gains_against_its_own_chart_there():
    """`Engine._fill_general` with a setup per song: a song worth more on a setup of its own at both its
    charts is played at the better one there, and what its other chart gains is against its own chart's
    figures on that same setup, not on the row's common one."""
    eng = object.__new__(ondemand.Engine)
    eng.charts = [SimpleNamespace(music_id=f"m{k}", difficulty="EXPERT") for k in range(3)]
    others = [SimpleNamespace(music_id="m1", difficulty="HARD", difficulty_level=26)]
    eng._other_charts = lambda clears: ({1: (0,)}, SimpleNamespace(ctx=SimpleNamespace(charts=others)))

    def figures(some, objective, cancel, other=None, charts=None):
        if other is None:
            return [[(100.0, 200.0)] * 3 for _ in some]
        # m1 HARD on the common setup: above m1's own chart there
        table = [[(100.4, 200.8)] for _ in some]
        return table if charts is None else [[t[c] for c in charts] for t in table]

    def own_setups(rows, tables, objective, a, cancel, pool=None, charts=None):
        # m1 on a setup of its own: its own chart, and its HARD chart higher still
        return [{1: (100.5, 201.0)} if pool is None else {0: (101.0, 202.0)} for _ in rows]

    eng._song_figures = figures
    eng._own_setups = own_setups
    rows = [{"k": 0, "common_board": {}}]
    eng._fill_general(rows, "expected", 30, True, None, None)
    assert rows[0]["played"] == {"1": "m1/HARD"}
    assert rows[0]["moved"] == {"1": {"level": 26, "own": [100.5, 201.0]}}
    assert rows[0]["per_chart"]["expected"][1] == 101.0


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
def test_in_general_no_team_is_scored_twice_on_a_sample_and_the_answer_is_the_same(monkeypatch):
    """`REQUEST_MEMO`: In general the second start and the settle ask again for teams the first
    start and the climb scored; those come from the request's record, never from the workers
    again, and the answer is the one scoring them again gives. The leader factors' reference
    teams are scored on every chart once for both samples."""
    import collections

    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(ondemand, "GENERAL_SAMPLE", 3)
    monkeypatch.setattr(ondemand, "SAMPLE_TRAIN", 40)
    monkeypatch.setattr(ondemand, "GENERAL_WIDE", 5)
    monkeypatch.setattr(ondemand, "FITTED_SAMPLE", 3)
    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )

    def run(memo):
        monkeypatch.setattr(ondemand, "REQUEST_MEMO", memo)
        eng, _calls = _fake_engine()
        eng.basis = "maxed"
        sent: collections.Counter = collections.Counter()
        every_chart = []
        inner = eng.pool.batch_score
        in_factors = [False]
        factors = eng.leader_factors

        def counting(teams, chart_indices=None, refine_activation=None):
            if refine_activation == "search":
                if chart_indices is None:
                    every_chart.append(len(teams))
                elif not in_factors[0]:  # the search's own requests (the factors' teams are its own)
                    for t in teams:
                        sent[(tuple(chart_indices), t.leader.id, tuple(m.id for m in t.members))] += 1
            return inner(teams, chart_indices, refine_activation)

        def counting_factors(*args, **kwargs):
            in_factors[0] = True
            try:
                return factors(*args, **kwargs)
            finally:
                in_factors[0] = False

        eng.pool.batch_score = counting
        eng.leader_factors = counting_factors
        return eng.search(None, objective="expected"), sent, every_chart

    got, sent, every_chart = run(True)
    plain, sent_plain, _every_chart = run(False)
    assert got["ranking"] == plain["ranking"]
    assert max(sent_plain.values()) > 1  # what the record is for
    assert max(sent.values()) == 1
    assert sum(sent.values()) < sum(sent_plain.values())
    assert len(every_chart) == 1  # the factors of the sample and of the wide sample


def test_assumptions_default_is_the_account_untouched_and_levers_parse():
    a = ondemand.parse_assumptions({})
    assert a == ondemand.Assumptions() and a.boards == "as_is" and a.level == "account"
    assert a.describe() == "your cards as they are; your Holomem Boards exactly as they are"
    b = ondemand.parse_assumptions(
        {
            "level": "60",
            "bloom": 2,
            "keep_higher": True,
            "boards": "plan",
            "max_points": True,
            "infinite": True,
        }
    )
    assert (b.level, b.bloom, b.keep_higher, b.boards, b.max_points, b.infinite) == (
        60,
        2,
        True,
        "plan",
        True,
        True,
    )
    assert b.notes(3) == [
        "3 teams had their boards planned with unlimited cubes and hexas. The ranking is on those boards."
    ]
    assert a.notes() == [] and ondemand.parse_assumptions({"boards": "plan"}).notes()
    assert ondemand.parse_assumptions({"level": "max"}).level == "max"
    for bad in ({"boards": "nope"}, {"level": 99}, {"bloom": 7}, {"level": "x"}):
        with pytest.raises(ValueError):
            ondemand.parse_assumptions(bad)
    assert a.key() != b.key()


def test_materials_mode_and_reset_cap():
    a = ondemand.parse_assumptions({"boards": "plan"})
    how = "had their boards planned with these limits: your cubes and hexas (a reset refunds what it takes off)."
    assert a.materials and a.notes()[0].startswith(f"The best teams of the search {how}")
    assert a.notes(41)[0].startswith(f"41 teams {how}") and a.notes(1)[0].startswith(f"1 team {how}")
    assert "does not see the limits" in a.notes(41)[0]
    assert a.notes(28, screened=True) == [f"28 teams {how} The ranking is on those boards."]
    assert "within your cubes and hexas" in a.describe()
    assert not ondemand.parse_assumptions({"boards": "plan", "infinite": True}).materials
    assert not ondemand.parse_assumptions({}).materials  # as they are
    assert ondemand.parse_assumptions({"boards": "plan", "max_resets": -1}).max_resets is None
    capped = ondemand.parse_assumptions({"boards": "plan", "max_resets": "5"})
    assert capped.max_resets == 5 and "at most 5 resets" in capped.describe()
    assert capped.key() != a.key()
    with pytest.raises(ValueError):
        ondemand.parse_assumptions({"boards": "plan", "max_resets": -3})


def test_every_lever_of_planned_boards_parses_and_is_replanned():
    a = ondemand.parse_assumptions({"boards": "plan", "infinite": True})
    assert a.replan and a.plan_opts("expected")["resources"] == "infinite"
    assert not ondemand.parse_assumptions({"infinite": True}).replan  # the boards as they are
    b = ondemand.parse_assumptions({"boards": "plan", "infinite": True, "branches": "gy"})
    assert b.branches == "GY" and b.replan and "only G/Y" in b.describe()
    c = ondemand.parse_assumptions(
        {
            "boards": "plan",
            "infinite": True,
            "targets": [
                {"chr": "chr-00036", "node": "R-044", "mode": "keep"},
                {"chr": "chr-00036", "node": "G-024"},
            ],
        }
    )
    assert c.replan and c.targets == (("chr-00036", "G-024", "buy"), ("chr-00036", "R-044", "keep"))
    assert c.plan_opts("expected")["targets"] == {"chr-00036": {"G-024": "buy", "R-044": "keep"}}
    d = ondemand.parse_assumptions(
        {"boards": "plan", "no_refund": True, "all_invited": True, "sp_training": 2, "level": "max"}
    )
    opts = d.plan_opts("max")
    assert opts["objective"] == "max" and d.plan_opts("expected")["objective"] == "expected"
    for missing in (None, "", "best"):
        with pytest.raises(ValueError):
            d.plan_opts(missing)
    assert opts["no_refund"] and opts["all_invited"] and opts["resources"] == "inventory"
    assert d.sp_training == 2 and "SP training 2" in d.describe() and "no refund" in d.describe()
    # no refund means nothing with unlimited materials
    assert not ondemand.parse_assumptions({"boards": "plan", "infinite": True, "no_refund": True}).plan_opts(
        "expected"
    )["no_refund"]
    for bad in (
        {"branches": "x"},
        {"sp_training": 5},
        {"targets": [{"chr": "x", "node": "G-1"}]},
        {"targets": [{"chr": "chr-1", "node": "G-1", "mode": "maybe"}]},
    ):
        with pytest.raises(ValueError):
            ondemand.parse_assumptions(bad)
    assert len({x.key() for x in (a, b, c, d)}) == 4


@pytest.mark.parametrize(
    "a",
    [
        ondemand.Assumptions(),
        ondemand.Assumptions(level=60, bloom=2, sp_training=3, keep_higher=True),
        ondemand.Assumptions(
            level="max", bloom=5, sp_training=4, boards="plan", max_points=True, infinite=True
        ),
        ondemand.Assumptions(
            boards="plan",
            all_invited=True,
            max_resets=0,
            no_refund=True,
            branches="BRY",
            targets=(("chr-00028", "Y-021", "keep"), ("chr-00036", "Y-013", "buy")),
            reset_min_gain=0.05,
        ),
        ondemand.Assumptions(boards="plan", max_resets=7, branches="G", reset_min_gain=5.0),
    ],
)
def test_the_levers_an_answer_publishes_read_back_as_the_same_levers(a):
    """An answer publishes its levers as `dataclasses.asdict` (secondary targets as
    [chr, node, mode] once through JSON) and a row's detail sends that object back: every lever
    reads back unchanged, and so does every key the engine and the plan are made from."""
    sent = json.loads(json.dumps(dataclasses.asdict(a)))
    got = ondemand.parse_assumptions(sent)
    assert got == a
    assert (got.key(), got.engine_key(), got.plan_opts("expected")) == (
        a.key(),
        a.engine_key(),
        a.plan_opts("expected"),
    )
    assert {f.name for f in dataclasses.fields(a)} == set(sent)
    with pytest.raises(ValueError):
        ondemand.parse_assumptions({**sent, "targets": [["chr-00028", "Y-021"]]})


def test_reset_min_gain_is_a_percent_lever_passed_to_the_plan_as_a_fraction():
    """A reset must earn this share of the team's score (the cost of a reset); within
    the account's materials only, never with unlimited cubes."""
    a = ondemand.parse_assumptions({"boards": "plan", "reset_min_gain": "0.05"})
    assert a.reset_min_gain == 0.05
    assert a.plan_opts("expected")["reset_min_gain"] == 0.0005
    assert "0.05 %" in a.describe()
    assert a.key() != ondemand.parse_assumptions({"boards": "plan"}).key()
    inf = ondemand.parse_assumptions({"boards": "plan", "infinite": True, "reset_min_gain": 0.2})
    assert inf.plan_opts("expected")["reset_min_gain"] == 0.0
    assert ondemand.parse_assumptions({}).reset_min_gain == 0.0
    with pytest.raises(ValueError):
        ondemand.parse_assumptions({"boards": "plan", "reset_min_gain": 9})


def test_five_star_pool_limits_the_members_not_the_leader():
    """'Only 5*' applies to the five members; an outfit leader of any rarity
    stays a candidate. The on-demand search must honour the switch."""
    from types import SimpleNamespace as C

    reps = [
        C(id="card-00001-5-uniq-0001-00"),
        C(id="card-00002-4-uniq-0002-00"),
        C(id="card-00003-3-uniq-0003-00"),
        C(id="card-00004-5-uniq-0004-00"),
    ]
    f = ondemand.parse_filters({"pool": "5star", "exclude": ["card-00004-5-uniq-0004-00"]})
    assert f.members_five_star and f.key() != ondemand.parse_filters({}).key()
    pool, leaders = ondemand.candidates(reps, f)
    assert [c.id for c in pool] == ["card-00001-5-uniq-0001-00"]
    assert [c.id for c in leaders] == [
        "card-00001-5-uniq-0001-00",
        "card-00002-4-uniq-0002-00",
        "card-00003-3-uniq-0003-00",
    ]
    pool, leaders = ondemand.candidates(reps, ondemand.parse_filters({}))
    assert len(pool) == len(leaders) == 4


def test_song_board_bonus_reports_yellow_per_singer_capped_and_the_singer_reds(monkeypatch):
    """The page shows what the boards add on THIS song -- yellow per singer
    against the 100-permil cap, and the red singer-conditional terms. `red_power`
    is the whole Overall Power the reds add: the song's Overall Power minus the
    song-less one, so the Member Power-Up paid on the red's board power is in it."""
    from types import SimpleNamespace as NS

    import row_detail

    from hbuilder.domain.song import OverallPower

    monkeypatch.setattr(
        row_detail, "overall_power_for", lambda members, leader, cfg: OverallPower.fixed(100000.0)
    )
    monkeypatch.setattr(row_detail, "song_overall_power", lambda members, leader, cfg, chart: 101274.4)

    class Board:
        def song_score_bonus_by_singer(self, singers, *, scope):
            assert scope == "group"
            return {"A": 0.075, "B": 0.040}

        def conditional_skill_effect_up_for(self, members, leader, singers):
            return 0.041 if leader == "A" else 0.0

        def conditional_stat_power_for(self, members, leader, singers):
            return 1234.4 if leader == "A" else 0.0

    team = NS(leader=NS(member="A"), members=())
    got = row_detail.song_board_bonus(
        team, NS(board=Board()), NS(singers=("chr-1", "chr-2"), singer_type="group")
    )
    assert got["yellow_permil"] == 100 and got["yellow_uncapped_permil"] == 115
    assert got["yellow_by_singer"] == [{"holomem": "A", "permil": 75}, {"holomem": "B", "permil": 40}]
    assert got["red_support_permil"] == 41 and got["red_power"] == 1274 and got["leader_sings"]
    assert row_detail.song_board_bonus(team, NS(board=Board()), None) is None


def test_the_engine_key_moves_when_a_refresh_moves_the_boards_or_the_wallet(tmp_path, monkeypatch):
    # the scoring key does not hash board_state.json (sockets, nodes), inventory.json (materials)
    # or the snapshot's unspent board points; a refresh that moved only those must still rebuild
    # the engine (every file a plan is made from: `test_refresh_keeps.py`)
    import materials_plan

    from hbuilder import paths

    dumps = tmp_path / "tools/recon/proxy/dumps"
    dumps.mkdir(parents=True)
    (dumps / "board_state.json").write_text('{"chr-00001": {"nodes": []}}')
    (dumps / "inventory.json").write_text('{"items": {}}')
    monkeypatch.setattr(paths, "REPO", tmp_path)
    monkeypatch.setattr(paths, "STATE", tmp_path / "state")
    monkeypatch.setattr(materials_plan, "DUMPS", dumps)
    monkeypatch.setattr(ondemand.leaf_inputs, "today_keys", lambda basis, difficulty: ({}, "scoring-key"))
    monkeypatch.setattr(ondemand.leaf_inputs, "every_chart_digest", lambda: "charts")
    k0 = ondemand.account_key("EXPERT")
    assert k0 and ondemand.account_key("EXPERT") == k0  # stable
    (dumps / "board_state.json").write_text('{"chr-00001": {"nodes": [], "slots": {"S-001": "card-1"}}}')
    k1 = ondemand.account_key("EXPERT")
    (dumps / "inventory.json").write_text('{"items": {"item-skill_tree_leader-1": 5}}')
    k2 = ondemand.account_key("EXPERT")
    # a holomem's unspent board points: her level, which the plans' budget reads
    (dumps / "account_snapshot_main.json").write_text(
        '{"board_points": [{"point_id": "skill_tree_point-chr-00001", "quantity": 3}]}'
    )
    k3 = ondemand.account_key("EXPERT")
    assert len({k0, k1, k2, k3}) == 4


@pytest.mark.parametrize("read", ["account_key", "basis_key"])
def test_the_engine_key_moves_with_any_difficulty_of_a_chart(read, tmp_path, monkeypatch):
    """An engine with a level cap scores HARD charts under the name of EXPERT: a factor K that
    changed on a HARD chart alone rebuilds it."""
    charts = tmp_path / "charts_all.json"
    monkeypatch.setattr(ondemand.leaf_inputs, "today_keys", lambda basis, difficulty: ({}, "scoring-key"))
    monkeypatch.setattr(ondemand.leaf_inputs, "charts_path", lambda difficulty="EXPERT": charts)

    def key(k: int):
        row = {"difficulty": "HARD", "score_coefficient_permyriad": k}
        charts.write_text(json.dumps({"charts": {"m0382/HARD": row}}))
        monkeypatch.setattr(ondemand, "_BASIS_KEYS", {})
        return (
            ondemand.account_key("EXPERT") if read == "account_key" else ondemand.basis_key("maxed", "EXPERT")
        )

    assert key(10000) == key(10000) != key(11000)


def test_materials_plan_rereads_a_file_a_refresh_rewrote(tmp_path, monkeypatch):
    import os

    import materials_plan

    dumps = tmp_path / "dumps"
    dumps.mkdir()
    path = dumps / "board_state.json"
    path.write_text('{"a": 1}')
    monkeypatch.setattr(materials_plan, "DUMPS", dumps)
    monkeypatch.setattr(materials_plan, "_FILES", {})
    assert materials_plan._read("board_state.json") == {"a": 1}
    path.write_text('{"a": 2}')
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # a later write
    assert materials_plan._read("board_state.json") == {"a": 2}


def test_with_play_sets_both_halves_of_auto():
    # AUTO = the AUTO judgement column AND no combo, together (`basis.auto_premise`'s
    # rule): the column alone would keep granting combo-gated overrides AUTO never earns
    import dataclasses
    from pathlib import Path

    from hbuilder.domain.scoring_config import load_scoring_config

    cfg = load_scoring_config(Path(__file__).resolve().parents[2] / "config.json")
    ctx = dataclasses.make_dataclass("Ctx", [("cfg", object)])(cfg)
    auto = ondemand.with_play(ctx, ("pc", True)).cfg
    assert (auto.platform, auto.song_auto, auto.run_state.combo) == ("pc", True, 0)
    manual = ondemand.with_play(ctx, ("mobile", False)).cfg
    assert (manual.platform, manual.song_auto, manual.run_state.combo) == (
        "mobile",
        False,
        cfg.run_state.combo,
    )
    assert ondemand.parse_play({"platform": "PC", "auto": True}) == ("pc", True, 0.0)
    assert ondemand.parse_play({}) == ("mobile", False, 0.0)
    assert manual.fever_weight == 0.0


def test_multi_play_weighs_the_fever_and_reports_it():
    # "multi": the run scores S + 1.5 F (the player's contribution to the room's MULTI
    # SCORE); a solo run's report and engine key keep their old shape
    import dataclasses
    from pathlib import Path

    from hbuilder.domain.scoring_config import load_scoring_config

    assert ondemand.parse_play({"multi": True, "auto": True}) == ("mobile", True, 1.5)
    assert ondemand.full_play(("pc", True)) == ("pc", True, 0.0)
    cfg = load_scoring_config(Path(__file__).resolve().parents[2] / "config.json")
    ctx = dataclasses.make_dataclass("Ctx", [("cfg", object)])(cfg)
    assert ondemand.with_play(ctx, ("mobile", True, 1.5)).cfg.fever_weight == 1.5
    assert ondemand.play_payload(("mobile", False, 0.0)) == {"platform": "mobile", "auto": False}
    assert ondemand.play_payload(("mobile", True, 1.5)) == {
        "platform": "mobile",
        "auto": True,
        "multi": True,
        "fever_weight": 1.5,
    }


def test_replan_takes_the_head_and_the_best_singer_led_teams_below_it():
    # the quick plan undervalues a singer's team (a singer's best can sit at the leaf's #190
    # and re-plan to #4): her best teams get the exact plan wherever they stand
    ranked = [("lui", k) for k in range(30)]
    ranked[27], ranked[29] = ("nene", 27), ("nene", 29)
    picked = plan_cut.SEARCHED.pick(ranked, sings=lambda r: r[0] == "nene")
    assert picked == list(range(24)) + [27, 29]
    assert plan_cut.SEARCHED.pick(ranked[:5], sings=lambda r: False) == [0, 1, 2, 3, 4]


def test_the_longest_plans_are_sent_first(monkeypatch):
    import materials_plan

    boards = {
        "chr-00001": {"nodes": ["B-001", "B-002", "G-001"]},
        "chr-00002": {"nodes": ["G-001", "G-002", "G-003"]},
        "chr-00003": {"nodes": ["B-001"]},
    }
    monkeypatch.setattr(materials_plan, "_read", {"board_state.json": boards}.get)

    def item(k, leader, *members, cap):
        return (k, f"card-{leader}-5", tuple(f"card-{m}-5" for m in members), "m", None, {"max_resets": cap})

    teams = [("00001", "00001"), ("00003", "00002"), ("00001", "00002"), ("00002", "00004")]
    for cap, order in (
        (None, [1, 0, 2, 3]),  # the singing leader's, then in the search's order
        (6, [3, 1, 2, 0]),  # the fewest blue nodes on the team's boards; none held of a holomem not there
    ):
        items = [item(k, *t, cap=cap) for k, t in enumerate(teams)]
        assert [it[0] for it in materials_plan.longest_first(items, {"chr-00003"})] == order
    assert materials_plan.longest_first([], set()) == []


def test_a_replanned_team_is_remembered_under_its_own_name(monkeypatch):
    # the singers' plans are sent first, so remembering each answer by its POSITION in
    # the reordered list would hold a team's plan under another team's name, and opening
    # that row would show a board that is not its own
    import materials_plan

    class Card(SimpleNamespace):
        pass

    leaders = [Card(id=f"card-0000{k}-5-a-0000-00", member=f"m{k}") for k in range(1, 4)]
    leaders[2] = Card(id="card-00031-5-a-0000-00", member="Nene")  # the singer
    pool = [Card(id=f"card-0100{k}-5-a-0000-00", member=f"p{k}") for k in range(6)]
    ranking = [(3.0 - k / 10, li, (0, 1, 2, 3, 4)) for k, li in enumerate((0, 1, 2))]

    class FakeWorkers:
        _processes = 2

        def apply_async(self, _fn, args, callback, error_callback):
            k, leader_id, members, _song, _ci, _opts, _carried, _generation = args[0]
            callback((k, 1.0, None, None, ("plan of", leader_id, members)))

    monkeypatch.setattr(materials_plan, "_joint_plans", lambda *_a: False)  # a stand-in: no second plan
    held = []
    monkeypatch.setattr(
        materials_plan,
        "remember",
        lambda leader_id, members, _song, _opts, entry: held.append(((leader_id, members), entry[1:])),
    )
    leaf = SimpleNamespace(
        cfg=SimpleNamespace(
            platform="mobile",
            song_auto=False,
            run_state=SimpleNamespace(combo=None),
            formation=None,
            member_power_up=None,
        )
    )
    a = SimpleNamespace(plan_opts=lambda objective: {"objective": objective}, key=lambda: ())
    engine = SimpleNamespace(
        difficulty="EXPERT",
        levels=None,
        max_level=None,
        charts=[SimpleNamespace(singers=("chr-00031",), difficulty="EXPERT")],
        index={"m0020": 0},
        pool=SimpleNamespace(
            _pool=FakeWorkers(), new_generation=lambda: 1, stop_through=lambda _g: None, ctx=leaf
        ),
    )
    monkeypatch.setattr("hbuilder.domain.team.Team", SimpleNamespace)
    # the plans are written in steps and run by the engine's own driver
    for name in (
        "_run_steps",
        "_run_steps_together",
        "_within_materials_steps",
        "_judged_opts",
        "_replan_teams",
        "_goal",
    ):
        setattr(engine, name, getattr(ondemand.Engine, name).__get__(engine))
    out, failed, optimal, _boards = ondemand.Engine._within_materials(
        engine, a, ranking, leaders, pool, "m0020", (0,), None, objective="expected"
    )
    assert failed == [] and len(out) == 3 and len(optimal) == 3
    assert held and all(team == entry for team, entry in held)


def test_a_rating_song_on_hard_holds_its_plans_where_its_detail_asks_for_them(monkeypatch):
    """A Rating team with boards for each song: a HARD song's plans are made on an engine built at
    EXPERT, and the row's detail asks for them at HARD (`row_detail._wallet_plan`)."""
    import materials_plan

    class Workers:
        _processes = 2

        def apply_async(self, _fn, args, callback, error_callback):
            callback((args[0][0], 1.0, None, None, ("stamp", ({}, {}, {}), False)))

    held: list = []
    monkeypatch.setattr("hbuilder.domain.team.Team", SimpleNamespace)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda *_a: False)  # a stand-in: no second plan
    monkeypatch.setattr(materials_plan, "remember", lambda _l, _m, song, opts, _e: held.append((song, opts)))
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *_a: None)
    cfg = SimpleNamespace(
        platform="mobile",
        song_auto=False,
        run_state=SimpleNamespace(combo=None),
        formation=None,
        member_power_up=None,
    )
    a = SimpleNamespace(plan_opts=lambda objective: {"objective": objective}, key=lambda: ())
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.difficulty, engine.levels, engine.max_level = "EXPERT", None, None
    engine.chart_keys = ("m1/EXPERT", "m2/HARD")
    engine.charts = [SimpleNamespace(music_id=k[:2], difficulty=k[3:], singers=()) for k in engine.chart_keys]
    engine.index = {k: i for i, k in enumerate(engine.chart_keys)}
    leaf = SimpleNamespace(cfg=cfg)
    engine.pool = SimpleNamespace(
        _pool=Workers(), new_generation=lambda: 1, stop_through=lambda _g: None, ctx=leaf
    )
    leaders = [SimpleNamespace(id="card-00001-5-a-0000-00", member="m")]
    pool = [SimpleNamespace(id=f"card-0100{k}-5-a-0000-00", member=f"p{k}") for k in range(5)]
    ranking = [(3.0, 0, (0, 1, 2, 3, 4))]

    # the rows the search reads are the ones planned again: a page's five, or a Rating song's three
    again: list = []
    funnel = materials_plan.Funnel
    monkeypatch.setattr(
        materials_plan, "Funnel", lambda *a, **kw: again.append(kw["second"]) or funnel(*a, **kw)
    )

    def planned(key, at, **kw):
        held.clear()
        engine._within_materials(a, ranking, leaders, pool, key, at, None, objective="expected", **kw)
        return held[-1]

    def asked(difficulty):
        return materials_plan.judged_opts(a.plan_opts("expected"), a, difficulty, leaf)

    assert planned("m2/HARD", (1,)) == ("m2/HARD", asked("HARD"))
    assert planned("m1/EXPERT", (0,)) == ("m1", asked("EXPERT"))
    planned("m1/EXPERT", (0,), need=3)
    assert [cut.first for cut in again] == [5, 5, 3]


@pytest.mark.parametrize("reason", ["unfunded", "ValueError: the solver failed"])
def test_a_team_the_wallet_funds_no_plan_for_leaves_the_others_planned(monkeypatch, reason):
    """`Engine.planned_results`, two teams of one batch, the second without a plan: None for it alone
    when the wallet funds none, and the failure told when its plan failed."""
    from pathlib import Path

    import materials_plan

    from hbuilder.domain.loader import load_cards

    reason = materials_plan.UNFUNDED if reason == "unfunded" else reason

    class Workers:
        _processes = 2

        def apply_async(self, _fn, args, callback, error_callback):
            k, leader_id, members, *_rest = args[0]
            if leader_id == cards[1].id:
                callback((k, None, None, reason, None))
            else:
                callback((k, 7.0, None, None, ("stamp", ({"chr-1": {}}, {}, {}), False)))

    catalogue = load_cards(Path(__file__).resolve().parents[2] / "data" / "cards.json")
    cards = list({c.member: c for c in catalogue}.values())[:7]  # one of each holomem
    monkeypatch.setattr(ondemand, "candidates", lambda reps, _filters: (reps, reps))
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda *_a: False)  # a stand-in: no second plan
    monkeypatch.setattr(materials_plan, "remember", lambda *_a: None)
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *_a: None)
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.assumptions, engine.difficulty, engine.levels, engine.max_level = None, "HARD", None, None
    engine.reps = cards
    engine.charts = [SimpleNamespace(singers=(), difficulty="HARD", music_id="m0020")]
    engine.index = {"m0020": 0}
    leaf = SimpleNamespace(
        cfg=SimpleNamespace(
            platform="mobile",
            song_auto=False,
            run_state=SimpleNamespace(combo=None),
            formation=None,
            member_power_up=None,
        )
    )
    engine.pool = SimpleNamespace(
        _pool=Workers(),
        new_generation=lambda: 1,
        stop_through=lambda _g: None,
        ctx=leaf,
        batch_both=lambda teams, *_a, **_kw: [(5.0, 7.0)] * len(teams),
    )
    a = SimpleNamespace(replan=True, plan_opts=lambda objective: {"objective": objective}, key=lambda: ())
    members = [c.id for c in cards[2:]]
    teams = [("m0020", c.id, members) for c in cards[:2]]
    if reason != materials_plan.UNFUNDED:
        with pytest.raises(KeyError, match="the solver failed"):
            engine.planned_results(teams, a, "max")
        return
    first, second = engine.planned_results(teams, a, "max")
    assert (first["expected"], first["max"], first["board_state"]) == (5.0, 7.0, {"chr-1": {}})
    assert second is None


def test_values_planned_together_say_which_plans_failed(monkeypatch):
    """`Engine.planned_values`: a team the wallet funds no plan for and one whose plan failed both have no
    figure, and only the second is a failure."""
    from pathlib import Path

    import materials_plan

    from hbuilder.domain.loader import load_cards

    broken = "RuntimeError: broken"

    def dispatch(_pool, items, _cancel):
        assert [it[0] for it in items] == [0, 1, 2]
        yield 0, None, None, materials_plan.UNFUNDED, None
        yield 1, None, None, broken, None
        yield 2, 7.0, {}, None, ("held",)

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *_a: None)
    monkeypatch.setattr(materials_plan, "remember", lambda *_a: None)
    eng = ondemand.Engine.__new__(ondemand.Engine)
    catalogue = load_cards(Path(__file__).resolve().parents[2] / "data" / "cards.json")
    cards = list({c.member: c for c in catalogue}.values())[:8]  # one of each holomem
    eng.assumptions, eng.pool = SimpleNamespace(replan=True), None
    eng.index, eng.by_id = {"m0001": 0}, {c.id: c for c in cards}
    eng.charts = [SimpleNamespace(difficulty="HARD")]
    eng._judged_opts = lambda *_a: {}
    teams = [("m0001", c.id, [m.id for m in cards[3:]]) for c in cards[:3]]
    assert eng.planned_values(teams, None, "expected") == [None, None, 7.0]
    failed: dict = {}
    assert eng.planned_values(teams, None, "expected", failed=failed) == [None, None, 7.0]
    assert failed == {1: broken}


def test_the_probes_plan_stops_with_the_job():
    """`Engine.served_value` on boards planned within the materials hands the job's cancel to the plans."""
    import threading

    cancel = threading.Event()
    seen = []
    eng = ondemand.Engine.__new__(ondemand.Engine)
    card = SimpleNamespace(id="card-00001-5-a-0000-00", member="m", rarity=5)
    eng.assumptions = None
    eng.index = {"m0001": 0}
    eng.reps = [card]
    eng._planned = lambda *_a, cancel=None, **_kw: seen.append(cancel) or {"expected": 5.0}
    a = SimpleNamespace(replan=True)
    assert eng.served_value("m0001", card.id, [card.id], a, "expected", cancel=cancel) == 5.0
    assert seen == [cancel]


@pytest.mark.parametrize("fixed", [False, True])
@pytest.mark.parametrize("bloom", ["account", 5])
def test_board_inputs_keep_the_captured_bench_or_restate_its_fixed_connect_at_bloom(
    monkeypatch, fixed, bloom, tmp_path
):
    import dataclasses
    import json
    from types import SimpleNamespace

    import materials_plan

    from hbuilder.domain import board_plan

    @dataclasses.dataclass
    class Context:
        bench_characters: dict
        bench_sockets: dict
        board_state_slots: bool = False
        made_from: tuple | None = None
        name_by_chr = {"chr-A": "A"}
        connect_cards = {"owned": ([(0, 0)], 600)}
        skilltree = {}

    state = {"chr-A": {"nodes": ["S-001"], "slots": {"S-001": "owned"}}}
    (tmp_path / "board_state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(ondemand, "DUMPS", tmp_path)
    captured = {"A": [{"connect_multiplier": 1.2}]}
    bought = {"A": [{"connect_multiplier": 1.3}]}
    recalculated = {"A": [{"connect_multiplier": 1.6}]}
    ctx = Context(captured, {})
    original = {"ctx": ctx, "cards": ["owned"], "granted": {"chr-A": 3}}
    monkeypatch.setattr(ondemand.leaf_inputs, "_namespace", lambda *_: SimpleNamespace())
    monkeypatch.setattr(ondemand.leaf_inputs, "build_account", lambda *args, **kw: original)
    monkeypatch.setattr(ondemand, "files_stamp", lambda: ("the files",))
    chosen = []

    def placements(bench, names, tree, cards, slots):
        chosen.append((bench, slots))
        assert cards == ctx.connect_cards
        return recalculated

    monkeypatch.setattr(board_plan, "bench_with_placements", placements)
    monkeypatch.setattr(
        materials_plan, "bench_of", lambda s: bought if fixed else pytest.fail("unexpected board rebuild")
    )
    args = ondemand.Assumptions(bloom=bloom)
    built = ondemand.build_inputs(args, "HARD", fixed_boards=json.dumps(state) if fixed else None)
    baseline = dataclasses.replace(
        ctx,
        board_state_slots=True,
        bench_characters=bought if fixed else captured,
        bench_sockets=ondemand.bench_sockets_of(state) if fixed else ctx.bench_sockets,
        # boards the request gives are not the files': the context states nothing
        made_from=None if fixed else ("the files",),
    )
    if bloom == "account":
        assert chosen == []
        assert built == {**original, "ctx": baseline}
        assert built["ctx"].bench_characters is baseline.bench_characters
    else:
        assert chosen == [(baseline.bench_characters, {"chr-A": {"S-001": "owned"}})]
        assert built == {**original, "ctx": dataclasses.replace(baseline, bench_characters=recalculated)}


@needs_account
def test_account_bonuses_follow_the_card_levers():
    """`account_bonuses` is the account bonuses the leaf of `build_inputs` scores with."""
    a = ondemand.parse_assumptions({"level": "max", "sp_training": 4})
    built = ondemand.build_inputs(a, "HARD")
    assert ondemand.account_bonuses(a) == built["ctx"].cfg.account
    plain = ondemand.account_bonuses(ondemand.parse_assumptions({}))
    assert plain.power_up_permyriad <= built["ctx"].cfg.account.power_up_permyriad


@needs_account
def test_maxed_bonuses_are_the_maxed_leaf_s():
    """`maxed_bonuses` is the `cfg.account` the Maxed account leaf scores with (every card
    in the game at max level: the roster's power-up ceiling)."""
    import leaf_inputs

    assert ondemand.maxed_bonuses() == leaf_inputs.leaf_inputs("maxed", "EXPERT")["ctx"].cfg.account


@needs_account
def test_maxed_memory_bonus_is_the_posters_the_game_has():
    """A maxed account holds every poster that EXISTS (the master's `Poster` rows), not the
    thresholds `PosterCollectEffect` runs to: its Memory Bonus is never above what an
    account can reach in the game today."""
    import precompute_optimisations as po

    n = po.master_poster_count()
    assert n is not None
    assert ondemand.maxed_bonuses().posters == n


def test_the_plan_options_share_one_engine():
    """Resets, refund, branches, targets and a reset's minimum gain shape only the re-plan
    within the materials: they are left out of the engine's key (its workers' context is
    the same) and kept in the full key, which the hints and the plan options carry."""
    base = ondemand.parse_assumptions({"boards": "plan"})
    for change in (
        {"max_resets": 3},
        {"no_refund": True},
        {"branches": "gy"},
        {"targets": [{"chr": "chr-00031", "node": "G-001", "mode": "buy"}]},
        {"reset_min_gain": 0.5},
    ):
        other = ondemand.parse_assumptions({"boards": "plan", **change})
        assert other.engine_key() == base.engine_key(), change
        assert other.key() != base.key(), change
    for change in (
        {"level": "max"},
        {"bloom": 2},
        {"infinite": True},
        {"max_points": True},
        {"all_invited": True},
        {"boards": "as_is"},
    ):
        assert ondemand.parse_assumptions({"boards": "plan", **change}).engine_key() != base.engine_key(), (
            change
        )


CUBE = "item-skill_tree_leader-3"


def _cubes(monkeypatch, loose, invested):
    """The account's one item with that many loose and in a node of a board."""
    import tree_optimise as to

    monkeypatch.setattr(to, "balance_from_disk", lambda *_a: ({CUBE: loose, "cube": 5}, "test"))
    monkeypatch.setattr(
        to, "_owned_nodes", lambda: {"chr-00001": ["S-001", *(["R-064"] if invested else [])]}
    )
    monkeypatch.setattr(to, "_prices", lambda: {"R-064": {"points": 5, CUBE: invested or 10}})


@pytest.mark.parametrize(
    "loose, invested, bought, unrefunded",
    [(10, 0, True, True), (0, 10, True, False), (0, 0, False, False), (3, 10, True, True)],
)
def test_a_node_is_bought_with_what_the_boards_give_back(monkeypatch, loose, invested, bought, unrefunded):
    """Its item loose or in a board, where a reset gives it back; without a refund, only loose. The two requests
    share an engine unless that changes what can be bought."""
    from hbuilder.domain.board_node_values import UNREACHABLE_PLAYER_LEVEL

    _cubes(monkeypatch, loose, invested)
    price = f"\b\u0003\u0012\u0018{CUBE}\u0018\n"
    tree = {"nodes": {"R-064": {"br": "R", "req": "cd-player_level-25"}}}
    master = [{"group_id": "R-064", "data": {"1000": [price]}}]
    for refund, can in ((True, bought), (False, unrefunded)):
        req = ondemand._gate_unheld(tree, master, refund=refund)["nodes"]["R-064"]["req"]
        assert req == ("cd-player_level-25" if can else f"cd-player_level-{UNREACHABLE_PLAYER_LEVEL}")
    plain, kept = (ondemand.parse_assumptions({"boards": "plan", "no_refund": n}) for n in (False, True))
    assert (plain.engine_key() == kept.engine_key()) == (bought == unrefunded)


@needs_account
def test_an_account_with_its_cubes_in_a_board_searches_with_their_node(monkeypatch):
    """Every search reads this leaf: none is told the node cannot be bought, unless nothing is given back."""
    import tree_optimise as to

    held, nodes = to.balance_from_disk()[0], to._owned_nodes()
    assert held is not None
    monkeypatch.setattr(to, "balance_from_disk", lambda *_a: ({**held, CUBE: 0}, "test"))
    first = min(nodes)
    monkeypatch.setattr(to, "_owned_nodes", lambda: {**nodes, first: [*nodes[first], "R-064"]})
    said = {}
    for changes in ({}, {"no_refund": True}, {"infinite": True}):
        a = ondemand.parse_assumptions({"boards": "plan", **changes})
        built = ondemand.build_inputs(a, "EXPERT")
        said[str(changes)] = built["ctx"].skilltree["nodes"]["R-064"]["req"]
    plain, unrefunded, infinite = said.values()
    assert plain == infinite != unrefunded


def test_a_search_uses_its_own_plan_options_and_hints():
    eng, _calls = _fake_engine()
    eng.assumptions = ondemand.parse_assumptions({"boards": "as_is"})
    other = ondemand.parse_assumptions({"boards": "plan"})
    with pytest.raises(ValueError):
        eng.search("m0001", assumptions=other, objective="expected")


def test_the_common_funnel_solves_in_the_quick_estimates_order_until_the_cut(monkeypatch):
    """In general: the funnel's candidates get a quick estimate of their common setup's mean, and
    are solved in that order until the next one cannot reach the rows served (`COMMON_RATIO`):
    the rows are the best by their solved mean, a team far down the plain ranking included, and
    the candidates the cut leaves out are never solved. Asked again, the engine solves and
    estimates nothing (`SETUPS_HELD`)."""
    from hbuilder.domain import team as team_mod
    from hbuilder.solver.common_board import CommonBoard

    monkeypatch.setattr(ondemand, "COMMON_FUNNEL", 30)
    monkeypatch.setattr(ondemand, "COMMON_EXTRA", 2)
    monkeypatch.setattr(ondemand, "COMMON_SAMPLE", 4)
    monkeypatch.setattr(ondemand, "COMMON_RATIO", 0.01)
    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )
    eng, _calls = _fake_engine(n_cards=40)
    eng.workers = 2
    asked, started = [], []
    # the 25th team by the plain mean has the best setup; the estimate is 0.5 % under the mean
    mean_of = {k: (2000.0 if k == 24 else 1000.0 - k) for k in range(40)}

    class Pool:
        def batch_quick(self, teams, sample, objective):
            asked.append(("quick", len(teams), tuple(sample)))
            return [(mean_of[int(t.leader.id.split("-")[1])] * 0.995, t.leader.id) for t in teams]

        def batch_common(self, teams, objective, screen_charts=None, first_deals=None):
            asked.append(("common", len(teams), tuple(screen_charts)))
            # each starts from the deal its own estimate was made with, when there was one
            assert all(d in (None, t.leader.id) for t, d in zip(teams, first_deals))
            started.extend(d is not None for d in first_deals)
            board = CommonBoard.of({"chr-x": ("n1",)}, {})
            return [(mean_of[int(t.leader.id.split("-")[1])], board, ()) for t in teams]

    eng.pool = Pool()
    leaders, pool = eng.reps, eng.reps
    ranking = [(1000.0 - k, k, (k + 1,)) for k in range(40)]
    chosen, values, boards = ondemand.Engine._common_funnel(eng, ranking, leaders, pool, 3, "expected")
    sample = eng._counts_charts
    assert len(sample) == 4
    # one estimate of the funnel's 30 teams on the sample; then 5 solved (3 rows + 2), and 2 more
    # (one worker each) before the next estimate, 1 % up, falls short of the third mean found
    assert asked[0] == ("quick", 30, sample)
    assert [n for kind, n, _c in asked[1:]] == [5, 2] and all(kind == "common" for kind, _n, _c in asked[1:])
    assert values[:3] == [2000.0, 1000.0, 999.0]
    assert [li for _v, li, _s in chosen[:3]] == [24, 0, 1]
    assert chosen[0][0] == ranking[24][0]  # each keeps its plain value
    assert set(boards) == {(li, s) for _v, li, s in chosen} and len(chosen) == 7
    # asked again: nothing is sent to the workers
    assert started == [True] * 7
    again = ondemand.Engine._common_funnel(eng, ranking, leaders, pool, 3, "expected")
    assert again == (chosen, values, boards)
    assert [n for _kind, n, _c in asked[3:]] == [0, 0, 0]
    # ... but a setup made for the Max is another one: nothing held for the expectation answers it
    asked.clear()
    ondemand.Engine._common_funnel(eng, ranking, leaders, pool, 3, "max")
    assert [n for _kind, n, _c in asked] == [30, 5, 2]
    # no more candidates than the rows and the extra: every one is solved, none estimated
    asked.clear()
    few, _values, _boards = ondemand.Engine._common_funnel(eng, ranking[:4], leaders, pool, 3, "expected")
    assert len(few) == 4 and all(kind == "common" for kind, _n, _c in asked)
    # an engine that holds fewer setups than one search makes drops its oldest while the search
    # runs, the ones it had just found among them: the answer is the same
    monkeypatch.setattr(ondemand, "SETUPS_HELD", 6)
    eng._setups = dict(list(eng._setups.items())[:6])
    again = ondemand.Engine._common_funnel(eng, ranking, leaders, pool, 3, "expected")
    assert again == (chosen, values, boards)
    assert len(eng._setups) <= 6


def test_leader_heads_keeps_the_head_of_every_leader_near_the_best():
    # leader 0 fills the best places; leader 1's best team is 1 % below the best, leader 2's 5 %:
    # leader 1's best three go to the re-score wherever they stand, none of leader 2's
    ranking = (
        [(1000.0 - k, 0, (k,)) for k in range(6)]
        + [(990.0 - k, 1, (10 + k,)) for k in range(5)]
        + [(950.0 - k, 2, (20 + k,)) for k in range(5)]
    )
    ranking.sort(key=lambda r: -r[0])
    heads = ondemand.leader_heads(ranking, per_leader=3, margin=0.02)
    assert heads == [(0, (0,)), (0, (1,)), (0, (2,)), (1, (10,)), (1, (11,)), (1, (12,))]
    assert ondemand.leader_heads([]) == []
    # a leader whose best team is outside the margin is left out even when a later team of
    # another leader is inside it
    assert all(li != 2 for li, _s in ondemand.leader_heads(ranking, per_leader=5, margin=0.045))


def test_a_song_s_other_chart_is_offered_only_when_its_best_team_scores_the_minimum_more():
    """`jobs._check_chart`, after the song's answer: the #1 team is scored on the other chart
    first (a one-team search); only a probe within CHART_SEARCH_GAP of it earns that chart a full
    search, and its #1 wins when it scores CHART_MIN_GAIN more. The event names both charts,
    their levels and the gain, and carries the other chart's payload when it scores more at all
    (`better`): under the minimum the page offers it without changing to it."""
    members = ["c1", "c2", "c3", "c4", "c5"]
    first = {"difficulty": "EXPERT", "ranking": [{"best": 100.0, "leader": "L", "members": members}]}
    contender = {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}

    def searcher(probe_value, full_value):
        calls = []

        def search_at(diff, filters, *, top, progress=None, eng=None):
            pinned = bool(filters.leader_card)
            calls.append((diff, pinned))
            if pinned:
                assert filters.leader_card == "L" and tuple(filters.require) == tuple(members)
            value = probe_value if pinned else full_value
            return {"difficulty": diff, "ranking": [{"best": value, "leader": "M", "members": members}]}

        return search_at, calls

    def check(probe_value, full_value):
        search_at, calls = searcher(probe_value, full_value)
        return jobs._check_chart(
            first, "EXPERT", contender, ondemand.Filters(), search_at, 5, objective="expected"
        ), calls

    ev, calls = check(99.0, 103.0)  # searched, HARD wins by 3 %
    assert calls == [("HARD", True), ("HARD", False)]
    cc = ev["check"]
    assert ev["type"] == "chart" and cc["wins"] and cc["searched"] and cc["gain"] == pytest.approx(0.03)
    assert (cc["level"], cc["other_level"]) == (26, 18) and ev["payload"]["difficulty"] == "HARD"
    assert ev["payload"]["chart_check"] is cc

    ev, calls = check(99.0, 100.0 * (1 + CC.CHART_MIN_GAIN) - 0.01)  # ahead, but under the minimum gain
    assert ev["check"]["searched"] and ev["check"]["better"] and not ev["check"]["wins"]
    assert ev["payload"]["chart_check"] is ev["check"]
    ev, calls = check(99.0, 100.0)  # a tie is no gain
    assert ev["check"]["searched"] and not ev["check"]["better"] and ev["payload"] is None
    assert ev["check"]["gain"] == 0.0

    ev, calls = check(99.0, 99.2)  # searched, the picked chart wins: the gain says by how much
    assert ev["check"]["searched"] and not ev["check"]["better"] and ev["payload"] is None
    assert ev["check"]["gain"] == pytest.approx(-0.008)

    ev, calls = check(
        100.0 / (1 + CC.CHART_SEARCH_GAP) - 0.01, 200.0
    )  # the probe cannot beat the first chart
    assert calls == [("HARD", True)] and not ev["check"]["searched"] and ev["payload"] is None
    # nothing but the probe was measured there: the gain is that one team's
    assert not ev["check"]["better"] and not ev["check"]["wins"] and "other_best" not in ev["check"]
    assert ev["check"]["gain"] == pytest.approx(ev["check"]["probe"] / 100.0 - 1)


class _ChartStub:
    """An engine per difficulty for the job's other-chart check: its #1 scores `best`; a team
    search pinned to one leader and five members (the probe) scores `probe`."""

    def __init__(self, best, probe=None, raise_=None):
        self.best, self.probe, self.raise_ = best, probe, raise_
        self.calls = []

    def search(self, song, filters, *, emit, cancel, top, objective):
        pinned = bool(filters.leader_card)
        self.calls.append(("probe" if pinned else "search", top))
        if self.raise_ and pinned:
            raise self.raise_
        members = ["c1", "c2", "c3", "c4", "c5"]
        value = self.probe if pinned else self.best
        return {
            "scope": "song",
            "song": song,
            "ranking": [{"best": value, "leader": "L", "members": members}],
        }


CONTENDER = {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}


def _chart_job(engines, **kw):
    job = jobs.Job(job_id="c1")
    jobs.run_search_job(job, _opts(contender=CONTENDER, **kw), engine_for=lambda b, d: engines[d])
    return _drain(job)


def test_a_song_s_answer_comes_first_then_its_other_chart_then_the_end():
    """One song with a contender: `result` (the picked chart's answer) -> `chart` (the other
    chart's check, its payload when it wins) -> `end`; each with the time since the request."""
    engines = {"EXPERT": _ChartStub(100.0), "HARD": _ChartStub(110.0, probe=104.0)}
    events = _chart_job(engines)
    kinds = [e["type"] for e in events]
    assert kinds[-3:] == ["result", "chart", "end"]
    result, chart = events[-3], events[-2]
    assert result["payload"]["ranking"][0]["best"] == 100.0
    assert chart["check"]["wins"] and chart["payload"]["chart_check"]["gain"] == pytest.approx(0.10)
    assert chart["elapsed_ms"] >= result["elapsed_ms"]
    assert engines["HARD"].calls == [("probe", 1), ("search", 50)]


def test_a_failed_check_is_a_chart_event_with_its_error_and_the_answer_stands():
    engines = {"EXPERT": _ChartStub(100.0), "HARD": _ChartStub(110.0, raise_=RuntimeError("bad chart"))}
    events = _chart_job(engines)
    assert [e["type"] for e in events][-3:] == ["result", "chart", "end"]
    chart = events[-2]
    assert chart["payload"] is None and chart["check"] == {"other": "HARD", "error": "bad chart"}


def test_a_cancel_during_the_check_ends_the_job_after_its_answer():
    engines = {"EXPERT": _ChartStub(100.0), "HARD": _ChartStub(110.0, raise_=ondemand.Cancelled())}
    events = _chart_job(engines)
    assert [e["type"] for e in events][-3:] == ["result", "cancelled", "end"]


def test_no_contender_no_check():
    engines = {"EXPERT": _ChartStub(100.0), "HARD": _ChartStub(110.0, probe=104.0)}
    job = jobs.Job(job_id="c2")
    jobs.run_search_job(job, _opts(contender=None), engine_for=lambda b, d: engines[d])
    assert [e["type"] for e in _drain(job)][-2:] == ["result", "end"]
    assert engines["HARD"].calls == []


class _Chart:
    def __init__(self, difficulty, level):
        self.difficulty, self.difficulty_level = difficulty, level


class _Library:
    """`ChartLibrary.contenders`/`get` for one song: EXPERT 26 and HARD 18; the contender is
    HARD within the cap; `raise_` makes `contenders` fail."""

    def __init__(self, raise_=None):
        self.raise_ = raise_
        self.caps = []

    def contenders(self, song, difficulty, cap, _fever):
        self.caps.append(cap)
        if self.raise_:
            raise self.raise_
        return (_Chart("HARD", 18),) if difficulty == "EXPERT" and (cap is None or cap >= 18) else ()

    def get(self, song, difficulty):
        return _Chart(difficulty, {"EXPERT": 26, "HARD": 18}[difficulty])


def test_contender_of_reads_the_level_and_the_opt_out(monkeypatch):
    from hbweb import search

    lib = _Library()
    monkeypatch.setattr(search, "_charts_all", lambda: lib)
    assert search.contender_of("m0459", "EXPERT", {"max_level": 30}) == {
        "other": "HARD",
        "levels": {"EXPERT": 26, "HARD": 18},
    }
    assert search.contender_of("m0459", "EXPERT", {"max_level": 17}) is None  # HARD 18 above the cap
    assert search.contender_of("m0459", "EXPERT", {"chart_check": False}) is None
    assert lib.caps == [30, 17]
    # the page opted out: the 202 still names the chart it did not try
    assert search.chart_check_of("m0459", "EXPERT", {"chart_check": False}) == {
        "contender": None,
        "unchecked": {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}},
    }
    assert search.chart_check_of("m0459", "EXPERT", {})["contender"]["other"] == "HARD"
    # Sort by Max, Multi Live and AUTO are checked too, each on the figure its search ranks by
    for play in ({"objective": "max"}, {"multi": True}, {"auto": True}):
        assert search.chart_check_of("m0459", "EXPERT", play) == {
            "contender": {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}
        }
    assert search.chart_check_of("", "EXPERT", {}) == {"contender": None}  # In general: no check


def test_the_other_chart_is_chosen_with_the_fever_the_search_ranks_with(monkeypatch):
    """Score's body states how the run is played, and the chart tried is chosen with that weight."""
    from hbweb import search

    asked = []

    class Library(_Library):
        def contenders(self, song, difficulty, cap, fever):
            asked.append(fever)
            return (_Chart("EASY" if fever == 1.5 else "HARD", 18),)

        def get(self, song, difficulty):
            return _Chart(difficulty, 26)

    monkeypatch.setattr(search, "_charts_all", Library)
    launched = []

    def launch(_runner, opts, _kind):
        launched.append(opts["contender"]["other"])
        return SimpleNamespace(job_id="1")

    monkeypatch.setattr(jobs, "launch", launch)
    for body in ({}, {"multi": True}, {"multi": True, "fever_weight": 0.3}):
        sent = {"song": "m0058", "difficulty": "EXPERT", **body}
        search.start_search(SimpleNamespace(read_json_body=lambda s=sent: s, reply_json=lambda *_a: None))
    assert asked == [0.0, 1.5, 0.3] and launched == ["HARD", "EASY", "HARD"]
    check = search.chart_check_of("m0058", "EXPERT", {"chart_check": False}, 1.5)
    assert check["contender"] is None and check["unchecked"]["other"] == "EASY"
    engines = {"EXPERT": _ChartStub(100.0), "EASY": _ChartStub(106.0, probe=104.0)}
    job = jobs.Job(job_id="easy")
    levels = {"other": "EASY", "levels": {"EXPERT": 26, "EASY": 7}}
    jobs.run_search_job(job, _opts(contender=levels), engine_for=lambda b, d: engines[d])
    chart = _drain(job)[-2]["check"]
    assert chart["wins"] and (chart["other"], chart["other_level"]) == ("EASY", 7)


def test_with_several_other_charts_the_one_the_team_is_worth_most_on_is_searched(monkeypatch):
    """In Multi Live every chart that comes near is probed with the #1 team, and only the best probe is
    searched; none of them near enough, the check tells the best one with no search."""
    from hbweb import search

    class Library(_Library):
        def contenders(self, song, difficulty, cap, fever):
            return _Chart("HARD", 18), _Chart("NORMAL", 12), _Chart("EASY", 7)

        def get(self, song, difficulty):
            return _Chart(difficulty, 26)

    monkeypatch.setattr(search, "_charts_all", Library)
    asked = search.contender_of("m0032", "EXPERT", {}, 1.5)
    assert asked == {
        "other": "HARD",
        "levels": {"EXPERT": 26, "HARD": 18, "NORMAL": 12, "EASY": 7},
        "others": ["HARD", "NORMAL", "EASY"],
    }

    def ran(hard, normal, easy):
        probes = {"HARD": hard, "NORMAL": normal, "EASY": easy}
        engines = {"EXPERT": _ChartStub(100.0)} | {d: _ChartStub(104.0, probe=v) for d, v in probes.items()}
        job = jobs.Job(job_id="several")
        jobs.run_search_job(job, _opts(contender=asked), engine_for=lambda b, d: engines[d])
        return _drain(job)[-2]["check"], {d: [c[0] for c in engines[d].calls] for d in probes}

    check, calls = ran(99.0, 101.0, 95.0)
    assert check["wins"] and (check["other"], check["other_level"], check["probe"]) == ("NORMAL", 12, 101.0)
    assert calls == {"HARD": ["probe"], "NORMAL": ["probe", "search"], "EASY": ["probe"]}
    check, calls = ran(90.0, 91.0, 95.0)
    assert not check["searched"] and (check["other"], check["other_level"]) == ("EASY", 7)
    assert check["gain"] == pytest.approx(-0.05)
    assert calls == {"HARD": ["probe"], "NORMAL": ["probe"], "EASY": ["probe"]}
    # an engine that scores the first teams on all of them at once: only the best one is probed
    seen = []

    def quick_on(self, song, teams, names, objective):
        seen.append((song, teams, names, objective))
        return {"HARD": 98.0, "NORMAL": 102.0, "EASY": 90.0}

    monkeypatch.setattr(_ChartStub, "quick_on", quick_on, raising=False)
    check, calls = ran(120.0, 101.0, 95.0)
    assert check["wins"] and check["other"] == "NORMAL"
    assert calls == {"HARD": [], "NORMAL": ["probe", "search"], "EASY": []}
    first = ("L", ["c1", "c2", "c3", "c4", "c5"])
    assert seen == [("m0342", [first], ["HARD", "NORMAL", "EASY"], "expected")]

    # it cannot score them: the #1 is probed on each, as without it
    def broken(self, *_asked):
        raise RuntimeError("no leaf")

    monkeypatch.setattr(_ChartStub, "quick_on", broken)
    check, calls = ran(99.0, 101.0, 95.0)
    assert check["wins"] and check["other"] == "NORMAL" and "error" not in check
    assert calls == {"HARD": ["probe"], "NORMAL": ["probe", "search"], "EASY": ["probe"]}


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_the_engine_scores_the_first_teams_on_the_other_charts_by_the_figure_asked(monkeypatch, objective):
    import chart_check

    from hbuilder.domain import team as team_mod

    eng, _calls = _fake_engine(n_cards=8)
    eng.by_id = {c.id: c for c in eng.reps}
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand.leaf_inputs, "charts_path", lambda difficulty: difficulty)
    library = SimpleNamespace(get=lambda song, difficulty: f"{song}/{difficulty}")
    monkeypatch.setattr(ondemand.leaf_inputs, "chart_library", lambda _path: library)
    asked = []
    monkeypatch.setattr(chart_check, "quick_figures", lambda *a: asked.append(a) or [3.0, 4.0])
    ids = [c.id for c in eng.reps]
    got = eng.quick_on("m0002", [(ids[0], ids[1:6])], ["HARD", "EASY"], objective)
    assert got == {"HARD": 3.0, "EASY": 4.0}
    team = SimpleNamespace(leader=eng.reps[0], members=tuple(eng.reps[1:6]))
    assert asked == [(eng.pool.ctx, [team], ["m0002/HARD", "m0002/EASY"], objective == "max")]


def test_contender_of_never_fails_the_search(monkeypatch):
    """The check is an extra after the answer: a library that cannot answer leaves the search
    without it (None), never a 500 from the route."""
    from hbweb import search

    monkeypatch.setattr(search, "_charts_all", lambda: _Library(raise_=ValueError("broken chart")))
    assert search.contender_of("m0459", "EXPERT", {}) is None

    def missing():
        raise FileNotFoundError("charts_all.json")

    monkeypatch.setattr(search, "_charts_all", missing)
    assert search.contender_of("m0459", "EXPERT", {}) is None


@pytest.mark.parametrize("top", [3, 53])
def test_a_search_by_max_serves_every_row_on_its_best_board(monkeypatch, top):
    from itertools import combinations

    from hbuilder.domain import team as team_mod

    eng, calls = _fake_engine(n_cards=8)
    filters = ondemand.Filters(leader_card=eng.reps[0].id)
    sets = list(combinations(range(8), 5))
    ranking = [(float(len(sets) - k), 0, s) for k, s in enumerate(sets)]
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand.joint_search, "search", lambda *a, **kw: {"ranking": ranking, "stats": {}})
    # a head of 50 of the 56 teams, so a list of 53 has rows past it
    monkeypatch.setattr(search_steps, "MAX_BOARDS_HEAD", 50)
    # no climb from the served rows
    monkeypatch.setattr(search_steps, "SERVED_CLIMB", 0)
    result = eng.search("m0002", filters, objective="max", top=top)
    assert not any(kind in ("both_max", "ceiling", "both") for _n, kind in calls)
    assert len(result["ranking"]) == top
    assert all(r["song_max"] is not None and r["refined"] is not False for r in result["ranking"])


def test_a_song_within_the_materials_is_searched_in_the_plain_order_too(monkeypatch):
    """One song with its boards planned within the materials: the search ranks by the count lens and
    also gets each team's plain value, the second order it tries every leader in
    (`joint_search.search`'s `also`). With the boards as they are there is one order."""
    from hbuilder.domain import team as team_mod

    class Searched(Exception):
        pass

    def search(pool, leaders, score_pairs, also=None, **_kw):
        pairs = [(0, (0, 1, 2, 3, 4)), (1, (2, 3, 4, 5, 6))]
        ranked = score_pairs(pairs)
        raise Searched(ranked, None if also is None else [also(*pair) for pair in pairs])

    def searched(assumptions):
        eng, _calls = _fake_engine(n_cards=8)
        plain = eng.pool.batch_score

        def batch_score(teams, chart_indices=None, refine_activation=None, **kw):
            if refine_activation == "lens_both":
                return [(v, 3 * v) for v in plain(teams, chart_indices)]
            return plain(teams, chart_indices, refine_activation, **kw)

        eng.pool.batch_score = batch_score
        eng.assumptions = ondemand.parse_assumptions(assumptions)
        with pytest.raises(Searched) as at:
            eng.search("m0002", ondemand.Filters(), objective="expected", top=5)
        return at.value.args

    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand.joint_search, "search", search)
    ranked, second = searched({"boards": "plan"})
    assert ranked == [3 * v for v in second] and second[0] != second[1]
    assert searched({"boards": "as_is"})[1] is None


def _searched_with_seeds(monkeypatch, never=()):
    """`joint_search.search` stand-in: every allowed set under every leader but the pairs `never`,
    ranked by the search's own value (`score_pairs`); returns the seeds of each call, as (leader
    id, sorted member ids)."""
    from itertools import combinations

    from hbuilder.domain import team as team_mod

    seen: list[set] = []

    def search(pool, leaders, score_pairs, seeds=(), require=(), allowed=None, **kw):
        seen.append({(leaders[li].id, tuple(sorted(pool[i].id for i in s))) for li, s in seeds})
        pairs = [
            (li, s)
            for li in range(len(leaders))
            for s in combinations(range(len(pool)), 5)
            if (li, s) not in never and all(r in s for r in require) and (allowed is None or allowed(li, s))
        ]
        ranked = sorted(zip(score_pairs(pairs), pairs), key=lambda r: (-r[0], r[1]))
        return {"ranking": [(v, li, s) for v, (li, s) in ranked], "stats": {}}

    monkeypatch.setattr(ondemand.joint_search, "search", search)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand.Engine, "served", search_steps.ServedTeams())
    return seen


def _extras_seen(monkeypatch) -> list[set]:
    """`search_steps.allowed_pairs` spy: the extras of each search, as (leader id, sorted member ids)."""
    real = search_steps.allowed_pairs
    seen: list[set] = []

    def spy(teams, leaders, pool, require, allowed):
        got = real(teams, leaders, pool, require, allowed)
        seen.append({(leaders[li].id, tuple(sorted(pool[i].id for i in s))) for li, s in got})
        return got

    monkeypatch.setattr(search_steps, "allowed_pairs", spy)
    return seen


def test_one_song_search_serves_beside_its_own_the_rows_served_before_and_on_the_other_chart(monkeypatch):
    """A search starts from its own hints only (the search's best of the last same request); the
    rows served before for it, those served under other filters that meet its own and those
    served for it on the song's other chart are its extras, served beside its own rows."""
    seen = _searched_with_seeds(monkeypatch)
    extras = _extras_seen(monkeypatch)
    eng, _calls = _fake_engine(n_cards=8, n_charts=2)
    first = eng.search("m0000", ondemand.Filters(), objective="expected", top=ondemand.RANKING)
    served = [(r["leader"], tuple(sorted(r["members"]))) for r in first["ranking"]]
    assert len(served) > ondemand.HINTS and not seen[-1] and not extras[-1]
    (hints,) = eng.hints.values()
    assert len(hints) == ondemand.HINTS
    # a repeat: seeded by the hints alone; every row served is an extra
    eng.search("m0000", ondemand.Filters(), objective="expected", top=ondemand.RANKING)
    assert seen[-1] == {(l, tuple(sorted(ms))) for l, ms in hints}
    assert set(served) <= extras[-1]
    # two members required: no seeds (no hints of its own yet); the rows served without them that
    # have both are extras, and nothing else
    a, b = served[0][1][:2]
    eng.search("m0000", ondemand.Filters(require=(a, b)), objective="expected", top=5)
    assert not seen[-1]
    assert {t for t in served if a in t[1] and b in t[1]} <= extras[-1]
    assert extras[-1] and all(a in ms and b in ms for _l, ms in extras[-1])
    # a pinned leader: the rows it led
    leader = served[0][0]
    eng.search("m0000", ondemand.Filters(leader_card=leader), objective="expected", top=5)
    assert not seen[-1] and {t for t in served if t[0] == leader} <= extras[-1]
    # by Max the expected rows are not extras (another objective)
    eng.search("m0000", ondemand.Filters(), objective="max", top=5)
    assert not seen[-1] and not extras[-1]
    # the same request on the song's HARD chart (another engine): the EXPERT rows are extras
    hard, _ = _fake_engine(n_cards=8, n_charts=2)
    hard.difficulty = "HARD"
    hard.search("m0000", ondemand.Filters(), objective="expected", top=5)
    assert not seen[-1] and set(served[: search_steps.SHOWN_ROWS]) <= extras[-1]
    # ... and not on another basis
    other, _ = _fake_engine(n_cards=8, n_charts=2)
    other.basis, other.difficulty = "maxed", "HARD"
    other.search("m0000", ondemand.Filters(), objective="expected", top=5)
    assert not extras[-1]


def test_the_teams_served_before_come_from_the_same_request_its_other_chart_and_its_other_pins(monkeypatch):
    """`ServedTeams.beside`: the request's own, then those of the same pins on the song's other chart (the
    rows a page lists), then those under other pins; no other request's, nor other pins on the other chart."""
    monkeypatch.setattr(search_steps, "SHOWN_ROWS", 2)
    monkeypatch.setattr(search_steps, "SERVED_HELD", 5)
    served = search_steps.ServedTeams()
    a, b, c, d, e, f = ((leader, ("x", "y")) for leader in "abcdef")
    ask = "maxed", "event", "m0001"
    served.hold(ask, "EXPERT", "", [a, b, a])
    served.hold(ask, "EXPERT", "pinned", [c])
    served.hold(ask, "HARD", "", [d, e, f])
    served.hold(ask, "HARD", "pinned", [f])
    served.hold(("maxed", "score", "m0001"), "EXPERT", "", [f])
    assert served.beside(ask, "EXPERT", "") == [a, b, d, e, c]
    assert served.beside(ask, "HARD", "") == [d, e, f, a, b, f]
    assert served.beside(("maxed", "event", "m0002"), "EXPERT", "") == []
    # the newest requests are kept, one asked again among them
    served.hold(ask, "EXPERT", "", [b])
    served.hold(ask, "HARD", "other", [])
    assert served.beside(ask, "EXPERT", "") == [b, d, e]


def test_an_account_written_again_forgets_the_teams_served_on_it_and_no_other():
    served = search_steps.ServedTeams()
    asks = [(basis, "score", "m0001") for basis in ("account", "maxed")]
    for ask in asks:
        served.hold(ask, "EXPERT", "", [("a", ("x", "y"))])
    served.refreshed(("as first found",))  # the first search: nothing to compare with
    served.refreshed(("as first found",))  # the next one, no refresh between them
    assert all(served.beside(ask, "EXPERT", "") for ask in asks)
    served.refreshed(("written again",))
    assert [bool(served.beside(ask, "EXPERT", "")) for ask in asks] == [False, True]


@pytest.mark.parametrize("finds", [True, False])
def test_one_song_search_by_max_climbs_from_its_best_rows(monkeypatch, finds):
    """By Max the search climbs from its best rows; a team the climb finds above the last row
    shown is served without a second search, and only it gets its best boards then."""
    new = (1, (0, 2, 3, 4, 7))  # a team the search never proposes
    seen = _searched_with_seeds(monkeypatch, never={new})
    eng, _calls = _fake_engine(n_cards=8, n_charts=2)
    boarded: list[int] = []
    levels = type(eng.pool).batch_board_levels

    def counted(self, teams, chart, max_order=False):
        boarded.append(len(teams))
        return levels(self, teams, chart, max_order)

    monkeypatch.setattr(type(eng.pool), "batch_board_levels", counted)
    starts: list = []

    def climb(pool, leaders, score, start, **kw):
        starts.append(list(start))
        values = score([*start, new]) if finds else score(list(start))
        pairs = [*start, new] if finds else list(start)
        return {"ranking": [(1e9 if p == new else v, *p) for v, p in zip(values, pairs)], "stats": {}}

    monkeypatch.setattr(ondemand.joint_search, "climb", climb)
    eng.search("m0000", ondemand.Filters(), objective="max", top=5)
    assert len(seen) == 1 and len(starts) == 1 and len(starts[0]) == search_steps.SERVED_CLIMB
    (held,) = eng.served._held.values()
    pool, _usable = ondemand.candidates(eng.reps, ondemand.Filters())
    team = (eng.reps[new[0]].id, tuple(pool[i].id for i in new[1]))
    assert (team in held) is finds
    assert boarded[0] == min(search_steps.MAX_BOARDS_HEAD, 8 * 56)
    # the climb's team is boarded alone, after the head
    assert sum(boarded[1:]) == (1 if finds else 0)
    # by the expectation, no climb
    eng.search("m0001", ondemand.Filters(), objective="expected", top=5)
    assert len(starts) == 1


def test_rows_served_under_other_filters_are_extras_only_where_these_allow(monkeypatch):
    _searched_with_seeds(monkeypatch)
    extras = _extras_seen(monkeypatch)
    eng, _ = _fake_engine(n_cards=8, n_charts=2)
    eng.search("m0000", ondemand.Filters(), objective="expected", top=ondemand.RANKING)
    eng.search("m0000", ondemand.Filters(no_leader_overlap=True), objective="expected", top=5)
    member = {c.id: c.member for c in eng.reps}
    assert extras[-1]
    assert all(member[leader] not in {member[m] for m in ms} for leader, ms in extras[-1])


def test_a_one_song_search_by_max_serves_the_best_of_its_boarded_head(monkeypatch):
    """More teams get their best boards (MAX_BOARDS_HEAD) than are served: RANKING rows, best first."""
    _searched_with_seeds(monkeypatch)
    monkeypatch.setattr(search_steps, "SERVED_CLIMB", 0)
    eng, _ = _fake_engine(n_cards=9, n_charts=2)
    got = eng.search("m0000", ondemand.Filters(), objective="max", top=ondemand.RANKING)
    values = [r["song_max"] for r in got["ranking"]]
    assert got["ranking_size"] == len(values) == ondemand.RANKING < search_steps.MAX_BOARDS_HEAD
    assert values == sorted(values, reverse=True)


@pytest.mark.parametrize("which", ["no_leader_overlap", "require"])
def test_a_climbed_search_serves_only_the_teams_its_filters_allow(monkeypatch, which):
    """The search scores teams its filters reject while it learns (`joint_search.search`: only
    the allowed ones are reported); when the climb serves the rows again from everything scored,
    those teams stay out."""
    from itertools import combinations

    from hbuilder.domain import team as team_mod

    def search(pool, leaders, score_pairs, require=(), allowed=None, **kw):
        pairs = [(li, s) for li in range(len(leaders)) for s in combinations(range(len(pool)), 5)]
        values = score_pairs(pairs)
        ranked = [
            (v, li, s)
            for v, (li, s) in zip(values, pairs)
            if all(r in s for r in require) and (allowed is None or allowed(li, s))
        ]
        return {"ranking": sorted(ranked, key=lambda r: (-r[0], r[1], r[2])), "stats": {}}

    def climb(pool, leaders, score, start, require=(), allowed=None, **kw):
        # one allowed team the search ranked last, now worth the most, and one the filters reject
        every = [(li, s) for li in range(len(leaders)) for s in combinations(range(len(pool)), 5)]
        pairs = [
            (li, s) for li, s in every if all(r in s for r in require) and (allowed is None or allowed(li, s))
        ]
        values = score(pairs)
        _v, li, s = min(zip(values, *zip(*pairs)))
        rejected = next(p for p in every if p not in set(pairs))
        return {"ranking": [(2e9, *rejected), (1e9, li, s)], "stats": {}}

    monkeypatch.setattr(ondemand.joint_search, "search", search)
    monkeypatch.setattr(ondemand.joint_search, "climb", climb)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)
    monkeypatch.setattr(ondemand.Engine, "served", search_steps.ServedTeams())
    eng, _ = _fake_engine(n_cards=8, n_charts=2)
    member = {c.id: c.member for c in eng.reps}
    required = eng.reps[3].id
    filters = (
        ondemand.Filters(no_leader_overlap=True)
        if which == "no_leader_overlap"
        else ondemand.Filters(require=(required,))
    )
    got = eng.search("m0000", filters, objective="max", top=ondemand.RANKING)
    assert got["ranking"]
    for r in got["ranking"]:
        if which == "no_leader_overlap":
            assert member[r["leader"]] not in {member[m] for m in r["members"]}
        else:
            assert required in r["members"]


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
@pytest.mark.parametrize("objective", ["expected", "max"])
def test_no_row_is_lower_than_the_search_alone_serves_and_the_extras_never_steer_it(monkeypatch, objective):
    """A page's flow of requests (cold, repeat, the #1's leader pinned, two of its members
    required, a card of rows 2-10 left out, back, the other chart), on engines with the extras
    (rows served before, other filters, the other chart, the climb by Max) and on engines without
    them: each search gets the same seeds on both, and row k with them is worth at least row k
    without them, for every k."""
    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )
    real_search = ondemand.joint_search.search
    figure = "song_max" if objective == "max" else "best"
    # a short search, so that it misses teams the extras bring
    effort = {"max_rounds": 1, "climb_rounds": 1}

    def run(extras: bool, requests=None, head: int = ondemand.RANKING):
        seeds: list = []

        def search(pool, leaders, score_pairs, **kw):
            seeds.append(
                sorted((leaders[li].id, tuple(pool[i].id for i in s)) for li, s in kw.get("seeds") or ())
            )
            return real_search(pool, leaders, score_pairs, **kw)

        with monkeypatch.context() as m:
            m.setattr(ondemand.joint_search, "search", search)
            m.setattr(ondemand.Engine, "served", search_steps.ServedTeams())
            if not extras:
                # the search alone, as it served before the extras: its own head of best boards
                m.setattr(search_steps.ServedTeams, "beside", lambda *_a: [])
                m.setattr(search_steps, "climbed", lambda *_a, **_kw: [])
                m.setattr(search_steps, "MAX_BOARDS_HEAD", head)
            expert, _ = _fake_engine(n_cards=16)
            hard, _ = _fake_engine(n_cards=16)
            hard.difficulty = "HARD"
            # a rugged landscape: each team's value moves by a fixed amount of its own
            smooth = type(expert.pool).batch_score

            def rugged(self, teams, *a, **kw):
                values = smooth(self, teams, *a, **kw)
                if kw.get("ceiling"):
                    return values  # the stand-in's Max is taken off the rugged expectation already
                # ... and each refinement level (and so each best board) by another amount of its
                # own, so a refined or boarded order is not the search's: a team the extras pushed
                # out of a head would serve a lower row
                level = a[1] if len(a) > 1 else kw.get("refine_activation")
                lift = level is True or level == 2
                bumps = [
                    (zlib.crc32(" ".join([t.leader.id, *sorted(m.id for m in t.members)]).encode()) % 1000)
                    * 2.0
                    + (
                        (
                            zlib.crc32(f"{level} {t.leader.id} {sorted(m.id for m in t.members)}".encode())
                            % 1000
                        )
                        * 3.0
                        if lift
                        else 0.0
                    )
                    for t in teams
                ]
                return [
                    (v[0] + d, v[1] + d) if isinstance(v, tuple) else v + d for v, d in zip(values, bumps)
                ]

            for e in (expert, hard):
                m.setattr(type(e.pool), "batch_score", rugged)
            answers = [
                expert.search(
                    "m0002", ondemand.Filters(), objective=objective, top=ondemand.RANKING, effort=effort
                )
            ]
            if requests is None:
                rows = answers[0]["ranking"]
                lead, members = rows[0]["leader"], rows[0]["members"]
                other = next(m for r in rows[1:10] for m in r["members"] if m not in members)
                requests = [
                    (expert, ondemand.Filters()),
                    (expert, ondemand.Filters(leader_card=lead)),
                    (expert, ondemand.Filters(require=tuple(members[:2]))),
                    (expert, ondemand.Filters(exclude=(other,))),
                    (expert, ondemand.Filters()),
                    (hard, ondemand.Filters()),
                ]
            for which, filters in requests:
                eng = expert if which is expert or which == "expert" else hard
                answers.append(
                    eng.search("m0002", filters, objective=objective, top=ondemand.RANKING, effort=effort)
                )
            spec = [("expert" if e is expert else "hard", f) for e, f in requests]
        return answers, seeds, spec

    alone, alone_seeds, spec = run(False)
    both, both_seeds, _ = run(True, spec)
    assert both_seeds == alone_seeds
    # ... and against the search alone with the same head of best boards
    same_head, same_seeds, _ = run(False, spec, search_steps.MAX_BOARDS_HEAD)
    assert same_seeds == alone_seeds
    lifted = 0
    for got, base, same in zip(both, alone, same_head):
        mine = [r[figure] for r in got["ranking"]]
        for theirs in ([r[figure] for r in base["ranking"]], [r[figure] for r in same["ranking"]]):
            assert len(mine) >= len(theirs)
            assert all(a >= b for a, b in zip(mine, theirs)), (mine, theirs)
        theirs = [r[figure] for r in base["ranking"]]
        lifted += mine[: len(theirs)] != theirs
    # the extras do serve something here: some answer has a row the search alone did not
    assert lifted


@pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")
def test_in_general_and_a_search_without_extras_take_none_and_do_not_climb(monkeypatch):
    from hbuilder.domain import team as team_mod

    monkeypatch.setattr(
        team_mod, "Team", lambda leader, members: SimpleNamespace(leader=leader, members=members)
    )
    monkeypatch.setattr(ondemand.Engine, "served", search_steps.ServedTeams())
    monkeypatch.setattr(ondemand, "GENERAL_SAMPLE", 3)
    monkeypatch.setattr(ondemand, "SAMPLE_TRAIN", 40)
    asked: list = []
    real = search_steps.ServedTeams.beside
    monkeypatch.setattr(
        search_steps.ServedTeams, "beside", lambda self, *a: asked.append("extras") or real(self, *a)
    )
    monkeypatch.setattr(search_steps, "climbed", lambda *_a: asked.append("climb") or [])
    eng, _ = _fake_engine()
    eng.search(None, objective="max")
    eng.search(None, objective="expected")
    eng.search("m0002", objective="max", extras=False)
    eng.search("m0002", objective="expected", extras=False)
    assert asked == []
    eng.search("m0002", objective="max")
    assert asked == ["extras", "climb"]


def _refined(level1, level2, rows, own=None, plain=None):
    """`search_steps.Goal.refined` of teams named by their position, `level1` their level 1 values and
    `level2(value)` theirs at level 2 (a ceiling twice the value), each plain 5 below unless `plain` says:
    `(level, value, ceiling)` of each, and the level 1 values of those level 2 was asked for."""
    asked: list = []

    def develop(teams, level):
        if level == 2:
            asked.append(list(teams))
        return [(v, 2 * v) for v in (teams if level == 1 else map(level2, teams))]

    goal = search_steps.Goal(None, lambda k: level1[k])
    ranking = [(v, k) for k, v in enumerate(plain or [v - 5.0 for v in level1])]
    return goal.refined(ranking, develop, rows, own), asked


def test_a_refined_team_keeps_the_best_of_its_boards_and_a_tie_the_lower_level():
    """Each team at its best value of the three, its level the board that value is of; no better board,
    the plain one, whose ceiling is not known here."""
    got, _asked = _refined(
        [100.0, 99.0, 98.0, 97.0], lambda v: 101.0 if v == 100.0 else v, 9, plain=[100.0, 99.5, 97.0, 97.0]
    )
    assert got == [(2, 101.0, 202.0), (0, 99.5, None), (1, 98.0, 196.0), (0, 97.0, None)]


def test_extras_do_not_move_the_search_s_own_level_2_refinements(monkeypatch):
    """`Goal.refined` with extras after the search's own head: the head's teams refined at
    level 2 are the ones it gets without them, however high the extras score."""
    monkeypatch.setattr(plan_cut, "COUNTED", Cut(0, 0.01, 2))
    own = [100.0, 99.5, 99.4, 90.0]
    extra = [200.0, 199.0, 150.0]
    got, asked = _refined(own + extra, lambda v: v + 1.0, 0, len(own))
    levels, values, _ceilings = zip(*got)
    # the head's own two within 1 % of its best, and the extras' two within 1 % of the best of all
    assert asked == [[100.0, 99.5, 200.0, 199.0]]
    assert levels == (2, 2, 1, 1, 2, 2, 1)
    assert values[:4] == (101.0, 100.5, 99.4, 90.0)
    # without extras, the same head
    assert _refined(own, lambda v: v + 1.0, 0, len(own))[1] == [[100.0, 99.5]]


def test_every_row_served_gets_level_2_and_is_ranked_by_it(monkeypatch):
    """`Goal.refined` refines at level 2 every row served (RANKING of them), not only the
    rows near the best: a row 4 % below the #1 whose frequency counts are worth +2 % is served
    at that value and ranked by it, above the row level 2 does not lift."""
    monkeypatch.setattr(plan_cut, "COUNTED", Cut(0, 0.015, 32))
    level1 = [100.0, 97.0, 96.0, 95.5]
    level2 = {96.0: 97.92}
    got, (asked,) = _refined(level1, lambda v: level2.get(v, v), ondemand.RANKING)
    assert sorted(asked) == [95.5, 96.0, 97.0, 100.0]
    assert got == [(1, 100.0, 200.0), (1, 97.0, 194.0), (2, 97.92, 195.84), (1, 95.5, 191.0)]


def test_level_2_reaches_the_teams_just_below_the_last_row(monkeypatch):
    """Of the refined head, level 2 goes to the best `rows` and to the teams below the last of
    them by at most its share, which it can lift among them; a team further below is left
    alone."""
    monkeypatch.setattr(plan_cut, "COUNTED", Cut(0, 0.015, 32))
    monkeypatch.setattr(plan_cut, "COUNTED_ROWS", Cut(0, 0.01, None))
    # level 1 values, best first; level 2 lifts the 3rd (+2 %) and the 5th (+1.5 %)
    level1 = [100.0, 97.0, 96.0, 95.5, 95.2, 90.0]
    level2 = {96.0: 97.92, 95.2: 96.628}
    got, asked = _refined(level1, lambda v: level2.get(v, v), 4)
    levels, values, ceilings = zip(*got)
    # the best 4 and the 5th (0.3 % below the 4th); the 6th is 5.8 % below
    assert sorted(v for batch in asked for v in batch) == [95.2, 95.5, 96.0, 97.0, 100.0]
    assert values == (100.0, 97.0, 97.92, 95.5, 96.628, 90.0)
    assert levels == (1, 1, 2, 1, 2, 1)
    assert ceilings == tuple(2 * v for v in values)
    # served best first, the 5th team now 4th: every row of the best 4 had level 2
    served = sorted(range(len(values)), key=lambda k: -values[k])[:4]
    assert served == [0, 2, 1, 4]


def test_rows_rule_keeps_the_head_s_own_rows_with_extras(monkeypatch):
    """With extras above the search's own head, the head's own rows still get level 2 (chosen
    among themselves, as without the extras), and the extras that rank among the rows of all."""
    monkeypatch.setattr(plan_cut, "COUNTED", Cut(0, 0.0, 32))
    monkeypatch.setattr(plan_cut, "COUNTED_ROWS", Cut(0, 0.0, None))
    own = [100.0, 99.0, 98.0, 97.0]
    extra = [200.0, 199.0, 50.0]
    _got, (asked,) = _refined(own + extra, lambda v: v, 2, len(own))
    assert sorted(asked) == [99.0, 100.0, 199.0, 200.0]


def test_a_cut_takes_the_rows_served_and_the_teams_just_below():
    values = [10.0, 9.0, 8.0, 7.96, 7.0]
    assert Cut(3, 0.01, None).pick(values) == [0, 1, 2, 3]
    assert Cut(3, 0.0, None).pick(values) == Cut(3, 0.01).pick(values) == [0, 1, 2]
    assert Cut(0, 0.01, None).pick(values) == []
    # at most `spare` of those just below, and of the ones near a value named
    assert Cut(1, 0.5, 2).pick(values) == Cut(0, 0.5, 3).pick(values, bar=10.0) == [0, 1, 2]
    # fewer teams than rows: all of them
    assert Cut(9, 0.0, None).pick(values[2:]) == [0, 1, 2]


def test_max_boards_serves_the_highest_max_and_a_tie_keeps_the_lower_level():
    """Objective Max: each team on the board whose Max is highest among the plain develop and
    the two activation refinements; equal Max keeps the lower level."""
    import ondemand

    per_level = {
        False: [(10.0, 100.0), (10.0, 100.0), (10.0, 100.0)],
        True: [(11.0, 104.0), (11.0, 100.0), (11.0, 103.0)],
        2: [(12.0, 103.0), (12.0, 100.0), (12.0, 105.0)],
    }
    eng = ondemand.Engine.__new__(ondemand.Engine)
    eng.pool = SimpleNamespace(
        batch_board_levels=lambda teams, chart, max_order=False: (
            list(zip(*per_level.values()))[: len(teams)] if max_order else []
        )
    )
    teams = [SimpleNamespace(leader=SimpleNamespace(id=x), members=()) for x in "abc"]
    assert eng._max_boards(teams, (0,)) == [
        (True, 11.0, 104.0),
        (False, 10.0, 100.0),
        (2, 12.0, 105.0),
    ]
    assert eng._max_boards([], (0,)) == []


def test_best_boards_are_worked_out_once_per_team_chart_and_objective():
    """A team's best boards are kept (`boards_held`): asked again, on the same chart and for the
    same objective, the pool is not asked; another chart, objective or team is worked out."""
    asked = []

    def levels(teams, chart, max_order=False):
        asked.append(([t.leader.id for t in teams], chart, max_order))
        return [((10.0 + chart, 100.0 + ord(t.leader.id)), (11.0, 90.0), (12.0, 80.0)) for t in teams]

    eng = ondemand.Engine.__new__(ondemand.Engine)
    eng.pool = SimpleNamespace(batch_board_levels=levels)
    a, b, c = (
        SimpleNamespace(leader=SimpleNamespace(id=x), members=(SimpleNamespace(id="m"),)) for x in "abc"
    )
    first = eng._max_boards([a, b], (0,))
    assert asked == [(["a", "b"], 0, True)]
    # the same teams again, one new and one twice: only the new one is worked out, all in order
    assert eng._max_boards([b, c, a, c], (0,)) == [
        first[1],
        *eng._max_boards([c], (0,)),
        first[0],
        eng._max_boards([c], (0,))[0],
    ]
    assert asked[1:] == [(["c"], 0, True)]
    # another chart and another objective are other boards
    eng._max_boards([a], (1,))
    eng._best_boards([a], (0,), "expected")
    assert asked[2:] == [(["a"], 1, True), (["a"], 0, False)]


def test_sort_by_max_reaches_the_search_as_the_max_objective():
    """Sort by Max on a song is a Max search (the job passes the objective on); the request
    states the expected score otherwise (`search.start_search`)."""
    for objective in ("max", "expected"):
        stub = _Stub()
        jobs.run_search_job(
            jobs.Job(job_id="o"), _opts(objective=objective), engine_for=lambda b, d, s=stub: s
        )
        assert stub.objective == objective and stub.screened == (objective == "max")
    # a job whose options do not state the objective is refused, never run as the expectation
    stub = _Stub()
    job = jobs.Job(job_id="d")
    opts = _opts()
    del opts["objective"]
    jobs.run_search_job(job, opts, engine_for=lambda b, d: stub)
    assert "error" in [e["type"] for e in _drain(job)] and not stub.calls


def test_a_direct_probe_skips_the_pinned_search_and_a_better_probe_tops_the_other_chart():
    """`jobs._check_chart` with `probe_at` (the team's served value, `Engine.served_value`): no
    pinned search when the full search's #1 is the best; when the probed team scores above that
    #1 it is the other chart's #1, its row from a pinned search, and the gain is its own."""
    members = ["c1", "c2", "c3", "c4", "c5"]
    first = {"difficulty": "EXPERT", "ranking": [{"best": 100.0, "leader": "L", "members": members}]}
    contender = {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}

    def run(probe_value, full_value):
        calls = []

        def search_at(diff, filters, *, top, progress=None, eng=None):
            pinned = bool(filters.leader_card)
            calls.append(("pinned" if pinned else "full", diff))
            rows = (
                [{"best": probe_value, "leader": "L", "members": members}]
                if pinned
                else [{"best": full_value, "leader": "M", "members": members}]
            )
            return {"difficulty": diff, "ranking": rows}

        def probe_at(diff, leader, ms):
            calls.append(("direct", diff))
            return probe_value

        ev = jobs._check_chart(
            first,
            "EXPERT",
            contender,
            ondemand.Filters(),
            search_at,
            5,
            probe_at=probe_at,
            objective="expected",
        )
        return ev, calls

    ev, calls = run(99.0, 103.0)
    assert calls == [("direct", "HARD"), ("full", "HARD")]
    assert ev["check"]["wins"] and ev["payload"]["ranking"][0]["leader"] == "M"
    ev, calls = run(104.0, 102.0)
    assert calls == [("direct", "HARD"), ("full", "HARD"), ("pinned", "HARD")]
    assert ev["payload"]["ranking"][0]["leader"] == "L"
    assert ev["check"]["other_best"] == 104.0 and ev["check"]["gain"] == pytest.approx(0.04)
    ev, calls = run(90.0, 200.0)
    assert calls == [("direct", "HARD")]
    assert not ev["check"]["searched"] and ev["check"]["gain"] == pytest.approx(-0.1)


def test_the_other_chart_is_judged_on_the_figure_the_search_ranks_by():
    """Sort by Max: the probe, the gate, the other chart's #1 and the gain are Max figures
    (`jobs.ranked_value`), never the expectation the rows also carry; by the expected score the
    same rows decide the other way. The job hands its objective to the check."""
    members = ["c1", "c2", "c3", "c4", "c5"]
    first = {"ranking": [{"best": 100.0, "song_max": 200.0, "leader": "L", "members": members}]}
    contender = {"other": "HARD", "levels": {"EXPERT": 26, "HARD": 18}}
    # HARD: a higher Max (+6 %), a lower expectation (-2 %)
    probe = {"best": 99.0, "song_max": 199.0, "leader": "L", "members": members}
    full = {"best": 98.0, "song_max": 212.0, "leader": "M", "members": members}

    def search_at(diff, filters, *, top, progress=None, eng=None):
        return {"difficulty": diff, "ranking": [probe if filters.leader_card else full]}

    by_max = jobs._check_chart(first, "EXPERT", contender, ondemand.Filters(), search_at, 5, objective="max")
    cc = by_max["check"]
    assert (cc["objective"], cc["probe"], cc["other_best"]) == ("max", 199.0, 212.0)
    assert cc["wins"] and cc["gain"] == pytest.approx(0.06) and by_max["payload"]["ranking"] == [full]
    by_expected = jobs._check_chart(
        first, "EXPERT", contender, ondemand.Filters(), search_at, 5, objective="expected"
    )
    cc = by_expected["check"]
    # the probed team (99) beats the search's #1 (98): it is the other chart's #1, still -1 %
    assert (cc["objective"], cc["probe"], cc["other_best"]) == ("expected", 99.0, 99.0)
    assert cc["searched"] and not cc["wins"] and by_expected["payload"] is None
    assert cc["gain"] == pytest.approx(-0.01)

    class _MaxStub(_ChartStub):
        def search(self, song, filters, *, emit, cancel, top, objective, screened):
            # a song by the Max: the job asks for the team screen's teams, on both charts
            self.objective = objective
            assert screened
            out = super().search(song, filters, emit=emit, cancel=cancel, top=top, objective=objective)
            for r in out["ranking"]:
                r["song_max"] = 2 * r["best"] if song == "m0342" and self is engines["HARD"] else r["best"]
            return out

    engines: dict = {}
    engines.update(EXPERT=_MaxStub(100.0), HARD=_MaxStub(99.0, probe=99.0))
    chart = _chart_job(engines, objective="max")[-2]
    # the HARD rows' Max doubles their expectation: a win by Max that the expectation misses
    assert engines["HARD"].objective == "max" and chart["check"]["wins"]
    assert chart["check"]["gain"] == pytest.approx(0.98)


@pytest.mark.parametrize("objective", ["max", "expected"])
@pytest.mark.parametrize(
    ("other", "wins"), [(4_000_000, False), (4_019_999, False), (4_020_000, True), (4_020_001, True)]
)
def test_the_minimum_gain_is_inclusive_and_exact(objective, other, wins):
    """+0.5 % exactly is a win: the decision compares the scores (200 x gain >= first), not a
    quotient minus one that rounds 4,020,000 / 4,000,000 - 1 below 0.005. A tie keeps the pick;
    any gain under the minimum is sent without winning."""
    members = ["a", "b", "c", "d", "e"]

    def row(value):
        return {"best": value, "song_max": value, "leader": "L", "members": members}

    ev = jobs._check_chart(
        {"ranking": [row(4_000_000)]},
        "EXPERT",
        {"other": "HARD"},
        ondemand.Filters(),
        lambda *a, **kw: {"ranking": [row(other)]},
        3,
        probe_at=lambda *a: other,
        objective=objective,
    )
    assert ev["check"]["searched"] and ev["check"]["wins"] is wins
    assert ev["check"]["better"] is (other > 4_000_000)
    assert (ev["payload"] is not None) is (other > 4_000_000)


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_a_probe_above_the_other_charts_number_one_leads_its_leaders_group_too(objective):
    """The probed team scored above the other chart's #1 is served first in `ranking` AND as its
    leader's best team in `rows` (the answer's teams grouped by leader): that leader's former best
    team and alternatives follow it, at most `ondemand.ALTERNATIVES`; every other leader's group
    is kept as it was."""
    key = "song_max" if objective == "max" else "best"

    def r(leader, members, value):
        return {
            "leader": leader,
            "members": members,
            "member_names": members,
            "best": value,
            "song_max": value,
        }

    first = {"ranking": [r("L", ["e1", "e2", "e3", "e4", "e5"], 100.0)]}
    mine = r("L", ["p1", "p2", "p3", "p4", "p5"], 110.0)
    old = r("L", ["h1", "h2", "h3", "h4", "h5"], 108.0)
    alts = [
        {"members": [f"a{k}"] * 5, "member_names": [], "best": 107.0 - k, "refined": False} for k in range(4)
    ]
    other_group = {**r("M", ["m1", "m2", "m3", "m4", "m5"], 109.0), "alternatives": []}

    def search_at(diff, filters, *, top, progress=None, eng=None):
        if filters.leader_card:
            return {"difficulty": diff, "ranking": [dict(mine)]}
        return {
            "difficulty": diff,
            "ranking": [dict(old), dict(other_group)],
            "rows": [{**old, "alternatives": alts}, other_group],
        }

    ev = jobs._check_chart(
        first,
        "EXPERT",
        {"other": "HARD"},
        ondemand.Filters(),
        search_at,
        5,
        probe_at=lambda *a: 110.0,
        objective=objective,
    )
    alt = ev["payload"]
    assert alt["ranking"][0]["members"] == mine["members"]
    lead, rest = alt["rows"]
    assert lead["leader"] == "L" and lead["members"] == mine["members"] and lead[key] == 110.0
    # its leader's former best team leads the alternatives; the last old alternative falls off
    assert [a["members"] for a in lead["alternatives"]] == [old["members"], *[a["members"] for a in alts[:3]]]
    assert len(lead["alternatives"]) == ondemand.ALTERNATIVES
    assert rest == other_group  # another leader's group, untouched


def test_more_workers_than_the_memory_holds_are_kept_and_said(monkeypatch, capsys):
    """A worker count the user set (HBUILDER_WEB_WORKERS, HBUILDER_WORKERS) above what the
    machine's memory is counted to hold is not lowered: the server log says so, once, when the
    workers are first asked for. A count that fits says nothing."""
    from hbuilder.solver import parallel

    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: 8.0)
    ondemand._warn_workers(4)
    assert capsys.readouterr().out == ""
    ondemand._warn_workers(16)
    said = capsys.readouterr().out
    assert "16 search workers were asked for" in said and "counted to hold 5" in said
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: None)  # memory unread: nothing to say
    ondemand._warn_workers(16)
    assert capsys.readouterr().out == ""


def test_an_engine_without_the_compiled_kernels_says_so_once(monkeypatch, capsys):
    """The answers are the same on the Python reference, so nothing else tells a script that timed
    a search that it timed that one."""
    from hbuilder.domain import song

    def build():
        ondemand._warn_reference.cache_clear()
        for _ in range(2):
            with pytest.raises(KeyError):  # past the check, and no further
                ondemand.Engine("account", "HARD", chart_keys=("none/HARD",))
        return capsys.readouterr().err.count("kernels are off")

    monkeypatch.setattr(ondemand.leaf_inputs, "leaf_inputs", lambda *a: {})
    monkeypatch.setattr(
        ondemand.leaf_inputs, "chart_library", lambda path: type("Library", (), {"charts": {}})()
    )
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", None)
    assert build() == 1
    monkeypatch.setenv("HBUILDER_NO_KERNEL", "1")
    assert build() == 0
    monkeypatch.delenv("HBUILDER_NO_KERNEL")
    monkeypatch.setattr(song, "NOTE_WALK_KERNEL", lambda *a: None)
    assert build() == 0


def test_a_replanned_rows_setup_is_held_under_its_plan_options(monkeypatch):
    """One engine serves every set of plan options (`Assumptions.engine_key` leaves them out),
    and a re-planned row's common setup is made under them: the setup an engine holds for a row
    (`SETUPS_HELD`) is not the one of the same team and plan under other options, nor of the
    row's other plan, nor of another kind of search."""
    import materials_plan

    base = {
        "level": "account",
        "bloom": "account",
        "sp_training": "account",
        "branches": "GBRY",
        "boards": "plan",
    }
    a = ondemand.parse_assumptions(base)
    b = ondemand.parse_assumptions({**base, "max_resets": 0})
    c = ondemand.parse_assumptions({**base, "no_refund": True})
    assert a.engine_key() == b.engine_key() == c.engine_key()
    leaders = [SimpleNamespace(id="card-00001-5-a", member="m")]
    pool = [SimpleNamespace(id=f"card-0100{k}-5-a") for k in range(5)]
    made: list = []

    def run_funnels(_pool, funnels, _cancel, known):
        (funnel,) = funnels
        waiting = funnel.start()
        while waiting:
            task, item = waiting.pop()
            answer = known(task, item)
            if answer is None:
                made.append(item)
                value = 2.0 if "first" in item[3] else 1.0
                answer = (item[0], value, {"plan_optimal": True, "team": {}, "of": len(made)}, None, None)
            waiting += funnel.more(task, answer)

    monkeypatch.setattr(materials_plan, "run_funnels", run_funnels)
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine._setups, engine.pool = {}, None

    def planned(asked, objective="expected", task=materials_plan.pool_and_score, records=(("m1", 5),)):
        before = len(made)
        opts = asked.plan_opts(objective)
        out, *_rest, made_of = engine._on_one_setup(
            asked, [(9.0, 0, (0, 1, 2, 3, 4))], leaders, pool, opts, task, records, cancel=None
        )
        return len(made) - before, out[0][0], made_of[0, (0, 1, 2, 3, 4)][2]["of"]

    # its first plan and its second one (none under a reset cap), then both as they are held
    assert planned(a) == (2, 2.0, 2) and planned(a) == (0, 2.0, 2)
    assert planned(b)[:2] == (1, 1.0) and planned(c)[0] == 2
    assert planned(a, "max")[0] == 2
    assert planned(a, task=materials_plan.plan_and_rate)[0] == 2
    assert planned(a, task=materials_plan.plan_and_rate, records=(("m1", 6),))[0] == 2
    assert planned(a) == (0, 2.0, 2)


def test_an_alternative_is_served_as_its_row_is():
    """`ondemand.alternative`: a team on its common setup keeps that number and that setup; a
    song's team is served at its plain value, not refined."""
    board = {"team": {"chr-x": {"nodes": ["n1"], "slots": {}}}, "bench_slots": {}, "counts": {}}
    common = {"members": ["a"], "member_names": ["A"], "best": 10.0, "best_plain": 9.0, "refined": "common"}
    got = ondemand.alternative({**common, "common_board": board, "plan_optimal": True})
    assert got == {
        "members": ["a"],
        "member_names": ["A"],
        "best": 10.0,
        "refined": "common",
        "common_board": board,
        "plan_optimal": True,
    }
    song = ondemand.alternative({**common, "refined": 2})
    assert song == {"members": ["a"], "member_names": ["A"], "best": 9.0, "refined": False}


def test_held_setups_are_read_before_any_is_held(monkeypatch):
    """`Engine._setups_of`: an engine that holds fewer setups than one call asks for answers
    every key all the same -- the ones it held when asked, though holding the new ones drops
    them -- and solves only the others, once."""
    monkeypatch.setattr(ondemand, "SETUPS_HELD", 2)
    eng = ondemand.Engine.__new__(ondemand.Engine)
    eng._setups = {("a",): "held a", ("b",): "held b"}
    asked: list = []

    def solve(new):
        asked.append(list(new))
        return [f"solved {k}" for k in new]

    keys = [("a",), ("c",), ("b",), ("d",), ("e",)]
    assert eng._setups_of(keys, solve) == ["held a", "solved 1", "held b", "solved 3", "solved 4"]
    assert asked == [[1, 3, 4]]
    assert list(eng._setups) == [("d",), ("e",)]
    # nothing new: nothing is solved (the solver is asked for no team), nothing is dropped
    assert eng._setups_of([("e",), ("d",)], solve) == ["solved 4", "solved 3"] and asked[1:] == [[]]


def test_held_rows_are_kept_and_read_by_several_searches_at_once(monkeypatch):
    """Two searches may end at once: holding the teams they served (dropping the oldest past
    SERVED_HELD) and reading them for the next requests' extras never fail, and the newest
    SERVED_HELD requests stay."""
    monkeypatch.setattr(search_steps, "SERVED_HELD", 4)
    served = search_steps.ServedTeams()
    pool = [SimpleNamespace(id=f"m{k}") for k in range(5)]
    team = ("L", tuple(c.id for c in pool))
    errors: list = []
    start = threading.Barrier(8)

    def work(t: int) -> None:
        try:
            start.wait()
            for k in range(300):
                served.hold(("maxed", "score", f"s{t}"), "EXPERT", k, [team])
                served.beside(("maxed", "score", "s"), "EXPERT", t)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(t,)) for t in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    assert len(served._held) == 4
    served.hold(("maxed", "score", "s"), "EXPERT", 0, [team])
    assert served.beside(("maxed", "score", "s"), "EXPERT", 1) == [team]
