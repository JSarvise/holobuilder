"""The teams planned beside those a search picked (`search_steps.Beside`): which ones, and that they take
nothing from the others. No solver, no pool, no account: the plans are numbers.

    python -m pytest tools/web/test_beside.py
"""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import Future
from types import SimpleNamespace

import materials_plan
import ondemand
import plan_cut
import pytest
import search_steps
from plan_cut import Cut


def test_beside_a_search_the_first_teams_it_did_not_pick_are_taken():
    ranked = [(100.0 - k, 0, (k,)) for k in range(40)]
    picked = [ranked[1], ranked[3]]
    got = search_steps.Beside(ranked, screened=False).pick(picked)
    assert got == [r for r in ranked if r not in picked][: plan_cut.BESIDE_SEARCHED.first]


def test_of_the_screen_s_teams_those_near_the_last_of_the_best_are_taken():
    """The best twenty-four and those within the share of the last of them, but the ones planned already."""
    ranked = [(1000.0 - k, 0, (k,)) for k in range(200)]
    picked = [*ranked[:20], ranked[30]]
    cut = plan_cut.BESIDE_SCREENED
    near = [k for k in range(24, 60) if 1000 - k >= (1000 - 23) * (1 - cut.within)]
    assert near and len(near) < cut.spare
    assert search_steps.Beside(ranked, screened=True).pick(picked) == ranked[20 : near[-1] + 1]
    close = [(1000.0 - k / 100, 0, (k,)) for k in range(200)]
    assert search_steps.Beside(close, screened=True).pick(close[:24]) == close[24 : cut.most]


def test_teams_named_in_a_thread_come_when_they_are_known():
    gate = threading.Event()

    def find():
        gate.wait(10)
        return [(1.0, 0, (1,))]

    slow = search_steps.Beside(find, screened=False)
    assert not slow.named.done()
    gate.set()
    assert slow.pick([]) == [(1.0, 0, (1,))] and slow.named.done()
    assert slow.added == {(0, (1,))}
    assert search_steps.Beside([], screened=True).named.done()


def test_an_error_while_naming_the_teams_is_raised_to_the_search():
    def find():
        raise ondemand.Cancelled

    with pytest.raises(ondemand.Cancelled):
        search_steps.Beside(find, screened=False).pick([])


def _items(rows):
    return [(k, "card-00001-5-a", ("m",), "m0020", None, {"objective": "expected"}, None) for k in rows]


HELD = (("stamp",), ({}, {}, {"c": {"nodes": [], "slots": {}}}), False)


def _played(monkeypatch, values, seconds, first, order=None, late=0, lost=(), **how):
    """A funnel of `first` teams, those from there on beside them, known after `late` answers; its tasks one at a
    time. The teams `lost` have no plan."""

    def plan(item, local=None):
        k, opts = item[0], item[5]
        again, opening = "first" in opts, opts.get("opening")
        if k in lost:
            return k, None, None, "ValueError: no plan", None
        v = seconds[k] if again else values[k] - (0.5 if opening else 0.0)
        return k, v, {}, None, HELD

    monkeypatch.setattr(materials_plan, "plan_and_score", plan)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: True)
    monkeypatch.setattr(materials_plan, "remember", lambda *_a: None)
    more, named = list(range(first, len(values))), Future()
    if more:
        how |= {"beside": lambda: _items(more), "named": named, "to_come": lambda: len(more)}
        if not late:
            named.set_result(None)
    funnel = materials_plan.Funnel(_items(range(first)), rank=lambda k, v: (-v, k), **how)
    waiting, answers = funnel.start(), 0
    while waiting or funnel.coming is not None:
        if funnel.coming is not None and (answers >= late or not waiting):
            waiting += funnel.arrived()
            continue
        task, item = waiting.pop(order(len(waiting)) if order else 0)
        waiting += funnel.more(task, task(item))
        answers += 1
    return funnel


