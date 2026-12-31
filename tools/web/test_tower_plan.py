"""The HTTP route adapter uses the stage law and keeps the account setup across plays."""

import threading
from types import SimpleNamespace

import pytest
import tower_mode
import tower_plan as plan
from hbweb import about, jobs, router, tower

from hbuilder.domain.live_tower import Stage, Tower


def example(monkeypatch, **body):
    stages = tuple(Stage("t", n, ("m",), n * 100, unit_b=500, must_play=n == 3) for n in range(1, 5))
    target = Tower("t", "PERMANENT", stages=stages)
    monkeypatch.setattr(tower, "towers", lambda: [target])
    monkeypatch.setattr(tower, "_missions", lambda: [])
    monkeypatch.setattr(tower, "_charts", lambda s, _, **kw: {"m": ["m/HARD"]})
    return plan.parse({"cleared": 0, "to": 3, **body})


def scored(opts, number, chance=1, eligible=True, leader="leader", maximum=999):
    stage = opts["tower"].stage(number)
    run = tower_mode.StageRun(opts["tower"], stage, opts["min_chance"])
    row = {
        "song": "m",
        "difficulty": "HARD",
        "leader": leader,
        "members": ["member"],
        "tower": {
            "chance": chance,
            "exact": True,
            "can_start": eligible,
            "permil": 0,
            "ahead": [
                {"number": s.number, "clear_score": s.clear_score, "chance": chance} for s in run.ahead
            ],
            "score": {"floor": 0, "p10": 0, "expected": maximum, "max": maximum},
            "unit": {"base": 300, "total": 300},
        },
    }
    run.rows[leader] = row
    return run


def test_route_request(monkeypatch):
    opts = example(monkeypatch)
    assert plan.shown(opts) == dict(tower="t", cleared=0, to=3, skips="none", rewards=False, min_chance=0.9)
    assert "/api/tower/route" in router.POST_ROUTES
    assert "route" in tower.supported_jobs()
    assert example(monkeypatch, assumptions={"boards": "plan"})["assumptions"].boards == "plan"
    with pytest.raises(ValueError, match="whole number"):
        example(monkeypatch, cleared=False)
    with pytest.raises(ValueError, match="does not report"):
        example(monkeypatch, cleared=None)


def test_upgraded_routes_use_their_own_verified_teams_and_laws_from_the_first_stage(monkeypatch):
    levers = {"level": "max", "bloom": 5, "sp_training": 4, "keep_higher": True}
    actual = example(monkeypatch, cleared=1)
    upgraded = example(monkeypatch, cleared=1, assumptions=levers)
    monkeypatch.setattr(plan.ondemand, "account_key", lambda _: "cards-test")

    def book(opts):
        return plan._book(
            "cards-test",
            opts["tower"],
            opts["filters"].key(),
            opts["play"],
            opts["max_level"],
            opts["min_chance"],
            opts["assumptions"].key(),
        )

    held = book(actual)
    funded = book(upgraded)
    assert funded is not held
    for changes in ({"level": 1}, {"bloom": 1}, {"sp_training": 1}, {"keep_higher": False}):
        assert book(example(monkeypatch, cleared=1, assumptions={**levers, **changes})) is not funded
    assert (
        tower.as_they_are(example(monkeypatch, assumptions={**levers, "boards": "plan"})["assumptions"])
        == upgraded["assumptions"]
    )
    for opts, leader in ((actual, "captured"), (upgraded, "upgraded")):
        current = book(opts)
        for s in opts["stages"]:
            run = current.runs[s.number] = scored(opts, s.number, leader=leader)
            run.rows[leader]["assumptions"] = {k: getattr(opts["assumptions"], k) for k in levers}
    event = threading.Event()
    got = []

    def receive(e):
        if e["type"] == "partial":
            got.append(e["payload"])
            event.set()

    with pytest.raises(plan.ondemand.Cancelled):
        plan.search(
            upgraded, receive, event, engine_for=lambda _: pytest.fail("the matching rows are cached")
        )
    (answer,) = got
    (route,) = answer["routes"]
    assert [s["row"]["leader"] for s in route["steps"]] == ["upgraded", "upgraded"]
    assert all(s["row"]["assumptions"] == levers for s in route["steps"])
    assert "Raising cards is not counted in the cost." in answer["assumptions"]
    assert route["cost"]["hologold"] == route["cost"]["resets"] == 0


