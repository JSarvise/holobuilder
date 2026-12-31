"""`materials_plan`'s worker side and its dispatch: a cancelled search
stops its plans, a plan the parent already holds is carried instead of solved again, a
time-limited plan is never carried (and says so in `plan_optimal`), one worker plans in the
server process, and a SystemExit inside a plan is a row note, not a hung search. No solver,
no pool: the plan itself is stubbed.

    python -m pytest tools/web/test_materials_plan.py
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import materials_plan
import plan_cut
import pytest
from plan_cut import Cut

from hbuilder.solver import parallel_refine as pr


@pytest.fixture(autouse=True)
def _the_leaf_deals_the_cards(monkeypatch):
    """These tests plan with stand-in leaves: a plan's Connect cards are the leaf's own deal
    (the exact deal and the joint planner read a real leaf's charts and cards; a test that wants a
    dealer passes one)."""
    monkeypatch.setattr(materials_plan, "_dealer", lambda *_a: None)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: False)


_REAL_STAMP = materials_plan._plan_stamp
_REAL_JOINT_PLANS = materials_plan._joint_plans


@pytest.mark.parametrize(("objective", "winner"), [("expected", 0), ("max", 2)])
@pytest.mark.parametrize("branches", ["G", "GB"])
def test_rating_screen_plans_and_rates_for_the_requested_objective_on_the_constrained_boards(
    monkeypatch, objective, winner, branches
):
    """The provisional plans are bought and judged for the run's objective (their options state it)
    and each team is rated by the figure its plan was judged by: by the Max, the Max at the slot
    order best for it, which `plan_and_score` returns for options made for the Max."""
    from hbuilder.solver import objective as obj

    teams = [SimpleNamespace(leader=SimpleNamespace(id=str(i)), members=()) for i in range(3)]
    charts = ("m0022/HARD", "m0303/EXPERT")
    opts = {"branches": branches, "max_resets": 0, "objective": objective}

    def dispatch(pool, items, cancel):
        assert len(items) == len(teams) * len(charts)  # one batch for every chart
        for (i, at), leader, _, song, (k,), plan_opts in reversed(items):
            assert at == k
            assert song == ("m0022/HARD", "m0303")[k]
            assert plan_opts == {**opts, "candidates": materials_plan.FIRST, "opening": True}
            # the figure each plan is judged by: here the expectation favours team 0, the Max team 2
            judged = float(i) if plan_opts["objective"] == "max" else 10.0 - i
            yield (i, k), judged, {}, None, (("stamp",), (leader, {}, {}), i == 1, {})

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    with obj.trace() as seen:
        assert materials_plan.screen_rating_teams(None, teams, charts, opts, sum, 1, None) == [winner]
    assert seen == [(obj.CANDIDATES, objective)]
    screen = materials_plan.opening_opts(opts)
    for i in range(3):
        for chart in charts:
            carried = materials_plan.carried_plan(str(i), (), materials_plan.chart_song(chart), screen)
            assert carried is None  # a provisional plan is the screen's alone, whatever is frozen
    with pytest.raises(KeyError):
        materials_plan.screen_rating_teams(None, teams, charts, {"branches": branches}, sum, 1, None)


@pytest.fixture(autouse=True)
def _no_held_plans(monkeypatch):
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("stamp",))


class _Pool:
    """A `RefinePool` whose `apply_async` runs inline; after `stop_after` submissions the
    cancel is set."""

    def __init__(self, processes=2, cancel=None, stop_after=None):
        self._pool = self
        self._processes = processes
        self.cancel, self.stop_after = cancel, stop_after
        self.submitted, self.stopped = [], []

    def new_generation(self):
        return 7

    def stop_through(self, generation):
        self.stopped.append(generation)

    def apply_async(self, fn, args, callback, error_callback):
        self.submitted.append(args[0])
        callback((args[0][0], 1.0, None, None, None))
        if self.stop_after is not None and len(self.submitted) >= self.stop_after:
            self.cancel.set()


def _items(n):
    return [
        (k, f"card-0000{k}-5-a-0000-00", ("m",), "m0020", None, {"objective": "expected"}) for k in range(n)
    ]


def test_dispatch_yields_every_plan_in_order_with_its_generation():
    pool = _Pool()
    got = [r[0] for r in materials_plan.dispatch(pool, _items(5))]
    assert got == [0, 1, 2, 3, 4]
    assert all(len(it) == 8 and it[6] is None and it[7] == 7 for it in pool.submitted)
    assert pool.stopped == []


def test_a_cancel_starts_no_queued_plan_and_stops_the_running_ones():
    cancel = threading.Event()
    pool = _Pool(processes=1, cancel=cancel, stop_after=2)
    got = [r[0] for r in materials_plan.dispatch(pool, _items(6), cancel)]
    assert len(pool.submitted) == 2 and len(got) <= 2
    assert pool.stopped == [7]  # a running plan stops before its next MILP


def test_a_caller_that_reads_no_further_on_a_cancel_stops_its_plans_still_out():
    cancel = threading.Event()
    pool = _Pool(processes=2)
    plans = materials_plan.dispatch(pool, _items(4), cancel)
    assert next(plans)[0] == 0
    cancel.set()
    plans.close()
    assert len(pool.submitted) == 2 and pool.stopped == [7]
    # with no cancel, a caller that has read enough leaves the plans out to end
    pool = _Pool(processes=2)
    plans = materials_plan.dispatch(pool, _items(4), threading.Event())
    assert next(plans)[0] == 0
    plans.close()
    assert pool.stopped == []


def test_a_plan_of_a_stopped_generation_returns_without_solving(monkeypatch):
    marks = [0] * pr.STOP_MARKS
    marks[7] = 7
    monkeypatch.setattr(pr, "_STOP", marks)
    monkeypatch.setattr(pr, "_SLOT", None)
    monkeypatch.setattr(materials_plan, "plan_for", lambda *a, **k: pytest.fail("a stopped plan was solved"))
    out = materials_plan.plan_and_score(
        (3, "card-00001-5-a-0000-00", ("m",), "m0020", None, {"objective": "expected"}, None, 7)
    )
    assert out[0] == 3 and out[1] is None and "cancelled" in out[3]
    # the plans of the searches begun after it and before it run
    assert not pr.stopped(8) and not pr.stopped(6)


def test_a_carried_plan_is_used_and_not_solved_again(monkeypatch):
    import board_plan_solver

    monkeypatch.setattr(
        board_plan_solver, "solve_team_board", lambda **k: pytest.fail("a carried plan was solved again")
    )
    plan = ({"chr-00001": {"nodes": []}}, {}, {"chr-00001": {"nodes": []}})
    carried = (("stamp",), plan, False)
    monkeypatch.setattr(pr, "_CTX", SimpleNamespace(), raising=False)
    monkeypatch.setattr(pr, "evaluate", lambda *a, **k: 7.0)
    monkeypatch.setattr(pr, "plan_context", lambda ctx, team_state, bench: ctx)
    out = materials_plan.plan_and_score(
        (0, "card-00001-5-a-0000-00", ("m",), "m0020", None, {"objective": "expected"}, carried, None)
    )
    assert out[1] == 7.0 and out[2] == plan[0]


def test_a_plan_judged_while_solved_keeps_its_score_and_bench(monkeypatch):
    import board_plan_solver

    whole = {"chr-00001": {"nodes": ["R-001"]}, "chr-00009": {"nodes": ["G-001"]}}
    benches: list = []
    monkeypatch.setattr(
        materials_plan,
        "bench_from_plan",
        lambda solved, team: benches.append(solved) or {"bench": len(benches)},
    )

    def solve(**k):
        k["judge"](whole)  # the planner rates its candidate with the judge
        return whole

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    monkeypatch.setattr(pr, "_CTX", SimpleNamespace(), raising=False)
    evaluations: list = []
    monkeypatch.setattr(pr, "evaluate", lambda *a, **k: evaluations.append(a) or 9.0)
    monkeypatch.setattr(pr, "plan_context", lambda ctx, team_state, bench: ctx)
    out = materials_plan.plan_and_score(
        (
            0,
            "card-00001-5-a-0000-00",
            ("card-00002-5-b-0000-00",),
            "m0020",
            None,
            {"objective": "expected"},
            None,
            None,
        )
    )
    # one evaluation (the judge's), one bench built: the row's score and bench are the judged ones
    assert out[1] == 9.0 and len(evaluations) == 1 and len(benches) == 1
    assert out[2] == {"chr-00001": {"nodes": ["R-001"]}}


def test_a_plan_judged_while_it_was_solved_is_served_as_it_was_judged_last(monkeypatch):
    """The fast planner asks the judge about a plan while it solves; the planner then spends the
    leftovers on that very plan, in place, and rates it as its candidate. The plan returned is
    served with the score, the cards and the bench of that last judgement, not of the first."""
    import board_plan_solver

    whole = {"chr-00001": {"nodes": ["R-001"]}, "chr-00009": {"nodes": ["G-001"]}}
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("stamp",))
    monkeypatch.setattr(
        materials_plan, "bench_from_plan", lambda solved, team: {"bench": list(solved["chr-00009"]["nodes"])}
    )

    def solve(**k):
        assert k["judge"](whole) == 1.0  # asked while solving
        whole["chr-00001"]["nodes"] = ["R-001", "R-002"]  # the leftovers, on the same plan
        whole["chr-00009"]["nodes"] = ["G-001", "G-002"]
        assert k["judge"](whole) == 2.0  # the candidate's own rating
        return whole

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)

    def dealer(state, bench, board):
        return {c: {**v, "nodes": list(v["nodes"]), "dealt": len(v["nodes"])} for c, v in state.items()}, {
            "bench": list(bench["bench"]),
            "dealt": True,
        }

    scored: dict = {}
    out = materials_plan.plan_for(
        "card-00001-5-a-0000-00",
        ["card-00002-5-b-0000-00"],
        "m0020",
        {"objective": "expected"},
        judge=lambda state, bench: float(len(state["chr-00001"]["nodes"])),
        scored=scored,
        dealer=dealer,
    )
    assert scored == {"score": 2.0}
    assert out[0] == {"chr-00001": {"nodes": ["R-001", "R-002"], "dealt": 2}}
    assert out[1] == {"bench": ["G-001", "G-002"], "dealt": True} and out[2] is whole


def test_a_dealer_states_the_plans_cards_before_it_is_judged(monkeypatch):
    """`plan_for(dealer=)`: each candidate's boards go through the dealer before the judge
    rates them, and the plan returned and held is the one the judge saw -- the team's boards
    with their cards stated, the bench with them placed -- with the judge's score."""
    import board_plan_solver

    whole = {"chr-00001": {"nodes": ["R-001"]}, "chr-00009": {"nodes": ["G-001"]}}
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("stamp",))
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda solved, team: {"bench": "as planned"})
    monkeypatch.setattr(board_plan_solver, "solve_team_board", lambda **k: (k["judge"](whole), whole)[1])
    seen: list = []

    def judge(state, bench):
        seen.append((state, bench))
        return 3.0

    def dealer(state, bench, board):
        assert board is whole and bench == {"bench": "as planned"}
        return {c: {**v, "slots": {"S-001": "card"}, "dealt": True} for c, v in state.items()}, {
            "bench": "dealt"
        }

    scored: dict = {}
    out = materials_plan.plan_for(
        "card-00001-5-a-0000-00",
        ["card-00002-5-b-0000-00"],
        "m0020",
        {"objective": "expected"},
        judge=judge,
        scored=scored,
        dealer=dealer,
    )
    stated = {"chr-00001": {"nodes": ["R-001"], "slots": {"S-001": "card"}, "dealt": True}}
    assert seen == [(stated, {"bench": "dealt"})]
    assert out == (stated, {"bench": "dealt"}, whole) and scored == {"score": 3.0}
    # held as judged: asked again, the same plan with its cards
    again = materials_plan.plan_for(
        "card-00001-5-a-0000-00",
        ["card-00002-5-b-0000-00"],
        "m0020",
        {"objective": "expected"},
        judge=judge,
        dealer=dealer,
    )
    assert again == out and len(seen) == 1


