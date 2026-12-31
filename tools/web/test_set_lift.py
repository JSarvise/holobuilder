"""The teams of a Highlight search by Event Points whose setup is planned (`set_lift`), and the rows
served from them (`event_mode._plan_pool_sets`), on made-up quick and planned values."""

from __future__ import annotations

import math
import random
import threading
from types import SimpleNamespace

import event_mode as em
import materials_plan
import numpy as np
import ondemand
import plan_cut
import pool_board
import pytest
import set_lift

from hbuilder.domain import marathon as mar

LEADERS = 40
SETS = [tuple(sorted(random.Random(s).sample(range(12), 5))) for s in range(30)]


def _values(seed: int):
    """`(quick, planned)` of every team: the plan lifts each member's board by her own factor and a leader's
    by a little, a team by about what they add up to, and the quick order says nothing of it."""
    rng = random.Random(seed)
    lead = [rng.uniform(0.96, 1.0) for _ in range(LEADERS)]
    card = [rng.uniform(0.995, 1.02) for _ in range(12)]
    board = [rng.uniform(0.998, 1.004) for _ in range(LEADERS)]
    base = {s: rng.uniform(0.96, 1.0) for s in SETS}
    quick = {(k, s): 2_000_000 * lead[k] * base[s] for k in range(LEADERS) for s in SETS}
    lift = lambda k, s: math.prod(card[m] for m in s) * board[k] * rng.uniform(0.999, 1.001)  # noqa: E731
    return quick, {(k, s): v * lift(k, s) for (k, s), v in quick.items()}


def _run(
    monkeypatch,
    quick,
    planned,
    *,
    workers=16,
    seed=0,
    allowed=None,
    singers=frozenset(),
    handed=200,
    levers=None,
    held=0,
    lift=None,
    second=None,
):
    """`_plan_pool_sets` on a pool of `workers` processes whose plans end in an order `seed` draws:
    `(rows as (leader, members), why the others have no plan, the teams planned in order)`. `held`: how
    many of the best rows are planned whatever the others are worth. `lift`: what a row's second plan is
    worth over its first (None: the first stays), `second` receives the rows that got one."""
    assumptions = ondemand.Assumptions(boards="plan", **(levers or {}))
    reps = [SimpleNamespace(id=f"card-01{k:03d}-5-a", member=f"p{k}") for k in range(12)]
    leaders = [SimpleNamespace(id=f"card-00{k:03d}-5-a", member=f"m{k}") for k in range(LEADERS)]
    at = {c.id: k for k, c in enumerate(reps)}
    objective = lambda v: mar.event_objective(v, objective="event_points")  # noqa: E731
    asked: list = []
    second = [] if second is None else second

    def dispatch(pool, pending, cancel, more, arrivals=(), most=None):
        rng = random.Random(seed)
        waiting, running = list(pending), []
        while waiting or running:
            while waiting and len(running) < workers:
                task, it = waiting.pop(0)
                assert task is pool_board.plan_pool
                running.append(it)
                if "first" not in it[3]:
                    asked.append((it[0][1], *it[1:]))
            it = running.pop(rng.randrange(len(running)))
            value = planned[(int(it[1][7:10]), tuple(at[m] for m in it[2]))]
            if "first" in it[3]:
                second.append(it[0][1])
                value = None if lift is None else value * lift
                why = None
            else:
                why = "the wallet cannot fund a plan for this team"
            out = (
                (it[0], None, None, why, None)
                if value is None
                else (it[0], value, {}, None, pool_board.Settled(("a",), (0, 1), value))
            )
            waiting += more(task, out)
            yield out

    def quick_rows(rows):
        for r in rows:
            r["score"] = quick[(int(r["leader"].id[7:10]), r["members"])]
            r["objective"] = objective(r["score"])

    monkeypatch.setattr(materials_plan, "_dispatch_tasks", dispatch)
    monkeypatch.setattr(materials_plan, "better_than_first", lambda *_a: True)
    best = sorted(quick, key=lambda p: -quick[p])
    rows = [
        {"leader": leaders[k], "members": s, "source": "event_search", "status": "searched"}
        for k, s in best
        if allowed is None or allowed(k, s)
    ]
    heads = {r["members"]: r for r in reversed(rows)}
    rows = [r for n, r in enumerate(rows) if n < handed or heads[r["members"]] is r]
    quick_rows(rows)
    searched = {(r["leader"].id, r["members"]): r["objective"] for r in rows}
    out, failed = em._plan_pool_sets(
        rows,
        reps,
        leaders,
        [(0, 0)] * 12,
        "event_points",
        assumptions,
        SimpleNamespace(
            ctx=SimpleNamespace(charts=(1, 2), cfg=SimpleNamespace(fever_weight=0.0, member_power_up=None))
        ),
        lambda: None,
        (0, 1),
        {},
        quick_rows,
        searched=searched,
        leader_best={c.id: objective(max(quick[k, s] for s in SETS)) for k, c in enumerate(leaders)},
        allowed=allowed,
        progress=lambda done, total: None,
        singers=singers,
        cancel=threading.Event(),
        room=None,
        held=rows[:held],
    )
    assert out == sorted(out, key=lambda r: -r["objective"])
    opts = materials_plan.first_opts(assumptions.plan_opts("expected"))
    assert all(it[3] == opts for it in asked) and {r["source"] for r in out} == {"replanned"}
    team = lambda it: (int(it[1][7:10]), tuple(at[m] for m in it[2]))  # noqa: E731
    numbered = sorted(asked, key=lambda it: it[0])
    assert [it[0] for it in numbered] == list(range(len(asked)))
    return [(int(r["leader"].id[7:10]), r["members"]) for r in out], failed, [team(it) for it in numbered]