def test_route_replan_and_skips_share_rows(monkeypatch):
    opts = example(monkeypatch)
    book = plan.Book(runs={n: scored(opts, n, leader="second" if n == 3 else "first") for n in range(1, 4)})
    event = threading.Event()

    def solve(opts):
        ans, _ = plan._answer(opts, book, event)
        (route,) = ans["routes"]
        return route

    route = solve(opts)
    assert [s["same_setup"] for s in route["steps"]] == [False, True, False]
    assert route["cost"]["team_changes"] == 1
    assert route["finish_by"][3] == 1
    assert [s["clears"] for s in solve({**opts, "skips": "by_target"})["steps"]] == [[1, 2], [3, 4]]
    resumed = solve(example(monkeypatch, cleared=2))
    assert resumed["cost"]["team_changes"] == 0
    assert resumed["steps"][0]["stage"] == 3


def test_reorder_keeps_the_team_and_its_stage_specific_slot_order(monkeypatch):
    opts = example(monkeypatch)
    book = plan.Book(runs={n: scored(opts, n) for n in range(1, 4)})
    for n, run in book.runs.items():
        run.rows["leader"]["members"] = ["a", "b"] if n == 1 else ["b", "a"]
    (route,) = plan._answer(opts, book, threading.Event())[0]["routes"]
    assert route["cost"]["team_changes"] == 0
    assert [(s["same_setup"], s["reorder"]) for s in route["steps"]] == [
        (False, False),
        (False, True),
        (True, False),
    ]
    assert route["steps"][1]["row"]["members"] == ["b", "a"]


@pytest.mark.parametrize(
    ("chance", "eligible", "maximum", "reason"),
    [
        (0, False, 999, "short of 500 by 200"),
        (0, True, 250, "target is 300"),
        (0.8, True, 999, "80.00%"),
    ],
)
def test_unreachable_and_search_focus(monkeypatch, chance, eligible, maximum, reason):
    opts = example(monkeypatch, cleared=2)
    book = plan.Book(runs={3: scored(opts, 3, chance, eligible, maximum=maximum)})
    payload, missing = plan._answer(opts, book, threading.Event())
    assert payload["routes"] == []
    assert reason in payload["reason"]
    assert plan._focus(opts, book, payload, missing).number == 3
    book.searched.add(3)
    assert plan._focus(opts, book, payload, missing) is None


def test_http_job_uses_route_runner_for_both_board_modes(monkeypatch):
    example(monkeypatch)
    answers = []
    launched = []

    def launch(runner, opts, name):
        launched.append((runner, opts))
        return jobs.Job("route-id")

    monkeypatch.setattr(jobs, "launch", launch)
    body = {"cleared": 1, "to": 2}
    handler = SimpleNamespace(read_json_body=lambda: body, reply_json=lambda *a: answers.append(a))
    router.POST_ROUTES["/api/tower/route"](handler)
    assert launched[0][0] is plan.run_job
    assert answers[0] == (
        202,
        {"job_id": "route-id", "account": about.account_stamp(), "opts": plan.shown(launched[0][1])},
    )
    body["assumptions"] = {"boards": "plan"}
    router.POST_ROUTES["/api/tower/route"](handler)
    assert answers[-1][0] == 202
    assert len(launched) == 2
    assert launched[-1][1]["assumptions"].boards == "plan"


def test_searching_a_second_gap_can_still_supply_a_team_for_the_first(monkeypatch):
    opts = example(monkeypatch)
    book = plan.Book(runs={1: scored(opts, 1, 0.8), 2: scored(opts, 2, 0.3), 3: scored(opts, 3)})
    answer, missing = plan._answer(opts, book, threading.Event())
    assert plan._focus(opts, book, answer, missing).number == 2
    book.searched.add(2)
    assert plan._focus(opts, book, answer, missing).number == 1


