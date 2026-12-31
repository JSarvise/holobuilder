"""The two bases of Upgrades (the account as it is, its cards maxed) and the run's time left."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import fields

import pytest

from hbuilder import paths
from upgrades import cache, eta
from upgrades.run import parse_objectives

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

engine = pytest.importorskip("upgrades.engine")
od = pytest.importorskip("ondemand")
connect_exact = pytest.importorskip("connect_exact")
song_table = pytest.importorskip("song_table")


# --------------------------------------------------------------------------- what each base is


def test_the_account_base_is_the_screen_the_page_always_ran():
    assert engine.screen_assumptions("account") is None
    assert engine.card_levers(engine.screen_assumptions("account")) == {}
    plan = engine.plan_assumptions("account")
    assert plan.boards == "plan" and plan.materials and not plan.max_points


def test_the_maxed_base_is_the_optimizers_upgraded_cards_at_max():
    """Level and bloom Max, boards planned at Max Holomem Board Pt with unlimited materials: the
    Optimizer's "My cards, upgraded" request, parsed by the server's own parser."""
    a = engine.screen_assumptions("maxed")
    want = od.parse_assumptions(
        {"level": "max", "bloom": 5, "boards": "plan", "max_points": True, "infinite": True}
    )
    assert {f.name: getattr(a, f.name) for f in fields(want)} == vars(want)
    assert want.replan and not a.replan  # Upgrades compares its actions on the boards a search develops
    assert connect_exact.deals(a) and song_table.moves(a) == "nodes"
    assert engine.plan_assumptions("maxed") == a
    levers = engine.card_levers(a)
    assert levers["assume_level"] == "max" and levers["assume_bloom"] == 5
    assert "assume_limit_break" not in levers  # a level assumption lifts it to the rarity's top
    with pytest.raises(ValueError):
        engine.screen_assumptions("other")


def test_no_bloom_is_an_action_on_the_maxed_base():
    class _Acc:
        ids = ["c-5-open"]
        states = {"c-5-open": type("S", (), {"bloom": 2, "max_bloom": 5})()}

    bases = {"k": {"rows": [["c-5-open", ["m"], 1.0]]}}
    assert engine.blooms_for(_Acc(), bases, engine.Job(objectives=[], new=[])) == ["c-5-open"]
    assert engine.blooms_for(_Acc(), bases, engine.Job(objectives=[], new=[], base="maxed")) == []


def _account(levers):
    try:
        acc = engine.Account(levers)
    except (OSError, ValueError) as exc:
        pytest.skip(f"no usable account here: {exc}")
    return acc


def test_the_maxed_cards_are_the_servers_own():
    """The cards of every variant are restated as the server builds the base (`build_inputs`):
    the same account bonuses as `ondemand.account_bonuses` under the same assumptions."""
    a = engine.screen_assumptions("maxed")
    acc = _account(engine.card_levers(a))
    _cards, _ids, bonuses, _report = acc.inputs(None)
    assert bonuses == od.account_bonuses(a)
    assert _account({}).inputs(None)[2] == od.account_bonuses(od.parse_assumptions({}))


def test_a_new_card_enters_the_maxed_base_at_its_max():
    """On the maxed base a new card is at its max level and bloom (the catalogue's own state, the
    whole-catalogue maxed basis); on the account as it is, at level 80, limit break 4, bloom 0."""
    acc = _account(engine.card_levers(engine.screen_assumptions("maxed")))
    new = [c for c in cache.new_cards(cache.REPO) if c not in acc.ids]
    if not new:
        pytest.skip("no new card in this catalogue")
    card = new[0]
    maxed = {c.id: c for c in acc.inputs(("new", card))[0]}[card]
    plain = {c.id: c for c in _account({}).inputs(("new", card))[0]}[card]
    catalogue = {c.id: c for c in acc.catalog}[card]
    assert maxed.stats == catalogue.stats and maxed.skills == catalogue.skills
    assert plain.stats != catalogue.stats


# --------------------------------------------------------------------------- what each action scores


def _auto(acc):
    acc.doc["player"] = dict(acc.doc.get("player") or {}, power_up_permyriad="auto")
    return acc


def _read_as_the_plan(acc, change, tmp_path):
    """The account's Power-Up as a plan engine reads it: the variant's document written to a
    private state file (`Run.confirm_plan`) and read back from the file."""
    from hbuilder.inputs import apply_collection

    path = tmp_path / f"collection-{len(list(tmp_path.iterdir()))}.json"
    path.write_bytes(json.dumps(acc.document(change)).encode("utf-8"))
    ids = acc.ids + acc.document(change)["trial"]
    return apply_collection(acc.catalog, str(path), owned_ids=ids)[1].bonuses.power_up_permyriad


def test_a_bloom_keeps_the_accounts_power_up_when_its_entry_is_inherited(tmp_path):
    """An owned card whose entry is the collection's `card_default`: its bloom writes the entry
    out at its resolved level, which the Power-Up derivation would count as a stated level. The
    account's Power-Up is the same with and without the bloom, in the screen and in what the plan
    reads, a fixed figure included."""
    from hbuilder.inputs import apply_collection

    card = "card-03006-5-uniq-0038-00"
    acc = _auto(_account({}))
    if card not in (acc.doc.get("cards") or {}):
        pytest.skip(f"{card} has no entry in this collection")
    acc.doc["card_default"] = acc.doc["cards"].pop(card)
    base = acc.inputs(None)[2].power_up_permyriad
    assert base is None  # the inherited entry leaves the account's figure underivable
    # the case: the bloom's entry written out with the player block as the account states it
    written = dict(acc.document(("bloom", card)), player=acc.doc["player"])
    plain = apply_collection(acc.catalog, str(engine.li.COLLECTION_PATH), document=written, owned_ids=acc.ids)
    assert plain[1].bonuses.power_up_permyriad == 491
    assert acc.inputs(("bloom", card))[2].power_up_permyriad == base
    assert _read_as_the_plan(acc, None, tmp_path) == base
    assert _read_as_the_plan(acc, ("bloom", card), tmp_path) == base
    fixed = _account({})
    fixed.doc["player"] = dict(fixed.doc.get("player") or {}, power_up_permyriad=500)
    fixed.doc["card_default"] = fixed.doc["cards"].pop(card)
    assert fixed.inputs(None)[2].power_up_permyriad == 500
    assert fixed.inputs(("bloom", card))[2].power_up_permyriad == 500
    assert _read_as_the_plan(fixed, ("bloom", card), tmp_path) == 500
    # a derivable figure is the same figure on both sides
    stated = _auto(_account({}))
    figure = stated.inputs(None)[2].power_up_permyriad
    assert figure is not None
    assert stated.inputs(("bloom", card))[2].power_up_permyriad == figure
    assert _read_as_the_plan(stated, ("bloom", card), tmp_path) == figure


def test_a_new_card_without_its_level_curve_row_is_not_scored(monkeypatch):
    """Without its curve row a new card keeps the catalogue's maxed stats and the account's
    Power-Up is no longer derivable: the action is left out, with why."""
    import hbuilder.inputs as hi

    card = "card-00015-5-uniq-0120-00"
    read = hi._load_json_if_present

    def without(path):
        doc = read(path)
        if doc and path.name == "card_level_curve.json":
            doc = dict(doc, cards={k: v for k, v in doc["cards"].items() if k != card})
        return doc

    acc = _auto(_account({}))
    if card not in acc.curve_ids or card in acc.ids:
        pytest.skip(f"{card} is not a new card with a curve row here")
    assert acc.check(("new", card)) is None
    monkeypatch.setattr(hi, "_load_json_if_present", without)
    acc = _auto(_account({}))
    acc.curve_ids.discard(card)
    cards, _ids, bonuses, _basis = acc.inputs(("new", card))
    got = {c.id: c for c in cards}[card]
    assert got.stats == {c.id: c for c in acc.catalog}[card].stats
    assert bonuses.power_up_permyriad is None
    assert acc.check(("new", card)) == "it has no row in the level curve"
    acc.curve_ids.add(card)  # with the row back in the set, the stats still say it
    assert acc.check(("new", card)) == "the level curve does not give its stats at level 80, bloom 0"


def _curve_without(monkeypatch, edit):
    """`card_level_curve.json` as every reader sees it, with `edit(cards)` applied to its rows."""
    import hbuilder.inputs as hi

    read = hi._load_json_if_present
    curve = paths.REPO / engine.COLLECTION_CURVE_PATH
    doc = json.loads(curve.read_bytes()) if curve.is_file() else None
    if not doc:
        pytest.skip("no card_level_curve.json here")
    rows = {k: dict(v) for k, v in doc["cards"].items()}
    edit(rows)
    edited = dict(doc, cards=rows)

    def load(path):
        return edited if path.name == "card_level_curve.json" else read(path)

    monkeypatch.setattr(hi, "_load_json_if_present", load)
    # the engine's own reads of the file (the curve's ids, the resolved states)
    text = json.dumps(edited)
    for name, value in (("read_bytes", text.encode("utf-8")), ("read_text", text)):
        original = getattr(engine.Path, name)

        def reader(self, *args, _original=original, _value=value, **kw):
            return _value if self == curve else _original(self, *args, **kw)

        monkeypatch.setattr(engine.Path, name, reader)
    return rows


@pytest.mark.parametrize("field", ["potential_group", "ratio_permil", "level_group"])
def test_a_new_card_whose_curve_row_is_partial_is_not_scored(monkeypatch, field):
    """A row that names the card but lacks one of its groups or its ratios gives no stats: the
    collection keeps the catalogue's maxed figures, and the action is left out with why, while its
    state and the account's Power-Up still resolve."""
    card = "card-00015-5-uniq-0120-00"
    acc = _auto(_account({}))
    if card not in acc.curve_ids or card in acc.ids:
        pytest.skip(f"{card} is not a new card with a curve row here")
    assert acc.check(("new", card)) is None
    _curve_without(monkeypatch, lambda rows: rows[card].pop(field))
    acc = _auto(_account({}))
    assert card in acc.curve_ids
    cards, _ids, _bonuses, basis_ = acc.inputs(("new", card))
    assert card in basis_.not_restated
    assert {c.id: c for c in cards}[card].stats == {c.id: c for c in acc.catalog}[card].stats
    assert acc.check(("new", card)) == "the level curve does not give its stats at level 80, bloom 0"