@pytest.mark.parametrize("seed", range(4))
def test_the_picks_and_the_rows_do_not_depend_on_which_plan_ends_first(monkeypatch, seed):
    """The same teams planned in the same order, and the same rows, on any number of worker processes and
    whichever of them answers first."""
    quick, planned = _values(seed)
    alone = _run(monkeypatch, quick, planned, workers=1)
    assert len(alone[2]) == len(set(alone[2])) <= set_lift.MOST
    for workers in (3, 16, 64):
        for order in range(3):
            assert _run(monkeypatch, quick, planned, workers=workers, seed=order) == alone


def test_the_picks_are_learnt_from_the_first_plans_alone(monkeypatch):
    """The rows shown get a second plan, after every pick is made: whatever it is worth, the teams planned
    are the same, and only the rows that got one can change place."""
    quick, planned = _values(1)
    plain = _run(monkeypatch, quick, planned)
    for workers in (1, 16):
        second: list = []
        out, _failed, asked = _run(monkeypatch, quick, planned, workers=workers, lift=1.5, second=second)
        assert asked == plain[2] and len(second) >= plan_cut.SECOND.first
        assert {asked[k] for k in second} == set(plain[0][: len(second)]) == set(out[: len(second)])
        assert out[len(second) :] == plain[0][len(second) :]


@pytest.mark.parametrize("handed", [200, 40])
@pytest.mark.parametrize("seed", range(8))
def test_the_best_planned_teams_are_served_wherever_their_quick_values_are(monkeypatch, seed, handed):
    """The best twenty teams of all by their planned values, the sets with one row alone among those the
    search hands on included. MOST plans give them, or teams worth nearly as much where many are."""
    quick, planned = _values(seed)
    true = sorted(planned, key=lambda p: -planned[p])[: set_lift.SHOWN]
    out, failed, _asked = _run(monkeypatch, quick, planned, handed=handed)
    assert not failed and planned[out[set_lift.SHOWN - 1]] > 0.998 * planned[true[-1]]
    monkeypatch.setattr(set_lift, "MOST", 1000)
    out, _failed, asked = _run(monkeypatch, quick, planned, handed=handed)
    assert out[: set_lift.SHOWN] == true and len(asked) < 200
    by_quick = sorted(quick, key=lambda p: -quick[p])
    assert len(set(by_quick[: plan_cut.SEARCHED.first]) & set(true)) < set_lift.SHOWN


