"""The Challenge Live stage search (`tower_mode`): who can start, what each team is, the order of
the answer, the charts searched, and `POST /api/tower/run`."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import queue
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import ondemand
import pytest
import row_detail
import tower_mode
from hbweb import config, jobs, songs, tower

from hbuilder.domain import live_tower as lt
from hbuilder.domain.card import Card, Stats
from hbuilder.domain.deck_panel import unit_score_from_panel

STAGE = lt.Stage(
    "t",
    80,
    ("m1", "m2"),
    2_440_000,
    bonus_chr_ids=("chr-1", "chr-2"),
    bonus_permil=200,
    unit_s=2_478_000,
    unit_a=1_911_000,
    unit_b=1_470_000,
)


def _tower(*stages: tuple[int, int, bool]) -> lt.Tower:
    return lt.Tower(
        "t", "PERMANENT", stages=tuple(lt.Stage("t", n, (), s, must_play=m) for n, s, m in stages)
    )


# ------------------------------------------------------------------ the Unit Score check


def test_the_owners_two_teams_on_stage_80():
    """1,456,291 without bonus members falls 13,709 short; 1,441,992 with two of them starts."""
    short = tower_mode.unit_figures(STAGE, 1_456_291, 0)
    assert (short["can_start"], short["grade"], short["need"] - short["total"]) == (False, None, 13_709)
    able = tower_mode.unit_figures(STAGE, 1_441_992, 400)
    assert (able["can_start"], able["bonus"], able["total"], able["grade"]) == (True, 576_796, 2_018_788, "A")


def test_the_gate_is_inclusive_and_a_point_decides():
    assert tower_mode.unit_figures(STAGE, 1_470_000, 0)["can_start"] is True
    assert tower_mode.unit_figures(STAGE, 1_469_999, 0)["can_start"] is False
    # 1,225,000 x 200 / 1000 is exactly what is missing
    assert tower_mode.unit_figures(STAGE, 1_225_000, 200)["can_start"] is True
    assert tower_mode.unit_figures(STAGE, 1_224_999, 200)["can_start"] is False


def test_the_stage_compares_the_unit_score_with_the_song_chosen():
    """Three members of the stage's on its own screen, the song chosen. The same Overall Power without
    the boards' bonuses for that song (a Score Bonus of 1246) is another figure."""
    base = unit_score_from_panel(244_942, 1310)
    assert (base, unit_score_from_panel(244_942, 1246) < base) == (1_152_760, True)
    got = tower_mode.unit_figures(STAGE, base, 600)
    assert (got["base"], got["bonus"], got["total"]) == (1_152_760, 691_656, 1_844_416)
    assert (got["need"], got["can_start"]) == (1_470_000, True)
    short = tower_mode.unit_figures(STAGE, unit_score_from_panel(164_093, 408), 200)
    assert short["base"] == 470_714
    assert (short["bonus"], short["can_start"]) == (94_142, False)


def test_a_stage_that_asks_for_none_lets_every_team_start():
    free = lt.Stage("t", 1, (), 1)
    assert tower_mode.unit_figures(free, 10, 0)["can_start"] is True


def _tied_team():
    """card-a and card-b tie for the one place of card-s's support: the earlier slot is paid, so the Unit
    Score depends on the order, and so does the run."""
    from support.builders import make_card, make_skill

    from hbuilder.domain.card import EffectTarget
    from hbuilder.domain.team import Team

    def active(every, lasts, magnitude=50.0):
        return make_skill(
            "ACTIVE",
            effect_type="score",
            duration=lasts,
            interval=every,
            probability_tier="High",
            magnitude=magnitude,
        )

    def special(magnitude):
        return make_skill(
            "SPECIAL", family="score_support", effect_type="score", duration=8.0, magnitude=magnitude
        )

    support = make_skill(
        "PASSIVE",
        family="score_support",
        effect_type="score",
        magnitude=60.0,
        target=EffectTarget(kind="type", value="Cute", count=1),
    )
    members = (
        make_card("card-a", type_="Cute", active=active(20.0, 10.0), special=special(80.0)),
        make_card("card-b", type_="Cute", active=active(25.0, 12.0)),
        make_card("card-c", type_="Cool", active=active(30.0, 9.0, 40.0), special=special(40.0)),
        make_card("card-d", type_="Cool", active=active(17.0, 6.0, 30.0)),
        make_card("card-s", type_="Cute", passive=support),
    )
    return Team(make_card("card-L", type_="Cool"), members)


def _rate_tied_team():
    """card-a and card-b tie behind card-l for the second place of its PASSIVE's Activation Rate UP:
    the earlier slot holds it, and their windows differ, so the Unit Score depends on the order."""
    from support.builders import make_card, make_skill

    from hbuilder.domain.card import EffectTarget, GateCondition, SlotRider
    from hbuilder.domain.team import Team

    def active(every, lasts, magnitude):
        return make_skill(
            "ACTIVE",
            effect_type="score",
            duration=lasts,
            interval=every,
            probability_tier="Medium",
            magnitude=magnitude,
        )

    gate, two = GateCondition(kind="type", target="Cute", count=3), EffectTarget("type", "Cute", 2)
    rate = make_skill(
        "PASSIVE",
        family="stat_up",
        effect_type="sense",
        magnitude=17.0,
        condition=gate,
        target=two,
        rider=SlotRider(
            family="activation_rate_up",
            effect_type="activation_rate",
            magnitude=19.0,
            condition=gate,
            target=two,
        ),
    )
    stats = Stats(performance=90_000, technique=90_000, sense=90_000)
    members = (
        make_card("card-l", type_="Cute", stats=stats, active=active(22.0, 7.0, 140.0), passive=rate),
        make_card("card-a", type_="Cute", stats=stats, active=active(30.0, 5.0, 100.0)),
        make_card("card-b", type_="Cute", stats=stats, active=active(20.0, 12.0, 100.0)),
        make_card("card-c", type_="Cool", stats=stats, active=active(30.0, 9.0, 40.0)),
        make_card("card-d", type_="Cool", stats=stats, active=active(19.0, 6.0, 30.0)),
    )
    return Team(make_card("card-L", type_="Cool"), members)


@pytest.mark.parametrize("by_max", [False, True])
@pytest.mark.parametrize("tied", ["support", "rate"])
def test_a_team_is_played_in_the_best_order_whose_unit_score_is_enough(by_max, tied):
    from support.builders import CERTAIN_TIERS, make_scoring_config

    from hbuilder.domain.song import ChartNote, SongChart
    from hbuilder.domain.song_rank import score_team_orders

    if tied == "support":
        team, cfg = _tied_team(), make_scoring_config(probability_tiers=CERTAIN_TIERS)
    else:  # a rate does nothing to an ACTIVE that is certain
        team, cfg = _rate_tied_team(), make_scoring_config()
    chart = SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=float(t), perfect_permil=1000) for t in range(2, 120, 2)),
        special_cues=(12.0, 31.0, 52.0, 71.0, 93.0),
    )
    worth = score_team_orders(team, chart, dataclasses.replace(cfg, active_all_fire=by_max))
    unit = {order: tower_mode.unit_score(team, chart, cfg, order) for order in worth}
    low, high = sorted(set(unit.values()))

    def asks(need):
        stage = lt.Stage("t", 1, ("m0001",), 1, unit_b=need)
        return tower_mode.order_to_start(team, chart, cfg, stage, by_max=by_max)

    assert worth[asks(low)] == max(worth.values())
    chosen = asks(high)
    assert unit[chosen] == high
    assert worth[chosen] == max(value for order, value in worth.items() if unit[order] == high)
    assert asks(high + 1) is None


def test_the_rows_detail_keeps_the_order_that_lets_it_start():
    """The detail gives its figures at the best order, whatever it is sent, but for such a row."""
    from hbweb import search

    members = [f"card-0000{k}-5-x-0000-00" for k in range(1, 6)]
    body = {"song": "m1", "difficulty": "EXPERT", "cards": ["card-00006-5-x-0000-00", *members]}
    own = {**body, "member_order": members[::-1]}
    assert search.row_request(own)["fixed_order"] is False
    kept = search.row_request({**own, "fixed_order": True})
    assert (kept["fixed_order"], kept["order"]) == (True, members[::-1])
    assert search.row_request({**body, "fixed_order": True})["fixed_order"] is False  # none to keep


# ------------------------------------------------------------------ the classes


@pytest.mark.parametrize(
    ("can_start", "floor", "top", "chance", "want"),
    [
        (False, 200, 300, 1.0, "ineligible"),
        (True, 50, 99, 0.0, "impossible"),
        (True, 100, 300, 1.0, "certain"),
        (True, 99, 300, 1.0, "likely"),  # a chance that rounds to 1 is no certainty
        (True, 50, 100, 1e-12, "possible"),  # the top reaches it: rare, not impossible
        (True, 50, 300, 0.9, "likely"),
        (True, 50, 300, 0.8999, "possible"),
    ],
)
def test_the_class_is_the_first_that_holds(can_start, floor, top, chance, want):
    assert tower_mode.classify(can_start, floor, top, chance, 100, 0.9) == want


def test_the_chance_counts_a_score_equal_to_the_target():
    law = [(10, 0.25), (20, 0.25), (30, 0.5)]
    assert tower_mode.reach(law, 20) == 0.75
    assert tower_mode.reach(law, 21) == 0.5
    assert (tower_mode.reach(law, 10), tower_mode.reach(law, 31)) == (1.0, 0.0)


def test_the_stages_ahead_stop_at_the_one_that_must_be_played():
    many = _tower((1, 10, False), (2, 20, False), (3, 30, True), (4, 40, False))
    assert [s.number for s in tower_mode.stages_ahead(many, many.stages[0])] == [2, 3]
    assert [s.number for s in tower_mode.stages_ahead(many, many.stages[2])] == [4]
    assert tower_mode.stages_ahead(many, many.stages[3]) == ()