@pytest.mark.parametrize("screen", [None, Cut(3, 0.02, None)])
def test_no_team_is_served_on_less_than_without_those_beside_it(monkeypatch, screen):
    """Whatever the new teams are worth; and the answer is one whichever plan ends first and whenever they come."""
    for trial in range(200):
        rng = random.Random(trial)
        first, more = rng.randint(4, 9), rng.randint(1, 5)
        values = [float(rng.randint(80, 100)) for _ in range(first + more)]
        seconds = [v + rng.randint(-2, 6) for v in values]
        lost = {k for k in range(first + more) if rng.random() < 0.1}
        how = {"screen": screen, "second": Cut(3, 0.005, 2), "lost": lost}
        alone = _played(monkeypatch, values[:first], seconds, first, **how).got
        got = _played(monkeypatch, values, seconds, first, **how).got
        assert all(got[k][1] >= out[1] for k, out in alone.items()), trial
        if screen is None:
            assert set(got) == set(range(first + more)) - lost
        other = _played(monkeypatch, values, seconds, first, rng.randrange, rng.randint(0, first), **how).got
        assert {k: out[1] for k, out in other.items()} == {k: out[1] for k, out in got.items()}, trial


def test_the_second_plans_do_not_wait_for_the_teams_beside(monkeypatch):
    """With one row shown its second plan starts once one first plan is left, whatever is still to come."""
    values = [100.0, 90.0, 80.0, 95.0]
    funnel = materials_plan.Funnel(
        _items(range(3)),
        rank=lambda k, v: (-v, k),
        second=Cut(1),
        beside=lambda: _items([3]),
        named=Future(),
        to_come=lambda: 1,
    )
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: True)
    tasks = {it[0]: task for task, it in funnel.start()}
    after = [funnel.more(tasks[k], (k, values[k], {}, None, HELD)) for k in range(3)]
    assert [[it[0] for _t, it in found] for found in after] == [[], [0], []]
    assert [it[0] for _t, it in funnel.arrived()] == [3] and funnel.coming is None


def test_the_second_plan_of_a_team_beside_does_not_wait_for_every_first_one(monkeypatch):
    """With one row shown, once one first plan is left the best row so far gets its second one."""
    values = [100.0, 105.0, 90.0]
    funnel = materials_plan.Funnel(
        _items([0]), rank=lambda k, v: (-v, k), second=Cut(1), beside=lambda: _items([1, 2])
    )
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: True)
    tasks = {it[0]: task for task, it in funnel.start()}
    after = [funnel.more(tasks[k], (k, values[k], {}, None, HELD)) for k in range(3)]
    assert [[it[0] for _t, it in found] for found in after] == [[0], [1], []]


@pytest.mark.parametrize("screen", [None, Cut(1, 0.5, None)])
def test_a_team_beside_without_a_plan_is_no_gap_of_the_answer(monkeypatch, caplog, screen):
    """The answer without it is whole: only the log says so. One of the search's own is told as ever."""
    with caplog.at_level(logging.WARNING, materials_plan.__name__):
        funnel = _played(monkeypatch, [90.0, 80.0, 85.0, 95.0], [90.0] * 4, 3, lost={1, 3}, screen=screen)
    assert funnel.failed == [(1, "ValueError: no plan")] and set(funnel.got) == {0, 2}
    assert [r.getMessage().split(":")[-1] for r in caplog.records] == [" no plan"]


class _Workers:
    """Four workers, each a thread."""

    _processes = 4

    def __init__(self):
        self.stopped, self.back = [], []
        self._pool = self

    def new_generation(self):
        return 5

    def stop_through(self, generation):
        self.stopped.append(generation)

    def apply_async(self, task, args, callback, error_callback):
        def go():
            out = task(*args)
            self.back.append(out[0])
            callback(out)

        threading.Thread(target=go, daemon=True).start()