def test_cached_route_survives_cancel_before_leasing_workers(monkeypatch):
    opts = example(monkeypatch)
    monkeypatch.setattr(plan.ondemand, "account_key", lambda _: "cached-route-test")
    book = plan._book(
        "cached-route-test",
        opts["tower"],
        opts["filters"].key(),
        opts["play"],
        None,
        0.9,
        opts["assumptions"].key(),
    )
    book.runs = {n: scored(opts, n) for n in range(1, 4)}
    events = []
    cancel = threading.Event()

    def emit(event):
        events.append(event)
        if event["type"] == "partial":
            cancel.set()

    with pytest.raises(plan.ondemand.Cancelled):
        plan.search(
            opts, emit, cancel, engine_for=lambda _: pytest.fail("the cached route was already returned")
        )
    assert events[0]["payload"]["routes"][0]["expected_plays"] == 3
    assert book.lock.acquire(blocking=False)
    book.lock.release()


def test_worker_release_failure_does_not_lock_out_the_next_route(monkeypatch):
    opts = example(monkeypatch, cleared=2)
    monkeypatch.setattr(plan.ondemand, "account_key", lambda _: "released-pool")
    book = plan._book(
        "released-pool",
        opts["tower"],
        opts["filters"].key(),
        opts["play"],
        None,
        0.9,
        opts["assumptions"].key(),
    )
    book.runs[3] = scored(opts, 3)
    book.teams["leader", ("member",)] = book.runs[3].rows["leader"]
    monkeypatch.setattr(plan, "_score", lambda *a, **kw: None)

    def release():
        raise RuntimeError("worker unavailable")

    with pytest.raises(RuntimeError, match="worker unavailable"):
        plan.search(
            opts, lambda _: None, threading.Event(), engine_for=lambda _: SimpleNamespace(release=release)
        )
    assert book.lock.acquire(blocking=False)
    book.lock.release()


def test_focused_search_stops_when_it_supplies_missing_continuation(monkeypatch):
    opts = example(monkeypatch, cleared=2)
    stage = opts["stages"][0]
    book = plan.Book(runs={3: scored(opts, 3, 0)})

    def stage_search(run, charts, filters, assumptions, *, engine, emit, cancel):
        run.rows.update(scored(opts, 3, leader="winner").rows)
        emit({"type": "partial", "payload": {"ranking": list(run.rows.values())}})
        pytest.fail("the route already has the team it needed")

    monkeypatch.setattr(tower_mode, "run_stage", stage_search)
    updates, released = [], []
    plan._refine(
        opts,
        book,
        stage,
        lambda _: SimpleNamespace(release=lambda: released.append(1)),
        lambda _: None,
        threading.Event(),
        lambda: updates.append(1),
        True,
    )
    assert updates == released == [1]
    assert 3 not in book.searched
    assert book.teams
    assert plan._answer(opts, book, threading.Event())[0]["routes"]


def _pending_row(opts, n, chance, leader="leader"):
    run = scored(opts, n, chance, leader=leader)
    row = run.rows.pop(leader)
    row.update(assumptions={"boards": "as_is"}, objective="expected")
    key = tower_mode.row_key(row)
    run.rows[key] = row
    run.work[key] = ("m/HARD", row, None, ("expected",))
    return run, key


def test_a_less_likely_landing_requires_its_fine_law(monkeypatch):
    opts = example(monkeypatch, skips="by_target")
    first = scored(opts, 1)
    for ahead in first.rows["leader"]["tower"]["ahead"]:
        ahead["chance"] = 0.9
    second, key = _pending_row(opts, 2, 0.95)
    book = plan.Book(runs={1: first, 2: second, 3: scored(opts, 3)})
    pending = set()
    trial, _ = plan._answer(opts, book, threading.Event(), pending=pending)
    assert [s["stage"] for s in trial["routes"][0]["steps"]] == [1, 3]
    assert pending == {(2, key)}
    confirmed, _ = plan._answer(opts, book, threading.Event(), fine_only=True)
    assert not confirmed["routes"]