# ------------------------------------------------------------------ the answer


def _search_row(leader: str, *members: str) -> dict:
    return {
        "leader": leader,
        "leader_name": leader,
        "members": list(members),
        "member_names": [m.upper() for m in members],
        "best": 1.0,
        "song_max": 2.0,
        "refined": False,
    }


CHART = SimpleNamespace(music_id="m1", difficulty="HARD", difficulty_level=17)


def _got(order, chance=0.5, floor=1.0, expected=2_500_000.0, top=3_000_000.0, unit=1_500_000, permil=0, **kw):
    return {
        "order": list(order),
        "expected": expected,
        "max": top,
        "floor": floor,
        "p10": floor,
        "p50": expected,
        "p90": top,
        "reach": {STAGE.clear_score: chance, **kw},
        "exact": True,
        "bin_width": 1,
        "verified": True,
        "permil": permil,
        "unit": unit,
        "fixed_order": False,
    }


def _run(sort="chance", min_chance=0.9, top=20) -> tower_mode.StageRun:
    return tower_mode.StageRun(lt.Tower("t", "PERMANENT", stages=(STAGE,)), STAGE, min_chance, sort, top)


def test_a_row_is_the_search_row_in_the_slot_order_its_figures_are_of():
    run = _run()
    run.add(_search_row("L", "a", "b"), CHART, "max", _got(("b", "a"), chance=0.95, permil=400))
    (row,) = run.payload()["ranking"]
    assert (row["members"], row["member_names"], row["member_order"]) == (["b", "a"], ["B", "A"], ["b", "a"])
    assert (row["song"], row["difficulty"], row["level"], row["objective"]) == ("m1", "HARD", 17, "max")
    assert (row["tower"]["chance"], row["tower"]["class"], row["tower"]["permil"]) == (0.95, "likely", 400)
    assert row["tower"]["unit"]["total"] == 2_100_000


def test_a_team_that_cannot_start_is_shown_only_when_no_other_is_left():
    run = _run()
    run.add(_search_row("L", "a", "b"), CHART, "expected", _got("ab", chance=1.0, floor=9e9, unit=1))
    only = run.payload()
    assert (only["only_ineligible"], [r["tower"]["class"] for r in only["ranking"]]) == (True, ["ineligible"])
    run.add(_search_row("K", "a", "b"), CHART, "expected", _got("ab", chance=0.1))
    both = run.payload()
    assert (both["only_ineligible"], [r["leader"] for r in both["ranking"]]) == (False, ["K"])
    assert both["classes"]["ineligible"] == 1


def test_the_two_slot_orders_of_a_team_are_one_row_the_better_one():
    run = _run()
    run.add(_search_row("L", "a", "b"), CHART, "expected", _got("ab", chance=0.2))
    run.add(_search_row("L", "b", "a"), CHART, "max", _got("ba", chance=0.3))
    (row,) = run.payload()["ranking"]
    assert (row["objective"], row["tower"]["chance"]) == ("max", 0.3)


def test_a_team_bought_twice_for_the_same_objective_is_one_row_the_better_one():
    """The stage's own purchase, and the plan a chart's search bought again from it. What is bought for the
    other objective is another row."""
    run, planned = _run(top=9), ondemand.Assumptions(boards="plan")

    def bought(leader, node, objective, chance):
        row = {**_search_row(leader, "card-3-a", "card-4-b"), "purchase_objective": objective}
        state = {"chr-1": {"nodes": [node], "slots": {}}}
        got = _got(row["members"], chance=chance)
        run.add(row, CHART, objective, got, planned, {"resets": 1}, state=state)

    def shown():
        return [(r["leader"], r["tower"]["chance"]) for r in run.payload()["ranking"]]

    bought("card-1-l", 1, "expected", 0.95)
    bought("card-1-l", 2, "expected", 0.96)
    bought("card-2-k", 3, "expected", 0.94)
    assert shown() == [("card-1-l", 0.96), ("card-2-k", 0.94)]
    bought("card-1-l", 4, "max", 0.945)
    assert shown() == [("card-1-l", 0.96), ("card-1-l", 0.945), ("card-2-k", 0.94)]


def test_a_chart_the_ranking_leaves_out_is_kept_with_its_first_team():
    run, easy = _run(top=1), SimpleNamespace(music_id="m1", difficulty="EASY", difficulty_level=3)
    run.add(_search_row("L", "a", "b"), CHART, "expected", _got("ab", chance=0.9))
    run.add(_search_row("K", "a", "b"), CHART, "expected", _got("ab", chance=0.8))
    run.add(_search_row("M", "a", "b"), easy, "expected", _got("ab", chance=0.2))
    run.add(_search_row("N", "a", "b"), easy, "expected", _got("ab", chance=0.3))
    got = run.payload()
    assert [r["leader"] for r in got["ranking"]] == ["L"]
    assert [(r["leader"], r["difficulty"]) for r in got["other_charts"]] == [("N", "EASY")]


def test_every_other_order_has_its_first_rows_in_the_answer():
    run = _run(top=1)
    run.each_order = 1
    run.add(_search_row("safe", "a", "b"), CHART, "expected", _got("ab", chance=0.99, floor=9.0))
    run.add(_search_row("free", "a", "b"), CHART, "expected", _got("ab", chance=0.95, floor=1.0))
    paid = _got("ab", chance=0.99, floor=2.0, expected=9e6, top=9e6)
    run.add(_search_row("paid", "a", "b"), CHART, "expected", paid, cost={"resets": 1})
    got = run.payload()
    # what costs nothing is enough, so the strongest team is not in the ranking
    assert [r["leader"] for r in got["ranking"]] == ["safe"]
    # ...and it is one row, though it leads two orders
    assert [r["leader"] for r in got["other_orders"]] == ["paid"]
    run.each_order = 0
    assert run.payload()["other_orders"] == []


def test_the_orders():
    def answer(sort, priced=True, **kw):
        run = _run(sort, **kw)
        run.priced = priced
        for name, got in {
            "sure": _got("ab", chance=0.99, floor=5.0, expected=2.0, top=10.0),
            "high": _got("ab", chance=0.5, floor=1.0, expected=9.0, top=20.0),
            "safe": _got("ab", chance=0.95, floor=7.0, expected=3.0, top=9.0),
        }.items():
            run.add(_search_row(name, "a", "b"), CHART, "expected", got, cost={"resets": int(name == "sure")})
        return [r["leader"] for r in run.payload()["ranking"]]

    # both are enough at 0.9: the one that costs less first
    assert answer("chance") == ["safe", "sure", "high"]
    assert answer("chance", min_chance=0.97) == ["sure", "safe", "high"]
    # with unlimited materials what a team costs tells none apart, unless the order is by the cost
    assert answer("chance", priced=False) == ["sure", "safe", "high"]
    assert answer("cost", priced=False) == ["safe", "high", "sure"]
    assert answer("floor") == ["safe", "sure", "high"]
    assert answer("expected") == ["high", "safe", "sure"]
    assert answer("max") == ["high", "sure", "safe"]
    assert answer("cost") == ["safe", "high", "sure"]


def test_chances_that_say_the_same_are_told_apart_by_the_low_end():
    run = _run()
    for name, got in {
        "a": _got("ab", chance=0.999999, floor=5.0, expected=9.0),
        "b": _got("ab", chance=0.999998, floor=7.0, expected=3.0),
        "c": _got("ab", chance=0.95, floor=9.0, expected=20.0),
    }.items():
        run.add(_search_row(name, "a", "b"), CHART, "expected", got)
    assert [r["leader"] for r in run.payload()["ranking"]] == ["b", "a", "c"]


def test_the_accounts_boards_and_planned_ones_are_two_rows_of_a_team():
    """The free one first while it is likely enough, whatever the plan adds."""
    run = _run()
    plan = ondemand.parse_assumptions({"boards": "plan"})
    as_is = ondemand.parse_assumptions({})
    row = _search_row("L", "a", "b")
    run.add(row, CHART, "expected", _got("ab", chance=1.0, floor=9.0), plan, {"resets": 3})
    run.add(row, CHART, "expected", _got("ab", chance=0.92, floor=1.0), as_is)
    got = run.payload()["ranking"]
    assert [r["assumptions"]["boards"] for r in got] == ["as_is", "plan"]
    assert [r.get("cost") for r in got] == [None, {"resets": 3}]
    run.min_chance = 0.95
    assert [r["assumptions"]["boards"] for r in run.payload()["ranking"]] == ["plan", "as_is"]


def test_planned_detail_uses_the_served_layout_after_the_search_process_exits():
    run = _run()
    cards = ["card-A-5", "card-B-5", "card-C-5"]
    source = _search_row(*cards)
    plan = ondemand.Assumptions(boards="plan", level="max", sp_training=4)
    key = run.add(source, CHART, "expected", _got(cards[1:]), plan, {"resets": 3})
    state = {
        "chr-A": {"nodes": ["S-001"], "slots": {}},
        "chr-B": {"nodes": ["G-001"], "slots": {}},
        "chr-C": {"nodes": [], "slots": {}},
        "chr-D": {"nodes": ["S-001", "G-001"], "slots": {"S-001": "card-X-5"}},
    }
    run.boards[key] = state
    (row,) = run.payload()["ranking"]
    assert row["refined"] == "common"
    assert row["assumptions"]["level"] == "max" and row["assumptions"]["sp_training"] == 4
    assert row["common_board"]["team"] == {c: v for c, v in state.items() if c != "chr-D"}
    assert row["common_board"]["bench_nodes"] == {"chr-D": state["chr-D"]["nodes"]}
    assert row["common_board"]["bench_slots"] == {"chr-D": {"S-001": "card-X-5"}}
    assert "common_board" not in run.rows[key]