def _funnel(monkeypatch, find, rows, seconds=0.0):
    """A funnel of `rows` whose plans take so long, and the teams `find` names beside them."""

    def plan(item):
        time.sleep(seconds)
        return item[0], 100.0, {}, None, HELD

    monkeypatch.setattr(materials_plan, "plan_and_score", plan)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: False)
    beside = search_steps.Beside(find, screened=False)
    return materials_plan.Funnel(
        _items(range(rows)),
        rank=lambda k, v: (-v, k),
        beside=lambda: _items(range(100, 100 + len(beside.pick([])))),
        named=beside.named,
        to_come=lambda: beside.cut.most,
    )


def test_an_error_while_naming_the_teams_stops_the_plans_that_are_out(monkeypatch):
    def find():
        time.sleep(0.05)
        raise ValueError("a bug")

    pool = _Workers()
    with pytest.raises(ValueError, match="a bug"):
        materials_plan.run_funnels(pool, [_funnel(monkeypatch, find, 8, seconds=0.3)])
    assert pool.stopped == [5] and not pool.back


@pytest.mark.parametrize("workers", [True, False])
def test_a_cancel_does_not_wait_for_the_teams_to_be_named(monkeypatch, workers):
    """Every plan is back and only the teams are missing: the search ends without them."""
    gate, cancel = threading.Event(), threading.Event()
    pool = _Workers()
    if not workers:
        monkeypatch.setattr(pool, "_pool", None)
        for name in ("ctx", "_by_id", "_tree_for", "_budget_for"):
            setattr(pool, name, None)
    funnel = _funnel(monkeypatch, lambda: gate.wait(20) and [], 3)
    if not workers:
        plan = materials_plan.plan_and_score
        funnel.task = lambda item, _local: plan(item)
        funnel.second = None
    threading.Timer(0.3, cancel.set).start()
    began = time.monotonic()
    materials_plan.run_funnels(pool, [funnel], cancel)
    assert time.monotonic() - began < 5 and len(funnel.first) == 3 and not funnel.named.done()
    gate.set()


def test_a_search_whose_teams_are_not_named_yet_holds_back_no_other(monkeypatch):
    """Two searches share the workers: the plans of the second one follow each other while the first waits."""
    gate, ran = threading.Event(), []

    def find():
        gate.wait(20)
        return [(1.0, 0, (1,))]

    slow = _funnel(monkeypatch, find, 1)
    chain = materials_plan.Funnel(
        _items([0]), rank=lambda k, v: (-v, k), follow=lambda out: _items([out[0] + 1]) if out[0] < 9 else []
    )

    def told(done, _total):
        ran.append(done)
        if len(chain.first) == 10:
            gate.set()

    materials_plan.run_funnels(_Workers(), [slow, chain], None, told)
    assert gate.is_set() and set(slow.first) == {0, 100} and len(ran) == 12


def test_one_process_waits_for_the_teams_named_after_its_last_plan(monkeypatch):
    gate = threading.Event()
    pool = SimpleNamespace(_pool=None, ctx=None, _by_id=None, _tree_for=None, _budget_for=None)
    funnel = _funnel(monkeypatch, lambda: gate.wait(20) and [(1.0, 0, (1,))], 2)
    funnel.task, funnel.second = lambda item, _local: (item[0], 100.0, {}, None, HELD), None
    materials_plan.run_funnels(pool, [funnel], None, lambda done, _total: done == 2 and gate.set())
    assert set(funnel.first) == {0, 1, 100}


def test_new_worker_processes_while_only_the_names_are_missing_end_no_search(monkeypatch):
    """With no plan out no answer can be lost: the processes may be others when the names come."""
    from hbuilder.solver import parallel_refine

    gate, processes = threading.Event(), [1]

    def told(_done, _total):
        processes[0] = 2
        threading.Timer(1.0, gate.set).start()  # past one look at the processes

    monkeypatch.setattr(parallel_refine, "worker_pids", lambda _workers: frozenset(processes))
    funnel = _funnel(monkeypatch, lambda: gate.wait(20) and [(1.0, 0, (1,))], 1)
    pool = _Workers()
    materials_plan.run_funnels(pool, [funnel], None, told)
    assert set(funnel.first) == {0, 100} and not pool.stopped


