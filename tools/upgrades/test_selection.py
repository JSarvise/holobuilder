"""Which teams a run selects when a step fails, and which part of a gain is the Power-Up's."""

from __future__ import annotations

import copy
import sys

import pytest

from hbuilder import paths
from upgrades import report
from upgrades.run import parse_objectives

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

engine = pytest.importorskip("upgrades.engine")


def _two_selections():
    """One difficulty with a song and Every song: their plans are separate selections."""
    song, every = parse_objectives("m0342:EXPERT,every:EXPERT")
    first = ["lead", ["a", "b", "c", "d", "e"]]
    after = ["lead", ["a", "b", "c", "d", "x"]]
    base = {
        "wallet": True,
        "plan_best": 100.0,
        "plan_team": first,
        "plan_pu": 101.0,
        "rows": [[*first, 98]],
        "screen_values": [98],
        "common_values": [98],
        "common_head": [0],
    }
    scr_song = {"unchanged": [[0, 99]], "best_swaps": []}
    scr_every = {
        "unchanged": [[0, 99]],
        "best_swaps": [],
        "common_unchanged": [[0, 99]],
        "common_swaps": [[104, 0, "M4", *after]],
        "plan_details": {"lead/a/b/c/d/x": {"focus": "tech"}},
    }
    d = {
        "bases": {song["key"]: copy.deepcopy(base), every["key"]: copy.deepcopy(base)},
        "variants": {
            "new:x": {"power_up": 499, "objectives": {song["key"]: scr_song, every["key"]: scr_every}}
        },
        # the song selection failed for this card; the Every song selection priced it
        "plan": {
            "base": {},
            "cards": {
                every["key"]: {"new:x": [[*after, 106.0], [*first, 102.0]]},
                "errors": {"new:x": "ValueError: No plan for m0342/EXPERT/expected"},
            },
        },
    }
    return song, every, d


def test_a_plan_failure_in_one_selection_does_not_erase_the_other():
    song, every, d = _two_selections()
    ev = report.evaluate({"difficulties": {"EXPERT": d}}, [song, every], 0.001, {})
    assert "error" in ev["objectives"][song["key"]]["actions"]["new:x"]
    row = ev["objectives"][every["key"]]["actions"]["new:x"]
    assert "error" not in row
    assert row["gain_with_power_up_pct"] == pytest.approx(6.0)


def test_only_the_failed_selection_loses_its_slice():
    song, every, d = _two_selections()
    cards = d["plan"]["cards"]
    d["plan"]["failures"] = {song["key"]: cards.pop("errors")}
    cards[song["key"]] = copy.deepcopy(cards[every["key"]])
    raw = {"difficulties": {"EXPERT": d}}
    assert not engine.slice_of(raw, "EXPERT", song["key"])["plan_cards"]
    assert engine.slice_of(raw, "EXPERT", every["key"])["plan_cards"] == cards[every["key"]]


def test_a_card_off_the_assembly_is_not_labelled_connect():
    """The control (the same team with the Power-Up of one more 5-star) re-plans and can land
    under the base plan. The card of this row neither plays nor sits in a socket, so its gain
    is no Connect gain."""
    _song, every, d = _two_selections()
    d["plan"]["cards"].pop("errors")
    base = d["bases"][every["key"]]
    base["plan_pu"] = 99.9
    d["plan"]["cards"][every["key"]]["new:x"] = [
        ["lead", ["a", "b", "c", "d", "x"], 99.0],
        [*base["plan_team"], 100.07],
    ]
    ev = report.evaluate({"difficulties": {"EXPERT": d}}, [every], 0.001, {})
    row = ev["objectives"][every["key"]]["actions"]["new:x"]
    assert row["connect"] is None
    assert row["where"] != "connect"