def test_the_candidates_keep_the_best_of_each_number_of_bonus_members(monkeypatch):
    monkeypatch.setattr(tower_mode, "LAW_ROWS", 2)
    monkeypatch.setattr(tower_mode, "LAW_ROWS_PER_BONUS", 1)
    rows = [
        {"leader": "L", "members": [str(k)], "best": -k, "permil": 0 if k < 8 else 200} for k in range(10)
    ]
    got = tower_mode.candidates(rows, lambda r: r["permil"])
    assert [r["members"][0] for r in got] == ["0", "1", "8"]
    got = tower_mode.candidates(rows[::-1], lambda r: r["permil"])  # a ranking by another figure
    assert [r["members"][0] for r in got] == ["9", "8", "0"]


# ------------------------------------------------------------------ the charts searched


class _Engine:
    """An engine whose searches and workers answer from a table."""

    def __init__(self, worth):
        self.charts = [
            SimpleNamespace(music_id=m, difficulty=d, difficulty_level=lv, singers=("chr-1",))
            for m in ("m1", "m2")
            for d, lv in (("EXPERT", 24), ("HARD", 17), ("EASY", 3))
        ]
        self.index = {f"{c.music_id}/{c.difficulty}": k for k, c in enumerate(self.charts)}
        # {chart: (expectation, Max)} of a team found by a look; a whole search finds better ones
        self.worth = worth
        self.searched: list[tuple] = []
        self.looked: list[tuple] = []
        self.released = 0
        self.chance = 0.95
        self.unable = False
        # what the search by the Unit Score reads: a card a holomem and the team's own total
        self.reps = [
            Card(
                id=f"card-{k}-5-x-0000-00",
                member=f"H{k}",
                generations=frozenset(),
                type="Cute",
                rarity="5★",
                costume_name="X",
                stats=Stats(100 + k, 100, 100),
                skills=(None, None, None),
                costume_skill=None,
            )
            for k in range(1, 9)
        ]
        self.lock = contextlib.nullcontext()
        self.pool = SimpleNamespace(
            batch_score=lambda teams, chart_indices: [
                float(sum(int(m.id.split("-")[1]) for m in t.members)) for t in teams
            ]
        )

    def search(
        self,
        key,
        filters,
        *,
        objective,
        emit,
        scores,
        effort=None,
        start=(),
        top,
        assumptions,
        cancel,
        extras,
    ):
        # each answer chooses what the stage searches next: no search serves extras (`Engine.search`)
        assert extras is False
        if effort is None:
            self.searched.append((key, objective))
        else:
            self.looked.append((key, len(start)))
        emit({"type": "progress", "stage": "refine"})
        row = _search_row("chr-L-5" if effort is None else "chr-K-5", "chr-1-a", "chr-9-b")
        return {"ranking": [row], "basis": "yours"}

    def release(self):
        self.released += 1


@pytest.fixture
def flat_teams(monkeypatch):
    """The workers' figures off the engine's table, and what each batch was asked."""
    asked = []

    def figures_of(eng, tasks, cancel):
        out = {}
        for k, leader, members, at, _refine, _plan, objectives, ask in tasks:
            chart = eng.charts[at]
            asked.append((f"{chart.music_id}/{chart.difficulty}", leader, objectives, ask))
            expected, top = eng.worth[f"{chart.music_id}/{chart.difficulty}"]
            got = {
                **_got(members, expected=expected, top=top, floor=expected / 2 if eng.chance >= 0.9 else 1.0),
                "p10": expected / 1.5,
                "reach": dict.fromkeys(ask.targets, eng.chance),
                "exact": False,
                "bin_width": 10 if ask.cap == tower_mode.FINE else 100,
                "board_state": {"chr-1": {"nodes": []}},
            }
            if eng.unable and not ask.unable:
                got["reach"] = None
            if eng.unable:
                got.update(unit=1)
            out[k] = (dict.fromkeys(objectives[:1] if eng.chance >= ask.enough else objectives, got), None)
        return out

    monkeypatch.setattr(tower_mode, "figures_of", figures_of)
    return asked


CHARTS = {"m1": ["m1/EXPERT", "m1/HARD", "m1/EASY"], "m2": ["m2/EXPERT", "m2/HARD", "m2/EASY"]}
WORTH = {
    "m1/EXPERT": (100e5, 200e5),
    "m1/HARD": (98e5, 190e5),
    "m1/EASY": (10e5, 20e5),
    "m2/EXPERT": (80e5, 150e5),
    "m2/HARD": (50e5, 198e5),
    "m2/EASY": (10e5, 20e5),
}


def _searched(eng, run=None, levers=None):
    events = []
    levers = ondemand.parse_assumptions(levers or {})
    run = run or _run()
    tower_mode.run_stage(run, CHARTS, ondemand.Filters(), levers, engine=eng, emit=events.append)
    return run, events


def test_every_song_is_looked_at_and_only_the_charts_that_can_win_are_searched(flat_teams):
    """The most promising first; one within the margin of the best by ANY figure is searched."""
    eng = _Engine(WORTH)
    run, events = _searched(eng)
    # each look starts from the teams of the one before
    assert eng.looked == [("m1/EXPERT", 0), ("m2/EXPERT", 1)]
    assert eng.searched == [("m1/EXPERT", "expected"), ("m1/HARD", "expected"), ("m2/HARD", "expected")]
    partial = [e["payload"] for e in events if e["type"] == "partial"]
    # an answer after the first song's hardest chart, after each look and after each search
    assert len(partial) == 3 + 3
    assert {(r["song"], r["difficulty"]) for r in partial[0]["ranking"]} == {("m1", "EXPERT")}
    # a chart left still answers with its look's teams
    assert {(r["song"], r["difficulty"]) for r in run.payload()["ranking"]} == {
        tuple(k.split("/")) for k in WORTH
    }
    assert [[c["searched"] for c in s["charts"]] for s in run.payload()["songs"]] == [
        [True, True, False],
        [False, True, False],
    ]
    told = [e["tower"] for e in events if e["type"] == "progress"]
    assert {e["stage"] for e in events if e["type"] == "progress"} == {"search"}
    assert told[0] == {"song": 1, "songs": 2, "chart": "m1/EXPERT", "phase": "look"}
    assert told[-1] == {"song": 2, "songs": 2, "chart": "m2/HARD", "phase": "search"}


def test_the_teams_of_the_highest_top_are_searched_when_the_target_is_up_there(flat_teams):
    eng = _Engine(WORTH)
    eng.chance = 0.4
    _searched(eng)
    by_max = [key for key, objective in eng.searched if objective == "max"]
    assert by_max == ["m1/EXPERT", "m2/HARD", "m1/HARD"]
    # not on a chart whose top is far under the target
    eng = _Engine({k: (e, 2_300_000.0 if k == "m1/HARD" else top) for k, (e, top) in WORTH.items()})
    eng.chance = 0.4
    _searched(eng)
    assert "m1/HARD" not in [key for key, objective in eng.searched if objective == "max"]
    # not for a target the middle of the runs reaches
    eng = _Engine(WORTH)
    eng.chance = 0.6
    _searched(eng)
    assert {o for _k, o in eng.searched} == {"expected"}
    # ...but when they are what is asked for
    eng = _Engine(WORTH)
    _searched(eng, _run("max"))
    assert [o for _k, o in eng.searched].count("max") == 3


def test_the_rows_served_are_on_the_full_law(flat_teams):
    eng = _Engine(WORTH)
    run, _events = _searched(eng)
    assert {r["tower"]["bin_width"] for r in run.payload()["ranking"]} == {10}
    assert {ask.cap for _c, _l, _o, ask in flat_teams} == {tower_mode.COARSE, tower_mode.FINE}
    # ...and so are the first of each chart the ranking has none of
    few = _run(top=1)
    flat_teams.clear()
    _searched(_Engine(WORTH), few)
    assert sum(ask.cap == tower_mode.FINE for _c, _l, _o, ask in flat_teams) == len(WORTH)
    got = few.payload()
    assert (len(got["ranking"]), len(got["other_charts"])) == (1, len(WORTH) - 1)
    assert {r["tower"]["law"] for r in got["ranking"] + got["other_charts"]} == {"fine"}
    # ...and those only another order shows, once each
    wide = _run(top=1)
    wide.each_order = 3
    _searched(_Engine(WORTH), wide)
    got = wide.payload()
    others = [tower_mode.row_key(r) for r in got["other_orders"]]
    assert others and not set(others) & {tower_mode.row_key(r) for r in got["ranking"] + got["other_charts"]}
    assert {r["tower"]["law"] for r in got["other_orders"]} == {"fine"}


def test_a_row_whose_full_law_fails_is_served_on_the_coarse_one_and_said(flat_teams, monkeypatch):
    figures = tower_mode.figures_of
    tried = []

    def broken(eng, tasks, cancel):
        out = figures(eng, tasks, cancel)
        for k, leader, _members, at, *_rest, ask in tasks:
            if ask.cap == tower_mode.FINE and eng.charts[at].difficulty == "EXPERT":
                tried.append((at, leader))
                out[k] = (None, "MemoryError: no")
        return out

    monkeypatch.setattr(tower_mode, "figures_of", broken)
    run, _events = _searched(_Engine(WORTH))
    got = run.payload()
    assert {(r["difficulty"] == "EXPERT", r["tower"]["law"]) for r in got["ranking"]} == {
        (True, "coarse"),
        (False, "fine"),
    }
    assert "chr-L-5: MemoryError: no" in got["failed"]
    assert len(tried) == len(set(tried))  # each was tried once


