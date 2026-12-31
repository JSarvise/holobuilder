"""Compare board purchases along a route with enumerating every affordable pair of plays."""

import threading
from itertools import product
from types import SimpleNamespace

import pytest
import tower_mode
import tower_options
import tower_paid as paid
import tower_purchases

from hbuilder.domain.live_tower import Reward, Stage, Tower
from hbuilder.domain.tower_route import Option, ScoreTails


def boards(*nodes):
    return tower_options.freeze({"chr-A": {"nodes": list(nodes)}})


def test_buying_the_last_stages_board_early_preserves_the_only_cube_and_proves_a_lower_floor(monkeypatch):
    import ondemand
    import tower_future

    stages = tuple(Stage("t", n, (), 100) for n in (1, 2, 3))
    opts = dict(
        tower=Tower("t", "PERMANENT", stages=stages),
        cleared=0,
        to=3,
        skips="none",
        stages=stages,
        rewards=False,
        min_chance=0.9,
        assumptions=ondemand.Assumptions(boards="plan", max_resets=0),
    )
    start = tower_options.Account(boards(), (("cube", 1),), 0, (("chr-A", 1),))
    prices = {n: {"points": 1, "cube": 1} for n in ("A", "B")}
    ways = tower_options.StageWays(
        opts["tower"], {}, ondemand.Filters(), opts["assumptions"], (), start=start.boards
    )
    monkeypatch.setattr(ways, "_market", lambda: (prices, {}))
    walk = paid.Walk(ways, opts, start)
    menus = {
        s.number: {
            option(s, q, b): {"leader": "card-A-5", "members": ["card-B-5"], "tower": {"chance": q}}
            for q, b in choices
        }
        for s, choices in zip(
            stages,
            (
                [(1.0, boards("A")), (0.96, boards("B"))],
                [(1.0, boards("A")), (0.97, boards("B"))],
                [(0.84, boards("B"))],
            ),
            strict=True,
        )
    }
    trial = tower_future.FutureWalk(walk, menus, {boards("B"): 3}, opts)
    exact = []
    for path in product(*(menus[s.number] for s in stages)):
        state = walk.start
        for o in path:
            transition = walk.apply(state, o)
            if transition is None:
                break
            state = transition[0]
        else:
            exact.append(min(dict(o.scores.points)[100] for o in path))
    assert max(exact) == 0.84
    assert tower_future.results(trial, threading.Event(), 0.9, 3) is None
    route = tower_future.results(trial, threading.Event(), 0, 3).routes[0]
    assert route.metrics.min_first_try == max(exact)
    assert route.likely_cost().materials == (("cube", 1),) and route.likely_cost().resets == 0
    check = {"stage": 3, "eligible": True, "stages": [{"stage": 3, "chance": 0.84}]}
    monkeypatch.setattr(tower_future, "compare", lambda *args: [(trial, check)])
    answer = tower_future.finish(
        walk,
        None,
        {"routes": [], "blockers": [{"stage": 3, "reason": "below the minimum"}]},
        {},
        [1],
        {},
        lambda e: None,
        threading.Event(),
        None,
    )
    assert [r["reaches"] for r in answer["routes"]] == [2]
    assert answer["risk_alternative"]["reaches"] == 3 and answer["risk_alternative"]["min_chance"] == max(
        exact
    )
    assert "84.00%" in answer["reason"]


def option(stage, q, after=None):
    return Option(
        "song",
        "HARD",
        tower_options.Setup("card-A-5", ("card-B-5",), after),
        ScoreTails(((stage.clear_score, q),)),
    )


