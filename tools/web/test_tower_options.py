"""What a route planner asks of a stage (`tower_options`): the ways to play it from a state of the
account, and what each takes and leaves."""

from __future__ import annotations

import contextlib
import dataclasses
from types import SimpleNamespace

import ondemand
import pytest
import tower_mode
import tower_options as ways

from hbuilder.domain import live_tower as lt
from hbuilder.domain.tower_route import RoutePlanner

PRICES = {
    "G-1": {"points": 2, "cube": 10},
    "G-2": {"points": 3, "cube": 20, "hexa": 1},
    "R-1": {"points": 4, "hexa": 5},
}
BOARDS = {
    "chr-1": {"nodes": ["S-001", "G-1"], "slots": {"S-001": "x"}},
    "chr-2": {"nodes": ["S-001"], "slots": {}},
}


def _account(**kw) -> ways.Account:
    start = ways.Account(
        ways.freeze(BOARDS), (("cube", 15), ("hexa", 6)), 5_000, (("chr-1", 6), ("chr-2", 5))
    )
    return dataclasses.replace(start, **kw)


def _setup(boards=None, leader="L", members=("a", "b")) -> ways.Setup:
    return ways.Setup(leader, members, None if boards is None else ways.freeze(boards))


def test_boards_are_one_value_whatever_order_they_are_read_in():
    other = {
        "chr-2": {"nodes": ["S-001"]},
        "chr-1": {"slots": {"S-001": "x", "S-2": None}, "nodes": ["G-1", "S-001"]},
    }
    assert ways.freeze(other) == ways.freeze(BOARDS) == ways.freeze(ways.thaw(ways.freeze(BOARDS)))
    hash(_account())


def test_a_team_on_the_boards_there_are_costs_nothing_but_the_change():
    start = _account()
    first, cost = ways.install(start, _setup(), PRICES)
    assert (first.boards, cost.team_changes, cost.resets) == (start.boards, 0, 0)
    again, cost = ways.install(first, _setup(members=("b", "a")), PRICES)  # another slot order is free
    assert (again, cost.team_changes) == (first, 0)
    assert ways.install(first, _setup(leader="K"), PRICES)[1].team_changes == 1


def test_a_plan_is_paid_once_and_a_reset_gives_its_materials_back():
    plan = {
        "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "y"}},
        "chr-2": {"nodes": ["S-001", "R-1"], "slots": {}},
    }
    after, cost = ways.install(_account(), _setup(plan), PRICES)
    # 20 cubes less the 10 the reset gives back; 1 + 5 hexas
    assert (cost.materials, cost.resets, cost.hologold) == ((("cube", 10), ("hexa", 6)), 1, 1_000)
    assert cost.connect_changes == 1
    assert (dict(after.materials), after.hologold) == ({"cube": 5, "hexa": 0}, 4_000)
    # in place, it costs nothing more
    assert ways.install(after, _setup(plan), PRICES) == (after, type(cost)())
    # and back: what was spent comes back, less the Hologold
    back, cost = ways.install(after, _setup(BOARDS), PRICES)
    assert dict(back.materials) == dict(_account().materials)
    assert (back.hologold, cost.resets) == (2_000, 2)
    assert cost.materials == (("cube", -10), ("hexa", -6))


