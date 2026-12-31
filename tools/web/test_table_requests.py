"""Who buys the boards of a Rating with a team per song: the tables (`team_buy`) for the requests they cover, the
joint planner for every other, for a team they decline and for a plan of theirs that cannot be right.

No game data but for the last tests, which say so."""

from __future__ import annotations

import dataclasses
import logging
import random
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE / "kernel", HERE.parent / "refresh"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import joint_plan  # noqa: E402
import materials_plan  # noqa: E402
import ondemand  # noqa: E402
import rating_mode  # noqa: E402
import row_detail  # noqa: E402
import team_buy  # noqa: E402
from plan_cut import Cut  # noqa: E402
from test_joint_plan_account import PLAN, SOLO  # noqa: E402

PLAY = ("mobile", False)


@pytest.fixture
def kernel(monkeypatch):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    monkeypatch.setattr(team_buy, "missing", lambda: None)


def _asked(basis="account", play=PLAY, filters=None, **changes) -> bool:
    return ondemand.buys_from_tables(basis, ondemand.parse_assumptions({**PLAN, **changes}), play, filters)


def _filters(**some):
    return dataclasses.replace(ondemand.Filters(), **some)


# ---------------------------------------------------------------------------- which requests
def test_the_account_s_materials_with_nothing_else_asked_are_bought_from_tables(kernel):
    assert _asked()
    assert _asked(filters=_filters())
    # what the teams may be made of changes nothing of how their boards are bought
    assert _asked(filters=_filters(exclude=frozenset({"card-00002-5-uniq-0104-00"})))


@pytest.mark.parametrize(
    "changes",
    [
        {"max_resets": 6},
        {"max_resets": 0},
        {"reset_min_gain": 0.1},
        {"no_refund": True},
        {"targets": [{"chr": "chr-04003", "node": "R-001", "mode": "keep"}]},
        {"sockets": [["chr-04003", "S-001"]]},
        {"boards": "as_is"},
        {"infinite": True},
        {"max_points": True},
        {"all_invited": True},
        {"branches": "GBY"},
        {"basis": "maxed"},
        {"play": ("mobile", False, True)},
        {"filters": _filters(require=frozenset({"card-00002-5-uniq-0104-00"}))},
        {"filters": _filters(leader_card="card-00002-5-uniq-0104-00")},
    ],
    ids=lambda c: "-".join(f"{k}" for k in c),
)
def test_a_request_the_tables_do_not_cover_is_not_bought_from_them(kernel, changes):
    assert not _asked(**changes)


def test_the_maxed_account_has_no_boards_to_buy(kernel):
    assert not ondemand.buys_from_tables("maxed", None, PLAY)
    assert not ondemand.buys_from_tables("account", None, PLAY)


def test_without_the_kernel_nothing_is_bought_from_tables(monkeypatch, kernel):
    monkeypatch.setattr(team_buy, "missing", lambda: "no library")
    assert not _asked()
    monkeypatch.setattr(team_buy, "missing", lambda: None)
    assert _asked()
    monkeypatch.setenv("HBUILDER_NO_KERNEL", "1")
    assert not _asked()