def test_missing_route_only_refines_reported_chances_and_the_active_search(monkeypatch):
    opts = example(monkeypatch)
    passing, k1 = _pending_row(opts, 1, 0.97)
    chance_gap, k2 = _pending_row(opts, 2, 0.7)
    score_gap, k3 = _pending_row(opts, 3, 0.0)
    score_gap.rows[k3]["tower"]["score"]["max"] = 299
    book = plan.Book(runs={1: passing, 2: chance_gap, 3: score_gap})
    for active, expected in [(None, {(2, k2)}), (1, {(1, k1), (2, k2)})]:
        pending = set()
        answer, gaps = plan._answer(opts, book, threading.Event(), pending=pending, verify_stage=active)
        assert not answer["routes"] and set(gaps) == {2, 3}
        assert pending == expected


def test_only_fine_chances_are_published_after_the_winner_changes(monkeypatch):
    opts = example(monkeypatch, cleared=2)
    monkeypatch.setattr(plan.ondemand, "account_key", lambda _: "recheck-winner")
    first, key1 = _pending_row(opts, 3, 0.99, "first")
    other, key2 = _pending_row(opts, 3, 0.95, "second")
    first.rows.update(other.rows)
    first.work.update(other.work)

    def screen(book, opts, engine, emit, cancel, **kw):
        book.runs[3] = first

    monkeypatch.setattr(plan, "_score", screen)
    monkeypatch.setattr(plan, "_strengthen", lambda *_: None)
    monkeypatch.setattr(plan, "_focus", lambda *_: None)
    calls = []

    def batch(opts, book, engine, evaluations, cap, cancel, on_row):
        assert cap == tower_mode.FINE
        for run, chart, row, goal in evaluations:
            calls.append(row["leader"])
            row["tower"]["chance"] = 0.89 if row["leader"] == "first" else 0.93
            for ahead in row["tower"]["ahead"]:
                ahead["chance"] = min(ahead["chance"], row["tower"]["chance"])
            run.work.pop(tower_mode.row_key(row))

    monkeypatch.setattr(plan, "_batch", batch)
    messages = []
    result = plan.search(
        opts,
        messages.append,
        threading.Event(),
        engine_for=lambda _: SimpleNamespace(release=lambda: None, search=lambda *a, **kw: {"ranking": []}),
    )
    assert calls == ["first", "second"]
    assert result["routes"][0]["steps"][0]["chance"] == 0.93
    assert [m["payload"]["routes"][0]["min_chance"] for m in messages if m["type"] == "partial"] == [0.93]


def test_failed_fine_score_drops_only_that_team_and_reports_its_chart(monkeypatch, caplog):
    opts = example(monkeypatch, cleared=2)
    run = tower_mode.StageRun(opts["tower"], opts["stages"][0], 0.9)
    book = plan.Book(runs={3: run})
    engine = SimpleNamespace(pool=None, index={"m/HARD": 0}, charts=["chart"])
    todo = []
    for leader in ("failed", "survives"):
        row = scored(opts, 3, leader=leader).rows[leader]
        row.update(assumptions={"boards": "as_is"}, objective="expected")
        k = tower_mode.row_key(row)
        run.rows[k] = row
        run.work[k] = ("m/HARD", row, None, ("expected",))
        todo.append((run, "m/HARD", row, "expected"))

    def dispatch(*args, **kwargs):
        # a full law is held until its worker has answered
        assert kwargs["settle"]
        yield 0, None, "distribution unavailable"
        yield 1, {"expected": {"reach": {300: 1.0}, "exact": True}}, None

    monkeypatch.setattr(plan.materials_plan, "dispatch", dispatch)
    monkeypatch.setattr(run, "add", lambda r, *args, **kwargs: tower_mode.row_key(r))
    plan._batch(opts, book, engine, todo, tower_mode.FINE, threading.Event(), lambda *args: None)
    (route,) = plan._answer(opts, book, threading.Event(), fine_only=True)[0]["routes"]
    assert route["steps"][0]["row"]["leader"] == "survives"
    assert not run.work and len(run.rows) == 1
    assert "Stage 3" in caplog.text and "m/HARD failed (expected): distribution unavailable" in caplog.text


