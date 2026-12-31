"""The engine's rules on stand-ins (no search runs): which blooms it tries and the collection it
simulates them with, resolved as the domain resolves a card; and a cancel that stops every phase
of a run, the plan included, instead of ending as an error or as a result."""

from __future__ import annotations

import json
import sys
import threading

import pytest

from hbuilder import paths
from hbuilder.domain.collection import CardState, resolve_card_state

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

engine = pytest.importorskip("upgrades.engine")
od = pytest.importorskip("ondemand")


def _state(cid: str, bloom: int | None, max_bloom: int | None = 5, level: int | None = 80) -> CardState:
    return CardState(cid, level, bloom, 4, 80, max_bloom, "manual")


class _Account:
    """`engine.Account` without its files: the collection document, the owned ids and the
    resolved state of each card."""

    def __init__(self, doc: dict, states: dict[str, CardState]) -> None:
        self.doc = doc
        self.ids = list(states)
        self._states = states

    states = property(lambda self: self._states)
    document = engine.Account.document


# ------------------------------------------------------------------ blooms


def _bases(*cards: str) -> dict:
    return {"k": {"rows": [[cards[0], list(cards[1:]), 1.0]]}}


def test_blooms_are_the_cards_below_their_resolved_maximum():
    """A card at its maximum, or whose bloom or maximum is unknown, is no bloom to try; the
    state is the domain's (a symbolic or inherited value), not the document's raw entry."""
    states = {
        "c-5-at-max": _state("c-5-at-max", 5),
        "c-5-unknown": _state("c-5-unknown", None),
        "c-5-no-caps": _state("c-5-no-caps", 2, max_bloom=None),
        "c-5-open": _state("c-5-open", 2),
        "c-4-open": _state("c-4-open", 0, max_bloom=3),
    }
    doc = {"card_default": "max", "cards": {"c-5-at-max": "max", "c-5-unknown": {"bloom": None}}}
    job = engine.Job(objectives=[], new=[])
    got = engine.blooms_for(_Account(doc, states), _bases(*states), job)
    assert got == ["c-5-open", "c-4-open"]


def test_a_cap_on_the_blooms_does_not_depend_on_the_other_objectives():
    """The blooms tried on a song are the same alone and with another song, whose cards come first
    by id. The charts of a Rating share one cap."""
    cards = ["c-5-a", "c-5-b", "c-5-c", "c-5-d"]
    acc = _Account({}, {c: _state(c, 2) for c in cards})
    one, other = _bases("c-5-b", "c-5-d")["k"], _bases("c-5-a", "c-5-c")["k"]
    songs = engine.Job(objectives=[dict(key="one"), dict(key="other")], new=[], blooms_cap=2)
    assert engine.blooms_for(acc, {"one": one}, songs) == ["c-5-b", "c-5-d"]
    assert engine.blooms_for(acc, {"one": one, "other": other}, songs) == cards
    rating = engine.Job(objectives=[dict(key="one", holomem="chr")], new=[], blooms_cap=2)
    assert engine.blooms_for(acc, {"one": one, "other": other}, rating) == cards[:2]


def test_a_bloom_is_simulated_from_the_resolved_state():
    """An entry that inherits its bloom from `card_default` blooms from that value, not from 0;
    a symbolic entry keeps its resolved level and limit break."""
    default = {"bloom": 3, "level": 80, "limit_break": 4}
    doc = {"card_default": default, "cards": {"inherits": {"level": 70}, "symbolic": "unknown"}}
    states = {
        "inherits": resolve_card_state("inherits", {"level": 70}, default, None),
        "symbolic": _state("symbolic", 2, level=60),
    }
    acc = _Account(doc, states)
    assert acc.document(("bloom", "inherits"))["cards"]["inherits"] == {"level": 70, "bloom": 4}
    got = acc.document(("bloom", "symbolic"))["cards"]["symbolic"]
    assert got == {"level": 60, "bloom": 3, "limit_break": 4}
    assert doc["cards"]["symbolic"] == "unknown"  # the account's own document is not changed


def test_the_engine_resolves_a_card_as_the_domain_does():
    """Through the domain's resolution (`apply_collection`): with `card_default: "max"`, `"max"`,
    `{"bloom": "max"}` and an entry without a bloom are at the maximum; `{"bloom": null}` is
    unknown. None of them is a bloom to try, and none raises."""
    caps = paths.DUMPS / "card_caps.json"
    if not caps.is_file() or not (paths.DUMPS / "card_level_curve.json").is_file():
        pytest.skip("no card_caps.json / card_level_curve.json in this checkout's dumps")
    from hbuilder.inputs import load_inputs  # noqa: PLC0415

    catalog, *_ = load_inputs(paths.REPO / "data" / "cards.json", None)
    five = [c.id for c in catalog if "-5-" in c.id][:4]
    entries = dict(zip(five, ["max", {"bloom": "max"}, {"level": 80}, {"bloom": None}], strict=True))
    doc = {"card_default": "max", "cards": entries}
    states = engine.resolved_states(doc, five)
    assert [states[c].bloom for c in five] == [5, 5, 5, None]
    acc = _Account(doc, {c: states[c] for c in five})
    assert engine.blooms_for(acc, _bases(*five), engine.Job(objectives=[], new=[])) == []


# ------------------------------------------------------------------ cancel


