"""Physical identity, concurrent fine judging and inclusive score thresholds."""

import math
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import tower_memory
import tower_mode as tm
import tower_teams as tt

from hbuilder.domain import song_distribution


def test_stage_scores_reuse_only_identical_order_and_evaluation():
    a, b = SimpleNamespace(id="a"), SimpleNamespace(id="b")
    one = SimpleNamespace(leader=a, members=[a, b])
    two = SimpleNamespace(leader=a, members=[b, a])
    batches = []

    def score(teams, charts, level, ceiling, max_order):
        batches.append([t.members for t in teams])
        return [(len(batches), i) for i in range(len(teams))]

    scores = tt.StageScores(SimpleNamespace(batch_score=score))
    assert scores.batch_score([one, two, one], (3,), "lens_both") == [(1, 0), (1, 1), (1, 0)]
    assert scores.batch_score([two, one], (3,), "lens_both") == [(1, 1), (1, 0)]
    assert scores.batch_score([one], (4,), "lens_both") == [(2, 0)]
    assert scores.batch_score([one], (3,), True) == [(3, 0)]
    assert scores.hits == scores.misses - 1 == 3


def test_native_frontier_compares_only_fresh_laws_in_the_original_first_round(monkeypatch):
    head = [{"key": k, "cost": {}} for k in ("a", "b", "c")]
    run = SimpleNamespace(
        work=dict.fromkeys("abcde"),
        stuck={"c"},
        shown=lambda: ([], head, [], False),
        by_other_orders=lambda: [head[0], {"key": "e", "cost": None}],
    )
    part = SimpleNamespace(run=run, held_laws={"b": True})
    monkeypatch.setattr(tm, "row_key", lambda r: r["key"])
    assert tt.prefer_challengers(part, ["b", "c", "d"])
    assert not tt.prefer_challengers(part, ["d", "e"])


@pytest.mark.parametrize("native", [False, True])
def test_tower_projection_matches_the_reference_on_atoms_and_between_them(native, compiled_kernels):
    import tower_law

    if native:
        import lawmerge

    rng = random.Random(160)
    for i in range(90):
        size = 1 + i % 17
        keys = rng.sample(range(-80, 90), size)
        p = [rng.random() for _ in keys]
        total = sum(p)
        raw = dict(zip(keys, [v / total for v in p], strict=True))
        low = min(keys) + i % 4
        high = max(low, max(keys) - i % 7)
        if i % 5 == 0:
            low = high
        base = 100
        width = 4 if i % 3 else 1
        top = (0.0, 0.001, 0.5, 1.0)[i % 4]
        ref = song_distribution._summary(raw, base, 60, width, base + low, base + high, True, top_mass=top)
        targets = tuple(range(15, 195))
        goal = 177
        near = tuple(goal / (1.0 + tm.RAISE_STEP) ** j for j in range(tm.RAISES + 1))
        law = lawmerge.CLaw.of(raw) if native else raw
        got = tower_law.project((1.0, base, law, low, high, top), width, targets, near)
        assert got["near"] == tm.raised(ref["law"], goal)
        assert got["reach"] == {t: tm.reach(ref["law"], t) for t in targets}
        assert got["floor"] == ref["min"]
        assert all(got[k] == ref[k] for k in ("max", "p10", "p50", "p90", "bin_width", "exact"))


def test_the_tails_are_each_ones_own_exact_sum():
    import tower_law

    rng = random.Random(88)
    for i in range(300):
        size = rng.choice((0, 1, 2, 30, 900))
        # masses of every size, from the likeliest to those a double hardly holds, and none
        wide = rng.choice((1, 60, 300))
        probs = [rng.random() * 10.0 ** -rng.randrange(wide) for _ in range(size)]
        for j in range(0, size, 7):
            probs[j] = rng.choice((0.0, 5e-324, 2.0**-53, 1.0, -probs[j]))
        starts = [rng.randrange(size + 1) for _ in range(i % 40)]
        want = {i: math.fsum(probs[i:]) for i in starts}
        assert {i: v.hex() for i, v in tower_law._tails(probs, starts).items()} == {
            i: v.hex() for i, v in want.items()
        }