@pytest.mark.parametrize(
    "short",
    [{"materials": (("cube", 9), ("hexa", 6))}, {"hologold": 999}, {"points": (("chr-1", 2), ("chr-2", 5))}],
)
def test_a_plan_the_account_cannot_pay_is_not_offered(short):
    plan = {**BOARDS, "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "x"}}}
    assert ways.install(_account(), _setup(plan), PRICES) is not None
    assert ways.install(_account(**short), _setup(plan), PRICES) is None


PLAN = {
    "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "y"}},
    "chr-2": {"nodes": ["S-001", "R-1"], "slots": {}},
}


def test_without_refunds_a_reset_gives_back_its_points_and_no_materials():
    rich = _account(materials=(("cube", 50), ("hexa", 20)))
    after, cost = ways.install(rich, _setup(PLAN), PRICES, refunds=False)
    assert (cost.materials, cost.resets, cost.hologold) == ((("cube", 20), ("hexa", 6)), 1, 1_000)
    assert dict(after.materials) == {"cube": 30, "hexa": 14}
    # going back buys the first node again
    back, cost = ways.install(after, _setup(BOARDS), PRICES, refunds=False)
    assert (cost.materials, cost.resets) == ((("cube", 10),), 2)
    assert (dict(back.materials), back.points) == ({"cube": 20, "hexa": 14}, rich.points)
    # 15 cubes are enough only with the 10 of the reset
    assert ways.install(_account(), _setup(PLAN), PRICES, refunds=False) is None


def test_materials_that_never_run_out_are_still_counted():
    poor = _account(materials=(), hologold=0)
    assert ways.install(poor, _setup(PLAN), PRICES) is None
    after, cost = ways.install(poor, _setup(PLAN), PRICES, limited=False)
    assert (cost.materials, cost.hologold) == ((("cube", 10), ("hexa", 6)), 1_000)
    assert (after.materials, after.hologold) == ((), 0)
    # the points limit all the same
    short = dataclasses.replace(poor, points=(("chr-1", 2), ("chr-2", 5)))
    assert ways.install(short, _setup(PLAN), PRICES, limited=False) is None


def test_the_levers_of_a_route_are_those_of_its_plans(monkeypatch):
    def levers(**raw):
        made = ways.StageWays(
            TOWER, {}, ondemand.Filters(), ondemand.parse_assumptions({"boards": "plan", **raw}), (), start=()
        )
        return made, made._levers

    assert levers()[1] == {"refunds": True, "limited": True}
    assert levers(no_refund=True)[1] == {"refunds": False, "limited": True}
    made, got = levers(infinite=True)
    # unlimited materials are planned over the whole account too, or a later stage would have no boards
    assert got == {"refunds": True, "limited": False} and made.assumptions.replan
    assert levers(infinite=True, max_resets=5)[0].assumptions.max_resets == 5


def test_the_highest_level_gives_its_points_at_every_step(monkeypatch):
    import leaf_inputs
    import row_detail
    from hbweb import config

    monkeypatch.setattr(row_detail, "_account_holdings", lambda: (PRICES, {"cube": 1}, 7, {"chr-1": 4}, None))
    monkeypatch.setattr(config, "read_json", lambda path: BOARDS)
    monkeypatch.setattr(leaf_inputs, "maxed_budget", lambda: 900)

    def points(**raw):
        return dict(ways.account_now(ondemand.parse_assumptions({"boards": "plan", **raw})).points)

    assert dict(ways.account_now().points) == points() == {"chr-1": 6, "chr-2": 0}
    assert points(max_points=True) == {"chr-1": 900, "chr-2": 900}
    assert points(all_invited=True) == {"chr-1": 6, "chr-2": 900}


def test_upgrading_owned_cards_keeps_the_starting_wallet_points_and_bill(monkeypatch):
    import row_detail
    from hbweb import config

    monkeypatch.setattr(
        row_detail,
        "_account_holdings",
        lambda: (PRICES, {"cube": 15, "hexa": 6}, 5000, {"chr-1": 4, "chr-2": 5}, None),
    )
    monkeypatch.setattr(config, "read_json", lambda path: BOARDS)
    raised = ondemand.Assumptions(boards="plan", level="max", bloom=5, sp_training=4, keep_higher=True)
    captured = ways.account_now()
    start = ways.account_now(raised)
    assert start == captured
    target = ways.freeze({**BOARDS, "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "x"}}})
    paid = ways.bill(start, target, PRICES)
    assert paid == ways.bill(captured, target, PRICES)
    assert paid is not None and paid[1]["resets"] == 1 and paid[1]["materials"] == {"cube": 10, "hexa": 1}


def test_a_connect_card_like_the_one_in_the_socket_is_no_change():
    plan = {**BOARDS, "chr-1": {"nodes": ["S-001", "G-1"], "slots": {"S-001": "y"}}}
    assert ways.install(_account(), _setup(plan), PRICES, {"x": 1, "y": 1})[1].connect_changes == 0
    assert ways.install(_account(), _setup(plan), PRICES, {"x": 1, "y": 2})[1].connect_changes == 1


def _row(name, chance, expected=10.0, floor=1.0, song="m1", boards="as_is", permil=0, can=True, resets=None):
    score = {
        "floor": floor,
        "p10": floor,
        "p50": expected,
        "p90": expected,
        "expected": expected,
        "max": expected,
    }
    return {
        "song": song,
        "difficulty": "HARD",
        "leader": name,
        "members": ["a", "b"],
        "objective": "expected",
        "assumptions": {"boards": boards},
        **({"cost": {"resets": resets}} if resets is not None else {}),
        "tower": {
            "permil": permil,
            "can_start": can,
            "chance": chance,
            "score": score,
            "ahead": [],
            "law": "fine",
        },
    }


def test_the_ways_are_unlike_each_other():
    rows = [_row(f"like{k}", 0.99, expected=50 - k, floor=20 - k) for k in range(20)]
    rows += [
        _row("safe", 0.95, floor=40.0),
        _row("strong", 0.91, expected=90.0),
        _row("other song", 0.5, song="m2"),
        _row("bonus", 0.6, permil=400),
        _row("planned", 1.0, boards="plan", resets=2),
        _row("short", 1.0, can=False),
        _row("never", 0.0),
    ]
    got = [r["leader"] for r in ways.varied(rows, 0.9, 8)]
    assert got[0] == "like0" and len(got) == 8
    assert {"safe", "strong", "other song", "bonus", "planned"} < set(got)
    assert not {"short", "never"} & set(got)
    assert ways.varied([_row("never", 0.0)], 0.9) == []


# ------------------------------------------------------------------ on a planner


STAGES = (lt.Stage("t", 1, ("m1",), 100), lt.Stage("t", 2, ("m1",), 200))
TOWER = lt.Tower("t", "PERMANENT", stages=STAGES)


def _ways(monkeypatch, rows, plans):
    """`StageWays` whose searches answer `rows[stage]`, `plans` the boards of the planned ones; what
    the teams give on other boards is asked of `scored`."""
    scored = []

    class Ways(ways.StageWays):
        def run_of(self, stage):
            found = {tower_mode.row_key(r): r for r in rows[stage.number]}
            return SimpleNamespace(
                rows=found, work={}, stuck=set(), boards={k: plans[k[2]] for k in found if k[-1] == "plan"}
            )

        def _on(self, stage, account, rows):
            scored.append((stage.number, account.boards))
            return [{**r, "assumptions": {"boards": "as_is"}} for r in rows]

        def _market(self):
            return PRICES, None

    made = Ways(
        TOWER,
        {1: {"m1": ["m1/HARD"]}, 2: {"m1": ["m1/HARD"]}},
        ondemand.Filters(),
        ondemand.parse_assumptions({"boards": "plan"}),
        ("mobile", False, 0.0),
        start=ways.freeze(BOARDS),
    )
    return made, scored


def test_a_route_pays_a_plan_once_and_plays_on_it(monkeypatch):
    """The second stage needs the plan; bought for the first or the second, it is paid once, and
    the teams are scored on the boards it leaves."""
    plan = {**BOARDS, "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "x"}}}
    planned = _row("P", 0.99, boards="plan", resets=1)
    made, scored = _ways(monkeypatch, {1: [_row("F", 0.95), planned], 2: [planned]}, {"P": plan})
    planner = RoutePlanner(TOWER, 2, made.options, made.apply, plays=6, min_chance=0.9)
    result = planner.plan(0, _account())
    cheapest = next(r for r in result.routes if "Lowest cost" in r.names)
    spent = cheapest.likely_cost()
    assert (spent.resets, spent.hologold) == (1, 1_000)
    assert scored == [(2, ways.freeze(plan))]


def test_the_same_stage_and_state_give_the_same_ways(monkeypatch):
    made, _scored = _ways(monkeypatch, {1: [_row("F", 0.95), _row("G", 0.97)], 2: []}, {})
    first = list(made.options(STAGES[0], _account()))
    assert first == list(made.options(STAGES[0], _account(hologold=1)))
    assert [o.setup.leader for o in first] == ["G", "F"]
    assert first[0].scores.points == ((100, 0.97),)
    assert list(made.options(STAGES[1], _account())) == []


@pytest.mark.parametrize("corrected", [0.83, None])
@pytest.mark.parametrize("source", ["stage", "incremental", "future"])
def test_settling_a_scored_plan_from_another_wallet_rechecks_the_retained_bench_socket(
    monkeypatch, corrected, source
):
    import threading

    import tower_future
    import tower_paid

    proposed = {**BOARDS, "chr-2": {"nodes": ["S-001", "R-1"], "slots": {}}}
    row = _row("P", 0.99, boards="plan")
    made, _ = _ways(monkeypatch, {1: [row] if source == "stage" else []}, {"P": proposed})
    monkeypatch.setattr(made, "_on", lambda *args: [])
    incoming = {**BOARDS, "chr-2": {"nodes": ["S-001"], "slots": {"S-001": "bench-card"}}}
    held = _account(boards=ways.freeze(incoming))
    rescored = []

    def score(stage, boards, source):
        assert ways.thaw(boards)["chr-2"]["slots"] == {"S-001": "bench-card"}
        rescored.append((stage, tuple(source["members"])))
        return _row("P", corrected) if corrected is not None else None

    monkeypatch.setattr(made, "_installed_row", score)
    if source == "stage":
        options = list(made.options(STAGES[0], held))
        planner = RoutePlanner(TOWER, 1, made.options, made.apply, plays=2, min_chance=0.9)
        assert not planner.plan(0, held).routes
    else:
        opts = dict(
            tower=TOWER,
            stages=STAGES[:1],
            cleared=0,
            to=1,
            skips="none",
            rewards=False,
            assumptions=made.assumptions,
            min_chance=0.9,
        )
        walk = tower_paid.Walk(made, opts, held)
        template = made._option(STAGES[0], row, ways.freeze(proposed))
        menu = {1: {template: row}}
        if source == "incremental":
            walk.verified = menu
        else:
            walk = tower_future.FutureWalk(walk, menu, {ways.freeze(proposed): 1}, opts)
        options = list(walk.options(STAGES[0], walk.start))
        assert not list(walk.solve(threading.Event()))[-1].routes
        if source == "future":
            assert tower_future.results(walk, threading.Event(), 0.9, 1) is None
            assert walk.best.get(1) == corrected
    assert rescored == [(STAGES[0], ("a", "b"))]
    if corrected is None:
        assert not any(o.setup.boards is not None for o in options)
    else:
        planned = next(o for o in options if o.setup.boards is not None)
        assert dict(planned.scores.points)[100] == corrected
        assert made.apply(held, planned)[0].boards == planned.setup.boards
        assert made.row_for(STAGES[0], held, planned)["tower"]["chance"] == corrected


def test_row_for_an_offered_policy_survives_layout_cache_invalidation(monkeypatch):
    made, _ = _ways(monkeypatch, {1: [_row("F", 0.97)]}, {})
    (option,) = made.options(STAGES[0], _account())
    made.rows.clear()
    made.ways.clear()
    assert made.row_for(STAGES[0], _account(), option)["tower"]["chance"] == 0.97


def test_the_row_of_a_way_costs_what_it_takes_from_where_the_account_is(monkeypatch):
    """Bought from the first boards, in place it costs nothing; from others it is the bill of going
    there. A team on boards an earlier stage left has the row that was scored on them."""
    plan = {**BOARDS, "chr-1": {"nodes": ["S-001", "G-2"], "slots": {"S-001": "x"}}}
    rows = [_row("F", 0.95), _row("P", 0.99, boards="plan", resets=77)]
    made, _scored = _ways(monkeypatch, {1: rows, 2: rows}, {"P": plan})
    start = _account()
    by = {
        o.setup.leader: o
        for o in made.options(STAGES[0], start)
        if o.setup.leader == "P" or not o.setup.boards
    }
    row = made.row_for(STAGES[0], start, by["P"])
    assert (row["cost"]["resets"], row["cost"]["hologold"], row["cost"]["buys"]) == (1, 1_000, 1)
    assert row["cost"]["materials"] == {"cube": 10, "hexa": 1}
    assert "cost" not in made.row_for(STAGES[0], start, by["F"])

    after, _cost = made.apply(start, by["P"])
    later = list(made.options(STAGES[1], after))
    in_place = next(o for o in later if o.setup.boards == after.boards)
    assert "cost" not in made.row_for(STAGES[1], after, in_place)
    inherited = next(o for o in later if o.setup.leader == "F" and o.setup.boards is None)
    assert made.row_for(STAGES[1], after, inherited)["leader"] == "F"
    with pytest.raises(KeyError):
        made.row_for(STAGES[0], after, by["P"])  # never offered from there
    with pytest.raises(ValueError, match="cannot pay"):
        poor = dataclasses.replace(start, hologold=0)
        made.row_for(STAGES[0], poor, by["P"])


def test_a_way_that_can_end_in_a_route_is_on_the_full_law():
    """The stage's varied rows all are, worked out again on the boards each is on until none is left."""
    rows = {}
    for row in (_row("A", 0.95), _row("B", 0.97, boards="plan"), _row("C", 0.99), _row("D", 1.0)):
        rows[tower_mode.row_key(row)] = row
    keys = list(rows)
    # the full law of the last one could not be worked out: it is no way of a route
    run = SimpleNamespace(
        rows=rows, work=dict.fromkeys((keys[0], keys[1], keys[3])), stuck={keys[3]}, boards={}
    )
    asked = []

    class Ways(ways.StageWays):
        @contextlib.contextmanager
        def _part(self, stage, run, *, planned):
            def refine(coarse):
                mine = [r for r in coarse if (tower_mode.row_key(r)[-1] == "plan") == planned]
                asked.append((planned, [r["leader"] for r in mine]))
                for r in mine:
                    del run.work[tower_mode.row_key(r)]

            yield SimpleNamespace(refine=refine)

    made = Ways(TOWER, {}, ondemand.Filters(), ondemand.parse_assumptions({"boards": "plan"}), (), start=())
    assert {r["leader"] for r in made._picked(STAGES[0], run)} == {"A", "B", "C"}
    assert list(run.work) == [keys[3]] and sorted(asked) == [(False, ["A"]), (True, ["B"])]


def test_a_row_on_other_boards_states_them_whole():
    row = {"leader": "card-1-5", "members": ["card-2-5"]}
    state = {**BOARDS, "chr-9": {"nodes": ["S-001"], "slots": {"S-001": "z"}}}
    got = ways.stated(row, state)
    assert got["refined"] == "common"
    assert got["common_board"]["team"] == BOARDS
    assert got["common_board"]["bench_nodes"] == {"chr-9": ["S-001"]}
    assert got["common_board"]["bench_slots"] == {"chr-9": {"S-001": "z"}}