def test_a_less_likely_skip_landing_can_set_the_reported_route_minimum(monkeypatch):
    opts = example(monkeypatch, skips="by_target", min_chance=0.5)
    book = plan.Book(runs={n: scored(opts, n, chance=q) for n, q in ((1, 0.99), (2, 0.6), (3, 1))})
    first = book.runs[1].rows["leader"]["tower"]
    for target in first["ahead"]:
        target["chance"] = 0.9
    (route,) = plan._answer(opts, book, threading.Event())[0]["routes"]
    assert [s["stage"] for s in route["steps"]] == [1, 3]
    assert route["min_chance"] == 0.6


def test_unit_score_rejection_needs_no_score_law(monkeypatch):
    opts = example(monkeypatch, cleared=2)
    run = tower_mode.StageRun(opts["tower"], opts["stages"][0], 0.9)
    book = plan.Book(runs={3: run})
    row = {"leader": "a", "members": ["b"]}
    engine = SimpleNamespace(pool=object(), index={"m/HARD": 0})

    def dispatch(pool, tasks, cancel, *, task, settle=False):
        ((play, work),) = tasks
        assert work[-1].cap == tower_mode.COARSE and not work[-1].unable
        yield 0, {"expected": {"reach": None, "unit": 180, "permil": 100}}, None

    monkeypatch.setattr(plan.materials_plan, "dispatch", dispatch)
    plan._batch(
        opts,
        book,
        engine,
        [(run, "m/HARD", row, "expected")],
        tower_mode.COARSE,
        threading.Event(),
        lambda *_: None,
    )
    assert not run.rows
    assert not run.work
    book.rejected(3, "m/HARD", ("a", ("b",)), 150)
    payload, _ = plan._answer(opts, book, threading.Event(), fine_only=True)
    assert payload["routes"] == []
    assert "short of 500 by 302" in payload["reason"]


def test_a_second_slot_order_can_turn_a_rejected_team_into_a_route_option(monkeypatch):
    opts = example(monkeypatch, cleared=2)
    run = tower_mode.StageRun(opts["tower"], opts["stages"][0], 0.9)
    book = plan.Book(runs={3: run})
    row = {"leader": "a", "members": ["b"]}
    engine = SimpleNamespace(pool=object(), index={"m/HARD": 0}, charts=["chart"])

    def dispatch(pool, tasks, cancel, *, task, settle=False):
        ((play, work),) = tasks
        assert work[-2] == ("expected", "max")
        yield (
            0,
            {
                "expected": {"reach": None, "unit": 490, "permil": 0},
                "max": {"reach": {300: 0.94}, "exact": False},
            },
            None,
        )

    monkeypatch.setattr(plan.materials_plan, "dispatch", dispatch)
    monkeypatch.setattr(run, "add", lambda r, chart, objective, got, assumptions, **kw: (objective,))
    chances = []
    plan._batch(
        opts,
        book,
        engine,
        [(run, "m/HARD", row, "expected")],
        tower_mode.COARSE,
        threading.Event(),
        lambda done, run, q: chances.append(q),
    )
    assert chances == [0.94]
    assert run.work[("max",)][-1] == ("max",)


def test_shared_search_builds_two_bonus_members_and_keeps_pins(monkeypatch):
    from tower_route_pool import specialists

    def card(name):
        return SimpleNamespace(id=f"card-{name}-5", member=name, stats=SimpleNamespace(total=lambda: 10))

    cards = [card(x) for x in ("L", "a", "b", "c", "d", "e", "x", "y")]
    by_id = {c.id: c for c in cards}
    engine = SimpleNamespace(
        reps=cards,
        by_id=by_id,
        pool=object(),
        index={"m/HARD": 0},
        charts=[SimpleNamespace(difficulty_level=12)],
    )
    filters = plan.ondemand.Filters(require=("card-a-5",), no_leader_overlap=True)
    stage = Stage("t", 1, ("m",), 400, bonus_chr_ids=("chr-x", "chr-y"), bonus_permil=100)
    original = ("card-L-5", tuple(c.id for c in cards[1:6]))

    def score(pool, jobs, cancel, *, task):
        for (group,) in jobs:
            scores = []
            for i, play, roster, at in group:
                assert play[-1] == stage.formation
                assert "card-a-5" in roster[1]
                chance = sum((6 - k) for k, c in enumerate(cards[1:6]) if c.id in roster[1])
                scores.append((i, (chance, chance)))
            yield scores

    monkeypatch.setattr(plan.materials_plan, "dispatch", score)
    found = specialists(
        engine,
        [stage],
        {1: {"m": ["m/HARD"]}},
        filters,
        ("mobile", False, 0.0),
        [original],
        threading.Event(),
    )
    assert (original[0], ("card-a-5", "card-b-5", "card-c-5", "card-x-5", "card-y-5")) in found[1]