@pytest.mark.parametrize("objective", ["max", "expected"])
@pytest.mark.parametrize("cap, covered", [(None, True), (6, False)])
def test_the_songs_of_a_rating_are_bought_from_tables_where_the_request_is_covered(
    kernel, objective, cap, covered
):
    """The engine is told, a row keeps who bought its plan, and a song what was refused."""
    told: list = []

    class Engine:
        def search_many(self, songs, _filters, *, proposed=None, tables=False, **_kw):
            told.append((bool(proposed), tables))
            row = {"leader": "L", "members": ["a"], "best": 1e6, "song_max": 2e6}
            if tables:
                row["planner"] = "tables"
            return [{"ranking": [row], **({"tables_declined": ["L: why"]} if tables else {})} for _ in songs]

        def search(self, song, filters, **kw):
            return self.search_many([song], filters, **kw)[0]

        def release(self):
            pass

    opts = {
        "basis": "account",
        "assumptions": ondemand.parse_assumptions({**PLAN, "max_resets": cap}),
        "play": PLAY,
        "objective": objective,
        "filters": _filters(),
    }
    proposed = {"m1": [(2e6, "L", ("a",))]}
    got = rating_mode._search_rows_many(Engine(), ["m1"], opts["filters"], opts, 1, None, proposed=proposed)
    (payload, rows) = got[0]
    assert told == [(True, covered)]
    assert rows[0].get("planner") == ("tables" if covered else None)
    song = {"music_id": "m1", "difficulty": "EXPERT", "level": 20}
    entry = rating_mode._entry(song, payload, rows, {})
    assert entry.get("tables_declined") == (["L: why"] if covered else None)
    # the songs the engine searches by itself are never told to
    told.clear()
    rating_mode._search_rows_many(Engine(), ["m1"], opts["filters"], opts, 1, None)
    assert told == [(False, False)]


def test_what_a_row_is_opened_with_says_who_bought_its_plan():
    """Its detail and a team file alike; a row that says nothing is the joint planner's."""
    import hbteam
    from hbweb import search

    body = {"song": "m0112", "cards": [SOLO[1], *SOLO[2]], "basis": "account", "difficulty": "EXPERT"}
    assert search.row_request(body)["planner"] is None
    assert search.row_request({**body, "planner": "tables"})["planner"] == "tables"
    assert hbteam.request_of({**body, "planner": "tables"})["planner"] == "tables"


# ---------------------------------------------------------------------------- a plan that is not served
REAL_JOINT_PLANS = materials_plan._joint_plans
WHOLE = {"chr-00001": {"nodes": ["S-001", "R-001"], "slots": {"S-001": "card-c"}}}


def _items(n):
    opts = materials_plan.table_opts({"objective": "max"})
    return [(k, f"card-0000{k}-5-a", ("card-00009-5-b",), "m0020", None, opts, None) for k in range(n)]


@pytest.fixture
def planner(monkeypatch):
    """`plan(tables, plain)`: `plan_and_score` answering the value of a team by who plans it, `(its first plan's, its
    second's)`, or why there is none; and the plans asked for, `(index, tables or not, which plan)`."""
    asked: list = []

    def plan(tables, plain):
        def answer(item, local=None):
            k, opts = item[0], item[5]
            bought, again = opts.get("planner") == materials_plan.TABLES, "first" in opts
            asked.append((k, bought, "second" if again else "first"))
            value = (tables if bought else plain)[k][again]
            if isinstance(value, str):
                return k, None, None, value, None
            whole = {**WHOLE, "by": {"tables": bought, "again": again}}
            return k, value, {}, None, (("stamp",), ({}, {}, whole), False, *([False] if again else []))

        monkeypatch.setattr(materials_plan, "_joint_plans", REAL_JOINT_PLANS)
        monkeypatch.setattr(materials_plan, "plan_and_score", answer)
        monkeypatch.setattr(materials_plan, "plan_again", answer)
        monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("stamp",))
        monkeypatch.setattr(materials_plan, "_leaf_side", lambda *_a: (NS(made_from=("stamp",)),))
        return asked

    return plan


def _run(n, *, most=None, pick=lambda n: 0, second=None):
    """The funnel at its end, the answers it told to hold, and its counts of the work."""
    held, counts = [], []
    funnel = materials_plan.Funnel(
        _items(n),
        rank=lambda k, value: (-value, k),
        on_plan=lambda out: held.append((out[0], out[1])),
        progress=lambda done, total: counts.append((done, total)),
        most=most,
        second=second or Cut(5, 0.0005, 3),
    )
    waiting = funnel.start()
    while waiting:
        task, item = waiting.pop(pick(len(waiting)))
        # as a worker's, the answer names its task by what the caller sent
        waiting += funnel.more(task, task(item))
    return funnel, held, counts