def test_a_cancelled_search_is_a_cancel():
    class _Engine:
        def acquire(self) -> None:
            pass

        def release(self) -> None:
            pass

        def search(self, *a, **k):
            raise od.Cancelled

    with pytest.raises(engine.Cancelled):
        engine.search(_Engine(), "m0001", "expected", threading.Event())


def _plan_run(tmp_path, monkeypatch, served):
    """A run at its plan stage: one song objective whose base and one card are asked."""
    obj = {"song": "m0001", "difficulty": "EXPERT", "objective": "expected", "key": "k"}
    run = engine.Run.__new__(engine.Run)
    monkeypatch.setattr(engine.basis, "web_workers", lambda: 1)
    run.job = engine.Job(objectives=[obj], new=["x"])
    run.cancel = threading.Event()
    run.emit = lambda event: None
    run.done = run.total = 0
    run._lock = threading.Lock()
    run.prior = {}
    run.eta = engine.eta.Eta([obj], ["EXPERT"])
    run.account = _Account({"cards": {}}, {})
    run.account.document = lambda change: {"cards": {}, "changed": list(change or [])}
    run.doc = {
        "difficulties": {
            "EXPERT": {
                "confirm": {"k": {"new:x": [["x", ["a"]]]}},
                "bases": {"k": {"rows": [["l", ["a"], 1.0]]}},
            }
        }
    }
    collection = tmp_path / "collection.json"
    collection.write_text('{"cards": {}}')
    monkeypatch.setattr(engine.li, "COLLECTION_PATH", collection)

    class _Planner:
        def served_value(self, song, leader, members, a, objective, cancel=None):
            return served(run, leader, cancel)

        def close(self) -> None:
            pass

    monkeypatch.setattr(engine, "build", lambda diff, a=None: _Planner())
    monkeypatch.setattr(engine.od, "parse_assumptions", lambda x: None)
    return run, obj, collection


def test_head_verification_replaces_a_failure_and_keeps_each_good_row(tmp_path, monkeypatch):
    run, obj, _ = _plan_run(tmp_path, monkeypatch, lambda *args: 100)
    run.doc["leader_plan"] = True
    rec = run.doc["difficulties"]["EXPERT"]
    rec["times"] = {}
    names = [f"new:{i}" for i in range(7)]
    rec["variants"] = {n: {"objectives": {"k": {}}} for n in names}
    rec["plan"] = {"cards": {"k": {n: [["lead", [], 110]] for n in names}}}
    events = []
    run.emit = events.append
    calls = []

    def search(group, change):
        assert group == [obj]
        calls.append(change[1])
        if change[1] == "1":
            raise ValueError("unavailable")
        return {"k": engine.optimizer.Answer([["lead", [], 109]], {}, "mixed", None)}

    def evaluate(doc, *args):
        d = doc["difficulties"]["EXPERT"]
        failed = d["plan"]["cards"].get("errors", {})
        actions = {
            n: {"error": failed[n]}
            if n in failed
            else dict(
                gain_points=10 - int(n[-1]), checked="full" if "full" in v["objectives"]["k"] else "swap"
            )
            for n, v in d["variants"].items()
        }
        return {"objectives": {"k": {"actions": actions}}}

    monkeypatch.setattr(run, "_wallet_search", search)
    monkeypatch.setattr(engine.report, "evaluate", evaluate)
    run._verify_head()
    run._verify_head()
    assert calls == list("012345")
    assert [e["card"] for e in events[1:]] == [names[i] for i in (0, 2, 3, 4, 5)]
    assert [e["done"] for e in events] == [0, 1, 2, 3, 4, 5]
    assert all(e["verification"] and e["total"] == 5 for e in events)
    assert rec["plan"]["failures"]["k"] == {names[1]: "ValueError: unavailable"}
    assert rec["variants"][names[-1]]["objectives"]["k"] == {}


def test_wallet_verification_restores_private_state_on_error(tmp_path, monkeypatch):
    run, obj, collection = _plan_run(tmp_path, monkeypatch, lambda *args: 100)
    original = collection.read_bytes()

    def fail(*args, **kwargs):
        assert json.loads(collection.read_bytes())["changed"] == ["new", "x"]
        raise ValueError("unavailable")

    monkeypatch.setattr(engine, "build", fail)
    with pytest.raises(ValueError, match="unavailable"):
        run._wallet_search([obj], ("new", "x"))
    assert collection.read_bytes() == original


def test_a_cancel_during_the_plan_stops_the_run(tmp_path, monkeypatch):
    """The flag set while the last card is planned: the run ends cancelled, nothing kept as a
    result, and the account's collection is back as it was."""

    def served(run, leader, cancel):
        if leader == "x":
            run.cancel.set()
        return 121.0

    run, obj, collection = _plan_run(tmp_path, monkeypatch, served)
    with pytest.raises(engine.Cancelled):
        run.confirm_plan("EXPERT", [obj])
    assert collection.read_text() == '{"cards": {}}'


def test_the_planners_cancel_is_the_runs(tmp_path, monkeypatch):
    """The planner is handed the run's flag, and its own cancel is the run's, not a card's error."""
    seen = []

    def served(run, leader, cancel):
        seen.append(cancel is run.cancel)
        if leader == "x":
            raise od.Cancelled
        return 100.0

    run, obj, _collection = _plan_run(tmp_path, monkeypatch, served)
    with pytest.raises(engine.Cancelled):
        run.confirm_plan("EXPERT", [obj])
    assert seen and all(seen)