def test_cheap_screen_keeps_a_reliable_team_and_a_high_mean_team(monkeypatch):
    import tower_route_pool as pool

    stage = Stage("t", 1, ("m",), 100)
    entries = [(stage, "m/HARD" if name == "C" else "m/EXPERT", (name, ())) for name in "ABCD"]
    values = dict(zip(entries, [(140, 240), (130, 210), (125, 135), (105, 105)], strict=True))
    monkeypatch.setattr(pool, "_rated", lambda *_: values)
    cache = {}
    chosen = pool.shortlist(None, (), entries, threading.Event(), cache)
    assert entries[0] in chosen and entries[2] in chosen
    monkeypatch.setattr(pool, "_rated", lambda *_: pytest.fail("the chart scores were already compared"))
    assert pool.shortlist(None, (), entries, threading.Event(), cache) == chosen


def test_native_screen_batches_share_only_the_matching_formation(monkeypatch):
    import tower_route_pool as pool

    setups = []

    def with_play(leaf, play):
        setups.append(play)
        return play

    monkeypatch.setattr(pool.ondemand, "with_play", with_play)
    monkeypatch.setattr(pool, "evaluate", lambda ctx, *args: ctx[0] + args[-1][2][0])
    local = object(), {}, None, None, None
    work = ((0, (1,), ("lead", ()), 2), (1, (1,), ("lead", ()), 3), (2, (2,), ("lead", ()), 3))
    assert pool._judge((work,), local) == ((0, 3), (1, 4), (2, 5))
    assert setups == [(1,), (2,)]


def test_local_search_can_switch_outfit_and_replace_a_bonus_card_of_the_same_member(monkeypatch):
    import tower_route_pool as pool

    stage = Stage("t", 1, ("m",), 100, bonus_chr_ids=("chr-A",), bonus_permil=200)
    cards = [
        SimpleNamespace(id=f"card-{member}-{version}", member=member, stats=SimpleNamespace(total=lambda: 10))
        for member, version in (("L", 1), ("L", 2), ("A", 1), ("A", 2), ("B", 1))
    ]
    engine = SimpleNamespace(reps=cards, by_id={c.id: c for c in cards})
    old, new, first, better, pinned = (c.id for c in cards)
    start = (old, (first, pinned))

    def rate(engine, play, edits, cancel):
        scores = {}
        for k in edits:
            _, _, (leader, members) = k
            assert pinned in members and len({engine.by_id[m].member for m in members}) == len(members)
            assert engine.by_id[leader].member not in {engine.by_id[m].member for m in members}
            weight = 2 * (leader == new) + (better in members)
            scores[k] = (weight, weight)
        return scores

    monkeypatch.setattr(pool, "_rated", rate)
    filters = plan.ondemand.Filters(require=(pinned,), no_leader_overlap=True)
    got = pool.neighbours(engine, (), [(stage, "m/HARD", start)], filters, threading.Event())
    assert (new, tuple(sorted((better, pinned)))) in got[1]


def _pool_of(*members):
    cards = [
        SimpleNamespace(id=f"card-{member}-5", member=member, stats=SimpleNamespace(total=lambda: 10))
        for member in members
    ]
    return SimpleNamespace(reps=cards, by_id={c.id: c for c in cards})