@pytest.mark.parametrize("odd", [math.nan, math.inf])
def test_a_mass_that_is_no_finite_number_ends_the_tail(odd):
    import tower_law

    probs = [0.1, 0.2, odd, 0.3, 0.4]
    got = tower_law._tails(probs, range(6))
    assert {i: v.hex() for i, v in got.items()} == {i: math.fsum(probs[i:]).hex() for i in range(6)}


def _figures(unit):
    return dict(
        order=("a",),
        unit=unit,
        permil=0,
        expected=8,
        max=9,
        board_state={"chr": {"slots": {"1": "card-a"}}},
        floor=1,
        p10=2,
        p50=3,
        p90=4,
        reach={8: 0.3},
        exact=True,
        bin_width=1,
        verified=True,
    )


def test_physical_order_distinguishes_sockets_and_unit():
    got = _figures(1)

    def key(fig):
        return tt.physical_order("song/HARD", "leader", ("a",), fig)

    assert key(got) != key({**got, "board_state": {"chr": {"slots": {"1": "card-b"}}}})
    assert key(got) != key({**got, "unit": 2})


def test_chart_head_reuses_only_the_purchases_of_the_same_chart_and_board(monkeypatch):
    teams = object.__new__(tt.StageTeams)
    teams.eng = SimpleNamespace(pool=None)
    held = ("stamp", ({"a": "original"}, {}, {}), False)
    other = ("stamp", ({"a": "other"}, {}, {}), False)
    teams.purchases = {("L", ("a",), "song/HARD", "{}"): (10.0, held)}
    item = (0, "L", ("a",), "song/HARD", (2,), {}, held)
    task = tt.materials_plan.plan_and_score

    def run_funnels(pool, funnels, cancel, known):
        assert known(task, item) == (0, 10.0, held[1][0], None, held)
        assert known(task, (*item[:3], "song/EASY", *item[4:])) is None
        assert known(task, (*item[:5], {"max_resets": 1}, held)) is None
        assert known(task, (*item[:6], other)) is None
        # a team the engine carries no plan of: the purchase answers while the account is the same
        monkeypatch.setattr(tt.materials_plan, "_plan_stamp", lambda: "stamp")
        assert known(task, (*item[:6], None))[1] == 10.0
        monkeypatch.setattr(tt.materials_plan, "_plan_stamp", lambda: "another")
        assert known(task, (*item[:6], None)) is None

    monkeypatch.setattr(tt.materials_plan, "run_funnels", run_funnels)
    teams.run_purchase_funnel(SimpleNamespace(), None)


def test_current_winners_nominate_each_metric_on_its_chart_and_skip_existing_purchase():
    teams = object.__new__(tt.StageTeams)

    def row(difficulty, leader, chance, expected, peak, source="current"):
        return dict(
            song="s",
            difficulty=difficulty,
            leader=leader,
            assembly=["a", "b"],
            tower=dict(
                source=source, can_start=True, chance=chance, score={"expected": expected, "max": peak}
            ),
        )

    teams.run = SimpleNamespace(
        rows=dict(
            enumerate(
                [
                    row("HARD", "chance", 0.9, 10, 20),
                    row("HARD", "expected", 0.5, 12, 20),
                    row("HARD", "max", 0.2, 9, 24),
                    row("HARD", "other", 1, 100, 100, "song_plan"),
                    row("EASY", "alone", 0.3, 9, 12),
                ]
            )
        )
    )
    teams.played = {("s/HARD", ("chance", ("b", "a")), "expected")}
    calls = {}
    teams.evaluate = lambda choices, obj: calls.update({obj: choices})
    teams.buy_current_winners()
    assert calls == {
        "expected": {"s/HARD": [("expected", ("a", "b"))], "s/EASY": [("alone", ("a", "b"))]},
        "max": {"s/HARD": [("max", ("a", "b"))], "s/EASY": [("alone", ("a", "b"))]},
    }