def test_a_failed_card_plan_is_reported_and_the_rest_stands(tmp_path, monkeypatch):
    def served(run, leader, cancel):
        if leader == "x":
            raise RuntimeError("no plan")
        return 100.0

    run, obj, _collection = _plan_run(tmp_path, monkeypatch, served)
    run.confirm_plan("EXPERT", [obj])
    plan = run.doc["difficulties"]["EXPERT"]["plan"]
    assert plan["base"]["k"] == [["l", ["a"], 100.0]]
    assert plan["cards"]["errors"] == {"new:x": "RuntimeError: no plan"}


def test_a_run_cancelled_after_its_last_difficulty_is_no_result(monkeypatch):
    run = engine.Run.__new__(engine.Run)
    run.job = engine.Job(objectives=[{"song": "", "difficulty": "EXPERT", "objective": "expected"}], new=[])
    run.cancel = threading.Event()
    run.doc = {}
    monkeypatch.setattr(engine.Run, "run_difficulty", lambda self, diff, objs: self.cancel.set())
    with pytest.raises(engine.Cancelled):
        run.run()


def test_the_raw_figures_name_each_blooms_change(monkeypatch):
    """The bloom a variant simulates goes into the raw figures, for the page to show."""
    states = {"c-5-open": _state("c-5-open", 2)}
    acc = _Account({"cards": {"c-5-open": {"bloom": 2}}}, states)
    assert engine.bloom_change(acc, "c-5-open") == {"from": 2, "to": 3, "level": 80}
    assert json.loads(json.dumps(engine.bloom_change(acc, "c-5-open")))["to"] == 3


def test_prices_fetched_during_the_first_run_keep_its_result(tmp_path, monkeypatch, capsys):
    """The materials plan may download the master's price table during a run (the self-heal of
    a copy that no longer decrypts, a fresh install's first run): the same prices the master's
    index names, so the result is kept, not dropped as an account that changed."""
    import types  # noqa: PLC0415

    from upgrades import cache, report, run  # noqa: PLC0415

    repo = tmp_path
    (repo / "data").mkdir()
    (repo / "state").mkdir()
    (repo / "data" / "owned.json").write_text(json.dumps({"owned": ["a"]}))
    (repo / "state" / "collection.json").write_text(json.dumps({"cards": {"a": {"level": 1}}}))
    (repo / "config.json").write_text("{}")
    dumps = repo / cache.DUMPS_REL
    dumps.mkdir(parents=True)
    (dumps / "master_index.json").write_text(json.dumps({"SkillTreeNode": {"seed_hex": "00"}}))
    refetched = dumps / "master_refetched" / "SkillTreeNode.db"

    class _Run:
        def __init__(self, job, work, *, emit, cancel, prior, held):
            pass

        def run(self) -> dict:
            refetched.parent.mkdir(parents=True, exist_ok=True)
            refetched.write_bytes(b"the table the index names")
            return {"difficulties": {}}

    monkeypatch.setattr(run, "REPO", repo)
    monkeypatch.setattr(run, "die_with_this_process", lambda: False)
    monkeypatch.setenv("HB_STATE_DIR", str(paths.STATE))
    monkeypatch.setattr(engine, "Run", _Run)
    monkeypatch.setattr(engine, "prepare_process", lambda settings: None)
    monkeypatch.setattr(report, "evaluate", lambda raw, objectives, threshold, collection: {"objectives": {}})
    objectives = run.parse_objectives("general")
    copied = cache.checkout_collection(repo)
    a = types.SimpleNamespace(
        no_plan=False,
        python=True,
        concurrency=None,
        recycle_every=None,
        cards=None,
        blooms=None,
        limit=None,
        key=None,
        stdin_cancel=False,
        out=None,
        base="account",
        fresh=False,
    )
    code = run._run(a, objectives, tmp_path / "work", 0.0, copied)
    events = [json.loads(line[3:]) for line in capsys.readouterr().out.splitlines() if line.startswith("@@ ")]
    assert code == 0, events[-1]
    assert events[-1]["type"] == "done"
    assert cache.read(events[-1]["key"], repo) is not None
    # a new master (its index) is still a new key
    k = events[-1]["key"]
    (dumps / "master_index.json").write_text(json.dumps({"SkillTreeNode": {"seed_hex": "01"}}))
    assert cache.key(objectives, cache.request_settings(), repo) != k