def test_both_slot_orders_are_tried_only_where_the_first_is_not_enough(flat_teams):
    _searched(_Engine(WORTH))
    assert {(o, ask.enough) for _c, _l, o, ask in flat_teams if ask.cap == tower_mode.COARSE} == {
        (tower_mode.OBJECTIVES, 0.9)
    }
    # a row served again keeps the order it has
    assert {o for _c, _l, o, ask in flat_teams if ask.cap == tower_mode.FINE} == {("expected",)}


def test_a_chart_no_team_can_start_on_is_still_compared():
    """By the figures of teams left without a law, and against those that can start while any can."""
    run = _run()
    run.note("as_is", "a", {"expected": 100.0, "max": 200.0}, can_start=False)
    run.note("as_is", "b", {"expected": 90.0, "max": 150.0}, can_start=False)
    assert run.falls_short("as_is", "b", 0.03, "ab") and not run.falls_short("as_is", "a", 0.03, "ab")
    assert not run.falls_short("as_is", "c", 0.03, "ab")  # nothing is known of it
    # what stands above them no longer counts once a team can start on another
    run.note("as_is", "b", {"expected": 80.0, "p10": 60.0, "max": 140.0}, can_start=True)
    assert not run.falls_short("as_is", "b", 0.03, "ab")
    run.note("as_is", "d", {"expected": 50.0, "max": 60.0}, can_start=False)
    assert run.falls_short("as_is", "d", 0.03, "abd")


def test_a_chart_is_left_unplanned_by_what_plans_did_to_its_own_song():
    run = _run()
    now = {"m1/EXPERT": 100.0, "m2/EXPERT": 92.0, "m2/HARD": 85.0, "m3/EXPERT": 83.0}
    for key, value in now.items():
        run.note("as_is", key, {"expected": value, "p10": value, "max": value}, can_start=True)

    def left(key, done):
        return run.outplanned("plan", key, done)

    # nothing is planned yet, or nothing is known of it
    assert not left("m1/EXPERT", []) and not left("m9/EXPERT", ["m1/EXPERT"])
    run.note("plan", "m1/EXPERT", {"expected": 130.0, "p10": 130.0, "max": 130.0}, can_start=True)
    # another song is given more room than another chart of a song whose gain is known
    assert not left("m2/EXPERT", ["m1/EXPERT"]) and left("m3/EXPERT", ["m1/EXPERT"])
    run.note("plan", "m2/EXPERT", {"expected": 126.0, "p10": 126.0, "max": 126.0}, can_start=True)
    assert left("m2/HARD", ["m1/EXPERT", "m2/EXPERT"])  # 85 * 126/92 is 116, against 130
    run.note("as_is", "m2/NORMAL", {"expected": 93.0, "p10": 1.0, "max": 1.0}, can_start=True)
    assert not left("m2/NORMAL", ["m1/EXPERT", "m2/EXPERT"])  # one figure within reach is enough


def test_no_song_is_left_by_its_score_while_no_team_can_start_on_its_plan():
    """The first song scores more and its plan falls short of the Unit Score; the second's reaches it."""
    run = _run()
    high, low = "m1/EXPERT", "m2/EXPERT"
    for key, value in ((high, 3_000_000.0), (low, 2_000_000.0)):
        run.note("as_is", key, {"expected": value, "p10": value, "max": value}, can_start=False)
    run.note("plan", high, dict.fromkeys(tower_mode.PROMISE, 3_000_000.0), can_start=False)
    assert not run.outplanned("plan", low, [high])
    run.note("plan", high, dict.fromkeys(tower_mode.PROMISE, 3_000_000.0), can_start=True)
    assert run.outplanned("plan", low, [high])


def _known(law, target=STAGE.clear_score):
    """What is known of a chart by one team of `law`."""
    total = sum(v * p for v, p in law)
    return {
        "expected": total,
        "max": law[-1][0],
        "p10": law[0][0],
        "near": tower_mode.raised(law, target),
    }


def test_the_chances_of_higher_scores():
    law = [(90, 0.25), (99, 0.25), (110, 0.5)]
    near = tower_mode.raised(law, 100)
    # 99 x 1.01 is just short of the target, 99 x 1.01^2 is not; 90 needs 11 steps
    assert near[:3] == (0.5, 0.5, 0.75)
    assert (near[10], near[11], near[-1]) == (0.75, 1.0, 1.0)
    assert tower_mode.raised([(50, 1.0)], 100)[-1] == 1.0  # twice as high
    # a factor between two steps takes the one above; one beyond them all reaches it
    assert (tower_mode.chance_at(near, 1.0), tower_mode.chance_at(near, 1.015)) == (0.5, 0.75)
    assert (tower_mode.chance_at(near, 0.9), tower_mode.chance_at(near, 9.0)) == (0.5, 1.0)


def test_a_chart_that_a_little_more_makes_the_likeliest_is_not_left():
    """Every figure of it is behind by more than the margin, and its runs just miss the target."""
    top = STAGE.clear_score
    a = [(top * 0.994, 0.05), (top * 1.2, 0.95)]
    b = [(top * 0.95, 0.04), (top * 0.996, 0.11), (top * 1.1, 0.85)]
    c = [(top * 0.9, 0.5), (top * 1.1, 0.5)]
    run = _run()
    for key, law in {"m1/EXPERT": a, "m2/EXPERT": b, "m2/HARD": c}.items():
        run.note("as_is", key, _known(law), can_start=True)
    keys = list(run.best["as_is"])
    assert all(
        run.best["as_is"]["m2/EXPERT"][n] * 1.03 < run.best["as_is"]["m1/EXPERT"][n]
        for n in tower_mode.PROMISE
    )
    assert run.falls_short("as_is", "m2/HARD", 0.03, keys)
    assert not run.falls_short("as_is", "m2/EXPERT", 0.03, keys)
    # the likeliest is never left, whatever the others score
    run.note("as_is", "m2/EASY", {**_known(c), "expected": 9e9, "p10": 9e9, "max": 9e9}, can_start=True)
    assert not run.falls_short("as_is", "m1/EXPERT", 0.03, [*keys, "m2/EASY"])


def test_between_charts_as_likely_the_low_end_decides():
    sure = STAGE.clear_score
    run = _run()
    for key, low in {"a": 1.5, "b": 1.4, "c": 1.48}.items():
        run.note("as_is", key, _known([(sure * low, 0.1), (sure * 2 * low, 0.9)]), can_start=True)
    assert run.falls_short("as_is", "b", 0.03, "abc") and not run.falls_short("as_is", "c", 0.03, "abc")


def test_a_plan_counts_the_chance_its_songs_gain_would_give():
    sure = STAGE.clear_score
    run = _run()
    run.note("as_is", "m1/EXPERT", _known([(sure * 0.95, 0.1), (sure * 1.1, 0.9)]), can_start=True)
    run.note("as_is", "m1/HARD", _known([(sure * 0.86, 0.1), (sure, 0.9)]), can_start=True)
    run.note("plan", "m1/EXPERT", _known([(sure * 0.99, 0.1), (sure * 1.2, 0.9)]), can_start=True)
    run.note("plan", "m2/EXPERT", _known([(sure * 0.995, 0.1), (sure * 1.3, 0.9)]), can_start=True)
    # 0.86 x (1.2 / 1.1) x 1.03 stays under the target with a tenth of its runs, as the best has
    assert run.outplanned("plan", "m1/HARD", ["m2/EXPERT", "m1/EXPERT"])
    run.note("as_is", "m1/HARD", _known([(sure * 0.9, 0.1), (sure, 0.9)]), can_start=True)
    assert not run.outplanned("plan", "m1/HARD", ["m2/EXPERT", "m1/EXPERT"])


def test_a_chart_left_without_a_plan_says_so_with_no_figure_of_what_one_would_give(flat_teams, monkeypatch):
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 2}, {"chr-1": {}}))
    run, _events = _searched(_Engine(WORTH))
    # boards as they are: nothing is planned, and nothing is said of it
    assert all("planned" not in c for s in run.payload()["songs"] for c in s["charts"])
    eng = _Engine(WORTH)
    eng.built, eng.served_plan = {"ctx": None}, lambda *a: ({}, {}, {})
    _searched(eng, run, {"boards": "plan"})
    charts = {f"{s['song']}/{c['difficulty']}": c for s in run.payload()["songs"] for c in s["charts"]}
    assert {k for k, c in charts.items() if c["planned"]} == {"m1/EXPERT", "m1/HARD", "m2/HARD"}
    assert {k for k, c in charts.items() if c["planned"] is False} == {"m1/EASY", "m2/EXPERT", "m2/EASY"}
    # a plan's gain on a song's other charts does not carry over: no estimate is given
    assert all(set(c) == {"difficulty", "level", "searched", "planned"} for c in charts.values())


def _units(monkeypatch, total) -> list:
    """The workers' Unit Scores off `total(leader, members, number of the song)`; returns the teams
    asked."""
    import materials_plan

    asked: list = []

    def dispatch(pool, tasks, cancel, task, settle=False):
        assert task is tower_mode.unit_totals
        for k, teams, ats in tasks:
            asked.extend(teams)
            yield k, [tuple(total(*team, n) for n in range(len(ats))) for team in teams], None

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    return asked