@pytest.mark.parametrize("balance", [0, 1, 2])
def test_two_purchases_with_one_wallet_match_enumeration(balance):
    stages = tuple(Stage("t", n, ("song",), n * 100) for n in (1, 2))
    start = tower_options.Account(boards(), (("cube", balance),), 0, (("chr-A", 2),))
    prices = {n: {"points": 1, "cube": 1} for n in ("A", "B")}
    opts = {
        "tower": Tower("t", "PERMANENT", stages=stages),
        "to": 2,
        "stages": stages,
        "assumptions": SimpleNamespace(max_resets=0),
        "rewards": False,
        "cleared": 0,
        "min_chance": 0.5,
        "skips": "none",
    }

    def choices(stage, account):
        existing = tower_options.thaw(account.boards)["chr-A"]["nodes"]
        node = ("A", "B")[stage.number - 1]
        return [option(stage, (0.8, 0.55)[stage.number - 1]), option(stage, 1.0, boards(*existing, node))]

    def install(account, opt):
        return tower_options.install(account, opt.setup, prices)

    provider = SimpleNamespace(options=choices, apply=install)
    walk = paid.Walk(provider, opts, start)
    result = list(walk.solve(threading.Event()))[-1]
    feasible = []
    for pair in product(range(2), repeat=2):
        account = start
        plays = 0.0
        for stage, i in zip(stages, pair, strict=True):
            op = choices(stage, account)[i]
            applied = install(account, op)
            if applied is None:
                break
            account, _ = applied
            plays += 1 / op.scores.points[0][1]
        else:
            feasible.append(plays)
    fastest = min(result.routes, key=lambda route: route.metrics.expected_plays)
    assert fastest.metrics.expected_plays == pytest.approx(min(feasible))
    if balance == 1:
        assert [node.cost.materials for node, _ in fastest.policy.likely_steps()] == [(), (("cube", 1),)]


def test_a_later_refund_cannot_pay_for_the_first_stage():
    stages = tuple(Stage("t", n, ("song",), 100) for n in (1, 2))
    start = tower_options.Account(boards("owned"), (("cube", 0),), 1000, (("chr-A", 2),))
    opts = {
        "tower": Tower("t", "PERMANENT", stages=stages),
        "to": 2,
        "stages": stages,
        "assumptions": SimpleNamespace(max_resets=1),
        "rewards": False,
        "cleared": 0,
        "min_chance": 0.9,
        "skips": "none",
    }
    for targets, feasible in [
        ([boards("owned", "new"), boards("new")], False),
        ([boards(), boards("new")], True),
    ]:

        def choices(stage, account, targets=targets):
            return [option(stage, 1.0, targets[stage.number - 1])]

        def install(account, opt):
            return tower_options.install(
                account, opt.setup, {n: {"cube": 1, "points": 1} for n in ("owned", "new")}
            )

        walk = paid.Walk(SimpleNamespace(options=choices, apply=install), opts, start)
        assert bool(list(walk.solve(threading.Event()))[-1].routes) is feasible


def test_blocked_stage_remembers_the_wallet_that_actually_arrived_even_if_no_team_can_start():
    stages = tuple(Stage("t", n, (), 100) for n in (1, 2))
    start = tower_options.Account(boards(), (("cube", 1),), 0, (("chr-A", 1),))
    opts = dict(
        tower=Tower("t", "PERMANENT", stages=stages),
        to=2,
        stages=stages,
        cleared=0,
        assumptions=SimpleNamespace(max_resets=0),
        rewards=False,
        skips="none",
        min_chance=0.9,
    )
    provider = SimpleNamespace(
        options=lambda stage, account: [option(stage, 1, boards("A"))] if stage.number == 1 else [],
        apply=lambda account, opt: tower_options.install(account, opt.setup, {"A": {"cube": 1, "points": 1}}),
    )
    walk = paid.Walk(provider, opts, start)
    assert not list(walk.solve(threading.Event()))[-1].routes
    (arrived,) = walk.arrivals[2]
    assert arrived.account.boards == boards("A") and dict(arrived.account.materials)["cube"] == 0


@pytest.mark.parametrize(("cap", "feasible"), [(1, False), (2, True)])
def test_reset_limit_accumulates_across_stages(cap, feasible):
    stages = tuple(Stage("t", n, ("song",), 100) for n in (1, 2))
    start = tower_options.Account(boards("A"), (("cube", 0),), 3000, (("chr-A", 1),))
    opts = dict(
        tower=Tower("t", "PERMANENT", stages=stages),
        to=2,
        stages=stages,
        assumptions=SimpleNamespace(max_resets=cap),
        rewards=False,
        cleared=0,
        min_chance=0.9,
        skips="none",
    )
    prices = {n: {"points": 1, "cube": 1} for n in "ABC"}
    provider = SimpleNamespace(
        options=lambda stage, account: [option(stage, 1, boards("BC"[stage.number - 1]))],
        apply=lambda account, opt: tower_options.install(account, opt.setup, prices),
    )
    result = list(paid.Walk(provider, opts, start).solve(threading.Event()))[-1]
    assert bool(result.routes) is feasible
    if feasible:
        assert result.routes[0].likely_cost().resets == 2