class _OneWorker:
    """A one-worker `RefinePool`: `dispatch` runs the tasks here with these helpers."""

    _pool = None
    ctx = _by_id = _tree_for = _budget_for = None


def test_a_team_asked_in_another_member_order_gets_its_held_plan(monkeypatch):
    import board_plan_solver

    monkeypatch.setattr(
        board_plan_solver, "solve_team_board", lambda **k: pytest.fail("the held plan was solved again")
    )
    plan = ({"chr-00001": {"nodes": ["R-001"]}}, {}, {"chr-00001": {"nodes": ["R-001"]}})
    materials_plan._hold(
        ("card-1", ("card-2", "card-3"), "m0020", '{"objective": "expected"}'), (("stamp",), plan, False)
    )
    # the row detail asks in the row's slot order
    assert materials_plan.plan_for("card-1", ["card-3", "card-2"], "m0020", {"objective": "expected"}) is plan
    assert (
        materials_plan.plan_optimal("card-1", ["card-3", "card-2"], "m0020", {"objective": "expected"})
        is True
    )
    # another team, another song: not that plan
    assert (
        materials_plan.held_plan("card-1", ["card-3", "card-4"], "m0020", {"objective": "expected"}) is None
    )
    assert (
        materials_plan.held_plan("card-1", ["card-3", "card-2"], "m0021", {"objective": "expected"}) is None
    )


def test_a_plan_judged_for_a_stages_bonus_is_no_other_pages():
    """The account's board plan asks without a judge and takes the team's latest plan: not one a
    Challenge Live stage chose, whatever its bonus."""
    team = ("card-1", ("card-2", "card-3"), "m0020")
    asked = {k: v for k, v in _judged().items() if k != "judge"}
    for name, formation in (("plain", None), ("two", (200, ("chr-1",))), ("four", (400, ("chr-1",)))):
        opts = _judged(formation=formation)
        assert {k: v for k, v in opts.items() if k != "judge"} == asked
        materials_plan.remember(*team, opts, (("stamp",), ({}, {}, {"chr-1": name}), False))
        # each judge finds its own
        assert materials_plan.held_plan(*team, opts)[1][2] == {"chr-1": name}
    assert materials_plan.held_plan(*team, asked)[1][2] == {"chr-1": "plain"}
    assert materials_plan.plan_for(*team, asked)[2] == {"chr-1": "plain"}
    del materials_plan._PLANS[materials_plan._plan_key(*team, _judged())]
    assert materials_plan.held_plan(*team, asked) is None


def test_a_plan_for_a_power_up_set_by_hand_is_no_other_values():
    """The nodes are valued at the rate the leaf scores with, so a plan made for a Member Power-Up set by
    hand is held, and asked for, under that value; without one the options are the account's own."""
    team = ("card-1", ("card-2", "card-3"), "m0020")
    own = _judged()
    assert "levers" not in own and _judged(power_up=None) == own
    for value in (0, 977):
        opts = _judged(power_up=value)
        assert opts == {**own, "levers": ("account", "account", "account", False, value)}
        materials_plan.remember(*team, opts, (("stamp",), ({}, {}, {"chr-1": value}), False))
    assert materials_plan.held_plan(*team, own) is None
    for value in (0, 977):
        asked = {k: v for k, v in _judged(power_up=value).items() if k != "judge"}
        assert materials_plan.plan_for(*team, asked)[2] == {"chr-1": value}
    # with card levers of its own the plan keeps them, the value after them
    cards = ("max", "5", "account", True)
    assert materials_plan.power_up_opts({"levers": cards}, 977) == {"levers": (*cards, 977)}


def test_only_a_plan_solved_to_optimality_is_carried():
    key = ("card-00001-5-a-0000-00", ("m",), "m0020", {"objective": "expected"})
    materials_plan._hold(materials_plan._plan_key(*key), (("stamp",), "plan", True))
    assert materials_plan.carried_plan(*key) is None
    materials_plan._hold(materials_plan._plan_key(*key), (("stamp",), "plan", False))
    assert materials_plan.carried_plan(*key) == (("stamp",), "plan", False)


def test_one_worker_plans_in_this_process_with_the_pools_own_helpers(monkeypatch):
    # a RefinePool of one worker has no worker processes (`_pool` None): the plans run
    # here, in order, on the pool's in-process context, never on the worker globals
    seen = []
    plan = ({"chr-00001": {"nodes": []}}, {"bench": 1}, {"chr-00001": {"nodes": []}})

    def plan_for(*_a, given, **_k):
        given.append((("stamp",), plan, False))
        return plan

    monkeypatch.setattr(materials_plan, "plan_for", plan_for)
    monkeypatch.setattr(pr, "_CTX", None, raising=False)
    monkeypatch.setattr(
        pr,
        "plan_context",
        lambda ctx, team_state, bench: (ctx, {"board_state": team_state, "bench_characters": bench}),
    )
    monkeypatch.setattr(
        pr,
        "evaluate",
        lambda ctx, by_id, tree_for, budget_for, team, **k: (
            seen.append((ctx, by_id, tree_for, budget_for, team)) or 5.0
        ),
    )
    pool = SimpleNamespace(_pool=None, ctx="leaf", _by_id={"id": 1}, _tree_for="trees", _budget_for="budgets")
    got = list(materials_plan.dispatch(pool, _items(3)))
    assert [r[0] for r in got] == [0, 1, 2] and all(r[1] == 5.0 for r in got)
    (ctx, kw), by_id, tree_for, budget_for, _team = seen[0]
    assert (ctx, by_id, tree_for, budget_for) == ("leaf", {"id": 1}, "trees", "budgets")
    assert kw["board_state"] == plan[0] and kw["bench_characters"] == plan[1]