def test_the_lift_of_a_set_nothing_is_planned_of_comes_from_its_members():
    """Members lifted 2 % in the teams planned are expected to lift another team, and members who were not
    lifted are not; the same whether the team is known before the plans or added after."""
    up, flat = (0, 1, 2, 3, 4), (5, 6, 7, 8, 9)
    new = {(9, (0, 1, 2, 3, 10)): 1.0, (9, (5, 6, 7, 8, 10)): 1.0}
    after, before = set_lift._Lift(), set_lift._Lift()
    before.add(new)
    for lift in (after, before):
        lift.add([(k, s) for k in range(3) for s in (up, flat)])
        for k in range(3):
            lift.tell((k, up), 1.10)
            lift.tell((k, flat), 1.00)
        lift.add(new)
    high, low = (after.expected()[after.at[p]] for p in new)
    assert 1.05 < high < 1.10 and 0.99 < low < 1.03
    for p in new:
        assert after.expected()[after.at[p]] == pytest.approx(before.expected()[before.at[p]], rel=1e-12)
        assert after.highest()[after.at[p]] == pytest.approx(before.highest()[before.at[p]], rel=1e-12)
    # what a solve of the whole system says
    p, told = next(iter(new)), [(k, s) for k in range(3) for s in (up, flat)]
    share = lambda a, b: (  # noqa: E731
        set_lift.COMMON**2
        + set_lift.LEADER**2 * (a[0] == b[0])
        + set_lift.MEMBER**2 * len({*a[1]} & {*b[1]})
        + set_lift.SET**2 * (a[1] == b[1])
    )
    system = [[share(a, b) + set_lift.REST**2 * (a == b) for b in told] for a in told]
    logs = [math.log(1.10 if s == up else 1.00) for _k, s in told]
    mean = float(np.array([share(p, t) for t in told]) @ np.linalg.solve(np.array(system), np.array(logs)))
    assert after.expected()[after.at[p]] == pytest.approx(math.exp(mean), rel=1e-9)


def test_a_search_none_of_whose_other_teams_can_reach_stops_early(monkeypatch):
    """One set far ahead: once twenty of its teams are planned and no other can reach them, nothing else is."""
    quick, planned = _values(0)
    quick = {(k, s): v * (1.0 if s == SETS[0] else 0.8) for (k, s), v in quick.items()}
    planned = {p: quick[p] * 1.01 for p in quick}
    out, _failed, asked = _run(monkeypatch, quick, planned)
    assert out[: set_lift.SHOWN] == sorted(planned, key=lambda p: -planned[p])[: set_lift.SHOWN]
    assert len(asked) < set_lift.MOST


@pytest.mark.parametrize(
    "levers", [{"max_resets": 3}, {"infinite": True, "branches": "B"}], ids=["materials", "one branch"]
)
def test_every_team_is_planned_under_the_options_asked(monkeypatch, levers):
    """The teams of the first round and the ones after it (`_run` compares each one's options)."""
    plain, asked = (ondemand.Assumptions(boards="plan", **kw).plan_opts("expected") for kw in ({}, levers))
    assert plain != asked
    assert len(_run(monkeypatch, *_values(3), levers=levers)[2]) > set_lift.FIRST


@pytest.mark.parametrize("seed", range(4))
def test_the_teams_held_are_all_planned_and_a_few_more(monkeypatch, seed):
    """Where a plan is slow: every team held, in its order, then the ones the model picks up to MOST_SLOW,
    so no place is worth less than with the teams held alone. The same on any number of processes."""
    quick, planned = _values(seed)
    alone = _run(monkeypatch, quick, planned, held=28, workers=1, levers={"max_resets": 0})
    out, _failed, asked = alone
    best = sorted(quick, key=lambda p: -quick[p])[:28]
    assert asked[:28] == best and len(asked) == len(set(asked)) == set_lift.MOST_SLOW
    before = sorted((planned[p] for p in best), reverse=True)
    after = [planned[p] for p in out]
    assert all(b >= a for a, b in zip(before, after))
    for workers in (3, 16, 64):
        for order in range(3):
            again = _run(
                monkeypatch,
                quick,
                planned,
                held=28,
                workers=workers,
                seed=order,
                levers={"max_resets": 0},
            )
            assert again == alone