def test_rewards_credit_only_completed_stages_and_board_change_includes_the_bench():
    start = tower_options.Account(boards(), (), 20, ())
    stage = Stage("t", 1, (), 100, rewards=(Reward("ITEM", "cube", 3), Reward("ITEM", "item-gold", 2)))
    got = paid.collect(paid.State(start), (stage,)).account
    assert (got.hologold, got.materials) == (22, (("cube", 3),))
    before = tower_options.freeze({"bench": {"nodes": ["a"], "slots": {"s": "card"}}})
    after = tower_options.freeze({"bench": {"nodes": ["b"]}})
    assert paid.change(before, after) == {
        "buy": {"bench": ["b"]},
        "reset": {"bench": ["a"]},
        "connect": [{"chr_id": "bench", "node_id": "s", "from": "card", "to": None}],
    }


@pytest.mark.parametrize("blocked_next", [False, True])
def test_funded_search_emits_replayable_steps_and_keeps_the_purchase_for_the_next_stage(
    monkeypatch, blocked_next
):
    import ondemand

    stages = (Stage("t", 1, ("m",), 100), Stage("t", 2, ("m",), 200))
    tower = Tower("t", "PERMANENT", stages=stages)
    held = tower_options.Account(boards(), (("cube", 1),), 300, (("chr-A", 2),))
    asked = ondemand.Assumptions(boards="plan", max_resets=0)
    opts = dict(
        tower=tower,
        stages=stages,
        cleared=0,
        to=2,
        skips="none",
        rewards=False,
        assumptions=asked,
        filters=ondemand.Filters(),
        stage_charts={s.number: {"m": ["m/HARD"]} for s in stages},
        play=("mobile", False, 0.0),
        min_chance=0.9,
    )

    def row(q, board):
        return {
            "song": "m",
            "difficulty": "HARD",
            "leader": "card-A-5",
            "members": ["card-B-5"],
            "objective": "expected",
            "assumptions": {"boards": board},
            "tower": {
                "chance": q,
                "permil": 0,
                "can_start": True,
                "exact": True,
                "ahead": [],
                "score": dict(expected=130, max=150, floor=80, p10=100),
            },
        }

    def runs(stage, q, board):
        r = row(q, board)
        key = tower_mode.row_key(r)
        paid_boards = {key: tower_options.thaw(boards("A"))} if board == "plan" else {}
        return tower_mode.StageRun(tower, stage, 0.9, rows={key: r}, boards=paid_boards)

    book = SimpleNamespace(
        runs={1: runs(stages[0], 0.7, "as_is"), 2: runs(stages[1], 0.7 if blocked_next else 0.99, "as_is")},
        units={},
        board_plans={},
        weak_searches={},
        purchases={},
    )
    monkeypatch.setattr(paid.inventory, "item_lang", lambda: {"la-cube-name": "Cube"})
    monkeypatch.setattr(tower_options, "account_now", lambda a: held)
    monkeypatch.setattr(
        tower_options.StageWays, "_market", lambda self: ({"A": {"points": 1, "cube": 1}}, {})
    )
    monkeypatch.setattr(tower_options.StageWays, "_on", lambda self, stage, account, rows: list(rows))
    searched = []

    def plan_boards(opts, stage, *args):
        searched.append(stage.number)
        return runs(stage, 0.8 if blocked_next and stage.number == 2 else 0.96, "plan")

    monkeypatch.setattr(paid, "board_plans", plan_boards)
    monkeypatch.setattr(tower_purchases, "assess", lambda *args: {})
    refined = []

    def stronger(opts, stage, installed, chart, *args):
        assert installed == boards("A") and chart == "m/HARD"
        refined.append(stage.number)
        yield (row(0.995, "as_is"),)

    monkeypatch.setattr(paid, "improve_stage", stronger)
    updates = []
    baseline = {
        "routes": [],
        "complete": False,
        "assumptions": [],
        "blockers": [{"stage": 1, "reason": "low chance"}],
        "reason": "low chance",
    }
    if blocked_next:
        baseline["blockers"].append({"stage": 2, "reason": "low chance"})
    p = paid.search(opts, book, baseline, [], lambda _: None, None, updates.append, threading.Event())
    if blocked_next:
        (prefix,) = p["routes"]
        assert prefix["names"] == ("Furthest reached",) and prefix["reaches"] == 1
        assert prefix["cost"]["materials"][0]["quantity"] == 1
        assert p["blockers"][0]["stage"] == 2 and "80.00%" in p["reason"]
        return
    assert searched == [1]
    (route,) = p["routes"]
    assert updates[-1]["payload"] == p
    assert refined == [1, 2]
    assert route["reaches"] == 2 and route["min_chance"] == 0.995
    assert any(
        e.get("payload", {}).get("routes", [{}])[0].get("min_chance") == 0.96
        for e in updates
        if e.get("payload", {}).get("routes")
    )
    assert route["expected_plays"] == pytest.approx(2 / 0.995)
    assert route["cost"]["materials"] == [
        {"id": "cube", "quantity": 1, "name": "Cube", "icon": "/itemicon/cube"}
    ]
    assert route["left"]["materials"][0]["quantity"] == 0 and route["left"]["hologold"] == 300
    assert [s["change"] for s in route["steps"]] == [{"buy": {"chr-A": ["A"]}}, {}]
    # the boards the first change is told against, of every holomem a step changes
    assert route["start"] == {"chr-A": {"nodes": [], "slots": {}}}
    assert route["steps"][1]["board_state"]["chr-A"]["nodes"] == ["A"]
    for step in route["steps"]:
        stated = step["row"]["common_board"]
        assert stated["team"] == step["board_state"]
        assert stated["bench_slots"] == step["bench_slots"]
        assert stated["order"] == step["row"]["members"]