CASES = {
    "the first plan declined": ((("no", 0.0)), 1000.0),
    "the first plan above its ceiling": (((120.0, 0.0)), 110.0),
    "the second plan declined": (((99.0, "no")), 1000.0),
    "the second plan above its ceiling": (((99.0, 120.0)), 110.0),
}


@pytest.mark.parametrize("case", CASES)
def test_a_plan_from_tables_that_is_refused_gives_way_to_the_planner_without_them(planner, caplog, case):
    """The team is served, and held, on both plans of the planner without tables, and it is counted."""
    tables, ceiling = CASES[case]
    asked = planner([tables, (90.0, 91.0)], [(100.0, 101.0), (0.0, 0.0)])
    with caplog.at_level(logging.WARNING):
        funnel, held, counts = _run(2, most=lambda _k: ceiling)
    assert funnel.got[0][1] == 101.0 and funnel.got[1][1] == 91.0
    assert funnel.got[0][4][1][2]["by"] == {"tables": False, "again": True}
    assert list(funnel.declined) == [0] and not funnel.failed
    assert not caplog.text
    # nothing of the tables' is asked for again, and what was refused is never held
    assert [a for a in asked if a[0] == 0][-2:] == [(0, False, "first"), (0, False, "second")]
    assert 120.0 not in [value for _k, value in held]
    # the options it is held under are those it was planned with
    assert "planner" not in funnel.item_of[0][5] and funnel.item_of[1][5]["planner"] == "tables"
    # all the work is counted, and it ends
    assert counts[-1][0] == counts[-1][1] == len(asked) and all(a <= b for a, b in counts)


def test_a_search_says_once_how_many_plans_from_tables_it_did_not_serve(planner, caplog, monkeypatch):
    planner([("why not", 0.0)] * 3 + [(90.0, 91.0)], [(100.0, 101.0)] * 4)

    def dispatch(pool, pending, cancel, more, **_how):
        waiting = list(pending)
        while waiting:
            task, item = waiting.pop(0)
            # the caller names each task by its funnel as well
            waiting += more(task, (item[0], *task((item[0][1], *item[1:]))[1:]))
            yield item

    monkeypatch.setattr(materials_plan, "_dispatch_tasks", dispatch)
    funnels = [materials_plan.Funnel(_items(n), rank=lambda k, value: (-value, k)) for n in (4, 2)]
    with caplog.at_level(logging.WARNING):
        materials_plan.run_funnels(None, funnels)
    assert [len(f.declined) for f in funnels] == [3, 2]
    (said,) = [r.getMessage() for r in caplog.records]
    assert said.startswith("5 teams ") and said.endswith("led by card-00000-5-a: why not")
    # and nothing where every plan is served
    caplog.clear()
    materials_plan.run_funnels(
        None, [materials_plan.Funnel(_items(1)[3:], rank=lambda k, value: (-value, k))]
    )
    assert not caplog.records


def test_a_plan_worth_its_ceiling_is_served(planner):
    planner([(100.0, 100.0)], [("none", "none")])
    funnel, *_rest = _run(1, most=lambda _k: 100.0)
    assert funnel.got[0][1] == 100.0 and not funnel.declined


def test_a_team_no_planner_can_plan_is_a_team_without_a_plan(planner):
    planner([("no", 0.0)], [("within the wallet", 0.0)])
    funnel, *_rest = _run(1)
    assert funnel.failed == [(0, "within the wallet")] and funnel.declined == {0: "no"}


def test_a_cancelled_plan_is_not_a_refused_one(planner):
    asked = planner([(materials_plan.CANCELLED, 0.0)], [(1.0, 1.0)])
    funnel, *_rest = _run(1)
    assert not funnel.declined and not funnel.got and asked == [(0, True, "first")]