def test_names_that_bring_no_team_leave_the_progress_at_its_end(monkeypatch):
    told: list = []
    funnel = materials_plan.Funnel(
        _items(range(2)),
        rank=lambda k, v: (-v, k),
        progress=lambda *at: told.append(at),
        beside=lambda: [],
        named=Future(),
        to_come=lambda: 6,
    )
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda opts, song: False)
    for task, item in funnel.start():
        assert not funnel.more(task, (item[0], 100.0, {}, None, HELD))
    assert told[-1] == (2, 8) and not funnel.arrived() and told[-1] == (2, 2)


# --- what each search asks for -------------------------------------------------------------------------------
CAPPED = {"boards": "plan", "max_resets": 10}


def _score(monkeypatch, named=()):
    """`(engine, asked)`: a Score engine of eight cards whose one leader has fifty-six teams, planned at what they
    are worth to the search but for the teams `named` (member positions), which the screen names beside its own and
    which are worth more. `asked`: how `TeamScreen.beside` was."""
    from itertools import combinations

    from test_ondemand import _fake_engine

    from hbuilder.domain import team as team_mod

    eng, _calls = _fake_engine(n_cards=8)
    asked: list = []
    plain = eng.pool.batch_score

    def batch_score(teams, chart_indices=None, refine_activation=None, **kw):
        values = plain(teams, chart_indices)
        return [(v, v) for v in values] if refine_activation == "lens_both" else values

    def ids(s):
        return tuple(eng.reps[i].id for i in s)

    def beside(self, chart, near, filters=None, **how):
        asked.append(SimpleNamespace(near=near, filters=filters, **how))
        return [(1e9 - k, eng.reps[0].id, ids(s)) for k, s in enumerate(named)]

    def search(pool, leaders, score_pairs, seeds=(), **_kw):
        eng.seeds.append([(leaders[li].id, tuple(pool[i].id for i in s)) for li, s in seeds])
        pairs = [(0, s) for s in combinations(range(len(pool)), 5)]
        ranked = sorted(zip(score_pairs(pairs), pairs), key=lambda r: (-r[0], r[1]))
        return {"ranking": [(v, li, s) for v, (li, s) in ranked], "stats": {}}

    def plan(item, _local=None):
        k, leader, members = item[:3]
        got = SimpleNamespace(members=[eng.by_id[m] for m in members], leader=eng.by_id[leader])
        eng.planned[-1].add(members)
        return k, plain([got])[0] + (1e6 if members in map(ids, named) else 0.0), {}, None, HELD

    def ceilings(_self, served, *_a, **_kw):
        for row in served:
            row["song_max"] = row["best"]

    eng.seeds, eng.planned = [], []
    eng.pool.batch_score, eng.pool._pool, eng.pool.ctx = batch_score, None, None
    eng.pool.new_generation = lambda: 1
    eng.pool._by_id = eng.pool._tree_for = eng.pool._budget_for = None
    monkeypatch.setattr(ondemand.TeamScreen, "beside", beside)
    monkeypatch.setattr(ondemand.joint_search, "search", search)
    monkeypatch.setattr(ondemand.Engine, "_judged_opts", lambda *_a, **_kw: {"objective": "expected"})
    monkeypatch.setattr(ondemand.Engine, "_ceilings", ceilings)
    monkeypatch.setattr(materials_plan, "plan_and_score", plan)
    monkeypatch.setattr(materials_plan, "carried_plan", lambda *_a: None)
    monkeypatch.setattr(materials_plan, "remember", lambda *_a: None)
    monkeypatch.setattr(materials_plan, "_joint_plans", lambda *_a: False)
    monkeypatch.setattr(team_mod, "Team", SimpleNamespace)

    def ask(objective="expected", resets=True, **how):
        eng.assumptions = ondemand.parse_assumptions(CAPPED if resets else {"boards": "plan"})
        eng.planned.append(set())
        filters = how.pop("filters", ondemand.Filters(leader_card=eng.reps[0].id))
        return eng.search("m0002", filters, objective=objective, top=50, **how)

    eng.ask, eng.ids = ask, ids
    return eng, asked