def test_an_owned_card_without_a_resolvable_maximum_bloom_is_counted_not_dropped(monkeypatch):
    """An owned card of a base team whose curve row is gone has no rarity, so no caps and no
    maximum bloom: it is no bloom to propose, and the result counts it with why."""
    card = "card-03006-5-uniq-0038-00"
    _curve_without(monkeypatch, lambda rows: rows.pop(card, None))
    acc = _account({})
    if card not in acc.ids:
        pytest.skip(f"{card} is not owned here")
    assert acc.states[card].max_bloom is None
    bases = {"k": {"rows": [[card, ["card-00002-5-uniq-0104-00"], 1.0]]}}
    job = engine.Job(objectives=[], new=[])
    assert card not in engine.blooms_for(acc, bases, job)
    assert engine.blooms_undetermined(acc, bases, job) == [card]
    _ok, left = engine.scorable(acc, [("bloom", card)])
    assert left == {f"bloom:{card}": "its maximum bloom is not known"}


def test_actions_the_account_cannot_score_are_left_out_and_counted():
    from upgrades.run import not_scored, warnings_of

    class _Acc:
        def check(self, change):
            return "it has no row in the level curve" if change[1] == "b" else None

    changes = [("new", "a"), ("new", "b"), ("bloom", "c")]
    ok, left = engine.scorable(_Acc(), changes)
    assert ok == [("new", "a"), ("bloom", "c")]
    assert left == {"new:b": "it has no row in the level curve"}
    raw = {
        "fixed_power_up": False,
        "catalogue_skipped": ["card-x"],
        "difficulties": {"EXPERT": {"power_up": None, "not_evaluable": left, "variants": {}}},
    }
    assert warnings_of(raw) == [
        "catalogue: 1 cards not loaded: card-x",
        "EXPERT: the account's Power-Up is not derivable (a card's level is not stated)",
        "EXPERT new:b: not scored: it has no row in the level curve",
    ]
    raw["fixed_power_up"] = True
    raw["catalogue_skipped"] = []
    # the same action left out at two difficulties is one action without a figure
    raw["difficulties"]["HARD"] = {"power_up": 1, "not_evaluable": dict(left), "variants": {}}
    assert not_scored(raw) == left
    del raw["difficulties"]["HARD"]
    raw["difficulties"]["EXPERT"]["not_evaluable"] = {}
    assert warnings_of(raw) == [] and not_scored(raw) == {}