def test_local_search_climbs_until_no_change_improves_it(monkeypatch):
    import tower_route_pool as pool

    stage = Stage("t", 1, ("m",), 100)
    engine = _pool_of("L", "a", "b", "c", "d", "w", "x", "y", "z")
    best = tuple(f"card-{m}-5" for m in "wxyz")
    calls = []

    def rate(engine, play, edits, cancel):
        edits = set(edits)
        assert not any(edits & before for before in calls)
        calls.append(edits)
        return {k: (len(set(k[2][1]) & set(best)),) * 2 for k in edits}

    monkeypatch.setattr(pool, "_rated", rate)
    start = ("card-L-5", tuple(f"card-{m}-5" for m in "abcd"))
    got = pool.neighbours(engine, (), [(stage, "m/HARD", start)], plan.ondemand.Filters(), threading.Event())
    # four cards to change, one a round, and a last round that finds nothing better
    assert any(members == best for _, members in got[1]) and len(calls) == 5


def test_only_the_stages_that_may_still_fail_are_steadied_and_once(monkeypatch):
    opts = example(monkeypatch, cleared=0)
    sure, weak, climbed = (s.number for s in opts["stages"])
    book = plan.Book(steadied={climbed})
    for n, chance in ((sure, 0.999), (weak, 0.95), (climbed, 0.5)):
        book.runs[n], _ = _pending_row(opts, n, chance, f"lead{n}")
    asked, scored = [], []

    def strengthen(engine, play, stages, charts, teams, filters, cancel):
        asked.append(([s.number for s in stages], [leader for leader, _ in teams]))
        return {weak: {("new", ("member",))}}

    monkeypatch.setattr(plan.tower_route_pool, "strengthen", strengthen)
    monkeypatch.setattr(plan, "_score", lambda *a, stages, **kw: scored.append([s.number for s in stages]))
    card = SimpleNamespace(id="new", member="m", costume_name="c")
    engine = SimpleNamespace(by_id={"new": card, "member": card})
    for _ in range(2):
        plan._strengthen(opts, book, engine, None, threading.Event())
    assert asked == [([weak], [f"lead{n}" for n in (sure, weak, climbed)])]
    assert scored == [[weak]] and ("new", ("member",)) in book.specialists[weak]


def test_a_stage_can_take_the_team_found_on_another(monkeypatch):
    import tower_route_pool as pool

    engine = _pool_of("L", "a", "b", "c", "d")
    weak = Stage("t", 1, ("m", "n"), 100)
    own, other = ("card-L-5", ("card-a-5", "card-b-5")), ("card-L-5", ("card-c-5", "card-d-5"))
    charts = {1: {"m": ["m/HARD"], "n": ["n/EXPERT", "n/HARD"]}}

    def rate(engine, play, edits, cancel):
        # the team of the other stage is the best here too, on a song its own was not found on,
        # and no single change leads from one to the other
        good = {("n/EXPERT", other[1]): 9, ("m/HARD", own[1]): 5}
        return {k: (good.get((k[1], k[2][1]), 1),) * 2 for k in edits}

    monkeypatch.setattr(pool, "_rated", rate)
    filters = plan.ondemand.Filters()
    alone = pool.strengthen(engine, (), [weak], charts, [own], filters, threading.Event())
    assert not any(members == other[1] for _, members in alone[1])
    shared = pool.strengthen(engine, (), [weak], charts, [own, other], filters, threading.Event())
    assert any(members == other[1] for _, members in shared[1])


def test_the_first_look_takes_no_extras(monkeypatch):
    """The first look's rows choose the teams every stage starts from, so it is the search's own
    answer: none of the teams the engine served before joins it (`Engine.search`'s `extras`)."""
    opts = example(monkeypatch, cleared=2)
    monkeypatch.setattr(plan.ondemand, "account_key", lambda _: "first-look-alone")
    asked = []

    class Looked(Exception):
        pass

    def score(*_a, **_kw):
        raise Looked

    def search(*_a, **kw):
        asked.append(kw)
        return {"ranking": []}

    monkeypatch.setattr(plan, "_score", score)
    with pytest.raises(Looked):
        plan.search(
            opts,
            lambda _: None,
            threading.Event(),
            engine_for=lambda _: SimpleNamespace(release=lambda: None, search=search),
        )
    assert asked and all(kw.get("extras") is False for kw in asked)