def test_incremental_plans_keep_purchases_and_check_the_remaining_wallet():
    import ondemand

    ch = "chr-A"
    graph = {"S-001": {"old", "new"}, "old": {"S-001"}, "new": {"S-001", "next"}, "next": {"new"}}
    start = tower_options.Account(boards("old"), (("cube", 1),), 3000, ((ch, 2),))
    target = boards("new", "next")
    prices = {n: {"points": 1, "cube": 1} for n in ("old", "new", "next")}
    row = {"leader": "card-A-5", "members": []}
    modes = ondemand.Assumptions(boards="plan")
    options = list(tower_purchases.proposals(start, target, row, {ch: graph}, prices, {}, modes, 0))
    assert boards("old", "new") in options
    for b in options:
        got = tower_options.bill(start, b, prices)
        if got and got[1]["resets"] == 0:
            assert "old" in tower_options.thaw(b)[ch]["nodes"]
            assert dict(got[0].materials)["cube"] >= 0
    after, _ = tower_options.bill(start, boards("old", "new"), prices)
    affordable = list(tower_purchases.proposals(after, target, row, {ch: graph}, prices, {}, modes, 1))
    assert target in affordable
    assert tower_options.bill(after, target, prices)[1]["resets"] == 1


def test_visibly_equal_routes_keep_the_lower_cost():
    cheap = dict(
        reaches=5,
        expected_plays=11.3036,
        min_chance=0.9082,
        finish_by=(0, 0.5, 1),
        cost=dict(resets=94, hologold=94000, materials=[], team_changes=10, connect_changes=23),
    )
    expensive = {**cheap, "expected_plays": 11.3045, "cost": {**cheap["cost"], "resets": 115}}
    safer = {**expensive, "min_chance": 0.99}
    assert paid.distinct_routes([expensive, cheap, safer]) == [cheap, safer]
    fast = {**cheap, "names": ("Fewest plays",), "cost": {**cheap["cost"], "card_changes": 8}}
    safe = {
        **cheap,
        "expected_plays": cheap["expected_plays"] + 0.00002,
        "names": ("Safest",),
        "cost": {**cheap["cost"], "card_changes": 5},
    }
    (tied,) = paid.distinct_routes([fast, safe])
    assert tied["cost"]["card_changes"] == 5 and set(tied["names"]) == {"Fewest plays", "Safest"}
    fewer_resets = {**fast, "cost": {**fast["cost"], "resets": 1}}
    assert paid.distinct_routes([fewer_resets, safe]) == [fewer_resets, safe]