@pytest.mark.parametrize("out", [False, True])
@pytest.mark.parametrize("changes", [False, True])
def test_a_run_keeps_nothing_when_its_inputs_changed_during_it(tmp_path, monkeypatch, capsys, out, changes):
    """The boards (or any input) change while the engine runs: the result is of neither state, so
    neither the cache's result, nor `--out`, nor any objective's slice is written, under the key
    of the state the run started from; with the inputs unchanged all of them are."""
    import types  # noqa: PLC0415

    from upgrades import cache, report, run  # noqa: PLC0415

    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    (repo / "state").mkdir()
    (repo / "data" / "owned.json").write_text(json.dumps({"owned": ["a"]}))
    (repo / "state" / "collection.json").write_text(json.dumps({"cards": {"a": {"level": 1}}}))
    dumps = repo / cache.DUMPS_REL
    dumps.mkdir(parents=True)
    boards = dumps / "board_state.json"
    boards.write_text("{}")

    class _Run:
        def __init__(self, job, work, *, emit, cancel, prior, held):
            pass

        def run(self) -> dict:
            if changes:
                boards.write_text(json.dumps({"boards": "another state"}))
            return {"difficulties": {}}

    monkeypatch.setattr(run, "REPO", repo)
    monkeypatch.setattr(run, "die_with_this_process", lambda: False)
    monkeypatch.setenv("HB_STATE_DIR", str(paths.STATE))
    monkeypatch.setattr(engine, "Run", _Run)
    monkeypatch.setattr(engine, "prepare_process", lambda settings: None)
    monkeypatch.setattr(engine, "slice_of", lambda raw, diff, key: {"base": "a slice"})
    monkeypatch.setattr(report, "evaluate", lambda raw, objectives, threshold, collection: {"objectives": {}})
    objectives = run.parse_objectives("m0342")
    copied = cache.checkout_collection(repo)
    started = cache.key(objectives, cache.request_settings(), repo, collection=copied)
    target = tmp_path / "out" / "resultado.json"
    a = types.SimpleNamespace(
        no_plan=False,
        python=True,
        concurrency=None,
        recycle_every=None,
        cards=None,
        blooms=None,
        limit=None,
        key=None,
        stdin_cancel=False,
        out=target if out else None,
        base="account",
        fresh=True,
    )
    code = run._run(a, objectives, tmp_path / "work", 0.0, copied)
    events = [json.loads(line[3:]) for line in capsys.readouterr().out.splitlines() if line.startswith("@@ ")]
    slices = list((cache.folder(repo) / cache.SLICES).glob("*.json"))
    if changes:
        assert code == 1 and events[-1] == {"type": "error", "message": "the account changed during the run"}
        assert not target.exists() and cache.read(started, repo) is None and slices == []
    else:
        assert code == 0 and events[-1]["type"] == "done"
        assert target.exists() if out else cache.read(started, repo) is not None
        assert len(slices) == 1


def test_a_results_plan_reference_is_the_optimizer_account_reference():
    import dataclasses  # noqa: PLC0415
    import types  # noqa: PLC0415

    from hbuilder.domain.collection import AccountBonuses  # noqa: PLC0415
    from hbuilder.inputs import load_inputs  # noqa: PLC0415

    catalog, _owned, cfg, _prov = load_inputs(paths.REPO / "data" / "cards.json", None)
    six = engine.li.account_seed(catalog)
    ref = six[0].id, tuple(c.id for c in six[1:])

    account = dataclasses.replace(cfg.account or AccountBonuses(), power_up_permyriad=100)
    ctx = types.SimpleNamespace(plan_cache_seed=ref, cfg=dataclasses.replace(cfg, account=account))
    assert engine.seed_doc(ctx) == {
        "leader": six[0].id,
        "members": [c.id for c in six[1:]],
        "power_up": 100,
    }


# ------------------------------------------------------------------ the gains the engine plans


def test_song_queue_prices_a_singer_even_if_only_power_up_beats_the_screen_base():
    from types import SimpleNamespace as NS

    def card(identifier, performance, technique):
        return NS(
            id=identifier,
            costume_skill=NS(effect_type="technique"),
            stats=NS(performance=performance, technique=technique, sense=1),
            stat=lambda field: {"technique": technique, "performance": performance}[field],
        )

    lead, singer, other, member = "card-001", "card-002", "card-003", "card-004"
    catalog = (card(lead, 1, 2), card(singer, 2, 1), card(other, 2, 1), card(member, 1, 2))
    changes = [("new", other), ("bloom", member), ("new", singer)]
    base = {"rows": [[lead, [member], 100]], "screen_values": [100]}
    queue = engine.song_queue(catalog, {"chr-002"}, base["rows"], changes)
    assert sorted(changes, key=queue.__getitem__, reverse=True) == changes[::-1]
    original = {"unchanged": [[0, 100.1]], "best_swaps": [[98, 0, "L", singer, [member]]]}
    alternative = {"unchanged": [[0, 100.1]], "best_swaps": [[100.5, 0, "L", other, [member]]]}
    name = "new:" + singer
    before = json.dumps(original)
    assert queue["new", singer].priority(base, original, name) > queue["new", other].priority(
        base, alternative, "new:" + other
    )
    assert json.dumps(original) == before
    assert engine.leader_picks(
        {name: {"objectives": {"k": original}}},
        {"k": base},
        [{"key": "k", "song": "song"}],
        engine.Settings(),
    ) == {"k": {name: [[singer, [member]], [lead, [member]]]}}


def test_member_priority_preserves_a_bloom_from_another_base_row():
    order = engine.SongOrder(False, False, True, True, 10, 1)
    base = {"rows": [["lead", ["x"], 100], ["lead", ["z"], 95]], "screen_values": [100, 95]}
    side = {"unchanged": [[0, 99], [1, 98]], "best_swaps": []}
    assert order.priority(base, side, "bloom:z") > 1
    assert order.priority(base, side, "bloom:y") == 0


def test_a_base_row_the_bloomed_card_leads_is_planned_when_it_overtakes():
    """With the bloom, row 1 (led by the card) overtakes row 0: the plan is asked about that team,
    as about a swap of the card as leader."""
    obj = {"song": "m0001", "difficulty": "EXPERT", "objective": "expected", "key": "k"}
    first = ["lead", ["a", "b", "c", "d", "e"]]
    row1 = ["z", ["a", "b", "c", "d", "e"]]
    bases = {"k": {"rows": [[*first, 100.0], [*row1, 98.0]], "screen_values": [100.0, 98.0]}}
    res = {"bloom:z": {"objectives": {"k": {"unchanged": [[0, 100.0], [1, 103.0]], "best_swaps": []}}}}
    picks = engine.leader_picks(res, bases, [obj], engine.Settings())
    assert picks == {"k": {"bloom:z": [row1, first]}}