def test_one_worker_stops_on_cancel_between_plans(monkeypatch):
    cancel = threading.Event()
    monkeypatch.setattr(
        materials_plan,
        "plan_and_score",
        lambda item, local=None: cancel.set() or (item[0], 1.0, None, None, None),
    )
    pool = SimpleNamespace(_pool=None, ctx=None, _by_id={}, _tree_for=None, _budget_for=None)
    assert [r[0] for r in materials_plan.dispatch(pool, _items(4), cancel)] == [0]


def _where(item, local=None):
    """A dispatch task: the item's number and the process that ran it."""
    return item[0], os.getpid()


def _held(item, local=None):
    """A dispatch task that says where it runs (`started` in its folder) and holds."""
    here = Path(item[1])
    (here / "starting").write_text(str(os.getpid()))
    (here / "starting").replace(here / "started")
    deadline = time.monotonic() + 60
    while not (here / "release").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    return item[0], os.getpid()


class _Kept:
    """A context a search kept through a replacement of the shared workers: it holds their
    handle, and what the dispatch asks of a `RefinePool`."""

    ctx, _by_id, _tree_for, _budget_for = "leaf", {}, None, None

    def __init__(self, shared) -> None:
        self.shared = shared
        self._pool = shared.pool()
        self.warnings: list[str] = []
        self.stopped: list[int] = []

    def new_generation(self) -> int:
        return self.shared.new_generation()

    def stop_through(self, generation: int) -> None:
        self.stopped.append(generation)

    def _warn(self, line: str) -> None:
        self.warnings.append(line)


@pytest.fixture
def replaced(monkeypatch):
    """A shared pool of two workers just replaced (no processes until the next task), and a
    context that kept its handle."""
    held = [0.3]
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: held[0])
    shared = pr.SharedPool(2)
    try:
        kept = _Kept(shared)
        shared.lease()
        shared.unlease()
        held[0] = 5.0
        shared.lease()
        shared.unlease()
        assert shared.recycles == 1 and shared._real is None
        held[0] = 0.3
        yield shared, kept
    finally:
        shared.close()


def _no_start(method=None):
    raise OSError("no room for a process")


def test_dispatch_plans_here_when_the_workers_cannot_start(replaced, monkeypatch):
    """The shared workers fail to start for a context that holds their handle: nothing was
    sent, so every task runs here, once and in order, and the search says so. The next
    search finds the workers again."""
    shared, kept = replaced
    here = os.getpid()
    tasks = [(_where, (k,)) for k in range(5)]
    follow = {0: [(_where, (9,))]}
    shared.lease()
    with monkeypatch.context() as patch:
        patch.setattr(pr.multiprocessing, "get_context", _no_start)
        got = list(
            materials_plan._dispatch_tasks(kept, tasks, more=lambda _task, out: follow.pop(out[0], []))
        )
        again = list(materials_plan._dispatch_tasks(kept, tasks))  # the same search dispatches again
    assert got == [(_where, (k, here)) for k in (0, 1, 2, 3, 4, 9)]
    assert again == [(_where, (k, here)) for k in range(5)]
    assert len(kept.warnings) == 1 and "OSError: no room for a process" in kept.warnings[0]
    assert "single process" in kept.warnings[0]
    assert shared._tasks == 0 and shared._real is None
    shared.unlease()
    # between searches the start is tried again: the same handle, the workers' own processes
    shared.lease()
    got = sorted(out for _task, out in materials_plan._dispatch_tasks(kept, tasks))
    shared.unlease()
    assert [k for k, _pid in got] == [0, 1, 2, 3, 4] and all(pid != here for _k, pid in got)
    assert len(kept.warnings) == 1 and shared._tasks == 0


def test_dispatch_here_stops_on_cancel(replaced, monkeypatch):
    shared, kept = replaced
    cancel = threading.Event()
    done: list = []

    def more(_task, out):
        done.append(out[0])
        if len(done) == 2:
            cancel.set()
        return []

    with monkeypatch.context() as patch:
        patch.setattr(pr.multiprocessing, "get_context", _no_start)
        got = list(materials_plan._dispatch_tasks(kept, [(_where, (k,)) for k in range(5)], cancel, more))
    assert [out[0] for _task, out in got] == [0, 1] and len(kept.warnings) == 1
    assert shared._tasks == 0 and shared._batches == 0


def test_dispatch_stops_the_search_s_plans_when_the_pool_answers_for_a_worker_that_ended():
    """The pool answers a task `WorkerDied` (its worker ended): the dispatch raises it, and
    stops the generation's other plans first."""

    class _Lost(_Pool):
        def apply_async(self, fn, args, callback, error_callback):
            self.submitted.append(args[0])
            error_callback(pr.WorkerDied("a worker process ended while this task was out"))

    pool = _Lost()
    with pytest.raises(pr.WorkerDied):
        list(materials_plan.dispatch(pool, _items(3)))
    assert pool.stopped == [7]


def test_a_task_the_workers_accepted_answers_once_when_the_rest_run_here(replaced, monkeypatch):
    """The workers stop taking tasks with one accepted: that one is waited for and answers
    from its worker, the others run here, and no task runs twice."""
    shared, kept = replaced
    here = os.getpid()
    start = shared._start

    def start_once():
        if not shared._sent:  # until a task has been accepted
            return start()
        shared.failed = "no room for a process"
        return None

    monkeypatch.setattr(shared, "_start", start_once)
    got = list(materials_plan._dispatch_tasks(kept, [(_where, (k,)) for k in range(4)]))
    assert sorted(out[0] for _task, out in got) == [0, 1, 2, 3]  # each task once
    ran = dict(out for _task, out in got)
    assert ran[0] != here and [ran[k] for k in (1, 2, 3)] == [here] * 3
    assert len(kept.warnings) == 1 and shared._tasks == 0


def test_a_worker_lost_as_the_first_plan_of_cold_workers_goes_out_is_noticed(replaced, monkeypatch, tmp_path):
    """The workers start with the dispatch's first task. One takes it and ends, and the pool
    has put another in its place, before the dispatch's wait begins: the wait knows the
    processes there were when the task went out, and raises `WorkerDied`."""
    shared, kept = replaced
    handle = kept._pool
    send = handle.apply_async

    def send_and_lose_its_worker(fn, args=(), callback=None, error_callback=None):
        reply = send(fn, args, callback=callback, error_callback=error_callback)
        deadline = time.monotonic() + 30
        while not (tmp_path / "started").exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        victim = int((tmp_path / "started").read_text())
        next(p for p in shared._real._pool if p.pid == victim).kill()
        while victim in pr.worker_pids(handle) or len(pr.worker_pids(handle)) != 2:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        return reply

    monkeypatch.setattr(handle, "apply_async", send_and_lose_its_worker)
    outcome: list = []

    def dispatch() -> None:
        try:
            list(materials_plan._dispatch_tasks(kept, [(_held, (0, str(tmp_path)))]))
        except BaseException as exc:  # noqa: BLE001 — what the dispatch said
            outcome.append(exc)
        else:
            outcome.append(None)

    shared.lease()
    waiting = threading.Thread(target=dispatch, daemon=True)
    waiting.start()
    waiting.join(30)
    (tmp_path / "release").touch()
    assert not waiting.is_alive(), "the dispatch waits for a plan its worker took with it"
    assert isinstance(outcome[0], pr.WorkerDied) and kept.stopped
    shared.unlease()
    assert shared._tasks == 0


def test_plan_optimal_reads_the_held_plans_time_limit_flag():
    key = ("card-00001-5-a-0000-00", ("m",), "m0020", {"objective": "expected"})
    assert materials_plan.plan_optimal(*key) is None
    materials_plan._hold(materials_plan._plan_key(*key), (("stamp",), "plan", True))
    assert materials_plan.plan_optimal(*key) is False
    materials_plan._hold(materials_plan._plan_key(*key), (("stamp",), "plan", False))
    assert materials_plan.plan_optimal(*key) is True