def test_confirmation_limits_simultaneous_judges_and_returns_them_before_publication(monkeypatch):
    teams = object.__new__(tt.StageTeams)
    laws = tower_memory.FineLaws(lambda: 2, lambda: 64.0)
    monkeypatch.setattr(tm, "FINE_LAWS", laws)
    teams.eng = SimpleNamespace(pool=None)
    teams.part = SimpleNamespace(cancel=None)
    teams.ask = None
    key = "song/HARD"
    teams.pending_tasks = [(i, "leader", ("a",), key, 0) for i in range(5)]
    teams.pending = {key: [(i, "expected", ({}, {}, {}), _figures(i)) for i in range(5)]}
    teams.confirm_orders = lambda _, candidates: candidates
    monkeypatch.setattr(tm, "fine_workers", lambda: 2)
    peak = active = 0
    counter = threading.Lock()

    def score_setup(item):
        nonlocal active, peak
        i = item[0]
        with counter:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait(timeout=3)
            # The last confirmation has the right metrics but the wrong physical board.
            got = _figures(i)
            if i == 4:
                got["board_state"] = {}
            return i, {"expected": got}, None
        finally:
            with counter:
                active -= 1

    monkeypatch.setattr(tm, "score_setup", score_setup)
    barrier = None

    def dispatch(pool, batch, cancel, task, settle=False):
        nonlocal barrier
        assert laws.running == len(batch)
        barrier = threading.Barrier(len(batch))
        with ThreadPoolExecutor(max_workers=len(batch)) as executor:
            yield from executor.map(task, batch)

    monkeypatch.setattr(tt.materials_plan, "dispatch", dispatch)
    rows = teams.confirm_pending()
    try:
        # A publisher can fail while retaining the suspended generator in its traceback.
        def publisher():
            assert next(rows)[2]
            raise ValueError("publication failed")

        with pytest.raises(ValueError, match="publication failed"):
            try:
                publisher()
            finally:
                # The suspended confirmation holds no law while its rows are published.
                assert laws.running == 0
        remaining = list(rows)
        assert all(r[2] for r in remaining[:-1])
        assert remaining[-1][2] is None and "different physical order" in remaining[-1][4]
        assert peak == tm.fine_workers()
    finally:
        rows.close()


def test_run_figures_counts_the_mass_exactly_at_each_target(monkeypatch):
    law = [(90, 0.2), (100, 0.3), (110, 0.5)]
    monkeypatch.setattr(
        song_distribution,
        "run_score_distribution",
        lambda *a, **k: dict(
            law=law, min=90, p10=90, p50=100, p90=110, exact=True, bin_width=1, expected_total=103, max=110
        ),
    )
    ask = tm.Ask(None, (89, 90, 99, 100, 109, 110, 111), tm.FINE, 1, True, False, near=False)
    got = tm._run_figures(
        SimpleNamespace(members=(), leader=None),
        None,
        SimpleNamespace(formation_permil=lambda _: 0),
        dict(member_order=(), song_est=103, song_max=110, deck_power=0),
        0,
        ask,
    )
    assert got["reach"] == {target: tm.reach(law, target) for target in ask.targets}


def _bought_row(
    leader, chance, *, law="fine", cost=True, can_start=True, difficulty="HARD", played="expected"
):
    return dict(
        song="s",
        difficulty=difficulty,
        leader=leader,
        members=["b", "a"],
        assembly=["a", "b"],
        objective=played,
        purchase_objective="expected",
        **({"cost": {"resets": 1}} if cost else {}),
        tower=dict(can_start=can_start, chance=chance, law=law),
    )