def test_what_a_rating_s_screen_settled_is_no_warning():
    from upgrades.run import not_scored, warnings_of

    raw = {
        "fixed_power_up": True,
        "rating_screened": 676,
        "difficulties": {"EXPERT": {"not_evaluable": {}, "variants": {}}},
    }
    assert warnings_of(raw) == [] and not_scored(raw) == {}
    assert raw["rating_screened"] == 676  # kept with the result's figures


# --------------------------------------------------------------------------- one result per base


def _repo(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "data" / "owned.json").write_text(json.dumps({"owned": ["a"]}))
    (tmp_path / "state" / "collection.json").write_text(json.dumps({"cards": {"a": {"level": 1}}}))
    (tmp_path / "config.json").write_text("{}")
    return tmp_path


def test_each_base_has_its_own_key(tmp_path):
    repo = _repo(tmp_path)
    objs = parse_objectives("general")
    mine = cache.key(objs, cache.request_settings(), repo)
    assert cache.key(objs, cache.request_settings(base="account"), repo) == mine
    assert cache.key(objs, cache.request_settings(base="maxed"), repo) != mine
    with pytest.raises(ValueError):
        cache.request_settings(base="catalogue")


def test_the_newest_kept_result_shown_is_of_the_base_asked(tmp_path):
    repo = _repo(tmp_path)
    past = time.time() - 100
    for i, base in enumerate(("account", "maxed")):
        path = cache.write(f"k{i}", {"key": f"k{i}", "settings": cache.request_settings(base=base)}, repo)
        os.utime(path, (past + i, past + i))
    assert cache.latest(repo)["key"] == "k1"
    assert cache.latest(repo, base="account")["key"] == "k0"
    assert cache.latest(repo, base="maxed")["key"] == "k1"
    # a result kept before the bases were named is of the account as it is
    path = cache.write("old", {"key": "old", "settings": {"plan": True}}, repo)
    assert cache.latest(repo, base="account")["key"] == "old"
    assert cache.latest(repo, base="maxed")["key"] == "k1"
    os.utime(path, (past - 10, past - 10))