def test_all_formations_use_only_the_starting_cards_and_respect_locks():
    from upgrades import team  # noqa: PLC0415

    cards = [f"card-{i:05d}-5-uniq-0000-00" for i in range(7)]
    start = [cards[0], cards[1:6]]
    initial = team.canonical(dict(leader=start[0], members=start[1], locked=[]))
    assert len(team.formations(start, initial)) == 36
    assert len(team.formations(start, initial, cards[6])) == 147
    locked = dict(initial, locked=[0, 2])
    for lead, members in team.formations(start, locked, cards[6]):
        assert lead == cards[0] and cards[2] in members
    all_fixed = dict(initial, locked=list(range(6)))
    assert team.formations(start, all_fixed, cards[6]) == [start]


def test_screen_losers_in_each_role_are_still_asked():
    team = ["original", list("abcde")]
    swaps = [
        [90, 0, "M0", "original", list("bcdex")],
        [80, 0, "LM0", "x", list("bcdex")],
        [70, 0, "L", "x", list("abcde")],
    ]
    proposals = report.contenders(
        "new:x",
        dict(rows=[[*team, 100]], screen_values=[100]),
        dict(unchanged=[[0, 102]], best_swaps=swaps),
        True,
    )
    assert [r[2] for r in proposals] == ["M0", "LM0", "L"]


@pytest.mark.parametrize("kind", ["new", "bloom"])
def test_role_selection_keeps_two_distinct_member_and_double_role_proposals(kind):
    first = ["lead", list("abcde")]
    swaps = [
        [95, 0, "L", "x", list("abcde")],
        [94, 1, "L", "x", list("abcdf")],
        [93, 0, "M3", "lead", list("abcex")],
        [92, 1, "M3", "lead", list("abcex")],
        [91, 0, "M0", "lead", list("bcdex")],
        [90, 0, "M1", "lead", list("acdex")],
        [89, 0, "LM0", "x", list("bcdex")],
        [88, 0, "LM1", "x", list("acdex")],
        [87, 0, "LM2", "x", list("abdex")],
    ]
    screen = dict(unchanged=[[0, 100]], best_swaps=swaps, common_unchanged=[[0, 100]], common_swaps=swaps)
    for song in (True, False):
        rows = report.contenders(kind + ":x", dict(rows=[[*first, 100]]), screen, song)
        assert [row[2] for row in rows] == ["L", "M3", "M0", "LM0", "LM1"]