def test_when_none_can_start_the_unit_score_is_searched_and_the_answer_says_so(flat_teams, monkeypatch):
    eng = _Engine(WORTH)
    eng.unable = True
    # the second song's boards give it half as much again
    asked = _units(
        monkeypatch, lambda leader, members, n: sum(int(m.split("-")[1]) for m in members) * (2 + n) // 2
    )
    run, events = _searched(eng)
    got = run.payload()
    assert got["only_ineligible"] and {r["tower"]["class"] for r in got["ranking"]} == {"ineligible"}
    # no chart is searched whole for teams that cannot start
    assert eng.searched == []
    said = got["unit_search"]
    assert (said["able"], said["best"], said["song"], said["need"]) == (0, 45, "m2", STAGE.unit_b)
    assert [(b["bonus_members"], b["best"], b["song"]) for b in said["by_bonus"]] == [
        (0, (4 + 5 + 6 + 7 + 8) * 3 // 2, "m2"),
        (1, (2 + 5 + 6 + 7 + 8) * 3 // 2, "m2"),
        (2, (1 + 2 + 6 + 7 + 8) * 3 // 2, "m2"),
    ]
    assert said["planned"] == []
    assert said["tried"] == len(set(asked)) == len(asked) and said["boards"] == "as_is"
    # a climb for each number of bonus members the cards allow
    assert {sum(m.split("-")[1] in "12" for m in members) for _leader, members in asked} == {0, 1, 2}
    assert "unit" in {e["tower"]["phase"] for e in events if e["type"] == "progress"}


def test_a_team_found_by_the_unit_score_is_served_and_the_charts_go_on(flat_teams, monkeypatch):
    """The searches find none; the best by the expectation of those whose Unit Score is enough is one."""
    eng = _Engine(WORTH)
    eng.unable = True
    figures = tower_mode.figures_of

    def once_found(engine, tasks, cancel):
        tasks = list(tasks)
        eng.unable = not any(t[1] in {c.id for c in eng.reps} for t in tasks)
        return figures(engine, tasks, cancel)

    monkeypatch.setattr(tower_mode, "figures_of", once_found)
    # only a team with the weakest card's holomem can start
    _units(
        monkeypatch, lambda leader, members, n: 9e6 if any(m.startswith("card-1-") for m in members) else 5
    )
    run, _events = _searched(eng)
    got = run.payload()
    assert got["unit_search"]["able"] > 0 and not got["only_ineligible"]
    best = {tuple(sorted(int(m.split("-")[1]) for m in r["members"])) for r in got["ranking"]}
    assert (1, 5, 6, 7, 8) in best
    assert eng.searched


def test_a_team_one_song_lets_start_is_not_served_on_the_other(flat_teams, monkeypatch):
    eng = _Engine(WORTH)
    eng.unable = True
    _units(monkeypatch, lambda leader, members, n: 9e6 if n == 1 else 5)
    run, _events = _searched(eng)
    assert run.unit_search["able"] == run.unit_search["tried"]
    by_unit = {chart.split("/")[0] for chart, leader, _o, _a in flat_teams if leader.startswith("card-")}
    assert by_unit == {"m2"}


def test_with_none_able_the_highest_unit_scores_are_planned_for_their_songs(flat_teams, monkeypatch):
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 2}, {"chr-1": {}}))
    eng = _Engine(WORTH)
    eng.unable = True
    _units(monkeypatch, lambda leader, members, n: sum(int(m.split("-")[1]) for m in members) + n)
    run, _events = _searched(eng)
    top = {(song, *members) for song, _leader, members in run.unit_teams}
    assert {song for song, *_members in top} == {"m1", "m2"}

    planned = _Engine(WORTH)
    planned.unable, planned.built = True, {"ctx": None}
    planned.by_id = {c.id: c for c in planned.reps}
    planned.served_plan = lambda *a: ({}, {}, {})
    asked: list = []

    def planned_values(teams, assumptions, objective, cancel, own_chart, failed):
        assert own_chart  # the plan a search of that chart alone serves, which the row is scored on
        asked.extend(teams)
        failed[1] = "RuntimeError: broken"  # a better board of the second, on its first plan
        return [None, *[1.0] * (len(teams) - 1)]  # the materials fund no plan for the first

    planned.planned_values = planned_values
    flat_teams.clear()
    _searched(planned, run, {"boards": "plan"})
    assert {(key.split("/")[0], *members) for key, _leader, members in asked} == top
    worked = [(chart, leader) for chart, leader, _o, _a in flat_teams if leader.startswith("card-")]
    assert set(worked) == {(key, leader) for key, leader, _members in asked[1:]}
    said = run.payload()["unit_search"]
    assert [p["best"] for p in said["planned"]] == [1]
    # the failure is told, the team without materials is not one
    assert run.failed == [f"{planned.by_id[asked[1][1]].member}: RuntimeError: broken"]
    assert run.payload()["partial"] == 1


def test_the_filters_hold_in_the_search_by_the_unit_score(flat_teams, monkeypatch):
    eng = _Engine(WORTH)
    eng.unable = True
    first, last = eng.reps[0].id, eng.reps[-1].id
    asked = _units(monkeypatch, lambda leader, members, n: 1)
    filters = ondemand.Filters(require=(first,), exclude=(last,), no_leader_overlap=True)
    tower_mode.run_stage(
        _run(), CHARTS, filters, ondemand.parse_assumptions({}), engine=eng, emit=lambda e: None
    )
    assert asked and all(
        first in members and last not in (leader, *members) and leader not in members
        for leader, members in asked
    )


def test_teams_the_unit_score_alone_stops_are_counted():
    def blocked():
        run = _run()
        part = object.__new__(tower_mode._Part)
        part.run, part.cancel, part.replan, part.boards = run, None, False, "as_is"
        part.engine = SimpleNamespace(index={"m1/HARD": 0}, charts=[CHART])
        part._figures([("m1/HARD", _search_row("L", "a", "b"), None, ("expected",))], 1, unable=False)
        return run.payload()["blocked"]

    with pytest.MonkeyPatch.context() as patch:
        for top, want in ((2_439_999.0, 0), (2_440_000.0, 1)):
            got = {"expected": {**_got("ab", top=top), "reach": None}}
            patch.setattr(tower_mode, "figures_of", lambda eng, tasks, cancel, got=got: {0: (got, None)})
            assert blocked() == want


def test_a_plan_within_the_materials_searches_what_the_boards_as_they_are_leave(flat_teams, monkeypatch):
    """No look of its own, the charts in the order the account's boards gave, and each row with
    its cost; the Max is not searched when a team is likely already."""
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 2}, {"chr-1": {}}))
    run, _events = _searched(_Engine(WORTH))
    eng = _Engine(WORTH)
    eng.built = {"ctx": None}
    eng.served_plan = lambda *a: ({}, {}, {})
    _searched(eng, run, {"boards": "plan"})
    assert eng.looked == []
    assert eng.searched == [("m1/EXPERT", "expected"), ("m1/HARD", "expected"), ("m2/HARD", "expected")]
    rows = run.payload()["ranking"]
    assert {(r["assumptions"]["boards"], (r.get("cost") or {}).get("resets")) for r in rows} == {
        ("as_is", None),
        ("plan", 2),
    }
    assert rows[0]["assumptions"]["boards"] == "as_is"  # enough already, and it spends nothing


def test_only_a_search_of_its_own_is_judged_at_its_charts_difficulty():
    """One chart of a merged search (a Holomem Rating) keeps the key its screening plans are held
    under, the engine's difficulty; a stage's chart has the one its row's detail asks with."""
    from hbuilder.solver import objective as obj

    eng = object.__new__(ondemand.Engine)
    eng.difficulty, eng.levels, eng.max_level = "HARD", None, None
    eng.chart_keys = ("m1/EXPERT", "m1/HARD")
    eng.charts = [SimpleNamespace(music_id="m1", difficulty=d) for d in ("EXPERT", "HARD")]
    cfg = SimpleNamespace(
        platform="mobile",
        song_auto=False,
        formation=None,
        member_power_up=None,
        run_state=SimpleNamespace(combo=None),
    )
    eng.pool = SimpleNamespace(ctx=SimpleNamespace(cfg=cfg))
    a = ondemand.parse_assumptions({"boards": "plan"})

    def judge(*args):
        return json.loads(eng._judged_opts(a, obj.received(obj.CANDIDATES, "expected"), *args)["judge"])[1]

    assert (judge((0,)), judge((0,), True), judge((1,), True)) == ("HARD", "EXPERT", "HARD")


# ------------------------------------------------------------------ the job and the route


def _row(number: int, **data) -> dict:
    return {"data": {"liveTowerId": "t", "number": number, "clearScore": "100", "musicIds": ["m1"], **data}}


@pytest.fixture
def tables(monkeypatch, tmp_path):
    files = {
        "TOWER_PATH": [{"data": {"id": "t"}}],
        "TOWER_STAGE_PATH": [
            _row(1),
            _row(
                2,
                bonusCharacterIds=["chr-2", "chr-1"],
                bonusCharacterScoreUpPermilUp=200,
                musicIds=["m1", "m2"],
            ),
        ],
        "SNAPSHOT_PATH": {
            "missions": [
                {"mission_id": "mission-absolute_live_tower_stage_clear_count-t-0001", "progress": 1},
            ]
        },
    }
    for name, value in files.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        monkeypatch.setattr(config, name, path)
    monkeypatch.setattr(
        songs,
        "chart_levels",
        lambda: {"m1": {"EASY": 3, "HARD": 17, "EXPERT": 24}, "m2": {"NORMAL": 12, "HARD": 12, "EXPERT": 30}},
    )