def test_a_system_exit_in_a_plan_is_a_row_note(monkeypatch):
    def boom(*_a, **_k):
        raise SystemExit("missing dumps/board_state.json")

    monkeypatch.setattr(materials_plan, "plan_for", boom)
    out = materials_plan.plan_and_score(
        (1, "card-00001-5-a-0000-00", ("m",), "m0020", None, {"objective": "expected"})
    )
    assert out[1] is None and out[3].startswith("SystemExit")


# ---------------------------------------------------------------- a held plan is never stale
# every file the planner or the bench reads: a refresh that rewrites any of them re-plans
ACCOUNT_FILES = [
    "data/cards.json",
    "data/owned.json",
    "state/collection.json",
    "config.json",
    *(
        f"tools/recon/proxy/dumps/{n}"
        for n in (
            "board_state.json",
            "inventory.json",
            "card_params.json",
            "account_snapshot_main.json",
            "card_level_curve.json",
            "card_caps.json",
            "skilltree.json",
            "master_SkillTreeNode.json",
            "charts.json",
            "skill_ladder.json",
            "master_index.json",
            "master_refetched/SkillTreeNode.db",
            # what the leaf that judges a plan is built from
            "board.json",
            "holodori/main_CharacterLevel.json",
            "holodori/main_Music.json",
            "holodori/main_Poster.json",
        )
    ),
]


def test_every_file_a_plan_is_made_from_is_in_its_stamp(monkeypatch, tmp_path):
    from hbuilder import paths

    monkeypatch.setattr(materials_plan, "_plan_stamp", _REAL_STAMP)
    monkeypatch.setattr(paths, "REPO", tmp_path)
    monkeypatch.setattr(paths, "STATE", tmp_path / "state")
    monkeypatch.setattr(materials_plan, "DUMPS", tmp_path / "tools/recon/proxy/dumps")
    for rel in ACCOUNT_FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("{}", encoding="utf-8")
    before = materials_plan._plan_stamp()
    # what a refresh that read another account writes: of the wallet and of the snapshot, the
    # part a plan reads (`test_refresh_keeps.py` has the parts it does not)
    other = {
        "inventory.json": '{"items": {"item-skill_tree_leader-1": 7}}',
        "account_snapshot_main.json": '{"board_points": [{"point_id": "skill_tree_point-chr-00001"}]}',
    }
    for rel in ACCOUNT_FILES:
        (tmp_path / rel).write_text(other.get(Path(rel).name, '{"moved": 1}'), encoding="utf-8")
        now = materials_plan._plan_stamp()
        assert now != before, f"{rel} is not in the plan's stamp"
        before = now


def _counting_solver(monkeypatch):
    import board_plan_solver

    solved: list = []

    def solve(**k):
        solved.append(k)
        return {"chr-00001": {"nodes": [f"R-{len(solved):03d}"]}}

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda solved_, team: {})
    return solved


def test_a_held_plan_is_planned_again_after_a_refresh(monkeypatch):
    solved = _counting_solver(monkeypatch)
    stamp = ["files as they were"]
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: tuple(stamp))
    first = materials_plan.plan_for(
        "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"}
    )
    assert (
        materials_plan.plan_for(
            "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"}
        )
        is first
        and len(solved) == 1
    )
    stamp[0] = "a refresh rewrote the inventory"
    again = materials_plan.plan_for(
        "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"}
    )
    assert len(solved) == 2 and again is not first
    # nor is the old one served to a row in another member order, or as the plan's flag
    assert (
        materials_plan.held_plan(
            "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0020", {"objective": "expected"}
        )[1]
        is again
    )


def test_a_score_comes_with_its_plan_though_the_files_are_written_while_it_is_solved(monkeypatch):
    solved = _counting_solver(monkeypatch)
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("before", "after")[bool(solved)])
    monkeypatch.setattr(materials_plan, "_joint", lambda *a: None)
    monkeypatch.setattr(materials_plan, "_dealer", lambda *a: None)
    monkeypatch.setattr(materials_plan, "leaf_judge", lambda *a: lambda state, bench: 1.0)
    monkeypatch.setattr(pr, "plan_context", lambda ctx, team_state, bench: ctx)
    monkeypatch.setattr(pr, "evaluate", lambda *a, **k: 7.0)
    team = "card-00001-5-a-0000-00", ("card-00002-5-b-0000-00",), "m0020"
    opts = {"objective": "expected"}
    leaf = SimpleNamespace(connect_cards=None)
    _k, value, state, _why, held = materials_plan.plan_and_score(
        (0, *team, (0,), opts), (leaf, {}, None, None, None)
    )
    assert value == 7.0 and held[1][0] == state == {"chr-00001": {"nodes": ["R-001"]}}
    # it is the plan of the account as it was: nothing asked later is answered with it
    assert materials_plan.held_plan(*team, opts) is None
    materials_plan.remember(*team, opts, held)
    assert materials_plan.held_plan(*team, opts) is None


def _judged(
    level="account", difficulty="EXPERT", auto=False, charts=None, formation=None, power_up=None, **opts_over
):
    import ondemand

    raw = {
        "level": level,
        "bloom": "account",
        "keep_higher": False,
        "sp_training": "account",
        "all_invited": False,
        "no_refund": False,
        "branches": "GBRY",
        "targets": [],
        "boards": "plan",
        "max_points": False,
        "infinite": False,
        "max_resets": None,
        "reset_min_gain": 0.01,
    }
    a = ondemand.parse_assumptions(raw)
    leaf = SimpleNamespace(
        cfg=SimpleNamespace(
            platform="mobile",
            song_auto=auto,
            run_state=SimpleNamespace(combo=0 if auto else None),
            formation=formation,
            member_power_up=power_up,
        )
    )
    return materials_plan.judged_opts(
        {**a.plan_opts("expected"), **opts_over}, a, difficulty, leaf, None, charts
    )


def test_a_change_of_settings_plans_again_and_nothing_else_does(monkeypatch):
    solved = _counting_solver(monkeypatch)
    lead, team = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00", "card-00003-5-c-0000-00"]

    def plan(members=team, song="m0020", **kw):
        return materials_plan.plan_for(lead, members, song, _judged(**kw), judge=lambda *a: 1.0)

    base = plan()
    assert plan() is base and plan(members=team[::-1]) is base and len(solved) == 1
    # every lever that changes the plan or the leaf that picks it: a plan of its own
    for change in (
        {"song": "m0021"},
        {"resources": "infinite"},
        {"branches": "GR"},
        {"max_resets": 0},
        {"level": "max"},
        {"difficulty": "MASTER"},
        {"auto": True},
        # the objective too: a plan made for the Max is never served for the expectation
        {"objective": "max"},
    ):
        n = len(solved)
        assert plan(**change) is not base, change
        assert len(solved) == n + 1, change
        assert solved[-1]["objective"] == change.get("objective", "expected"), change
    assert plan() is base and len(solved) == 9  # the first is still held


def test_the_first_plan_is_its_judges_and_a_caller_without_one_gets_the_latest(monkeypatch):
    solved = _counting_solver(monkeypatch)
    lead, team = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"]
    other = materials_plan.plan_for(lead, team, "m0020", materials_plan.first_opts(_judged()))
    first = materials_plan.plan_for(lead, team, "m0020", materials_plan.first_opts(_judged(level="max")))
    assert first is not other and len(solved) == 2  # another judge's first plan is another plan
    # a judged request is never served the first plan by itself: only a search that kept it
    # for its row holds it under its judge (`remember`), and then that row opens on it
    judged = materials_plan.plan_for(lead, team, "m0020", _judged(), judge=lambda *a: 1.0)
    assert judged is not first and len(solved) == 3
    materials_plan.remember(lead, tuple(team), "m0020", _judged(level="max"), (("stamp",), first, False, {}))
    assert (
        materials_plan.plan_for(lead, team, "m0020", _judged(level="max"), judge=lambda *a: 1.0) is first
        and len(solved) == 3
    )
    # the account board plan for the row on screen (no judge): the team's latest plan
    plain = {k: v for k, v in _judged().items() if k != "judge"}
    assert materials_plan.plan_for(lead, team, "m0020", plain) is first and len(solved) == 3
    assert materials_plan.plan_optimal(lead, team, "m0020", plain) is True