def test_the_command_line_refuses_blooms_on_the_maxed_base():
    from upgrades import run

    with pytest.raises(SystemExit) as exc:
        run.main(["--base", "maxed", "--blooms", "card-x"])
    assert exc.value.code == 2


# --------------------------------------------------------------------------- the time left


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


SONG = {"song": "m1", "difficulty": "EXPERT", "objective": "expected", "key": "s"}
GEN = {"song": "", "difficulty": "EXPERT", "objective": "expected", "key": "g"}


def test_no_time_left_before_anything_is_measured():
    e = eta.Eta([SONG, GEN], ["EXPERT"], clock=_Clock())
    e.at("build", "EXPERT")
    assert e.left(new_variants=10) is None


def test_the_screen_left_is_its_own_rate_once_variants_are_done():
    clk = _Clock()
    e = eta.Eta([GEN], ["EXPERT"], plan=False, clock=clk)
    e.at("build", "EXPERT")
    clk.t = 2.0
    e.built(2.0)
    e.at("base", "EXPERT")
    clk.t = 12.0
    e.base_done(GEN, 10.0)
    e.screen_total(40)
    e.at("screen", "EXPERT")
    for _ in range(4):
        clk.t += 3.0
        e.variant_done({"g": 6.0})
    # 4 variants in 12 s: 36 more take 108 s
    assert e.left() == pytest.approx(108.0)