@pytest.mark.parametrize("cancelled", [True, False])
def test_an_interrupted_score_batch_cannot_leave_a_missing_or_forever_coarse_law(monkeypatch, cancelled):
    import ondemand
    import tower_layouts

    layout = object.__new__(tower_layouts.LayoutScores)
    layout.cancel = threading.Event()
    stage = Stage("t", 1, (), 100)
    layout.opts = {"play": ("mobile", False, 0.0)}
    layout.engine = SimpleNamespace(pool=None, index={"s/HARD": 0})
    layout.ways = SimpleNamespace(
        runs={1: SimpleNamespace(targets=(100,), chance=0)},
        min_chance=0.9,
        assumptions=ondemand.Assumptions(),
    )
    layout.laws = {}
    layout.emit = lambda e: None
    row = {"leader": "leader", "members": [], "objective": "expected"}

    def interrupted(*args, **kwargs):
        if cancelled:
            layout.cancel.set()
        return []

    monkeypatch.setattr(tower_layouts.materials_plan, "dispatch", interrupted)
    with pytest.raises(ondemand.Cancelled if cancelled else RuntimeError):
        layout.score((), {}, {}, {"k": (stage, "s/HARD", row, set())}, tower_mode.FINE)


@pytest.mark.parametrize("bench_affects_team", [False, True])
def test_layout_laws_reuse_only_identical_team_and_effective_bench_and_batch_the_span(
    monkeypatch, bench_affects_team
):
    import tower_layouts

    stages = tuple(Stage("t", n, (), 100) for n in (1, 2, 3))
    start = tower_options.freeze({"chr-A": {"nodes": []}, "chr-X": {"nodes": []}})
    bought = tower_options.freeze({"chr-A": {"nodes": []}, "chr-X": {"nodes": ["node"]}})
    row = dict(
        song="s",
        difficulty="HARD",
        leader="card-A-5",
        members=[],
        objective="expected",
        assumptions={"boards": "as_is"},
        tower=dict(chance=0.95, can_start=True, score={"max": 120}),
    )
    runs = {s.number: SimpleNamespace(rows={tower_mode.row_key(row): row}, work={}) for s in stages}
    ways = SimpleNamespace(
        start=start,
        runs=runs,
        ways={},
        rows={},
        core=None,
        assumptions=None,
        min_chance=0.9,
        _picked=lambda *a: [row],
    )
    monkeypatch.setattr(paid, "_seeds", lambda *args: [])
    monkeypatch.setattr(
        tower_layouts.materials_plan,
        "bench_of",
        lambda state: {
            "X": [
                {
                    "node": "G-001",
                    "effects": [
                        "skill_tree_effect-all_parameter_up-5-skill_tree_effect_target-all-always"
                        if bench_affects_team
                        else "skill_tree_effect-sense_up-50-skill_tree_effect_target-skill_tree_character-always"
                    ],
                }
            ]
            if state["chr-X"]["nodes"]
            else []
        },
    )
    layout = tower_layouts.LayoutScores(
        SimpleNamespace(built={"ctx": SimpleNamespace(name_by_chr={"chr-A": "A", "chr-X": "X"})}),
        dict(stages=stages, to=3),
        ways,
        SimpleNamespace(runs=runs, layout_laws={}),
        [2],
        lambda _: None,
        threading.Event(),
    )
    batches = []

    def score(boards, state, bench, pending, cap):
        if pending:
            batches.append((cap, [k[0] for k in pending]))
        for key in pending:
            layout.laws[key] = {**row, "tower": {**row["tower"], "chance": 0.97}}, cap == tower_mode.FINE

    monkeypatch.setattr(layout, "score", score)
    for s in stages[:2]:
        (actual,) = layout.rows(s, bought, [row])
        assert actual["tower"]["chance"] == (0.97 if bench_affects_team else 0.95)
        assert actual["common_board"]["bench_nodes"]["chr-X"] == ["node"]
    assert batches == ([(tower_mode.COARSE, [1, 2])] if bench_affects_team else [])
    from hbuilder.domain.tower_route import RoutePlanner

    account = paid.State(tower_options.Account(bought, (), 0, ()))
    planner = RoutePlanner(
        Tower("t", "PERMANENT", stages=stages),
        2,
        lambda s, _: [Option("s", "HARD", tower_options.Setup("card-A-5", ()), ScoreTails(((100, 0.97),)))],
        lambda a, o: (a, paid.Cost()),
        plays=3,
    )
    routes = planner.plan(0, account).routes
    assert layout.confirm(account, routes) is bench_affects_team
    assert not layout.confirm(account, routes)
    assert batches == ([(tower_mode.COARSE, [1, 2]), (tower_mode.FINE, [1, 2])] if bench_affects_team else [])