def test_existing_lineup_can_overtake_without_fielding_the_card():
    obj = {"song": "m0001", "key": "k"}
    first = ["lead", ["a", "b", "c", "d", "e"]]
    other = ["lead", ["a", "b", "c", "d", "f"]]
    b = {"rows": [[*first, 100], [*other, 99]], "screen_values": [90, 85], "plan_focus": "mixed"}
    scr = {"unchanged": [[0, 90], [1, 88]], "best_swaps": []}
    variants = {"new:z": {"objectives": {"k": scr}}}
    picks = engine.leader_picks(variants, {"k": b}, [obj], engine.Settings())
    assert picks == {"k": {"new:z": [other, first]}}


@pytest.mark.parametrize(
    ("song", "objective", "screened"),
    [("m0001", "max", True), ("m0001", "expected", False), ("", "max", False)],
)
def test_the_base_is_searched_as_the_optimizer_searches_it(monkeypatch, song, objective, screened):
    """One song by the Max takes its teams from the team screen there: the base is the team it serves."""
    from types import SimpleNamespace

    asked = []

    def search(where, filters, **options):
        asked.append((where, options.get("screened", False)))
        return {"ranking": [dict(leader="x", members=["b", "a"], song_max=100, best=90)]}

    eng = SimpleNamespace(
        search=search, acquire=lambda: None, release=lambda: None, assumptions=None, clears=None
    )
    monkeypatch.setattr(engine.optimizer, "_answer", lambda eng, obj, rows, board: rows)
    rows = engine.optimizer.search(eng, dict(key="k", song=song, objective=objective), None)
    assert asked == [(song or None, screened)]
    assert rows == [["x", ["a", "b"], 100.0 if objective == "max" else 90.0]]


def test_rating_search_plans_the_whole_ranking_without_the_preliminary_cutoff():
    from types import SimpleNamespace

    calls = []

    def search_many(songs, filters, **options):
        calls.append((songs, filters, options))
        return [
            {"ranking": [dict(leader="x", members=["a"], song_max=100 - n) for n in range(32)]} for _ in songs
        ]

    eng = engine.optimizer._RatingEngine(SimpleNamespace(search_many=search_many))
    filters = od.Filters(leader_member="member")
    eng.search_many(["one", "two"], filters, top=3, need=3, objective="max")
    assert calls == [(["one", "two"], filters, dict(top=od.RANKING, objective="max"))]
    assert eng.rows["one"][-1] == eng.rows["two"][-1] == ["x", ["a"], 69]


@pytest.mark.parametrize("together", [True, False])
def test_rating_prices_a_chart_whose_engine_its_search_never_asked_for(monkeypatch, together):
    """A song is offered on its two charts, and the search may plan on one of them alone."""
    from types import SimpleNamespace

    held = []

    class Stub:
        assumptions = None

        def __init__(self, diff):
            self.diff = diff

        def acquire(self):
            held.append(self.diff)

        def release(self):
            held.remove(self.diff)

        def close(self):
            assert not held

        def planned_values(self, teams, *_args, own_chart):
            assert held == [self.diff] == ["HARD"] and own_chart
            return [90.0 for _ in teams] if together else None

        def served_value(self, *_args):
            assert not together
            return 90.0

    won = dict(leader="x", members=["b", "a"], max=100.0)
    monkeypatch.setattr(
        engine.optimizer.rating_mode,
        "run_each_song",
        lambda *_a, **_k: {"songs": [dict(music_id="one", difficulty="EXPERT", rows=[won])]},
    )
    monkeypatch.setattr(engine.optimizer, "_answer", lambda eng, obj, rows: SimpleNamespace(rows=rows))
    charts = [
        dict(song="one", difficulty=d, key=d, objective="max", leader_member="x") for d in ("EXPERT", "HARD")
    ]
    answers = engine.optimizer.rating(charts, Stub, None)
    assert {k: a.rows for k, a in answers.items()} == {
        "EXPERT": [["x", ["a", "b"], 100.0]],
        "HARD": [["x", ["a", "b"], 90.0]],
    }


# ------------------------------------------------------------------ In general: the common setup


def _general_screen(monkeypatch, objective: str, card: str, order_swap: float = 97.0):
    """One In general variant on stand-ins: six base rows, order values 100 for row 0 and below
    for the rest, every swap `order_swap` on the order (a skip at 1 %), and on the common setup
    the card leading row 0's members at 110, every other team at 90 and row 0 at 100."""
    from types import SimpleNamespace as NS

    rows = [[f"a{i}", [f"m{i}{s}" for s in range(5)], 100.0 - i] for i in range(6)]
    if card == "m21":
        rows[2][1][1] = card  # a bloom of a card head row 2 already plays
    key = lambda t: (t.leader.id, tuple(sorted(m.id for m in t.members)))  # noqa: E731
    order = {(r[0], tuple(sorted(r[1]))): r[2] for r in rows}
    star = (card, tuple(sorted(rows[0][1])))
    calls: list[list] = []

    def team_of(_e, leader, members):
        return NS(leader=NS(id=leader), members=tuple(NS(id=m) for m in members))

    def exact(_e, _song, _objective, teams):
        return [order.get(key(t), order_swap) for t in teams]

    def common(_e, _objective, teams):
        calls.append([key(t) for t in teams])
        return [
            100.0 if key(t) == key(team_of(0, *rows[0][:2])) else 110.0 if key(t) == star else 90.0
            for t in teams
        ]

    monkeypatch.setattr(engine, "team_of", team_of)
    monkeypatch.setattr(engine, "common", common)
    screen = engine.Screen(None, engine.Settings(k_general=1000), exact)
    screen.ratios = lambda _obj, _base: [1.0] * len(rows)
    obj = {"song": "", "difficulty": "EXPERT", "objective": objective, "key": "g"}
    base = {"rows": rows, "common_head": list(range(6)), "first": 0}
    return screen.run(None, obj, card, base), calls