class _ThreadPool:
    """A `RefinePool` whose tasks finish on timers (`delay(item)` seconds), so they complete
    out of order and overlap as real workers do; `log` records each submit and completion."""

    def __init__(self, processes, delay):
        self._pool = self
        self._processes = processes
        self.delay = delay

    def new_generation(self):
        return 1

    def stop_through(self, generation):
        pass

    def apply_async(self, fn, args, callback, error_callback):
        threading.Timer(self.delay(args[0]), lambda: callback(fn(args[0]))).start()


FIRST_OF = {"team": {"chr-00001": {"nodes": ["R-001"], "slots": {}}}, "bench_slots": {}, "counts": {}}


def _pool_task(values, seconds, log=None):
    """A task of a setup for several charts: a first plan worth `values[index]` (None: not funded), a
    second one worth `seconds[index]`, None where the first stays, a text where it fails."""

    def task(item, local=None):
        index, opts = item[0], item[3]
        at = index[1] if isinstance(index, tuple) else index
        if log is not None:
            log.append(("second" if "first" in opts else "first", at))
        if "first" not in opts:
            v = values[at]
            return index, v, None if v is None else {**FIRST_OF, "of": at}, None if v else "no", None
        assert opts["first"] == (values[at], {**FIRST_OF, "of": at})
        v = seconds.get(at)
        if v is None or isinstance(v, str):
            return index, None, None, v, None
        return index, v, {**FIRST_OF, "second": at}, None, None

    return task


def _pool_items(n, **opts):
    return [(k, f"card-0000{k}-5-a", ("m",), {"objective": "expected", **opts}, "charts") for k in range(n)]


def _run(funnel, order=None):
    """Its tasks one at a time, the next one `order(waiting)` picks."""
    waiting = funnel.start()
    while waiting:
        task, item = waiting.pop(order(len(waiting)) if order else 0)
        waiting += funnel.more(task, task(item))
    return funnel


def _second(rows):
    """`plan_cut.SECOND` for a page of `rows` rows."""
    return Cut(rows, plan_cut.SECOND.within, plan_cut.SECOND.most - rows)


def _by_value(k, v):
    return -v, k


def test_the_rows_shown_and_those_near_them_get_a_second_plan(monkeypatch):
    """Two rows shown: the third's first plan is within the margin of the second's, the fourth's is not.
    A row is served on the better of its two plans, so none is worth less than with one."""
    values = [100.0, 99.0, 98.5, 90.0, None]
    log: list = []
    task = _pool_task(values, {0: None, 1: 103.0, 2: 101.0}, log)
    funnel = _run(materials_plan.Funnel(_pool_items(5), task=task, second=Cut(2, 0.01, 10), rank=_by_value))
    assert sorted(k for kind, k in log if kind == "second") == [0, 1, 2]
    assert {k: out[1] for k, out in funnel.got.items()} == {0: 100.0, 1: 103.0, 2: 101.0, 3: 90.0}
    assert "of" in funnel.got[0][2] and "second" in funnel.got[1][2]
    assert funnel.failed == [(4, "no")]
    # every plan made, with the item that asked for it
    assert sorted(item[0] for item, _out in funnel.answers) == [0, 0, 1, 1, 2, 2, 3]


@pytest.mark.parametrize("n", [plan_cut.SECOND.most - 1, plan_cut.SECOND.most + 8])
def test_however_many_teams_are_close_no_more_than_the_limit_get_a_second_plan(n):
    """Teams all within the margin: the best by their first plan get a second one, up to `Cut.most`,
    the rows shown always among them, whichever plan ends first. None left out passes one that got it."""
    import random

    values = [1000.0 + (k * 7) % n / 10 for k in range(n)]
    best = sorted(range(n), key=lambda k: _by_value(k, values[k]))
    most = plan_cut.SECOND.most
    served = set()
    for order in (None, lambda waiting: waiting - 1, random.Random(3).randrange, random.Random(4).randrange):
        log: list = []
        task = _pool_task(values, dict.fromkeys(range(n)), log)
        funnel = _run(
            materials_plan.Funnel(_pool_items(n), task=task, second=plan_cut.SECOND, rank=_by_value),
            order,
        )
        second = [k for kind, k in log if kind == "second"]
        assert sorted(second) == sorted(best[:most])
        assert set(best[: plan_cut.SECOND.first]) <= set(second)
        served.add(tuple(sorted(funnel.got, key=lambda k: _by_value(k, funnel.got[k][1]))))
    assert served == {tuple(best)}


def test_a_second_plan_that_fails_leaves_the_first_and_says_so():
    funnel = _run(
        materials_plan.Funnel(
            _pool_items(2),
            task=_pool_task([5.0, 4.0], {0: "broken"}),
            second=_second(1),
            rank=_by_value,
        )
    )
    assert funnel.got[0][1] == 5.0 and funnel.failed == [(0, "broken")]


def test_a_purchase_from_a_song_s_finished_plan_that_fails_loses_no_team(monkeypatch, caplog):
    _joint_song(monkeypatch, [5.0, 4.0], [9.0, 9.0], [])
    plan = materials_plan.plan_and_score

    def broken(item, local=None):
        return (item[0], None, None, "IllegalPlan: a node", None) if "first" in item[5] else plan(item)

    monkeypatch.setattr(materials_plan, "plan_and_score", broken)
    # the funnel runs the task it was made with
    funnel = _run(materials_plan.Funnel(_song_items(2), rank=_by_value))
    assert set(funnel.started) == funnel.taken == {0, 1}
    assert {k: out[1] for k, out in funnel.got.items()} == {0: 5.0, 1: 4.0}
    assert funnel.failed == [] and materials_plan.partial(why for _k, why in funnel.failed) == {}
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 2 and all(m.endswith(" keeps its first plan: IllegalPlan: a node") for m in said)


def test_a_reset_cap_has_no_second_plan():
    """Its first plan is the whole purchase already."""
    log: list = []
    task = _pool_task([5.0, 4.0], {}, log)
    _run(materials_plan.Funnel(_pool_items(2, max_resets=10), task=task, second=_second(2), rank=_by_value))
    assert log == [("first", 0), ("first", 1)]
    assert materials_plan.second_plan({"max_resets": 0}, 1.0, FIRST_OF) is None


def test_boards_nothing_is_bought_for_have_a_second_plan_that_names_only_the_first():
    """Its first plan is all it asks for: `pool_board.plan_pool` deals that setup's Connect cards again."""
    assert materials_plan.second_plan(None, 5.0, FIRST_OF) == {"first": (5.0, FIRST_OF)}


def _song_items(n, charts=None, **opts):
    return [
        (
            k,
            f"card-0000{k}-5-a",
            ("card-00009-5-b",),
            "m0020",
            charts,
            {"objective": "expected", **opts},
            None,
        )
        for k in range(n)
    ]


def _joint_song(monkeypatch, values, seconds, log):
    """The joint planner's `plan_and_score`: a first plan worth `values[index]`, made again worth `seconds[index]`."""

    def plan(item, local=None):
        sent, opts, carried = item[0], item[5], item[6]
        index = sent[1] if isinstance(sent, tuple) else sent
        log.append(("second" if "first" in opts else "first", index))
        whole = {"chr-00001": {"nodes": ["S-001", "R-001"], "slots": {"S-001": "card-c"}}}
        if "first" in opts:
            assert carried is None and opts["first"] == (values[index], {"team": whole})
            return sent, seconds[index], {}, None, (("stamp",), ({}, {}, whole), False)
        return sent, values[index], {}, None, carried or (("stamp",), ({}, {}, whole), False)

    monkeypatch.setattr(materials_plan, "_joint_plans", _REAL_JOINT_PLANS)
    monkeypatch.setattr(materials_plan, "plan_and_score", plan)


@pytest.mark.parametrize("cap", [None, 10])
def test_the_rows_shown_of_one_song_are_planned_again_from_their_first(monkeypatch, cap):
    """Each is served, and held, on the better of the two; one already served so is not planned again."""
    log: list = []
    values = [100.0 - 10 * k for k in range(8)]
    seconds = [101.0, 89.0, 80.0, 71.0, 60.5, 0.0, 0.0, 0.0]
    _joint_song(monkeypatch, values, seconds, log)
    held: dict = {}
    funnel = materials_plan.Funnel(
        _song_items(8, max_resets=cap),
        rank=_by_value,
        on_plan=lambda out: held.update({out[0]: (out[1], out[4])}),
    )
    _run(funnel)
    assert sorted(k for kind, k in log if kind == "second") == [0, 1, 2, 3, 4]
    want = [101.0, 90.0, 80.0, 71.0, 60.5, 50.0, 40.0, 30.0]
    assert [funnel.got[k][1] for k in range(8)] == want == [held[k][0] for k in range(8)]
    log.clear()
    values[:] = want
    items = [(*it[:6], held[it[0]][1]) for it in _song_items(8, max_resets=cap)]
    seconds[:] = [0.0] * 8
    again = _run(materials_plan.Funnel(items, rank=_by_value))
    assert sorted(k for kind, k in log if kind == "second") == [1, 2]
    assert [again.got[k][1] for k in range(8)] == want