@pytest.mark.parametrize("fails", [False, True])
def test_confirming_a_shared_law_keeps_both_layouts_renderable(monkeypatch, caplog, fails):
    import ondemand
    import tower_layouts

    stages = tuple(Stage("t", n, ("s",), 100) for n in (1, 2))
    tower = Tower("t", "PERMANENT", stages=stages)
    modes = ondemand.Assumptions(boards="plan")
    chart = SimpleNamespace(music_id="s", difficulty="HARD", difficulty_level=1, notes=1)
    charts = {n: {"s": ["s/HARD"]} for n in (1, 2)}
    runs = {s.number: tower_mode.StageRun(tower, s, 0.9) for s in stages}
    raw = {s.number: tower_mode.StageRun(tower, s, 0.9) for s in stages}

    def layout(*bought):
        return tower_options.freeze(
            {ch: {"nodes": ["n"] if ch in bought else [], "slots": {}} for ch in ("chr-X", "chr-Y")}
        )

    def team(leader):
        return dict(leader=leader, leader_name=leader, members=["card-M-1"], member_names=["M"])

    def figures(q, exact):
        return dict(
            order=["card-M-1"],
            unit=1,
            fixed_order=False,
            permil=0,
            expected=100.0,
            max=120.0,
            floor=0,
            p10=1,
            p50=1,
            p90=1,
            exact=exact,
            bin_width=0,
            reach={100: q},
        )

    for ch, leader, q in (("chr-X", "card-P-1", 0.99), ("chr-Y", "card-Q-1", 0.98)):
        k = runs[1].add(
            team(leader), chart, "expected", figures(q, True), modes, dict(resets=0, materials={}, connect=0)
        )
        runs[1].boards[k] = tower_options.thaw(layout(ch))
    free = ondemand.Assumptions()
    other = team("card-Z-1")
    k = raw[2].add(other, chart, "expected", figures(0.6, False), free, cap=tower_mode.COARSE)
    raw[2].work[k] = ("s/HARD", other, None, ("expected",))
    row = team("card-X-1")
    k = raw[2].add(row, chart, "expected", figures(0.3, True), free)
    runs[2].rows[k] = raw[2].rows[k]

    def dispatch(pool, tasks, cancel, task, settle=False):
        for _, (i, leader, _, _, _, (state, _, _), objectives, ask) in tasks:
            if leader == other["leader"]:
                if fails and ask.cap == tower_mode.FINE:
                    yield i, None, "fine score unavailable"
                    continue
                q = 0.6
            else:
                q = 0.95 if state["chr-X"]["nodes"] else 0.3
            yield i, {objectives[0]: figures(q, leader == row["leader"])}, None

    monkeypatch.setattr(tower_layouts.materials_plan, "dispatch", dispatch)
    monkeypatch.setattr(tower_layouts.materials_plan, "bench_of", lambda state: {})
    opts = dict(
        tower=tower,
        stages=stages,
        to=2,
        cleared=0,
        assumptions=modes,
        min_chance=0.9,
        skips="none",
        rewards=False,
        play=("mobile", False, 0.0),
    )
    ways = paid.RouteWays(tower, charts, ondemand.Filters(), modes, opts["play"], runs=runs, start=layout())
    ways.__dict__["market"] = ({"n": {"points": 0}}, None)
    engine = SimpleNamespace(
        built={"ctx": SimpleNamespace(name_by_chr={})}, index={"s/HARD": 0}, charts=[chart], pool=None
    )
    book = SimpleNamespace(runs=raw, layout_laws={})
    halt = threading.Event()
    ways.layouts = tower_layouts.LayoutScores(engine, opts, ways, book, [2], lambda e: None, halt)
    walk = paid.Walk(ways, opts, tower_options.Account(layout(), (), 0, ()))
    routes = [r for result in walk.confirmed(halt) for r in result.routes]
    assert routes
    if fails:
        assert "Stage 2" in caplog.text and "s/HARD card-Z-1: fine score unavailable" in caplog.text
    for r in routes:
        steps = walk.show(r, {})["steps"]
        assert [s["row"]["tower"]["chance"] for s in steps] == [0.99, 0.95]