def test_a_skip_on_max_still_refines_the_best_swaps(monkeypatch):
    """The order mean does not bound the common setup's on Max: a variant skipped by the order
    values still puts its best `min_refine` swaps on the common setup, and the swap that wins
    there is found; on Expected a skip refines none."""
    got, _calls = _general_screen(monkeypatch, "max", "z")
    assert got["skipped"] and got["refined_n"] == 3
    assert max(v for v, *_w in got["common_swaps"]) == 110.0
    got, _calls = _general_screen(monkeypatch, "expected", "z")
    assert got["skipped"] and got["refined_n"] == 0 and got["common_swaps"] == []


def test_a_skipped_variant_puts_only_row_0_of_the_head_on_the_common_setup(monkeypatch):
    """With no swap refined and no head row playing the card, the rest of the head counts
    against nothing: only row 0 (the account part) is evaluated, in one batch. A head row the
    bloomed card plays is a team with the card, so the whole head is evaluated then."""
    got, calls = _general_screen(monkeypatch, "expected", "z")
    assert got["common_unchanged"] == [[0, 100.0]] and len(calls) == 1
    got, calls = _general_screen(monkeypatch, "expected", "m21")
    assert [i for i, _v in got["common_unchanged"]] == list(range(6))
    got, calls = _general_screen(monkeypatch, "max", "z")
    assert [i for i, _v in got["common_unchanged"]] == list(range(6)) and len(calls) == 1
    assert len(calls[0]) == 6 + 3


# ------------------------------------------------------------------ one objective's slice


def _two_objective_raw() -> dict:
    var = lambda v: {"value": v}  # noqa: E731
    return {
        "difficulties": {
            "EXPERT": {
                "power_up": 491,
                "seed": {"s": 1},
                "connect_n": 3,
                "reps_n": 10,
                "base_view_same": True,
                "bases": {"a": {"rows": [["l", ["m"], 1.0]]}, "b": {"rows": [["l2", ["m2"], 2.0]]}},
                "pu_control_card": "n1",
                "pu_control": {"a": 1.5, "b": 2.5},
                "variants": {
                    "new:n1": {
                        "power_up": 499,
                        "objectives": {"a": var(1), "b": var(2)},
                        "seconds_by": {"a": 0.1, "b": 0.2},
                        "seconds": 0.3,
                    },
                    "bloom:z": {"error": "RuntimeError: boom"},
                },
                "plan": {
                    "base": {"a": [["l", ["m"], 10.0]]},
                    "cards": {"a": {"new:n1": [["n1", ["m"], 11.0]]}, "errors": {"bloom:z": "x"}},
                },
            }
        }
    }


A = {"song": "m1", "difficulty": "EXPERT", "objective": "expected", "key": "a"}
B = {"song": "m2", "difficulty": "EXPERT", "objective": "expected", "key": "b"}


def test_a_slice_is_one_objective_of_a_run_and_its_variants_rebuild_from_slices():
    raw = _two_objective_raw()
    sa, sb = engine.slice_of(raw, "EXPERT", "a"), engine.slice_of(raw, "EXPERT", "b")
    assert engine.slice_of(raw, "EXPERT", "c") is None
    assert sa["base"] == {"rows": [["l", ["m"], 1.0]]} and sa["pu_control"] == ["n1", 1.5]
    assert sa["difficulty"] == {
        "power_up": 491,
        "seed": {"s": 1},
        "connect_n": 3,
        "reps_n": 10,
        "base_view_same": True,
    }
    assert set(sa["variants"]) == {"new:n1"}  # a failed variant is computed again
    assert sa["plan_base"] == [["l", ["m"], 10.0]] and sa["plan_cards"] == {"new:n1": [["n1", ["m"], 11.0]]}
    assert sb["plan_base"] is None and sb["plan_cards"] == {}
    # both objectives held, in either order: the variant's record as the run had it (its time apart)
    for objs in ([A, B], [B, A]):
        got = engine.held_variant("new:n1", objs, {"a": sa, "b": sb})
        want = dict(raw["difficulties"]["EXPERT"]["variants"]["new:n1"])
        want.pop("seconds")
        assert got == want and list(got["objectives"]) == [o["key"] for o in objs]
    # one held, the other screened now: one record, in the request's order
    now = {"power_up": 499, "objectives": {"b": {"value": 2}}, "seconds_by": {"b": 0.2}, "seconds": 0.2}
    got = engine.joined(engine.held_variant("new:n1", [B, A], {"a": sa}), now, [B, A])
    assert list(got["objectives"]) == ["b", "a"] and got["objectives"]["a"] == {"value": 1}
    assert engine.joined(engine.held_variant("new:n1", [A], {"a": sa}), {"error": "e"}, [A]) == {"error": "e"}
    # a plan that failed as a whole is not held
    raw["difficulties"]["EXPERT"]["plan"]["error"] = "RuntimeError: x"
    failed = engine.slice_of(raw, "EXPERT", "a")
    assert failed["plan_base"] is None and failed["plan_cards"] == {}