def test_the_rows_close_below_those_shown_are_planned_again_up_to_three(monkeypatch):
    """The sixth to the ninth are within the margin of the fifth: the first three of them get a second plan.
    With the same three and the next one past the margin, only those within it do."""
    log: list = []
    near = [100.0, 99.0, 98.0, 97.0, 96.0, 95.98, 95.97, 95.96, 95.955]
    _joint_song(monkeypatch, near, [0.0] * 5 + [96.5, 0.0, 0.0, 0.0], log)
    funnel = _run(materials_plan.Funnel(_song_items(9), rank=_by_value))
    assert sorted(k for kind, k in log if kind == "second") == list(range(8)) == sorted(funnel.taken)
    assert funnel.got[5][1] == 96.5
    _joint_song(monkeypatch, [*near[:6], 95.9, 95.8, 95.7], [0.0] * 9, log)
    assert _run(materials_plan.Funnel(_song_items(9), rank=_by_value)).taken == set(range(6))


@pytest.mark.parametrize("now, kept", [(("stamp",), True), (("read later",), False), (None, False)])
def test_a_second_plan_is_kept_only_when_it_read_the_account_its_first_was_made_from(monkeypatch, now, kept):
    """Kept for the other processes under the key of the first plan, whose stamp says what it was read from."""
    _joint_song(monkeypatch, [5.0], [9.0], [])
    monkeypatch.setattr(materials_plan, "_leaf_side", lambda *_a: (SimpleNamespace(made_from=now),))
    seen: list = []
    monkeypatch.setattr(
        materials_plan, "_keep_plan", lambda key, _entry, score, _opts, kind: seen.append((key, score, kind))
    )
    funnel = _run(materials_plan.Funnel(_song_items(1), rank=_by_value))
    assert funnel.got[0][1] == 9.0
    _k, leader, members, song, _charts, opts, _held = _song_items(1)[0]
    under = materials_plan._plan_key(leader, members, song, opts)
    assert seen == ([(under, 9.0, materials_plan.AGAIN)] if kept else [])


@pytest.mark.parametrize("screen", [None, Cut(8)], ids=["every team planned", "screened"])
def test_a_song_s_rows_do_not_depend_on_which_plan_ends_first(monkeypatch, screen):
    """A second plan starts while the last first ones run: a row they put out of the cut keeps its first."""
    import random

    dropped = 0
    for trial in range(40):
        rng = random.Random(trial)
        values = [None if rng.random() < 0.1 else float(rng.randint(80, 100)) for _ in range(12)]
        seconds = [(v or 0) + rng.randint(-3, 9) for v in values]

        def played(order, values=values, seconds=seconds):
            log: list = []
            _joint_song(monkeypatch, values, seconds, log)
            held: dict = {}
            funnel = materials_plan.Funnel(
                _song_items(12),
                rank=_by_value,
                on_plan=lambda out: held.update({out[0]: out[1]}),
                screen=screen,
            )
            _run(funnel, order)
            order_of = sorted(funnel.first, key=lambda k: _by_value(k, funnel.first[k][1]))
            cut = materials_plan.SHOWN.pick(order_of, lambda k: funnel.first[k][1])
            assert funnel.pending == 0 and funnel.taken == {order_of[i] for i in cut}
            got = {k: out[1] for k, out in funnel.got.items()}
            assert got == {k: v for k, v in held.items() if v is not None}
            return got, len(funnel.started) - len(funnel.taken)

        runs = [played(None), played(rng.randrange), played(lambda waiting: waiting - 1)]
        assert runs[0][0] == runs[1][0] == runs[2][0], trial
        dropped += sum(n for _got, n in runs)
    assert dropped


def test_a_search_read_for_fewer_rows_plans_no_more_of_them_again(monkeypatch):
    log: list = []
    _joint_song(monkeypatch, [100.0 - k for k in range(8)], [0.0] * 8, log)
    funnel = materials_plan.Funnel(_song_items(8), rank=_by_value, second=materials_plan.shown(3))
    _run(funnel)
    assert sorted(funnel.taken) == sorted(funnel.started) == [0, 1, 2]


def test_a_screened_search_plans_again_from_whole_plans_never_from_the_screen(monkeypatch):
    """The teams the screen leaves out are not bought for again, and the others from the plan they are served
    on, with the options of that plan."""
    log: list = []
    _joint_song(monkeypatch, [100.0 - k for k in range(9)], [0.0] * 9, log)
    funnel = _run(materials_plan.Funnel(_song_items(9), rank=_by_value, screen=Cut(3), second=Cut(3)))
    assert log == [("first", k) for k in range(9)] + [("first", k) for k in range(3)] + [
        ("second", k) for k in range(3)
    ]
    assert funnel.taken == {0, 1, 2} and all("opening" not in it[5] for it in funnel.started.values())


def test_songs_that_share_the_workers_plan_again_only_the_rows_they_serve(monkeypatch):
    """The answers are those of each song alone, which starts second plans it may not serve."""
    values = [float(v) for v in (90, 80, 70, 60, 50, 95, 94, 93, 92, 91)]
    seconds = [v + 1 for v in values]

    def made(songs):
        funnels = [materials_plan.Funnel(_song_items(10), rank=_by_value) for _ in range(songs)]
        materials_plan.run_funnels(_ThreadPool(1, lambda item: 0.0), funnels)
        return funnels

    _joint_song(monkeypatch, values, seconds, [])
    (alone,) = made(1)
    for funnel in made(2):
        assert {k: out[1] for k, out in funnel.got.items()} == {k: out[1] for k, out in alone.got.items()}
        assert set(funnel.started) == funnel.taken == alone.taken < set(alone.started)


@pytest.mark.parametrize("changed", [{"charts": (0, 1)}, {"song_pool": ((("m0020",), 1.0),)}])
def test_a_plan_of_several_charts_is_not_made_again(monkeypatch, changed):
    log: list = []
    _joint_song(monkeypatch, [5.0, 4.0], [9.0, 9.0], log)
    funnel = _run(materials_plan.Funnel(_song_items(2, **changed), rank=_by_value))
    assert log == [("first", 0), ("first", 1)] and not funnel.started


def test_the_answer_does_not_depend_on_which_plan_ends_first():
    import random

    for trial in range(40):
        rng = random.Random(trial)
        n = rng.randint(3, 12)
        values = [None if rng.random() < 0.1 else float(rng.randint(80, 100)) for _ in range(n)]
        seconds = {k: rng.choice([None, 100.0 + rng.randint(0, 9)]) for k in range(n)}
        shown = rng.randint(1, 5)

        def played(order, values=values, seconds=seconds, shown=shown, n=n):
            log: list = []
            task = _pool_task(values, seconds, log)
            funnel = _run(
                materials_plan.Funnel(
                    _pool_items(n),
                    task=task,
                    second=_second(shown),
                    rank=_by_value,
                ),
                order,
            )
            return {k: out[1:] for k, out in sorted(funnel.got.items())}, sorted(log)

        assert played(None) == played(rng.randrange) == played(lambda waiting: waiting - 1), trial


def test_a_row_sure_to_be_shown_gets_its_second_plan_while_the_last_first_ones_run():
    values = [100.0, 90.0, 10.0, 200.0, 150.0, 120.0]
    task = _pool_task(values, {})
    funnel = materials_plan.Funnel(_pool_items(6), task=task, second=_second(4), rank=_by_value)
    items = {it[0]: it for _task, it in funnel.start()}
    follow = [[it[0] for _t, it in funnel.more(task, task(items[k]))] for k in range(6)]
    # after the third, three are out: only row 0 has fewer than four that can still pass it
    assert follow == [[], [], [0], [3], [4], [5]]


def test_a_first_plan_brings_more_teams_and_their_seconds_wait_for_them():
    """`follow`: a second plan starts only once no team still to come can take its place."""
    values = [100.0, 90.0, 95.0]
    log: list = []
    task = _pool_task(values, {}, log)
    items = _pool_items(3)
    left = [items[2]]

    funnel = materials_plan.Funnel(
        items[:2],
        task=task,
        second=_second(1),
        rank=_by_value,
        follow=lambda out: [left.pop()] if out[0] == 1 else [],
        to_come=lambda: len(left),
    )
    _run(funnel)
    assert log == [("first", 0), ("first", 1), ("first", 2), ("second", 0)]