def test_the_screen_starts_its_clock_before_its_first_variant():
    """The screen's start is an event of its own: the rate of its first variants is the time since
    then, and the time left does not drop to the plan's alone when the first variant is done."""
    clk = _Clock()
    run = engine.Run.__new__(engine.Run)
    run.job = engine.Job(objectives=[GEN], new=["x"] * 40)
    run.done, run.total = 0, 40
    run._lock = threading.Lock()
    run.prior = {}
    run.eta = eta.Eta([GEN], ["EXPERT"], plan=False, clock=clk)
    events: list[dict] = []
    run.emit = events.append
    run._start_screen("EXPERT", 40)
    assert events[-1]["stage"] == "screen" and events[-1]["total"] == 40
    clk.t = 3.0
    run.eta.variant_done({"g": 3.0})
    run._progress("screen", "EXPERT", variant="new:x")
    # one variant in 3 s: 39 more take 117 s (from the first variant's own event, 0 s)
    assert events[-1]["eta_s"] == pytest.approx(117.0)


def test_a_base_search_under_way_is_all_that_has_run_of_the_bases_left():
    clk = _Clock()
    other = {**SONG, "key": "s2"}
    e = eta.Eta(
        [SONG, other],
        ["EXPERT"],
        plan=False,
        prior={"base_s": {"song": 10.0}, "variant_s": {"song": 1.0}, "parallel": 1.0},
        clock=clk,
    )
    e.at("base", "EXPERT")
    clk.t = 10.0
    e.base_done(SONG, 10.0)
    clk.t = 12.0
    # the second search has run 2 s of its 10: not the stage's 12 s
    assert e.left(new_variants=0) == pytest.approx(8.0)


def test_the_time_left_from_the_last_run_of_the_base():
    """Before a stage is timed, its cost is the last kept run's, per kind of objective: a run of
    other songs still has one."""
    raw = {
        "blooms": [],
        "difficulties": {
            "EXPERT": {
                "times": {
                    "build_s": 2.0,
                    "base_s": {"x": 6.0, "g": 30.0},
                    "screen_s": 100.0,
                    "plan_s": 30.0,
                    "plan_engines": 3,
                    "kinds": {"x": "song", "g": "general"},
                },
                "blooms": ["b1", "b2"],
                "variants": {f"new:{i}": {"seconds_by": {"x": 1.0, "g": 3.0}} for i in range(50)},
            }
        },
    }
    prior = eta.prior_of(raw)
    assert prior["base_s"] == {"song": 6.0, "general": 30.0}
    assert prior["parallel"] == pytest.approx(2.0)  # 200 s of work in 100 s
    assert prior["plan_engine_s"] == pytest.approx(10.0)
    assert prior["plan_engines_per_song"] == 3
    assert prior["blooms_n"] == 2
    clk = _Clock()
    e = eta.Eta([SONG, GEN], ["EXPERT"], prior=prior, clock=clk)
    e.at("build", "EXPERT")
    # build 2 + bases 6 + 30 + 20 variants x (1 + 3) / 2 + 3 plan engines x 10
    assert e.left(new_variants=20) == pytest.approx(2 + 36 + 40 + 30)


def test_the_plan_left_is_its_own_engines_once_one_is_timed():
    clk = _Clock()
    e = eta.Eta([SONG], ["EXPERT"], prior={"plan_engine_s": 99.0}, clock=clk)
    e.plan_total(4)
    e.at("plan", "EXPERT")
    clk.t = 5.0
    e.plan_engine_done(5.0)
    # three engines to go at 5 s each, the next one just begun
    assert e.left() == pytest.approx(15.0)
    clk.t = 7.0
    assert e.left() == pytest.approx(13.0)


def test_a_stage_that_overruns_its_estimate_never_reads_zero():
    assert eta.stage_rest(10.0, 4.0) == pytest.approx(6.0)
    assert eta.stage_rest(10.0, 30.0) > 0


def test_parallel_eta_waits_for_a_wave_and_excludes_the_base_plan():
    clk = _Clock()
    e = eta.Eta([SONG], ["EXPERT"], clock=clk)
    e.at("plan", "EXPERT")
    e.plan_engine_done(25.0)
    e.plan_total(7, parallel=2)
    e.plan_engine_done(4.0)
    assert e.left() is None
    e.plan_engine_done(0.0)
    assert e.left() == 8.0