def test_a_plan_held_for_the_same_teams_builds_no_engine(tmp_path, monkeypatch):
    """The base side and a card's teams a held slice answered are taken from it; a card asked
    with other teams is planned again."""
    built = []

    def served(run, leader, cancel):
        return 7.0

    run, obj, _collection = _plan_run(tmp_path, monkeypatch, served)
    planner = engine.build
    monkeypatch.setattr(engine, "build", lambda diff, a=None: built.append(diff) or planner(diff, a))
    held = {"k": {"plan_base": [["l", ["a"], 100.0]], "plan_cards": {"new:x": [["x", ["a"], 121.0]]}}}
    assert run.confirm_plan("EXPERT", [obj], held) == 0 and built == []
    plan = run.doc["difficulties"]["EXPERT"]["plan"]
    assert plan["base"]["k"] == [["l", ["a"], 100.0]] and plan["cards"]["k"]["new:x"] == [["x", ["a"], 121.0]]
    run.doc["difficulties"]["EXPERT"].pop("plan")
    held["k"]["plan_cards"]["new:x"] = [["x", ["b"], 121.0]]  # other teams: asked again
    assert run.confirm_plan("EXPERT", [obj], held) == 1 and built == ["EXPERT"]
    assert run.doc["difficulties"]["EXPERT"]["plan"]["cards"]["k"]["new:x"] == [["x", ["a"], 7.0]]


def test_an_engine_of_upgrades_has_its_own_served_teams(monkeypatch):
    """An action's account is no other request's: its engines neither read the Optimizer's served teams nor
    leave theirs there, or to another action's."""
    import search_steps

    monkeypatch.setattr(engine.UpgradeEngine, "__init__", lambda *_a, **_kw: None)
    one, other = engine.build("EXPERT", workers=1), engine.build("EXPERT", workers=1)
    assert len({id(x) for x in (one.served, other.served, search_steps.SERVED)}) == 3


def test_slices_beyond_the_kept_number_go_oldest_first(tmp_path, monkeypatch):
    import os

    from upgrades import cache

    monkeypatch.setattr(cache, "KEEP_SLICES", 2)
    for i in range(3):
        path = cache.write_slice(f"s{i}", {"i": i}, tmp_path)
        os.utime(path, (1000 + i, 1000 + i))
    cache.write_slice("s3", {"i": 3}, tmp_path)
    left = sorted(p.stem for p in (cache.folder(tmp_path) / cache.SLICES).glob("*.json"))
    assert left == ["s2", "s3"] and cache.read_slice("s3", tmp_path) == {"i": 3}
    assert cache.read_slice("s0", tmp_path) is None


def test_a_batch_separates_objectives_and_keeps_physical_ids_and_order():
    batch = engine.PlanBatch("EXPERT", None, None, b"{}", {})
    obj = {"key": "m0001/EXPERT/expected"}
    first = batch.add(obj, ["l", ["a", "b"]])
    assert batch.add(obj, ["l", ["a", "b"]]) == first
    assert batch.add(obj, ["l", ["b", "a"]]) != first
    assert batch.add(obj, ["l", ["a", "c"]]) != first
    assert batch.add({"key": "m0001/EXPERT/max"}, ["l", ["a", "b"]]) != first
    assert len(batch.asks) == 4


def test_reuse_of_an_off_team_bloom_requires_an_identical_bonus_and_connect():
    from hbuilder.domain.collection import AccountBonuses  # noqa: PLC0415

    card = "card-00001-5-uniq-0001-00"
    team = ["card-00002-4-cmmn-0000-00", ["card-00003-5-uniq-0002-00"]]
    acc = _Account({}, {card: _state(card, 2)})
    acc.base_power_up = lambda: 491
    acc.inputs = lambda change: (None, None, AccountBonuses(power_up_permyriad=491))
    assert engine.unchanged_bloom(acc, card, team)
    assert not engine.unchanged_bloom(acc, card, ["card-00001-4-cmmn-0000-00", team[1]])
    acc._states[card] = _state(card, 4)
    assert not engine.unchanged_bloom(acc, card, team)
    acc._states[card] = _state(card, 2)
    acc.base_power_up = lambda: 490
    assert not engine.unchanged_bloom(acc, card, team)


def test_the_shared_process_queue_is_bounded_and_cancel_releases_it(tmp_path, monkeypatch):
    run, _, _ = _plan_run(tmp_path, monkeypatch, lambda *args: 1)
    run.work = tmp_path
    calls = []

    class Shared:
        def lease(self):
            calls.append("lease")

        def unlease(self):
            calls.append("unlease")

        def pool(self):
            return self

        def apply_async(self, fn, args):
            assert fn is engine.price_batch and args[1] == tmp_path / "plans"
            calls.append(args[0])
            return self

        def ready(self):
            return True

        def get(self):
            return {}

    monkeypatch.setattr(od, "shared_pool", lambda n: Shared() if n == 2 else None)
    monkeypatch.setattr(engine.basis, "web_workers", lambda: 2)
    iterator = run._dispatch_plans(["a", "b", "c", "d"], b"")
    assert next(iterator) == (0, {})
    assert calls == ["lease", "a", "b"]
    run.cancel.set()
    with pytest.raises(engine.Cancelled):
        list(iterator)
    assert calls == ["lease", "a", "b", "unlease"]