@pytest.mark.parametrize("head", [plan_cut.SEARCH_HEAD.first, plan_cut.SEARCHED.first, 50])
def test_the_teams_held_are_the_head_of_the_search_and_its_singers(head):
    singer, other = SimpleNamespace(id="card-00001-5-a"), SimpleNamespace(id="card-00002-5-a")
    rows = [
        {"leader": singer if n >= 30 and n % 5 == 0 else other, "members": (n,), "n": n} for n in range(200)
    ]
    handed = [(r["leader"].id, r["members"]) for r in rows]
    more = [{"leader": other, "members": (-1,), "n": -1}]  # another set's row: never one of them
    held = em._plain_picks(more + rows, handed, [singer], {em._chr_of(singer.id)}, head)
    led = [r["n"] for r in held if r["leader"] is singer]
    assert [r["n"] for r in held if r["leader"] is other] == list(range(min(head, 24)))
    # the 24 best rows of those handed on, then the 4 best singer-led ones after them
    assert led == [30 + 5 * k for k in range(28 - min(head, 24))]


def test_a_leader_the_request_refuses_is_planned_on_no_set(monkeypatch):
    quick, planned = _values(1)
    free = _run(monkeypatch, quick, planned)
    refused = free[0][0]
    out, _failed, asked = _run(monkeypatch, quick, planned, allowed=lambda k, s: (k, s) != refused)
    assert refused not in asked and refused not in out


def test_the_first_round_holds_the_best_singer_led_rows():
    """The best row of each of the best sets, and SINGER_LED rows a singer leads, wherever they are."""
    quick = {(k, s): 100.0 - n - k / 100 for n, s in enumerate(SETS) for k in range(LEADERS)}
    first = set_lift.SetLift(quick, singers={30, 31}).first()
    led = first[-set_lift.SINGER_LED :]
    assert led == [(30, SETS[0]), (31, SETS[0]), (30, SETS[1]), (31, SETS[1])][: set_lift.SINGER_LED]
    assert first[: -set_lift.SINGER_LED] == [(0, s) for s in SETS[: set_lift.FIRST - set_lift.SINGER_LED]]
    # none leads a row: every place goes to a set
    assert set_lift.SetLift(quick).first() == [(0, s) for s in SETS[: set_lift.FIRST]]


def test_a_set_whose_best_team_has_no_plan_is_tried_through_its_next_one(monkeypatch):
    quick, planned = _values(2)
    first = _run(monkeypatch, quick, planned)[2][0]
    out, failed, asked = _run(monkeypatch, quick, {**planned, first: None})
    assert first not in out and len(failed) == 1 and "cannot fund a plan" in failed[0]
    assert any(p[1] == first[1] for p in asked if p != first)
    with pytest.raises(KeyError, match="no team could be planned"):
        _run(monkeypatch, quick, dict.fromkeys(planned))


def test_a_dispatch_queues_what_a_result_brings():
    """`materials_plan.dispatch`'s `more` on a pool of one worker: after the items waiting."""
    pool = SimpleNamespace(_pool=None, ctx=None, _by_id=None, _tree_for=None, _budget_for=None)
    more = lambda out: [(out[0] + 10,), (out[0] + 20,)] if out[0] < 2 else []  # noqa: E731
    got = materials_plan.dispatch(pool, [(0,), (1,), (2,)], None, lambda it, _local: (it[0],), more=more)
    assert [out[0] for out in got] == [0, 1, 2, 10, 20, 11, 21]