def test_the_request_defaults_to_the_accounts_next_stage_with_its_bonus(tables):
    got = tower.parse_run({})
    assert (got["tower"].id, got["stage"].number, got["min_chance"], got["sort"]) == ("t", 2, 0.9, "chance")
    # the harder chart first, and of two of one level the harder difficulty
    assert got["charts"] == {
        "m1": ["m1/EXPERT", "m1/HARD", "m1/EASY"],
        "m2": ["m2/EXPERT", "m2/HARD", "m2/NORMAL"],
    }
    assert got["play"] == ("mobile", False, 0.0, (200, ("chr-1", "chr-2")))
    # the account as it is, not an engine of another basis
    assert got["assumptions"].boards == "as_is"
    # the stage's bonus is the stage's, whatever the body says
    body = {"stage": 1, "formation": {"permil": 900, "chr_ids": ["chr-1"]}, "platform": "pc"}
    assert tower.parse_run(body)["play"] == ("pc", False, 0.0)


def test_the_level_and_the_songs_narrow_the_charts(tables):
    assert tower.parse_run({"max_level": 17})["charts"]["m1"] == ["m1/HARD", "m1/EASY"]
    assert list(tower.parse_run({"songs": ["m2"]})["charts"]) == ["m2"]
    assert list(tower.parse_run({"max_level": 5})["charts"]) == ["m1"]


@pytest.mark.parametrize(
    "body",
    [
        {"tower": "other"},
        {"stage": 9},
        {"stage": "two"},
        {"songs": ["m9"]},
        {"max_level": 2},
        {"min_chance": 90},
        {"min_chance": True},
        {"sort": "best"},
        {"top": 0},
        {"multi": True},
        {"assumptions": []},
        [],
    ],
)
def test_a_bad_request_says_what_is_wrong(tables, body):
    with pytest.raises(ValueError, match=r"\w"):
        tower.parse_run(body)


def _events(job) -> list[dict]:
    out = []
    while True:
        try:
            out.append(job.events.get_nowait())
        except queue.Empty:
            return out


def test_a_job_ends_with_its_answer_and_gives_the_engine_back(tables, flat_teams):
    eng = _Engine(WORTH)
    job = jobs.Job("x")
    tower.run_job(job, tower.parse_run({"songs": ["m1"]}), engine_for=lambda opts: eng)
    kinds = [e["type"] for e in _events(job)]
    assert kinds[0] == "plan"
    assert kinds[-3:] == ["partial", "result", "end"]
    assert (job.done, eng.released) == (True, 1)


def _planned_stage_engine(monkeypatch, cancel_after_first=False, miss=None):
    import tower_teams

    eng = _Engine(WORTH)
    eng.by_id = {card.id: card for card in eng.reps}
    eng.built, eng.basis, eng.play = (
        {"ctx": SimpleNamespace(cfg=SimpleNamespace(formation_permil=lambda members: 200))},
        "account",
        ("mobile", False),
    )
    eng.pool = SimpleNamespace(batch_both=lambda *a, **k: [(1.0, 2.0)])
    eng._judged_opts = lambda *a, **kw: {}
    ids = list(eng.by_id)
    roster = (ids[0], tuple(ids[1:6]))
    second = (ids[0], tuple(ids[2:7]))
    chart_winner = (ids[-1], tuple(ids[:5]))
    native_search = eng.search

    def search(key, filters, **kw):
        answer = native_search(key, filters, **kw)
        answer["ranking"] = [_search_row(chart_winner[0], *chart_winner[1])]
        return answer

    eng.search = search
    eng.served_plan = lambda *a: None if miss in ("all", "unverified") else ({}, {}, {})
    fine_orders = []
    monkeypatch.setattr(tower_teams.basis, "load_precompute", lambda: {})
    monkeypatch.setattr(tower_teams.materials_plan, "bench_of", lambda _state: {})
    monkeypatch.setattr(tower_teams.boardplan, "connect_groups", lambda *a: {})
    monkeypatch.setattr(row_detail, "CAPTURED_BOARD", config.TOWER_PATH.with_name("empty.json"))
    monkeypatch.setattr(
        tower_mode, "plan_spending", lambda *a, **kw: ({"resets": 2}, {"chr-1": {"nodes": [8]}})
    )

    def nominate(part, keys):
        return (
            {key: {"expected": [roster, second], "max": [roster]} for key in keys},
            {k: -i for i, k in enumerate(keys)},
            [roster],
        )

    monkeypatch.setattr(tower_teams, "nominate", nominate)

    def verified(members):
        return miss != "unverified" and not (miss == "disagrees" and members == second[1])

    def dispatch(pool, tasks, cancel, task, settle=False):
        if cancel is not None and cancel.is_set():
            return
        if task is tower_mode.score_setup:
            for i, leader, members, at, _, board, (played,), ask in tasks:
                fine_orders.append((leader, members, at, played))
                assert ask.cap == tower_mode.FINE and board == ({}, {}, {})
                got = {
                    **_got(reversed(members), permil=200),
                    "reach": dict.fromkeys(ask.targets, 0.96),
                    "board_state": {"chr-1": {"nodes": []}},
                    "exact": False,
                    "bin_width": 2,
                    "verified": verified(members),
                }
                yield i, {played: got}, None
            return
        for i, _leader, members, _key, _at, _opts, objective, ask, _free, _both in tasks:
            if miss == "all" or (miss == "one" and members == second[1]):
                yield i, None, None, None, tower_teams.NO_BOARD_PLAN
                continue
            why = "RuntimeError: broken" if miss == "upgrade" and members == second[1] else None
            coarse = ask.cap != tower_mode.FINE
            got = {
                **_got(reversed(members), permil=200),
                "reach": dict.fromkeys(ask.targets, 0.99 if coarse else 0.95),
                "exact": not coarse,
                "board_state": {"chr-1": {"nodes": []}},
                "verified": verified(members),
            }
            yield i, ({}, {}, {}), {objective: got}, {objective: got.copy()} if _free else None, why
            if cancel_after_first:
                cancel.set()
                return

    monkeypatch.setattr(tower_teams.materials_plan, "dispatch", dispatch)
    opts = tower.parse_run(
        {"songs": ["m1"], "assumptions": {"boards": "plan", "level": "max", "max_resets": 1}}
    )
    return eng, opts, roster, second, fine_orders


def test_route_search_keeps_current_boards_and_purchases_distinct(tables, monkeypatch, flat_teams):
    import tower_options

    eng, opts, *_ = _planned_stage_engine(monkeypatch)
    stage = opts["stage"]
    route = tower_options.StageWays(
        opts["tower"],
        {stage.number: opts["charts"]},
        opts["filters"],
        opts["assumptions"],
        opts["play"],
        engine_for=lambda _: eng,
        start=(),
    )
    options = route._ways(stage, tower_options.Account((), (), 0, ()))
    rows = route.rows[stage.number, ()]
    current = [o for o in options if rows[o]["tower"]["source"] == "current"]
    paid = [o for o in options if rows[o]["tower"]["source"] == "song_plan"]
    assert current and all(o.setup.boards is None for o in current)
    assert paid and all(o.setup.boards is not None for o in paid)
    run = route.runs[stage.number]
    stated = run._detail_rows([rows[current[0]], rows[paid[0]]])
    assert [r["common_board"]["team"]["chr-1"]["nodes"] for r in stated] == [[], [8]]
    previous = rows[paid[0]]
    key = run.add(
        previous,
        eng.charts[eng.index[f"{previous['song']}/{previous['difficulty']}"]],
        "expected",
        {**_got(previous["members"]), "reach": dict.fromkeys(run.targets, 0.5)},
        tower.as_they_are(opts["assumptions"]),
    )
    assert not {"plan_id", "assembly", "cost"} & run.rows[key].keys()


@pytest.mark.parametrize("cancel_after_first", [False, True])
def test_planned_stage_publishes_verified_boards_and_keeps_them_on_cancel(
    tables, monkeypatch, flat_teams, cancel_after_first
):
    eng, opts, roster, second, fine_orders = _planned_stage_engine(monkeypatch, cancel_after_first)
    job = jobs.Job("x")
    tower.run_job(job, opts, engine_for=lambda opts: eng)
    events = _events(job)
    snapshots = [e["payload"] for e in events if e["type"] == "partial"]
    assert all(
        r["tower"]["chance"] != 0.99
        for snap in snapshots
        for field in ("ranking", "other_charts", "chart_bests", "other_orders")
        for r in snap[field]
    )
    assert eng.released == (1 if cancel_after_first else 2)
    assert {c["status"] for c in snapshots[0]["songs"][0]["charts"]} == {"pending"}
    first = snapshots[1]
    assert [c["planned"] for c in first["songs"][0]["charts"]].count(True) == 1
    payload = snapshots[-1]
    assert "Raising cards is not counted in the cost." in payload["notes"]
    kinds = {r["assumptions"]["boards"]: r for r in payload["ranking"]}
    early = next(r for r in first["ranking"] if r["tower"]["source"] == "song_plan")
    assert early["common_board"]["team"]["chr-1"]["nodes"] == [8]
    assert early["members"] == list(reversed(early["assembly"]))
    assert tuple(early["assembly"]) in (roster[1], second[1])
    assert early["purchase_objective"] == "expected"
    assert early["tower"]["unit"]["total"] == 1_800_000
    charts = payload["songs"][0]["charts"]
    if cancel_after_first:
        assert all(c["status"] == "cancelled" for c in charts)
        assert set(kinds) == {"plan"}
        assert events[-2]["type"] == "cancelled"
        assert [c["planned"] for c in charts].count(True) == 1
    else:
        assert fine_orders and any(r["tower"]["chance"] == 0.96 for r in payload["ranking"])
        current = [
            r for r in [*payload["ranking"], *payload["chart_bests"]] if r["tower"]["source"] == "current"
        ]
        assert current and all(r["common_board"]["team"]["chr-1"]["nodes"] == [] for r in current)
        assert all(r["plan_id"] != kinds["plan"]["plan_id"] for r in current)
        assert events[-2]["type"] == "result"
        winner = eng.reps[-1].id
        assert any(r["leader"] == winner and r["tower"]["source"] == "current" for r in payload["ranking"])
        assert any(
            r["leader"] == winner
            and r["tower"]["source"] == "song_plan"
            and r["best"] == WORTH["m1/EXPERT"][0]
            for r in payload["ranking"] + payload["chart_bests"]
        )
        assert all(c["status"] == "complete" and c["planned"] and c["searched"] for c in charts)