def test_the_answer_does_not_depend_on_which_plan_ends_first(planner):
    refused = 0
    for trial in range(60):
        rng = random.Random(trial)
        tables = [
            (rng.choice(["no", 90.0 + rng.random() * 10]), rng.choice(["no", 95.0 + rng.random() * 10]))
            for _ in range(9)
        ]
        plain = [(90.0 + rng.random() * 10, 95.0 + rng.random() * 10) for _ in range(9)]
        ends = []
        for order in (lambda _n: 0, lambda n: n - 1, rng.randrange):
            planner(tables, plain)
            funnel, *_rest = _run(9, most=lambda _k: 103.0, pick=order)
            ends.append({k: out[1] for k, out in funnel.got.items()})
        refused += bool(funnel.declined)
        assert ends[0].keys() == ends[1].keys() == ends[2].keys() == set(range(9))
        assert max(ends[0].values()) <= 105.0
        assert ends[0] == ends[1] == ends[2]
    assert refused > 40


@pytest.mark.parametrize("bought", [True, False])
def test_no_more_than_so_many_teams_are_bought_at_once(monkeypatch, bought):
    """However many workers there are; without the tables, as many as workers. No task answers until that many
    are out, and then after a while in which one more would be sent."""
    import threading

    out, seen, most, full = [0], [], 5 if bought else 12, threading.Event()

    class Workers:
        _processes, _pool = 12, ()

        def apply_async(self, task, args, *, callback, error_callback):
            out[0] += 1
            seen.append(out[0])
            if out[0] >= most:
                full.set()

            def answer():
                full.wait(10)
                out[0] -= 1
                callback((args[0][0], 1.0, {}, None, (("stamp",), ({}, {}, WHOLE), False, True)))

            threading.Timer(0.02, answer).start()

    monkeypatch.setattr(materials_plan, "TABLES_AT_ONCE", 5)
    pool = NS(_pool=Workers(), new_generation=lambda: 1, stop_through=lambda _g: None)
    items = _items(30)
    if not bought:
        items = [(*it[:5], {"objective": "max"}, None) for it in items]
    funnel = materials_plan.Funnel(items, rank=lambda k, value: (-value, k))
    materials_plan.run_funnels(pool, [funnel])
    assert len(funnel.got) == 30 and max(seen) == most


def test_by_the_expected_the_plans_from_tables_are_bought_again_further_down():
    plain = {"objective": "expected"}
    tables = materials_plan.table_opts(plain)
    assert materials_plan.shown(3, tables) == dataclasses.replace(materials_plan.SHOWN_EXPECTED, first=3)
    by_max = materials_plan.table_opts({"objective": "max"})
    for opts in (None, plain, by_max):
        assert materials_plan.shown(3, opts) == dataclasses.replace(materials_plan.SHOWN, first=3)


# ---------------------------------------------------------------------------- on the account's own data
@pytest.fixture(scope="module")
def searches(compiled_kernels):
    """`(engine of a difficulty, the request)`, on the account's data."""
    a = ondemand.parse_assumptions(PLAN)
    made: dict = {}

    def engine(difficulty):
        if difficulty not in made:
            try:
                made[difficulty] = ondemand.Engine(
                    "account", difficulty, workers=2, assumptions=a, play=("mobile", False)
                )
            except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
                pytest.skip(f"the account inputs are not available here: {exc!r}")
        return made[difficulty]

    yield engine, a
    for one in made.values():
        one.close()


def _rating_rows(searches, objective, difficulty="EXPERT", song=SOLO[0], **kw):
    """The rows of one song as a Rating asks for them: the first teams of the screen, bought from tables."""
    engine, a = searches
    e = engine(difficulty)
    chart = {song: e.charts[e.index[song]]}
    teams = e.screen_first(chart, assumptions=a, expected=objective == "expected", keep=5)
    return e.search_many(
        [song], None, assumptions=a, objective=objective, need=3, proposed=teams, tables=True, **kw
    )[0]