def _chain_teams(sort, rows):
    teams = object.__new__(tt.StageTeams)
    teams.run = SimpleNamespace(
        sort=sort,
        rows=dict(enumerate(rows)),
        stage=SimpleNamespace(clear_score=100, can_start=lambda total: total >= 10),
    )
    teams.eng = SimpleNamespace(
        index={"s/HARD": 0, "s/EASY": 1},
        _judged_opts=lambda _a, objective, _at, own_chart: {"judge": objective},
    )
    teams.part = SimpleNamespace(assumptions=None, cancel=None)
    teams.ask = tm.Ask(teams.run.stage, (100,), tm.FINE, 0.9, True, False)
    return teams


def test_a_chance_stage_keeps_the_walk_s_deal_only_where_it_reaches_the_target_more_often(monkeypatch):
    monkeypatch.setattr(tm, "unit_total", lambda unit, _permil: unit)
    rows = [
        _bought_row("higher", 0.695),
        _bought_row("tie", 0.7),
        _bought_row("cannot start", 0.699),
        _bought_row("far below", 0.5),
        _bought_row("sure", 1.0, difficulty="EASY"),
        _bought_row("sure too", 1.0, difficulty="EASY"),
        _bought_row("free", 0.9, cost=False),
        _bought_row("coarse", 0.9, law="coarse"),
    ]
    teams = _chain_teams("chance", rows)
    walked = {"higher": (0.71, 20), "tie": (0.7, 20), "cannot start": (0.9, 5)}
    asked = []

    def verified_purchases(tasks):
        asked.extend(tasks)
        for task in tasks:
            chance, unit = walked[task[1]]
            got = {"reach": {100: chance}, "unit": unit, "permil": 0, "verified": True}
            yield task, ("plan",), {"expected": got}, None, None

    published = []
    teams.verified_purchases = verified_purchases
    teams.publish = lambda results: published.extend(results)
    teams.chain_fallback()
    assert [t[1] for t in asked] == ["higher", "tie", "cannot start"]
    assert all(t[5] == {"judge": "expected", "connect_flow": False} and t[2] == ("a", "b") for t in asked)
    assert [(task[1], list(paid)) for task, _plan, paid, *_ in published] == [("higher", ["expected"])]


@pytest.mark.parametrize(
    ("why", "told"), [("RuntimeError: broken", ["RuntimeError: broken"]), (tt.NO_BOARD_PLAN, []), (None, [])]
)
def test_a_walk_s_deal_that_fails_is_told_and_leaves_the_team_as_it_was(why, told):
    teams = _chain_teams("chance", [_bought_row("higher", 0.7)])
    published = []
    teams.verified_purchases = lambda tasks: ((t, None, None, None, why) for t in tasks)
    teams.publish = lambda results: published.extend(results)
    teams.chain_fallback()
    assert [(paid, reason) for _task, _plan, paid, _current, reason in published] == [({}, r) for r in told]


@pytest.mark.parametrize("sort", ["max", "expected", "floor", "cost"])
def test_no_other_sort_buys_a_team_again_for_the_walk_s_deal(sort):
    teams = _chain_teams(sort, [_bought_row("higher", 0.5)])

    def never(*_args):
        raise AssertionError("bought again")

    teams.verified_purchases = teams.publish = never
    teams.chain_fallback()


def test_a_purchase_is_bought_again_in_the_order_whose_chance_admitted_it(monkeypatch):
    """A purchase for Expected whose best chance is at Max's slot order: the walk's deal raises the
    chance there alone (0.864372 -> 0.865004, the Expected order stays at 0.840068). Both orders are
    played again, the second although the first already reaches the stage's chance."""
    monkeypatch.setattr(tm, "unit_total", lambda unit, _permil: unit)
    teams = _chain_teams(
        "chance", [_bought_row("tied", 0.840067534), _bought_row("tied", 0.864372361, played="max")]
    )
    teams.eng.pool = None
    teams.pending_tasks, teams.purchases = [], {}
    plan = ({"chr-a": {"nodes": []}}, {}, {"chr-a": {"nodes": []}})
    monkeypatch.setattr(
        tt.materials_plan, "plan_and_score", lambda *_a: (0, 1.0, {}, None, ("stamp", plan, True))
    )
    walked = {"expected": 0.840067534, "max": 0.865004202}
    asked = []

    def score_setup(item, local=None):
        i, _leader, _members, _at, _refine, planned, objectives, ask, *_ = item
        asked.append((planned is plan, objectives, ask.enough))
        got = {o: {"reach": {100: walked[o]}, "unit": 20, "permil": 0, "verified": True} for o in objectives}
        return i, got, None

    monkeypatch.setattr(tm, "score_setup", score_setup)
    monkeypatch.setattr(tm, "dispatch_laws", lambda pool, batch, cancel, task, fine: [task(t) for t in batch])
    published = []
    teams.publish = lambda results: published.extend(results)
    teams.chain_fallback()
    assert asked == [(True, ("expected", "max"), float("inf"))]
    assert [(task[1], paid) for task, _plan, paid, *_ in published] == [
        ("tied", {"max": {"reach": {100: 0.865004202}, "unit": 20, "permil": 0, "verified": True}})
    ]