def test_a_second_plan_is_a_plan_of_its_own_wherever_it_is_held():
    opts = {"objective": "expected"}
    again = materials_plan.second_plan(opts, 5.0, FIRST_OF)
    other = materials_plan.second_plan(opts, 6.0, FIRST_OF)
    texts = {materials_plan.opts_text(o) for o in (opts, again, other)}
    assert len(texts) == 3 and materials_plan.opts_text(opts) == json.dumps(opts, sort_keys=True)
    assert materials_plan.opts_text(json.loads(json.dumps(again))) in texts
    held, first = materials_plan._made_from(again)
    assert first is FIRST_OF and "R-001" not in json.dumps(held)
    assert materials_plan._made_from(opts) == (opts, None)


def test_a_second_plan_is_served_only_above_the_first():
    opts = {"objective": "expected"}
    again = materials_plan.second_plan(opts, 5.0, FIRST_OF)
    assert materials_plan.better_than_first(opts, 0.0, FIRST_OF)
    assert materials_plan.better_than_first(again, 5.1, FIRST_OF)
    assert not materials_plan.better_than_first(again, 5.0, FIRST_OF)
    # one bought from tables that is worth as much has more of the account's nodes
    tables = materials_plan.table_opts(again)
    assert materials_plan.better_than_first(tables, 5.0, FIRST_OF)
    assert not materials_plan.better_than_first(tables, 4.9, FIRST_OF)
    # the nodes the request asks for come before the score, as inside each plan
    asked = {**again, "targets": {"chr-00001": {"R-001": "buy"}}}
    without = {**FIRST_OF, "team": {"chr-00001": {"nodes": [], "slots": {}}}}
    assert not materials_plan.better_than_first(asked, 9.0, without)
    assert materials_plan.better_than_first({**asked, "first": (5.0, without)}, 1.0, FIRST_OF)


def test_chart_song_names_every_chart_but_expert():
    assert materials_plan.chart_song("m0365") == "m0365"
    assert materials_plan.chart_song("m0365", "EXPERT") == "m0365"
    assert materials_plan.chart_song("m0365/EXPERT") == "m0365"
    assert materials_plan.chart_song("m0365", "hard") == "m0365/HARD"
    assert materials_plan.chart_song("m0365/HARD", "EXPERT") == "m0365/HARD"
    assert materials_plan.chart_song(None, "HARD") is None


def test_a_hard_plan_never_shares_an_expert_plans_key():
    first = materials_plan.first_opts({"boards": "plan", "judge": '["HARD"]', "objective": "expected"})
    team = ("ldr", ("m1", "m2", "m3", "m4", "m5"))
    expert = materials_plan._plan_key(*team, materials_plan.chart_song("m0365", "EXPERT"), first)
    hard = materials_plan._plan_key(*team, materials_plan.chart_song("m0365", "HARD"), first)
    assert expert != hard


def test_a_plan_for_the_max_is_judged_on_the_all_fire_leaf():
    import dataclasses

    @dataclasses.dataclass(frozen=True)
    class Cfg:
        active_all_fire: bool = False

    @dataclasses.dataclass(frozen=True)
    class Leaf:
        cfg: Cfg

    leaf = Leaf(Cfg())
    # options without an objective are no plan's: refused, never judged as the expectation
    with pytest.raises(KeyError):
        materials_plan.objective_leaf(leaf, {})
    assert materials_plan.objective_leaf(leaf, {"objective": "expected"}) is leaf
    judged = materials_plan.objective_leaf(leaf, {"objective": "max"})
    assert judged.cfg.active_all_fire and not leaf.cfg.active_all_fire
    assert materials_plan.objective_leaf(judged, {"objective": "max"}) is judged


def test_a_screen_plans_in_full_only_the_teams_near_the_rows_read(monkeypatch):
    """A `Funnel` with a `screen`, read for its `first` best rows: a screening plan for every team, then
    plans only for the teams whose screening value is within the share of the last of those."""
    first = [100.0, 99.0, 98.0, 97.5, 90.0, 80.0, 99.5, None]
    # the screen scores lower than a first plan and nearly orders alike; team 7 cannot be funded
    screen = [96.0, 95.0, 94.5, 93.0, 80.0, 70.0, 95.5, None]
    seen: list = []

    def plan(item, local=None):
        (_which, index), opts, carried = item[0], item[5], item[6]
        opening = opts == materials_plan.opening_opts({"objective": "expected"})
        kind = "screen" if opening else "first"
        seen.append((kind, index, carried is not None))
        v = (screen if opening else first)[index]
        whole = {"chr-00001": {"nodes": ["R-001"], "slots": {}}}
        held = (("stamp",), ({"chr": index}, {}, whole), False, {"lv": index})
        why = None if v is not None else materials_plan.UNFUNDED
        return (item[0], v, None, why, held if v is not None else None)

    monkeypatch.setattr(materials_plan, "plan_and_score", plan)
    pool = _ThreadPool(3, lambda item: 0.01)
    planned: list = []
    screened: dict = {}
    items = [
        (
            k,
            f"card-0000{k}-5-a-0000-00",
            ("card-00009-5-b-0000-00",),
            "m0020",
            None,
            {"objective": "expected"},
            None,
        )
        for k in range(8)
    ]
    funnel = materials_plan.Funnel(
        items,
        rank=lambda k, v: (-v, k),
        on_plan=planned.append,
        screen=Cut(2, 0.02, None),
        screened=screened,
    )
    materials_plan.run_funnels(pool, [funnel])
    assert screened == {k: v for k, v in enumerate(screen) if v is not None}
    # the bar is the second best screen (95.5): within 2 % of it are teams 0, 6, 1, 2 (94.5);
    # team 3 (93.0) and the rest get no plan
    assert sorted(r[0] for r in planned) == [0, 1, 2, 6]
    assert funnel.failed == [(7, materials_plan.UNFUNDED)]
    # each first plan is solved once
    assert sorted(s for s in seen if s[0] == "first") == [
        ("first", 0, False),
        ("first", 1, False),
        ("first", 2, False),
        ("first", 6, False),
    ]
    assert sorted(s[1] for s in seen if s[0] == "screen") == list(range(8))


@pytest.mark.parametrize("why", ["RuntimeError: broken", materials_plan.UNFUNDED])
def test_a_team_whose_screening_plan_failed_still_gets_its_first_plan(why):
    """A failure says nothing about the team, so it is planned as if the screen had kept it; one the
    wallet funds no plan for has none, and says so."""
    items = [(k, f"card-0000{k}-5-a", ("card-00009-5-b",), None, None, {}) for k in range(4)]
    funnel = materials_plan.Funnel(items, rank=lambda k, v: (-v, k), screen=Cut(1, 0.02, None))
    screens = funnel.start()
    assert [it[0] for _task, it in screens] == [0, 1, 2, 3]
    answers = {0: (99.0, None), 1: (None, why), 2: (98.5, None), 3: (50.0, None)}
    follow: list = []
    for screen, it in screens:
        value, reason = answers[it[0]]
        follow += funnel.more(screen, (it[0], value, {}, reason, None))
    again = {it[0] for t, it in follow if t is materials_plan.plan_and_score}
    # the bar is the best screen: team 2 is within 2 % of it, team 3 is not
    assert again == ({0, 1, 2} if why != materials_plan.UNFUNDED else {0, 2})
    assert funnel.failed == ([(1, why)] if why == materials_plan.UNFUNDED else [])


def test_an_answer_is_partial_only_when_a_team_was_lost_to_a_failure():
    """What the account cannot pay for, what has no plan and what a cancel stopped are answers."""
    known = [
        f"Suisei: {materials_plan.UNFUNDED}",
        f"m1/HARD card: {materials_plan.NO_BOARD_PLAN}",
        f"Miko: PlanStopped: {materials_plan.CANCELLED}",
    ]
    assert materials_plan.partial([]) == {} == materials_plan.partial(known)
    assert materials_plan.partial([*known, "Subaru: RuntimeError: broken"]) == {"partial": 1}


def test_a_team_whose_own_figures_disagree_is_not_scored_and_not_offered_again():
    """The check fails the same way on every search; a plan that was lost may be there on the next one."""
    never = ["m1/HARD card: the law disagrees with the verified order"]
    never += ["m1/HARD card: the confirmed law belongs to a different physical order"]
    again = ["Suisei: its plan is no longer held", "m1: its plan was not kept"]
    assert materials_plan.partial(never) == {"unscored": 2}
    assert materials_plan.partial(again) == {"partial": 2}
    assert materials_plan.partial(again + never) == {"partial": 2, "unscored": 2}