def _figures(answer):
    return [(r["leader"], tuple(r["members"]), r["best"], r["song_max"]) for r in answer["ranking"]]


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_a_rating_s_song_repeats_opens_its_rows_and_changes_chart_on_plans_from_tables(
    searches, objective, monkeypatch
):
    """Asked again, every team starts from the plan held; the detail of a row is on the row's own plan, and so
    are the boards it shows; and a search of the other chart in between changes nothing."""
    _engine, a = searches
    kept: list = []
    remember = materials_plan.remember
    monkeypatch.setattr(
        materials_plan, "remember", lambda *held: (kept.append(held[3].get("planner")), remember(*held))
    )
    once = _rating_rows(searches, objective)
    rows = once["ranking"]
    # each plan is held as the one its row's detail asks for
    assert kept and set(kept) == {"tables"}
    assert rows and all(r["planner"] == "tables" for r in rows) and "tables_declined" not in once
    other = _rating_rows(searches, objective, "HARD")
    assert all(r["planner"] == "tables" for r in other["ranking"]) and _figures(other) != _figures(once)
    carried: list = []
    run = materials_plan.run_funnels

    def spied(pool, funnels, *a, **kw):
        carried.extend(it[6] is not None for f in funnels for it in f.items)
        return run(pool, funnels, *a, **kw)

    monkeypatch.setattr(materials_plan, "run_funnels", spied)
    assert _figures(_rating_rows(searches, objective)) == _figures(once)
    assert carried and all(carried)
    sent = {"assumptions": a, "play": PLAY, "objective": objective, "planner": "tables"}
    for r in rows[:2]:
        team = ("account", SOLO[0], "EXPERT", r["leader"], r["members"])
        shown = row_detail.two_stage_detail(*team, **sent)
        assert (shown["song_est"], shown["song_max"]) == (r["best"], r["song_max"])
        whole, _optimal = row_detail.row_whole_plan(*team, **sent)
        assert row_detail._whole_plan_cost(whole, _engine("EXPERT").pool.ctx)["affordable"] is True


def test_a_rating_s_song_can_be_cancelled_while_its_boards_are_bought(searches):
    import threading

    stop = threading.Event()
    materials_plan._PLANS.clear()

    def told(event):
        if event["phase"] == "plans":
            stop.set()

    with pytest.raises(ondemand.Cancelled):
        _rating_rows(searches, "expected", cancel=stop, progress=told)
    # and the next search answers
    assert _rating_rows(searches, "max")["ranking"]


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_a_row_opened_on_a_plan_no_search_made_is_bought_twice_as_a_search_buys_it(
    searches, objective, tmp_path, monkeypatch
):
    """Its figures and its boards are the ones a search serves the same team on, and the next detail reads them,
    in this process or in another. The first purchase alone resets boards the second leaves alone."""
    import kept

    _engine, a = searches
    sent = {"assumptions": a, "play": PLAY, "objective": objective, "planner": "tables"}

    def anew(folder):
        monkeypatch.setenv(kept.ENV_FOLDER, str(tmp_path / folder))
        monkeypatch.setenv(kept.ENV_CODE, "test")
        materials_plan._PLANS.clear()

    anew("search")
    row = _rating_rows(searches, objective)["ranking"][0]
    team = ("account", SOLO[0], "EXPERT", row["leader"], row["members"])
    served, _optimal = row_detail.row_whole_plan(*team, **sent)
    anew("detail")
    shown = row_detail.two_stage_detail(*team, **sent)
    assert (shown["song_est"], shown["song_max"]) == (row["best"], row["song_max"])
    assert row_detail.row_whole_plan(*team, **sent)[0] == served

    def bought(*_a):
        raise AssertionError("bought again")

    monkeypatch.setattr(team_buy.Buyer, "__call__", bought)
    monkeypatch.setattr(joint_plan.Planner, "__call__", bought)
    assert row_detail.row_whole_plan(*team, **sent)[0] == served
    materials_plan._PLANS.clear()
    assert row_detail.row_whole_plan(*team, **sent)[0] == served