# the last teams of the search's order, which it does not plan
PASSED = [(0, 1, 2, 3, 4), (0, 1, 2, 3, 5)]


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_a_score_search_asks_for_the_teams_beside_with_its_own_request(monkeypatch, objective):
    """By the score it is ranked by, under its filters, from its best teams."""
    eng, asked = _score(monkeypatch, PASSED)
    filters = ondemand.Filters(leader_card=eng.reps[0].id, exclude=(eng.reps[7].id,))
    got = eng.ask(objective, filters=filters)
    (how,) = asked
    assert how.by_max is (objective == "max") and how.filters == filters
    assert how.assumptions is eng.assumptions
    # seven cards make twenty-one teams, planned already: nothing is planned twice
    assert len(eng.planned[0]) == 21 == len(got["ranking"])
    assert {leader for leader, _members in how.near} == {eng.reps[0].id}
    assert {members for _leader, members in how.near} == eng.planned[0]
    eng.ask(objective)
    assert set(map(eng.ids, PASSED)) <= eng.planned[1]


@pytest.mark.parametrize("named", [PASSED, []], ids=["some", "none"])
def test_the_next_request_starts_from_the_search_s_own_teams(monkeypatch, named):
    """Its seeds are the best of the teams the search picked, in their order: those it would leave without the ones
    planned beside them, however good those are. So a repeated request is one answer."""
    eng, _asked = _score(monkeypatch, named)
    answers = [eng.ask() for _ in range(3)]
    listed = [tuple(sorted(r["members"])) for r in answers[0]["ranking"]]
    assert listed[: len(named)] == [eng.ids(s) for s in named]
    first, second, third = eng.seeds
    assert not first and len(second) == ondemand.HINTS and second == third
    assert [team for _leader, team in second] == listed[len(named) :][: ondemand.HINTS]
    assert answers[1]["ranking"] == answers[2]["ranking"]


@pytest.mark.parametrize("extras", [True, False])
def test_teams_of_the_screen_are_cut_as_the_screen_s(monkeypatch, extras):
    """Of the teams the screen proposes, those near the last of the best are planned too (`BESIDE_SCREENED`), and
    no other screen is asked; none for a caller that wants the search's own answer."""
    from itertools import combinations

    monkeypatch.setattr(plan_cut, "SCREENED", Cut(56))
    eng, asked = _score(monkeypatch)
    sets = [eng.ids(s) for s in combinations(range(8), 5)]
    proposed = [(1e6 - (k if k < 40 else 1e5), eng.reps[0].id, s) for k, s in enumerate(sets)]
    monkeypatch.setattr(ondemand.TeamScreen, "screen", lambda *_a, **_kw: {"m0002": proposed})
    eng.ask("max", resets=False, screened=True, extras=extras)
    assert not asked and eng.planned[0] == set(sets[:40] if extras else sets[:24])


def test_a_leader_and_four_cards_name_no_whole_team():
    assert search_steps.one_team("L", "abcde")
    assert not search_steps.one_team("L", "abcd") and not search_steps.one_team("L", "aabcd")
    assert not search_steps.one_team("LM", "abcde")


def test_no_team_is_named_beside_a_search_that_wants_its_own_answer_or_has_one_team(monkeypatch):
    """Challenge Live's (`extras`), whose next steps follow from each answer, and a request of a whole team."""
    eng, asked = _score(monkeypatch, PASSED)
    eng.ask(extras=False)
    assert not asked and len(eng.planned[0]) == plan_cut.SEARCHED.first
    whole = ondemand.Filters(leader_card=eng.reps[0].id, require=eng.ids((0, 1, 2, 3, 4)))
    monkeypatch.setattr(
        ondemand.joint_search,
        "search",
        lambda pool, leaders, score_pairs, **_kw: {
            "ranking": [(score_pairs([(0, (0, 1, 2, 3, 4))])[0], 0, (0, 1, 2, 3, 4))],
            "stats": {},
        },
    )
    assert len(eng.ask(filters=whole)["ranking"]) == 1 and not asked