def test_core_route_keeps_the_leader_and_one_extra_member_across_stages():
    from hbuilder.domain.tower_route import RoutePlanner

    stages = tuple(Stage("t", n, (), 100) for n in (1, 2, 3))
    start = tower_options.Account(boards(), (), 0, ())
    template = [
        [("A", ("B", "C"), 1.0)],
        [("X", ("Y", "Z"), 1.0), ("A", ("C", "D"), 0.96)],
        [("A", ("D", "C"), 1.0)],
    ]

    def options(stage, account):
        return [
            Option("song", "HARD", tower_options.Setup(leader, members), ScoreTails(((100, p),)))
            for leader, members, p in template[stage.number - 1]
        ]

    planner = RoutePlanner(
        Tower("t", "PERMANENT", stages=stages),
        3,
        options,
        lambda a, o: tower_options.install(a, o.setup, {}),
        plays=4,
        min_chance=0.9,
    )
    routes = planner.plan(0, start).routes
    fastest = next(r for r in routes if "Fewest plays" in r.names)
    core = next(r for r in routes if "Fewest card changes" in r.names)
    assert fastest.likely_cost().card_changes == 6 and fastest.metrics.expected_plays == 3
    assert core.likely_cost().card_changes == 1
    assert [s.cost.card_changes for s, _ in core.policy.likely_steps()] == [0, 1, 0]


def test_board_plan_is_served_by_the_search_of_the_actual_chart_and_pinned_team(monkeypatch):
    import ondemand

    stage = Stage("t", 1, ("m",), 100)
    sample = {
        "leader": "card-A-5",
        "members": ["card-B-5"],
        "member_names": ["B"],
        "song": "m",
        "difficulty": "HARD",
    }
    opts = dict(
        tower=Tower("t", "PERMANENT", stages=(stage,)),
        min_chance=0.9,
        play=("mobile", False, 0.0),
        assumptions=ondemand.Assumptions(boards="plan"),
        filters=ondemand.Filters(),
    )
    held = {}

    def search(chart, filters, **kw):
        assert (
            chart == "m/HARD" and filters.leader_card == sample["leader"] and filters.require == ("card-B-5",)
        )
        assert kw["assumptions"] == opts["assumptions"] and kw["cancel"] is halt
        assert kw["extras"] is False
        held[chart] = sample
        return {"ranking": [sample]}

    def work_out(objective, rows):
        assert objective == "expected" and all(held[k] is r for k, r in rows)

    halt = threading.Event()
    engine = SimpleNamespace(search=search, release=lambda: None)
    monkeypatch.setattr(
        tower_mode, "_Part", lambda *a: SimpleNamespace(work_out=work_out, finish=lambda: None)
    )
    paid.board_plans(opts, stage, [sample], lambda _: None, halt, lambda _: engine)
    assert held == {"m/HARD": sample}