@pytest.mark.parametrize("infinite", [False, True])
def test_the_stages_answer_has_every_team_its_chart_search_bought(tables, monkeypatch, flat_teams, infinite):
    """The one past the winners of its chart by chance, Expected and Max too."""
    eng, opts, *_ = _planned_stage_engine(monkeypatch)
    opts["assumptions"] = dataclasses.replace(opts["assumptions"], infinite=infinite)
    ids, search = list(eng.by_id), eng.search
    past = (ids[-2], tuple(ids[:5]))

    def two(key, filters, **kw):
        answer = search(key, filters, **kw)
        return {**answer, "ranking": [*answer["ranking"], _search_row(past[0], *past[1])]}

    eng.search = two
    job = jobs.Job("x")
    tower.run_job(job, opts, engine_for=lambda _: eng)
    payload = next(e["payload"] for e in _events(job) if e["type"] == "result")
    bought = {r["leader"] for r in payload["ranking"] if r.get("cost") is not None}
    assert {ids[-1], past[0]} <= bought


@pytest.mark.parametrize("current", [True, False], ids=["with the boards as they are", "planned alone"])
@pytest.mark.parametrize("priced", [True, False])
def test_the_chart_search_of_a_stage_orders_by_cost_only_where_the_stage_does(
    tables, monkeypatch, flat_teams, current, priced
):
    import tower_teams

    eng, opts, *_ = _planned_stage_engine(monkeypatch)
    seen, buy = [], tower_teams.StageTeams.buy_chart_heads

    def heads(self, native):
        seen.append(native.priced)
        return buy(self, native)

    monkeypatch.setattr(tower_teams.StageTeams, "buy_chart_heads", heads)
    run = tower_mode.StageRun(
        opts["tower"], opts["stage"], opts["min_chance"], opts["sort"], opts["top"], priced=priced
    )
    tower_mode.run_stage(
        run,
        opts["charts"],
        opts["filters"],
        opts["assumptions"],
        engine=eng,
        emit=lambda _event: None,
        current=tower.as_they_are(opts["assumptions"]),
        current_engine=(lambda: eng) if current else None,
    )
    assert seen == [priced]


@pytest.mark.parametrize("miss", ["all", "one", "unverified"])
def test_chart_completion_requires_a_verified_purchase_when_plans_fail(tables, monkeypatch, flat_teams, miss):
    eng, opts, *_ = _planned_stage_engine(monkeypatch, miss=miss)
    monkeypatch.setattr(tower_mode._Part, "by_unit", lambda self, *, nominate_only: None)
    job = jobs.Job("chart-plans")
    tower.run_job(job, opts, engine_for=lambda _: eng)
    payload = next(e["payload"] for e in _events(job) if e["type"] == "result")
    charts = payload["songs"][0]["charts"]
    assert all(c["searched"] == (miss == "one") for c in charts)
    assert all(c["planned"] == (miss == "one") for c in charts)
    if miss == "unverified":
        assert not any(r["tower"]["source"] == "song_plan" for r in payload["ranking"])


def test_a_chart_is_whole_when_a_team_of_it_has_figures_that_disagree(tables, monkeypatch, flat_teams):
    """Searching again leaves the same team out: the answer counts it, and its chart is not incomplete."""
    eng, opts, *_ = _planned_stage_engine(monkeypatch, miss="disagrees")
    job = jobs.Job("chart-plans")
    tower.run_job(job, opts, engine_for=lambda _: eng)
    payload = next(e["payload"] for e in _events(job) if e["type"] == "result")
    assert payload["unscored"] and "partial" not in payload
    assert any(r["tower"]["source"] == "song_plan" for r in payload["ranking"])
    assert all(c["searched"] and c["status"] == "complete" for c in payload["songs"][0]["charts"])


def test_a_chart_with_a_better_board_that_failed_keeps_its_rows_and_is_not_whole(
    tables, monkeypatch, flat_teams
):
    eng, opts, _roster, second, _orders = _planned_stage_engine(monkeypatch, miss="upgrade")
    job = jobs.Job("chart-plans")
    tower.run_job(job, opts, engine_for=lambda _: eng)
    payload = next(e["payload"] for e in _events(job) if e["type"] == "result")
    rows = [r for field in ("ranking", "other_charts", "chart_bests") for r in payload[field]]
    assert any(r["tower"]["source"] == "song_plan" and r["assembly"] == list(second[1]) for r in rows)
    assert payload["partial"] and "unscored" not in payload
    charts = payload["songs"][0]["charts"]
    assert all(c["planned"] and not c["searched"] and c["status"] == "failed" for c in charts)


def test_different_purchases_of_one_team_keep_their_own_key_and_board():
    run = _run()
    a, b = "card-1-a", "card-2-b"
    row = _search_row(a, b)
    keys = [
        run.add(
            row,
            CHART,
            "expected",
            _got([b]),
            ondemand.Assumptions(boards="plan"),
            state={"chr-1": {"nodes": [node]}},
        )
        for node in (8, 9)
    ]
    assert len(set(keys)) == 2
    assert {r["common_board"]["team"]["chr-1"]["nodes"][0] for r in run.payload()["ranking"]} == {8, 9}
    for resets in (0, 1):
        run.add(
            row,
            CHART,
            "expected",
            _got([b]),
            ondemand.Assumptions(boards="plan"),
            {"resets": resets},
            state={"chr-1": {"nodes": [8]}},
        )
    assert len(run.rows) == 4


def test_a_stage_shows_a_playable_free_setup_even_when_paid_wins_every_metric():
    run = _run(top=1)
    run.planned_source = "song_plan"
    row = _search_row("card-1-a", "card-2-b")
    free = _got(row["members"], chance=0.2, expected=2e6, top=2.8e6)
    run.add(row, CHART, "expected", free, ondemand.Assumptions(boards="as_is"))
    run.add(row, CHART, "expected", _got(row["members"]), ondemand.Assumptions(boards="plan"), {"resets": 1})
    payload = run.payload()
    assert [r["tower"]["source"] for r in payload["ranking"]] == ["song_plan"]
    assert [r["tower"]["source"] for r in payload["chart_bests"]] == ["current"]


@pytest.mark.parametrize(("ram", "judges"), [(4, 1), (16, 1), (None, 1), (24, 2), (64, 7)])
def test_fine_judges_fit_the_hosts_memory(monkeypatch, ram, judges):
    monkeypatch.setattr(tower_mode.parallel, "physical_ram_gb", lambda: ram)
    assert tower_mode.fine_workers() == judges


def test_by_max_also_serves_each_free_metric_winner():
    run = _run(sort="max", top=1)
    run.planned_source = "song_plan"
    for leader, chance, expected, peak in (
        ("card-1-a", 0.2, 2e6, 4e6),
        ("card-2-b", 0.8, 2.2e6, 3e6),
        ("card-4-d", 0.1, 2.8e6, 3.2e6),
    ):
        row = _search_row(leader, "card-5-e")
        run.add(
            row,
            CHART,
            "max",
            _got(row["members"], chance=chance, expected=expected, top=peak),
            ondemand.Assumptions(boards="as_is"),
        )
    row = _search_row("card-3-c", "card-5-e")
    run.add(
        row,
        CHART,
        "max",
        _got(row["members"], chance=1, expected=4e6, top=5e6),
        ondemand.Assumptions(boards="plan"),
        {"resets": 1},
    )
    payload = run.payload()
    shown = [
        r for field in ("ranking", "other_orders", "other_charts", "chart_bests") for r in payload[field]
    ]
    assert {r["leader"] for r in shown if r["tower"]["source"] == "current"} == {
        "card-1-a",
        "card-2-b",
        "card-4-d",
    }


def test_unfunded_purchase_still_judges_current_boards(monkeypatch):
    import tower_teams

    monkeypatch.setattr(
        tower_teams.materials_plan,
        "plan_and_score",
        lambda *_a: (0, None, None, tower_teams.materials_plan.UNFUNDED, None),
    )
    ask = tower_mode.Ask(STAGE, (STAGE.clear_score,), tower_mode.FINE, 0.9, True, False)
    current = ({"chr-1": {"nodes": []}}, {}, {})

    def score(item, local):
        assert item[5] == current
        return 0, {"expected": {"verified": True}}, None

    monkeypatch.setattr(tower_mode, "score_setup", score)
    _, purchase, paid, free, why = tower_teams.purchase(
        (0, "L", ("a",), "m1/HARD", 0, {}, "expected", ask, current, True)
    )
    assert purchase is None and paid is None and why
    assert free["expected"]["verified"]
    monkeypatch.setattr(
        tower_teams.materials_plan, "plan_and_score", lambda *_a: pytest.fail("free boards bought")
    )
    _, purchase, paid, free, why = tower_teams.purchase(
        (0, "L", ("a",), "m1/HARD", 0, {}, "current", ask, current, False)
    )
    assert purchase is None and paid is None and why is None
    assert free["expected"]["verified"]