@pytest.mark.parametrize(
    "objective, by_max", [("event_song", False), ("event_song", True), ("event_points", False)]
)
def test_the_event_s_part_is_asked_with_its_own_bonus(objective, by_max):
    """`event_mode._beside`: the song bonus of the cards, or their share of the Event Pt; the rows by what they are
    worth with it."""
    import event_mode as em

    asked: list = []
    reps = [SimpleNamespace(id=f"card-{k}") for k in range(7)]
    bonus = [(0, 0)] * 5 + [(200, 100), (0, 0)]  # live, song
    near = [{"leader": reps[0], "members": (0, 1, 2, 3, 4)}]
    plain, better = tuple(c.id for c in reps[:5]), tuple(c.id for c in reps[1:6])

    def beside(chart, teams, filters, **how):
        asked.append((chart, teams, filters, how))
        return [(1_010_000.0, "card-0", plain), (1_000_000.0, "card-6", better)]

    screen = SimpleNamespace(reps=reps, beside=beside)
    rows = em._beside(screen, "chart", near, "filters", bonus, objective, None, by_max=by_max)
    ((chart, teams, filters, how),) = asked
    assert (chart, teams, filters, how["by_max"]) == ("chart", [("card-0", plain)], "filters", by_max)
    song = objective == "event_song"
    assert how["bonus"] == ({c.id: 0.1 if k == 5 else 0.0 for k, c in enumerate(reps)} if song else None)
    assert how["points"] == (None if song else (em.POINTS_PLUS, [0.0] * 5 + [0.2, 0.0]))
    assert [r["leader"].id for r in rows] == ["card-6", "card-0"]
    assert [(r["live_permil"], r["song_permil"]) for r in rows] == [(200, 100), (0, 0)]


def test_the_screens_part_is_asked_under_the_leaders_of_the_best_teams(monkeypatch):
    """`TeamScreen.beside`: the search's own best teams and the screen's, each once, by the value asked."""
    cards = [SimpleNamespace(id=f"card-{k}") for k in range(8)]
    screen = ondemand.TeamScreen(
        "account", ondemand.Assumptions(boards="plan"), ("mobile", False, 0.0), cards, None, 2
    )
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    asked = {}
    import team_expected
    import team_screen

    def screened(self, charts, filters, a, objective, keep, *_rest, **how):
        asked.update(how, keep=keep, objective=objective)
        return {None: [team_screen.Proposal(9.0, 0, (1, 2)), team_screen.Proposal(8.0, 0, (3, 4))]}

    def ordered(account, chart, teams, threads=1):
        made = [team_screen.Proposal(float(sum(t.members)), t.leader, t.members) for t in teams]
        return sorted(made, key=lambda p: -p.value)

    monkeypatch.setattr(ondemand.TeamScreen, "_screened_teams", screened)
    monkeypatch.setattr(ondemand.TeamScreen, "_screen_tables", lambda *_a: None)
    monkeypatch.setattr(team_expected, "reads", lambda reps: True)
    monkeypatch.setattr(team_expected, "ordered", ordered)
    monkeypatch.setattr(team_screen, "ordered", ordered)
    near = [("card-0", ("card-2", "card-1")), ("card-5", ("card-7", "card-6"))]
    for by_max in (False, True):
        got = screen.beside("chart", near, by_max=by_max)
        assert got == [
            (13.0, "card-5", ("card-6", "card-7")),
            (7.0, "card-0", ("card-3", "card-4")),
            (3.0, "card-0", ("card-1", "card-2")),
        ]
    assert asked["under"] == {"card-0", "card-5"} and asked["objective"] == "max"
    # a Multi Live has no tables
    screen.play = ("mobile", False, 1.0)
    assert screen.beside("chart", near, by_max=True) == []