def test_worker_restores_the_original_state_even_if_the_planner_fails(tmp_path, monkeypatch):
    from hbweb import router  # noqa: PLC0415

    original = paths.STATE, engine.li.COLLECTION_PATH

    def fail(batch, cancel, local):
        assert local and paths.STATE.parent == tmp_path
        assert engine.li.COLLECTION_PATH == paths.STATE / "collection.json"
        raise ValueError("failed plan")

    monkeypatch.setattr(router, "_enable_kernels", lambda: None)
    monkeypatch.setattr(engine, "_price", fail)
    with pytest.raises(ValueError, match="failed plan"):
        engine.price_batch(None, tmp_path)
    assert (paths.STATE, engine.li.COLLECTION_PATH) == original


def test_confirmed_progress_waits_for_the_best_screen_and_never_uses_an_unpriced_row(tmp_path, monkeypatch):
    run, obj, _ = _plan_run(tmp_path, monkeypatch, lambda *args: 100)
    rec = run.doc["difficulties"]["EXPERT"]
    rec["bases"]["k"].update(screen_values=[100])
    rec["confirm"]["k"] = {"new:x": [["x", ["a"]]], "new:y": [["y", ["a"]]]}
    rec["variants"] = {
        f"new:{card}": {
            "objectives": {"k": {"unchanged": [[0, 100]], "best_swaps": [[score, 0, "L", card, ["a"]]]}}
        }
        for card, score in (("x", 105), ("y", 110))
    }
    events = []
    run.emit = events.append

    def dispatch(batches, original):
        assert [json.loads(b.document)["changed"][1] for b in batches] == ["y", "x"]
        yield 1, {next(iter(batches[1].asks)): (104, None, None)}
        assert not any(e.get("confirmed") for e in events)
        yield 0, ValueError("no plan")

    def snapshot(doc, selected, threshold, account):
        d = doc["difficulties"]["EXPERT"]
        assert list(d["variants"]) == ["new:x"]
        return d["plan"]["cards"]["k"]["new:x"]

    monkeypatch.setattr(run, "_dispatch_plans", dispatch)
    monkeypatch.setattr(engine.report, "evaluate", snapshot)
    run.confirm_plan("EXPERT", [obj])
    assert [e["card"] for e in events if "card" in e] == ["new:y", "new:x"]
    assert [(e["done"], e["total"]) for e in events if e["stage"] == "plan"] == [(0, 2), (1, 2), (2, 2)]
    assert "confirmed" not in events[-2]
    assert events[-1]["confirmed"] == [["x", ["a"], 104]]


def test_a_view_of_an_engine_reads_nothing_the_base_s_searches_kept():
    """A view is the same engine on another account: a figure kept for a team is the base's, and read
    by the view it would say that the card added gives nothing."""
    import inspect
    import re
    from types import SimpleNamespace as NS

    kept = re.findall(r"self\.(\w+): dict\b", inspect.getsource(od.Engine.__init__))
    assert {"boards_held", "developed_held", "deals_held"} <= set(kept)
    base = NS(**{name: {"a team": "the base's"} for name in kept})
    view = engine.fresh_view(base)
    assert {name: getattr(view, name) for name in kept} == {name: {} for name in kept}
    assert all(getattr(base, name) for name in kept)


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("objective", ["expected", "max"])
def test_the_best_teams_of_each_role_are_those_of_dealing_every_team(monkeypatch, seed, objective):
    """A deal of Connect cards raises each team by its own amount: the best of a kind can come from behind
    on the plain boards. The few dealt hold the best of each kind whatever their order was before, and a
    team that cannot reach them is not dealt."""
    import random

    rng = random.Random(seed)
    boards = [rng.uniform(900, 1000) for _ in range(120)]
    values = [b * rng.uniform(1.005, 1.02) for b in boards]
    kinds = [rng.choice(["L", "M", "LM"]) for _ in boards]
    at = 2 if objective == "max" else 1

    class Views:
        index = {"m0001": 0}

        def _best_boards(self, teams, charts, aim):
            assert (charts, aim) == ((0,), objective)
            return [(2, *(boards[t] if k == at else 0.0 for k in (1, 2))) for t in teams]

    asked: list = []

    def score(e, song, aim, teams):
        asked.extend(teams)
        return [values[t] for t in teams]

    monkeypatch.setattr(engine, "python_score", score)
    limit = {"L": 1, "M": 2, "LM": 2}
    # the least and the most seen on other teams: a team can rise less than the least
    rises = (1.012, 1.02)
    got = engine.best_scores(Views(), "m0001", objective, list(range(120)), kinds, limit.__getitem__, rises)
    assert len(asked) == len(set(asked)) < 120 and {t for t, v in enumerate(got) if v is not None} == set(
        asked
    )
    for kind, n in limit.items():
        every = sorted((v for v, k in zip(values, kinds, strict=True) if k == kind), reverse=True)
        dealt = sorted(
            (v for v, k in zip(got, kinds, strict=True) if v is not None and k == kind), reverse=True
        )
        assert dealt[:n] == every[:n]
    assert engine.best_scores(Views(), "m0001", objective, [], [], limit.__getitem__, rises) == []