@pytest.mark.parametrize(
    ("reason", "told"),
    [("RuntimeError: broken", "RuntimeError: broken"), (tt.materials_plan.UNFUNDED, tt.NO_BOARD_PLAN)],
)
def test_a_purchase_whose_plan_failed_is_not_told_as_a_team_without_one(monkeypatch, reason, told):
    monkeypatch.setattr(tt.materials_plan, "plan_and_score", lambda *_a: (0, None, None, reason, None))
    item = (0, "L", ("a",), "m1/HARD", 2, {"objective": "expected"}, "expected", None, None, False)
    assert tt.purchase(item) == (0, None, None, None, told)


def test_a_purchase_is_scored_on_its_plan_and_carries_it(monkeypatch):
    held = ("stamp", ({"chr-a": {}}, {}, {}), False)
    monkeypatch.setattr(tt.materials_plan, "plan_and_score", lambda *_a: (0, 10.0, {}, None, held))
    monkeypatch.setattr(tm, "score_setup", lambda item, _local: (0, {"expected": "figures"}, None))
    item = (0, "L", ("a",), "m1/HARD", 2, {"objective": "expected"}, "expected", None, None, False)
    _i, plan, paid, current, why = tt.purchase(item)
    assert (plan, paid, current, why) == ((*held[1], (10.0, held)), {"expected": "figures"}, None, None)


def test_every_team_the_chart_search_shows_enters_the_stages_answer():
    """Bought and verified teams past their chart's winners rank with the others; free, unfinished
    and unable ones do not come this way, and a purchase already listed stays as it was."""
    rows = [
        _bought_row("listed", 0.9),
        _bought_row("past the winners", 0.8),
        _bought_row("free", 0.9, cost=False),
        _bought_row("coarse", 0.9, law="coarse"),
        _bought_row("cannot start", 0.9, can_start=False),
        _bought_row("first of its chart", 0.7, difficulty="EASY"),
        _bought_row("first by Max", 0.6, played="max"),
    ]
    rows = [{**r, "assumptions": {"boards": "plan"}, "plan_id": "p"} for r in rows]
    native = SimpleNamespace(
        shown=lambda: (rows, rows[:5], rows[5:6], False),
        by_other_orders=lambda: rows[6:],
        boards={tm.row_key(r): {"chr-a": r["leader"]} for r in rows},
    )
    teams = _chain_teams("max", [])
    kept = {**rows[0], "purchase_objective": "max"}
    teams.run.rows, teams.run.boards = {tm.row_key(kept): kept}, {}
    status: dict = {}
    teams.status = lambda key: status.setdefault(key, {})
    teams.list_chart_teams(native)
    assert [r["leader"] for r in teams.run.rows.values()] == [
        "listed",
        "past the winners",
        "first of its chart",
        "first by Max",
    ]
    assert teams.run.rows[tm.row_key(kept)] is kept
    assert list(teams.run.boards.values()) == [{"chr-a": r["leader"]} for r in (rows[1], rows[5], rows[6])]
    assert status == {"s/HARD": {"planned": True}, "s/EASY": {"planned": True}}