def test_point_controls_for_the_same_collection_keep_both_projected_budgets(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS  # noqa: PLC0415

    from upgrades.test_engine_rules import _plan_run  # noqa: PLC0415

    run, obj, _ = _plan_run(tmp_path, monkeypatch, lambda *args: 100)
    run.job.rank = "reachable"
    run.ranks = NS(
        for_action=lambda change, states: {
            "a": {"points_before": 10, "points_after": 20 if change[1] == "x" else 30}
        }
    )
    rec = run.doc["difficulties"]["EXPERT"]
    rec["power_up_with_one"] = 499
    first = ["l", ["a"]]
    rec["bases"]["k"].update(
        plan_team=first, plan_best=100, plan_pu=101, plan_pu_deal={}, wallet=True, screen_values=[100]
    )
    rec["confirm"]["k"] = {name: [first] for name in ("new:x", "new:y")}
    rec["variants"] = {
        name: {"objectives": {"k": {"unchanged": [[0, 100]], "best_swaps": []}}}
        for name in rec["confirm"]["k"]
    }
    monkeypatch.setattr(engine.report, "evaluate", lambda *args: {})
    monkeypatch.setattr(engine, "set_budget", lambda *args: None)

    def dispatch(batches, original):
        for i, batch in enumerate(batches):
            yield i, {key: (100 + batch.grants["a"], None, None) for key in batch.asks}

    monkeypatch.setattr(run, "_dispatch_plans", dispatch)
    run.confirm_plan("EXPERT", [obj])
    assert [rec["variants"][name]["objectives"]["k"]["plan_points"] for name in ("new:x", "new:y")] == [
        120,
        130,
    ]


@pytest.mark.parametrize("out", [True, False])
@pytest.mark.parametrize("when", [1, 2, 3])
def test_cancellation_restores_the_previous_result_and_each_slice(tmp_path, monkeypatch, out, when):
    import threading  # noqa: PLC0415

    from upgrades import cache  # noqa: PLC0415

    target = tmp_path / "result.json" if out else None
    stop = threading.Event()
    parts = {"a": {"score": 1}, "b": {"score": 2}}
    previous = {"score": 5}
    path = cache.publish("k", previous, {"a": {"score": 9}}, tmp_path, stop, target)
    before = path.read_bytes()
    replace = cache.os.replace
    calls = []

    def interrupt(src, dst):
        replace(src, dst)
        calls.append(dst)
        if len(calls) == when:
            stop.set()

    monkeypatch.setattr(cache.os, "replace", interrupt)
    assert cache.publish("k", {"score": 7}, parts, tmp_path, stop, target) is None
    assert path.read_bytes() == before
    assert cache.read_slice("a", tmp_path) == {"score": 9}
    assert cache.read_slice("b", tmp_path) is None
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize(
    "entry",
    [
        {"error": "global"},
        {"cards": {"errors": {"new:x": "failed"}}},
        {"failures": {"k": {"new:x": "no board"}}},
    ],
)
def test_execution_failures_are_never_current_or_reusable(tmp_path, entry):
    import threading  # noqa: PLC0415

    from upgrades import cache  # noqa: PLC0415

    doc = {
        "raw": {"catalogue_skipped": ["y"], "difficulties": {"EXPERT": {"not_evaluable": {"z": "unknown"}}}}
    }
    path = cache.write("k", doc, tmp_path)
    assert cache.read("k", tmp_path) == doc
    before = path.read_bytes()
    doc["raw"]["difficulties"]["EXPERT"]["plan"] = entry
    with pytest.raises(ValueError, match="incomplete"):
        cache.publish("k", doc, {"song": {"x": 1}}, tmp_path, threading.Event())
    assert path.read_bytes() == before and cache.read_slice("song", tmp_path) is None
    cache.write("legacy", doc, tmp_path)
    assert cache.read("legacy", tmp_path) is None and cache.latest(tmp_path) == cache.read("k", tmp_path)


def test_focus_reads_the_exact_any_key_and_only_matching_winners(tmp_path, monkeypatch):
    from upgrades import cache  # noqa: PLC0415

    read_ = ("snapshot", "engine")
    monkeypatch.setattr(cache, "reading", lambda repo: read_)
    goals = parse_objectives("m0342")
    settings = cache.request_settings(focus="sense", rank="reachable")
    key = cache.key_of(read_, goals, settings)
    any_key = cache.key_of(read_, goals, dict(settings, focus=None))
    rows = {"new:x": {"focus": "sense"}, "bloom:y": {"focus": "mixed"}}
    cache.write(any_key, dict(evaluation=dict(actions=rows, objectives={"k": {"actions": rows}})), tmp_path)
    filtered = cache.focused(goals, settings, key, tmp_path)
    assert list(filtered["evaluation"]["actions"]) == ["new:x"]
    assert list(filtered["evaluation"]["objectives"]["k"]["actions"]) == ["new:x"]
    assert cache.focused(goals, settings, "old-key", tmp_path) is None
    assert cache.read(any_key, tmp_path)["evaluation"]["actions"] == rows


def test_focus_post_emits_the_cached_result_without_a_process(monkeypatch):
    from hbweb import jobs
    from hbweb import upgrades as route

    monkeypatch.setattr(route.cache, "focused", lambda *args: {"key": "focused"})
    monkeypatch.setattr(route.subprocess, "Popen", lambda *args, **kw: pytest.fail("launched the CLI"))
    job = jobs.Job(job_id="focus")
    route.run_job(job, {"objectives": "m0342:EXPERT", "options": {"focus": "tech"}, "key": "focused"})
    assert job.done
    assert job.events.get_nowait()["payload"]["key"] == "focused"
    assert job.events.get_nowait() == {"type": "end"}


@pytest.mark.parametrize("with_output", [True, False])
@pytest.mark.parametrize(
    "plan", [{"error": "global"}, {"cards": {"errors": {"new:x": "planner lost the deal"}}}]
)
def test_run_rejects_an_incomplete_pass_before_publishing(tmp_path, monkeypatch, with_output, plan):
    from types import SimpleNamespace as NS

    from hbweb import router

    from upgrades import cache, run

    original = tmp_path / "complete.json"
    original.write_bytes(b"previous")
    opts = NS(
        no_plan=False,
        python=True,
        concurrency=None,
        recycle_every=None,
        cards=None,
        blooms=None,
        limit=None,
        key=None,
        stdin_cancel=False,
        out=original if with_output else None,
        base="account",
        fresh=True,
    )
    objectives = run.parse_objectives("m0342")
    raw = {"difficulties": {"EXPERT": {"plan": plan}}}
    events = []
    monkeypatch.setattr(run, "REPO", tmp_path)
    monkeypatch.setattr(run, "die_with_this_process", lambda: True)
    monkeypatch.setenv("HB_STATE_DIR", str(paths.STATE))
    monkeypatch.setattr(run, "emit", events.append)
    monkeypatch.setattr(router, "_enable_kernels", lambda: None)
    monkeypatch.setattr(engine.od.song_domain, "NOTE_WALK_KERNEL", object())
    monkeypatch.setattr(engine, "prepare_process", lambda settings: None)
    monkeypatch.setattr(engine, "Run", lambda *a, **kw: NS(run=lambda: raw))
    monkeypatch.setattr(engine, "slice_of", lambda *a: {"data": "invalid"})
    monkeypatch.setattr(cache, "reading", lambda *a, **kw: ("s", "e"))
    monkeypatch.setattr(cache, "new_cards", lambda *a: [])
    key = cache.key_of(("s", "e"), objectives, cache.request_settings())
    cache.write(key, {"key": "previous"}, tmp_path)
    assert run._run(opts, objectives, tmp_path, 0, {}) == 1
    assert events[-1]["type"] == "error" and events[-1]["incomplete"]
    assert original.read_bytes() == b"previous"
    assert cache.read(key, tmp_path) == {"key": "previous"}
    assert cache.read_slice(key, tmp_path) is None


def test_wallet_template_reuses_only_common_inputs_within_one_process(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS  # noqa: PLC0415

    path = tmp_path / "collection.json"
    monkeypatch.setattr(engine.li, "COLLECTION_PATH", path)
    monkeypatch.setattr(engine, "_worker_leaf", None)
    monkeypatch.setattr(engine, "card_levers", lambda _: {})
    built, closed, seen = [], [], []

    def build(diff, assumptions, *, clears, workers):
        assert workers == 1
        built.append((diff, clears, path.read_bytes()))
        return NS(close=lambda: closed.append(diff), pool=NS(ctx=NS(made_from=None)))

    class Account:
        def __init__(self, levers):
            pass

        def view(self, base, change, stores, *, planning, made_from):
            seen.append((base, planning, path.read_bytes()))
            return object()

    monkeypatch.setattr(engine, "build", build)
    monkeypatch.setattr(engine, "Account", Account)
    for cap, source, trial in [(25, b"a", 1), (25, b"a", 2), (30, b"a", 3), (30, b"b", 4)]:
        batch = engine.PlanBatch("EXPERT", None, cap, str(trial).encode(), {}, original=source)
        engine._wallet_view(batch)
    assert seen[0][0] is seen[1][0]
    assert [row[1:] for row in seen] == [(n, str(n).encode()) for n in range(1, 5)]
    assert built == [("EXPERT", 25, b"a"), ("EXPERT", 30, b"a"), ("EXPERT", 30, b"b")]
    assert closed == ["EXPERT", "EXPERT"]