def test_a_cancelled_job_keeps_the_answer_it_had(tables, flat_teams):
    eng = _Engine(WORTH)
    job, search = jobs.Job("x"), eng.search

    def cut(key, filters, **kw):
        if key.startswith("m2"):
            raise ondemand.Cancelled
        return search(key, filters, **kw)

    eng.search = cut
    opts = tower.parse_run({})
    opts["charts"] = {m: [k for k in keys if k in eng.index] for m, keys in opts["charts"].items()}
    tower.run_job(job, opts, engine_for=lambda opts: eng)
    events = _events(job)
    assert [e["type"] for e in events][-3:] == ["partial", "cancelled", "end"]
    assert events[-3]["payload"]["ranking"]
    assert eng.released == 1


def test_the_route_refuses_a_bad_body(web_base):
    request = urllib.request.Request(
        f"{web_base}/api/tower/run",
        data=json.dumps({"tower": "no such tower"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=30)
    assert refused.value.code == 400
    assert json.loads(refused.value.read())["error"]


def test_a_rows_detail_reads_back_the_levers_the_row_was_published_with(tables, monkeypatch):
    """A row publishes its levers as `dataclasses.asdict` (secondary targets as [chr, node, mode]);
    the page sends them back to `/api/row-detail`, which must read the same levers, not fail."""
    from hbweb import basis
    from hbweb import search as search_routes

    # the stage's charts are the fixture's: no chart file on disk holds them
    monkeypatch.setattr(basis, "parse_difficulty", lambda body, song: str(body["difficulty"]))
    levers = {
        "boards": "plan",
        "level": "max",
        "sp_training": 4,
        "max_resets": 3,
        "reset_min_gain": 0.05,
        "branches": "BRY",
        "targets": [
            {"chr": "chr-00036", "node": "Y-013", "mode": "buy"},
            {"chr": "chr-00028", "node": "Y-028"},
            {"chr": "chr-00028", "node": "Y-021", "mode": "keep"},
        ],
    }
    plan = tower.parse_run({"songs": ["m1"], "assumptions": levers})["assumptions"]
    run = _run()
    run.add(_search_row("L", "a", "b"), CHART, "expected", _got("ab"), plan, {"resets": 1})
    (row,) = json.loads(json.dumps(run.payload()["ranking"]))
    assert row["assumptions"]["targets"][0] == ["chr-00028", "Y-021", "keep"]
    body = {
        "song": row["song"],
        "difficulty": row["difficulty"],
        "cards": ["card-00028-5-uniq-0121-00", *(f"card-0003{i}-5" for i in range(5))],
        "assumptions": row["assumptions"],
    }
    assert search_routes.row_request(body)["assumptions"] == plan


def _planned_engine() -> _Engine:
    eng = _Engine(WORTH)
    eng.built, eng.served_plan = {"ctx": None}, lambda *a: ({}, {}, {})
    return eng


PLAN = {"songs": ["m1"], "assumptions": {"boards": "plan"}}


def test_chart_head_uses_the_screen_for_selection_and_a_held_law_for_confirmation(monkeypatch, flat_teams):
    eng, run = _planned_engine(), _run()
    key = "m1/HARD"
    part = tower_mode._Part(
        run,
        {"m1": [key]},
        ondemand.Filters(),
        ondemand.Assumptions(boards="plan"),
        eng,
        lambda _: None,
        threading.Event(),
    )
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 1}, {}))
    part.known_law = lambda key, row, got: {"reach": dict.fromkeys(run.targets, 0.875)}
    confirmed = []
    part.paid_witness = lambda at, got: confirmed.append(run.rows[at]["tower"]["chance"])
    part.work_out("expected", [(key, _search_row("chr-L-5", "chr-1-a", "chr-9-b"))])
    (row,) = run.rows.values()
    assert row["tower"]["chance"] == eng.chance and row["tower"]["law"] == "coarse" and not confirmed
    assert part.refine([row])
    assert [a[3].cap for a in flat_teams] == [tower_mode.COARSE]
    assert confirmed == [0.875] and not run.work


def test_a_chart_is_searched_alone_only_on_planned_boards_and_of_the_stage(tables):
    assert tower.parse_chart({**PLAN, "chart": "m1/HARD"})["chart"] == "m1/HARD"
    for body in ({**PLAN, "chart": "m2/HARD"}, {**PLAN, "chart": ""}, {"songs": ["m1"], "chart": "m1/HARD"}):
        with pytest.raises(ValueError, match=r"\w"):
            tower.parse_chart(body)


def test_a_chart_searched_alone_answers_with_its_own_rows_on_the_stages_engine(
    tables, flat_teams, monkeypatch
):
    searched, *_ = _planned_stage_engine(monkeypatch)
    made = []

    def engine_for(opts):
        made.append(opts)
        return searched

    stage = jobs.Job("s")
    tower.run_job(stage, tower.parse_run(PLAN), engine_for=engine_for)
    told = _events(stage)
    assert [e["type"] for e in told if e["type"] != "progress"][-2:] == ["result", "end"], [
        e for e in told if e["type"] == "error"
    ]
    job = jobs.Job("c")
    opts = tower.parse_chart({**PLAN, "chart": "m1/EASY"})
    eng = _planned_engine()
    tower.chart_job(job, opts, engine_for=lambda o: made.append(o) or eng)
    # the engine of the stage's search: its charts, its levers
    planned = next(m for m in made[:-1] if m["assumptions"].replan)
    assert made[-1]["charts"] == planned["charts"] and made[-1]["assumptions"] == planned["assumptions"]
    assert eng.searched == [("m1/EASY", "expected")] and eng.looked == [] and eng.released == 1
    events = _events(job)
    assert [e["type"] for e in events if e["type"] != "progress"][-2:] == ["result", "end"]
    (result,) = [e["payload"] for e in events if e["type"] == "result"]
    assert {(r["song"], r["difficulty"]) for r in result["ranking"]} == {("m1", "EASY")}
    assert result["songs"] == [
        {"song": "m1", "charts": [{"difficulty": "EASY", "level": 3, "searched": True, "planned": True}]}
    ]


@pytest.mark.parametrize(
    ("sort", "min_chance", "chance", "by_max"),
    [
        ("chance", 0.9, 0.95, False),
        ("max", 0.9, 0.95, True),  # asked for
        ("chance", 0.9, 0.3, True),  # its best chance under half
        ("chance", 0.4, 0.3, True),  # under the chance accepted, itself under half
        ("chance", 0.2, 0.3, False),
    ],
)
def test_a_chart_searched_alone_takes_the_highest_top_when_its_stages_search_would(
    tables, flat_teams, monkeypatch, sort, min_chance, chance, by_max
):
    """The search of a chart alone is the stage's search of that chart: the same objectives as a
    stage of that chart only."""
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 2}, {"chr-1": {}}))
    opts = tower.parse_chart({**PLAN, "chart": "m1/HARD", "sort": sort, "min_chance": min_chance})
    click, alone = _planned_engine(), _planned_engine()
    click.chance = alone.chance = chance
    tower.search_chart(opts, lambda e: None, threading.Event(), engine_for=lambda o: click)
    run = tower_mode.StageRun(opts["tower"], opts["stage"], opts["min_chance"], opts["sort"], opts["top"])
    tower_mode.run_stage(
        run, {"m1": ["m1/HARD"]}, opts["filters"], opts["assumptions"], engine=alone, emit=lambda e: None
    )
    assert click.searched == alone.searched
    assert (("m1/HARD", "max") in click.searched) is by_max


@pytest.mark.parametrize("infinite", [False, True])
def test_with_unlimited_materials_the_cost_does_not_order_the_safe_teams(
    tables, flat_teams, monkeypatch, infinite
):
    monkeypatch.setattr(tower_mode, "plan_spending", lambda *a: ({"resets": 2}, {"chr-1": {}}))
    asked = {**PLAN, "assumptions": {**PLAN["assumptions"], "infinite": infinite}}
    opts = tower.parse_chart({**asked, "chart": "m1/HARD"})
    run = tower.search_chart(opts, lambda e: None, threading.Event(), engine_for=lambda o: _planned_engine())
    assert run.priced is not infinite


class _Handler:
    def __init__(self, body):
        self.body = body

    def read_json_body(self):
        return self.body

    def reply_json(self, status, payload):
        self.status, self.reply = status, payload


def test_a_chart_is_searched_alone_while_no_other_tower_job_runs(tables, monkeypatch):
    """A chart's search is refused beside another tower job; a stage's search, or a route's, stops
    the chart's that runs and starts."""
    release = threading.Event()
    started = []

    def blocked(job, opts):
        started.append(job)
        release.wait(5)
        job.done = True

    monkeypatch.setattr(tower, "chart_job", blocked)
    monkeypatch.setattr(tower, "run_job", blocked)
    monkeypatch.setattr(tower, "_RUNNING", {})
    try:
        chart, again = _Handler({**PLAN, "chart": "m1/HARD"}), _Handler({**PLAN, "chart": "m1/EASY"})
        tower.start_chart(chart)
        tower.start_chart(again)
        assert (chart.status, again.status) == (202, 409)
        assert "error" in again.reply
        stage = _Handler(PLAN)
        tower.start_run(stage)
        assert stage.status == 202
        first = jobs.JOBS[chart.reply["job_id"]]
        assert first.cancel.is_set() and not jobs.JOBS[stage.reply["job_id"]].cancel.is_set()
        late = _Handler({**PLAN, "chart": "m1/EASY"})
        tower.start_chart(late)
        assert late.status == 409
    finally:
        release.set()
    _ended()
    # once they end, a chart is searched again
    done = _Handler({**PLAN, "chart": "m1/HARD"})
    tower.start_chart(done)
    assert done.status == 202
    _ended()


def _ended() -> None:
    for _ in range(500):
        if all(job.done for _kind, job in tower._RUNNING.values()):
            return
        time.sleep(0.01)
    raise AssertionError(f"tower jobs still running: {tower._RUNNING}")