def test_a_rating_team_dropped_by_a_failed_provisional_plan_is_named(monkeypatch):
    teams = [SimpleNamespace(leader=SimpleNamespace(id=str(i), member=f"m{i}"), members=()) for i in range(4)]
    said = {1: "RuntimeError: broken", 2: materials_plan.UNFUNDED}

    def dispatch(pool, items, cancel):
        for (i, k), *_rest in items:
            yield (i, k), None if i in said else 5.0 - i, {}, said.get(i), None if i in said else ((), ())

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    failed: list = []
    opts = {"objective": "expected"}
    got = materials_plan.screen_rating_teams(None, teams, ("m1/HARD",), opts, sum, 2, None, failed)
    assert got == [0, 3] and failed == ["m1: RuntimeError: broken"]


def test_funnels_run_together_answer_as_each_alone():
    """`run_funnels`: several searches' plans in one dispatch, the tasks interleaved on the same
    workers and each result back in its own funnel -- the answers each funnel gives alone."""
    import random

    rng = random.Random(11)
    sizes = [rng.randint(4, 8) for _ in range(4)]
    tasks = [
        _pool_task(
            [None if rng.random() < 0.15 else float(rng.randint(1, 50)) for _ in range(n)],
            {k: float(rng.randint(51, 60)) for k in range(n)},
        )
        for n in sizes
    ]

    def funnel(which, n):
        return materials_plan.Funnel(_pool_items(n), task=tasks[which], second=_second(2), rank=_by_value)

    alone = []
    for which, n in enumerate(sizes):
        one = funnel(which, n)
        materials_plan.run_funnels(_ThreadPool(2, lambda item: rng.random() * 0.01), [one])
        alone.append({k: out[1:] for k, out in one.got.items()})
    together = [funnel(which, n) for which, n in enumerate(sizes)]
    told: list = []
    materials_plan.run_funnels(
        _ThreadPool(3, lambda item: rng.random() * 0.01),
        together,
        progress=lambda done, total: told.append((done, total)),
    )
    assert [{k: out[1:] for k, out in f.got.items()} for f in together] == alone
    assert any(f.seconds for f in together)
    # one event after each task back, counted up to the tasks known by then; the first plans are
    # known from the start, the candidates as their rows earn them
    assert [done for done, _total in told] == list(range(1, len(told) + 1))
    assert all(total >= done for done, total in told) and told[-1][0] == told[-1][1]
    assert told[0][1] >= sum(sizes) and told[-1][1] > sum(sizes)


def test_a_first_plan_made_for_a_judge_is_no_other_judges(monkeypatch):
    """A first plan depends on its judge, which the planner asks which of two plans to answer. Two
    requests of one team under two leaves (two difficulties here) each get the plan their own
    judge decides, whichever comes first, in this process and carried to a worker."""
    import board_plan_solver

    solved: list = []

    def solve(**k):
        # the planner's settled plan and the plan it was made from, by the caller's judge
        solved.append(k)
        before = {"chr-00001": {"nodes": ["Y-001"]}}
        settled = {"chr-00001": {"nodes": ["G-003"]}}
        return settled if k["judge"](settled) >= k["judge"](before) else before

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda solved_, team: {})
    lead, team = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"]

    def likes(node):
        return lambda state, bench: 2.0 if state["chr-00001"]["nodes"] == [node] else 1.0

    for objective in ("max", "expected"):
        high = materials_plan.first_opts({**_judged(), "objective": objective})
        low = materials_plan.first_opts({**_judged(difficulty="HARD"), "objective": objective})
        assert high != low and "judge" in high, objective

        def nodes(opts, judge):
            return materials_plan.plan_for(lead, team, None, opts, judge=judge)[0]["chr-00001"]["nodes"]

        monkeypatch.setattr(materials_plan, "_PLANS", {})
        del solved[:]
        assert nodes(high, likes("G-003")) == ["G-003"] and len(solved) == 1
        # the plan made for the other judge is neither held for this one nor carried to its worker
        assert materials_plan.held_plan(lead, team, None, low) is None
        assert materials_plan.carried_plan(lead, team, None, low) is None
        warm = nodes(low, likes("Y-001"))
        assert len(solved) == 2
        monkeypatch.setattr(materials_plan, "_PLANS", {})
        assert warm == nodes(low, likes("Y-001")) == ["Y-001"]
        # ... and each judge finds its own plan held
        assert nodes(low, likes("Y-001")) == ["Y-001"] and len(solved) == 3


def test_a_plan_judged_on_a_selection_of_charts_is_no_other_selections(monkeypatch):
    """One setup for every song is planned for ONE chart of the selection and judged on all of
    them. Two selections that share that chart, with the same team and options, are two plans:
    the second, planned after the first in one process, holds what it holds when planned alone,
    and the first's plan is not carried to its worker. The same selection in another order is
    the same plan; a plan with no selection keeps the key it had."""
    import board_plan_solver

    def chart(music):
        return SimpleNamespace(music_id=music, difficulty="EXPERT")

    one = materials_plan.charts_key([chart("m0001"), chart("m0002")])
    other = materials_plan.charts_key([chart("m0001"), chart("m0003")])
    assert one == ["m0001/EXPERT", "m0002/EXPERT"]
    assert materials_plan.charts_key([chart("m0002"), chart("m0001")]) == one
    assert _judged(charts=None) == _judged() and "charts" not in _judged()["judge"]
    solved: list = []

    def solve(**k):
        # two plans the planner cannot tell apart: the caller's judge decides
        solved.append(k)
        this = {"chr-00001": {"nodes": ["G-003"]}}
        that = {"chr-00001": {"nodes": ["Y-001"]}}
        return this if k["judge"](this) >= k["judge"](that) else that

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    monkeypatch.setattr(materials_plan, "bench_from_plan", lambda solved_, team: {})
    lead, team, song = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"], "m0001"

    def likes(node):
        return lambda state, bench: 2.0 if state["chr-00001"]["nodes"] == [node] else 1.0

    def nodes(opts, judge):
        return materials_plan.plan_for(lead, team, song, opts, judge=judge)[0]["chr-00001"]["nodes"]

    for first_only in (True, False):
        a, b = _judged(charts=one), _judged(charts=other)
        assert a != b and {k: v for k, v in a.items() if k != "judge"} == {
            k: v for k, v in b.items() if k != "judge"
        }
        if first_only:
            a, b = materials_plan.first_opts(a), materials_plan.first_opts(b)
        assert a != b
        monkeypatch.setattr(materials_plan, "_PLANS", {})
        del solved[:]
        assert nodes(a, likes("G-003")) == ["G-003"] and len(solved) == 1
        assert materials_plan.held_plan(lead, team, song, b) is None
        assert materials_plan.carried_plan(lead, team, song, b) is None
        warm = nodes(b, likes("Y-001"))
        assert len(solved) == 2
        monkeypatch.setattr(materials_plan, "_PLANS", {})
        assert warm == nodes(b, likes("Y-001")) == ["Y-001"]


def test_a_first_plan_dealt_by_its_judge_is_no_other_judges(monkeypatch):
    """With the exact Connect deal the first plan is held with the cards its judge chose: a
    request another leaf judges -- other card levels here -- gets a plan of its own, in this
    process and in a worker (`carried_plan`), and the same judge gets the held one."""
    solved = _counting_solver(monkeypatch)
    lead, team = "card-00001-5-a-0000-00", ["card-00002-5-b-0000-00"]
    account, maxed = materials_plan.first_opts(_judged()), materials_plan.first_opts(_judged(level="max"))
    assert account["judge"] != maxed["judge"] and account["candidates"] == materials_plan.FIRST
    first = materials_plan.plan_for(lead, team, "m0020", maxed)
    assert materials_plan.carried_plan(lead, team, "m0020", maxed) is not None
    assert materials_plan.held_plan(lead, team, "m0020", account) is None
    assert materials_plan.carried_plan(lead, team, "m0020", account) is None
    assert materials_plan.plan_for(lead, team, "m0020", account) is not first and len(solved) == 2
    assert materials_plan.plan_for(lead, team, "m0020", maxed) is first and len(solved) == 2
    # every lever of the judge: Auto, the chart, and the objective the plan is made for
    for other in (
        _judged(auto=True),
        _judged(difficulty="HARD"),
        {**_judged(level="max"), "objective": "max"},
    ):
        assert materials_plan.carried_plan(lead, team, "m0020", materials_plan.first_opts(other)) is None