@pytest.mark.parametrize("objective", ["max", "expected"])
def test_two_requests_of_a_row_at_the_same_time_are_answered_the_same_plan(searches, objective, monkeypatch):
    """The second one, asked between the two purchases of the first, waits for the plan the row stays on."""
    import threading

    _engine, a = searches
    sent = {"assumptions": a, "play": PLAY, "objective": objective, "planner": "tables"}
    row = _rating_rows(searches, objective)["ranking"][0]
    team = ("account", SOLO[0], "EXPERT", row["leader"], row["members"])
    materials_plan._PLANS.clear()
    alone, _optimal = row_detail.row_whole_plan(*team, **sent)
    again, first, answers = materials_plan.bought_again, [], []
    other = threading.Thread(target=lambda: answers.append(row_detail.row_whole_plan(*team, **sent)[0]))

    def between(item, value, whole, local):
        first.append(whole)
        other.start()
        other.join(3)  # answered here only if it does not wait
        return again(item, value, whole, local)

    monkeypatch.setattr(materials_plan, "bought_again", between)
    materials_plan._PLANS.clear()
    assert row_detail.row_whole_plan(*team, **sent)[0] == alone
    other.join()
    assert answers == [alone]
    assert len(first) == 1 and first != answers  # the plan it would have been answered with


@pytest.mark.parametrize("error", [team_buy.Declined, RuntimeError, MemoryError])
def test_a_detail_the_tables_decline_is_planned_as_a_row_without_them(searches, monkeypatch, error):
    """Whatever stops the purchase here, a team the tables planned for the search opens (its files may have
    changed since). A cancelled plan is not one of them."""
    import board_plan_solver

    engine, a = searches
    engine("EXPERT")

    def fails(why):
        def declined(_self, _plan):
            raise why("not here")

        return declined

    monkeypatch.setattr(team_buy.Buyer, "__call__", fails(error))
    team = ("account", *SOLO[:1], "EXPERT", SOLO[1], SOLO[2])
    sent = {"assumptions": a, "play": PLAY, "objective": "max"}
    materials_plan._PLANS.clear()
    plain = row_detail.two_stage_detail(*team, **sent)
    materials_plan._PLANS.clear()
    assert row_detail.two_stage_detail(*team, **sent, planner="tables") == plain
    monkeypatch.setattr(team_buy.Buyer, "__call__", fails(board_plan_solver.PlanStopped))
    materials_plan._PLANS.clear()
    with pytest.raises(board_plan_solver.PlanStopped):
        row_detail.two_stage_detail(*team, **sent, planner="tables")


@pytest.mark.parametrize("planner", [None, "tables"])
@pytest.mark.parametrize("cap", [None, 6])
def test_a_row_s_detail_and_its_boards_are_planned_by_who_planned_the_row(monkeypatch, kernel, planner, cap):
    """Both views alike; and only a request the tables cover is planned from them, whatever it says."""
    asked: list = []

    class Asked(Exception):
        pass

    def plan(*_a, tables=False, **_kw):
        asked.append(tables)
        raise Asked

    monkeypatch.setattr(row_detail, "_leaf_inputs", lambda *_a: {"ctx": NS(), "by_id": {}, "charts": []})
    monkeypatch.setattr(row_detail, "_chart_song", lambda song, _difficulty: song)
    monkeypatch.setattr(row_detail, "_wallet_plan", plan)
    a = ondemand.parse_assumptions({**PLAN, "max_resets": cap})
    sent = {"assumptions": a, "play": PLAY, "objective": "max", "planner": planner}
    for view in (row_detail.row_whole_plan, row_detail.two_stage_detail):
        with pytest.raises(Asked):
            view("account", SOLO[0], "EXPERT", SOLO[1], SOLO[2], **sent)
    assert asked == [planner == "tables" and cap is None] * 2
