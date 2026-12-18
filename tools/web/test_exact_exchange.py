"""A plan for the expectation improved by the exact score it is served at (`exact_exchange`,
`board_plan_solver.PLANNER_EXPECTED` "exact"): the plan a row is served on scores what its judge
says and never less than the plan it started from, it is paid and breaks no permission, the same
request gives the same plan, and where the planner does not apply the MILP's plan is served.

Real data (the account's cards, boards and wallet, the charts); the tests that need it skip
without it. Read-only."""

from __future__ import annotations

import dataclasses
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

HERE = Path(__file__).resolve().parent
for folder in (HERE / "kernel", HERE.parent / "refresh"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

PLAN = {
    "level": "account",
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
    "reset_min_gain": 0,
}
MEMBERS = (
    "card-00002-5-uniq-0104-00",
    "card-00019-5-uniq-0108-00",
    "card-00031-5-uniq-0105-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
)
# a leader who sings the song alone; a song of every holomem, whose bonus every board adds to
SOLO = ("m0112", "card-04003-5-uniq-0044-00", MEMBERS)
EVERYONE = ("m0001", "card-00019-5-uniq-0108-00", MEMBERS)


@pytest.fixture
def planned(monkeypatch):
    """`(case, changed plan options, planner) -> what the row's own route plans`: the plan, its
    score, the planner's `_Plan` and what the plan costs."""
    if shutil.which("gcc") is None:
        pytest.skip("requires kernel compiler")
    from hbweb import router

    from hbuilder.domain import board_plan, song, song_distribution

    dumps = HERE.parent / "recon/proxy/dumps"
    if not all(
        (dumps / n).exists()
        for n in ("board_state.json", "inventory.json", "charts.json", "card_params.json")
    ):
        pytest.skip("dumps/ not on this checkout")
    # the compiled kernels the server runs on, for this test only: they are module globals and
    # environment variables, and other files' tests choose their own
    hooks = {
        board_plan: ("CONNECT_KERNEL", "BOARD_KERNEL", "JOINT_KERNEL", "JOINT_MATCHING"),
        song: ("NOTE_WALK_KERNEL", "CHART_KERNEL", "COOLDOWN_SCREEN_KERNEL"),
        song_distribution: ("MERGE_KERNEL",),
    }
    for module, names in hooks.items():
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name))
    environ = dict(os.environ)
    router._enable_kernels()
    import board_plan_solver as bps
    import materials_plan as mp
    import ondemand
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    seen: dict = {}
    solve = bps._solve_milp

    def capture(plan, *a, **k):
        seen["plan"] = plan
        return solve(plan, *a, **k)

    monkeypatch.setattr(bps, "_solve_milp", capture)

    def run(case, planner="exact", **changes):
        song, leader, members = case
        monkeypatch.setattr(bps, "PLANNER_EXPECTED", planner)
        mp._PLANS.clear()
        a = ondemand.parse_assumptions({**PLAN, **changes})
        built = row_detail._leaf_inputs("account", song, "EXPERT", a, ("mobile", False))
        if any(c not in built["by_id"] for c in (leader, *members)):
            pytest.skip("the team is not in this account's pool")
        opts = mp.judged_opts(a.plan_opts("expected"), a, "EXPERT", built["ctx"])
        with RefinePool(built["ctx"], workers=1) as helper:
            side = (built["ctx"], built["by_id"], helper._tree_for, helper._budget_for, leader, members, None)
            judge = mp.leaf_judge(*side)
            improver = mp._improver(*side, opts, song)
            scored: dict = {}
            plan = mp.plan_for(
                leader,
                members,
                song,
                opts,
                judge=judge,
                scored=scored,
                dealer=mp._dealer(*side, opts, improver),
                improver=improver,
            )
            again = judge(plan[0], plan[1])
        held = mp.held_plan(leader, members, song, opts)
        mp._PLANS.clear()
        return NS(
            whole=plan[2],
            score=scored["score"],
            again=again,
            improver=improver,
            solver=seen["plan"],
            held=held,
            cost=row_detail._whole_plan_cost(plan[2], built["ctx"]),
            captured=mp._read("board_state.json"),
        )

    yield run
    for name in set(os.environ) - set(environ):
        del os.environ[name]
    os.environ.update(environ)


def _broken(got) -> list[str]:
    import board_plan_fast as fast

    return fast.violations(got.solver, None, got.whole)


@pytest.mark.parametrize("case", [SOLO, EVERYONE], ids=["solo", "everyone"])
def test_the_plan_served_scores_what_its_search_said_and_no_less_than_the_others(planned, case):
    got = planned(case)
    assert got.improver.board is got.whole
    # the score the search ended on is the leaf's on the very boards and cards served
    assert got.again == got.score
    assert got.cost["affordable"] is True and not _broken(got)
    # a first plan and a whole one are one plan: no other candidate follows it
    assert len(got.held) == 3 and got.held[2] is False
    for other in ("fast", "milp"):
        assert got.score >= planned(case, other).score
    # every card stands in one socket of the plan
    cards = [(c, s, card) for c, b in got.whole.items() for s, card in b["slots"].items()]
    assert len({card for _c, _s, card in cards}) == len(cards)
    assert all(s in got.whole[c]["nodes"] for c, s, _card in cards)


def test_the_same_request_gives_the_same_plan(planned):
    first, second = planned(SOLO), planned(SOLO)
    assert first.whole == second.whole and first.score == second.score


def test_the_core_and_its_reference_make_every_solve_of_the_plan(planned, monkeypatch):
    """`HB_FAST_NATIVE=check` raises at the first put that differs."""
    import board_plan_fast as fast
    import exact_exchange

    monkeypatch.setattr(fast, "NATIVE", "check")
    monkeypatch.setattr(exact_exchange.Polish, "ROUNDS", 1)
    assert planned(SOLO).score > 0


def test_the_permissions_of_the_request_hold(planned):
    def changed(got, letter):
        return [
            (c, n)
            for c, b in got.whole.items()
            for n in set(b["nodes"]) ^ set((got.captured.get(c) or {}).get("nodes") or [])
            if n[0] == letter
        ]

    base = planned(SOLO)
    assert changed(base, "Y")
    got = planned(SOLO, branches="GBR")
    assert not changed(got, "Y") and got.cost["affordable"] is True and not _broken(got)

    held = set((base.captured.get("chr-04003") or {}).get("nodes") or [])
    node = min(n for n in base.whole["chr-04003"]["nodes"] if n[0] == "R" and n not in held)
    got = planned(SOLO, targets=[{"chr": "chr-04003", "node": node, "mode": "keep"}])
    assert node not in got.whole["chr-04003"]["nodes"] and not _broken(got)

    got = planned(SOLO, no_refund=True)
    wallet, need = got.cost["wallet"], got.cost["materials"]
    assert not _broken(got) and all(q <= int(wallet.get(m, 0)) for m, q in need.items())


def test_a_dearer_reset_never_takes_more_of_the_account_s_nodes(planned):
    free, dear = planned(SOLO), planned(SOLO, reset_min_gain=0.1)
    assert dear.cost["resets"] <= free.cost["resets"]
    penalty = dear.solver.reset_penalty
    assert penalty > 0
    # net of what the resets must earn, the plan made for that price is the better one
    assert dear.score - penalty * dear.cost["resets"] >= free.score - penalty * free.cost["resets"]


def test_the_planner_answers_one_chart_s_expectation_and_nothing_else(planned, monkeypatch):
    import board_plan_solver as bps
    import materials_plan as mp

    chart = NS(music_id="m1", difficulty="EXPERT", singers=(), singer_type="")
    leaf = NS(charts=(chart, chart))
    base = {"objective": "expected", "max_resets": None, "branches": "GBRY"}

    def applies(opts=None, song="m1", charts=(0,)):
        return (
            mp._improver(leaf, {}, None, None, "card-1", (), charts, {**base, **(opts or {})}, song)
            is not None
        )

    monkeypatch.setattr(bps, "PLANNER_EXPECTED", "exact")
    assert applies()
    assert not applies(charts=(0, 1)) and not applies(charts=None)  # a plan judged on two charts
    assert not applies(song=None)
    for opts in (
        {"objective": "max"},
        {"max_resets": 3},
        {"song_pool": [{}]},
        {"reference": object()},
        {"act_search": False},
        {"branches": "GBR"},
        {"act_search": False, "branches": "GRY"},
        {"no_refund": True},
    ):
        assert not applies(opts), opts
    assert applies({"no_refund": False, "branches": "YRBG", "targets": {"chr-1": {"B-001": "buy"}}})
    for planner in ("milp", "hybrid", "fast"):
        monkeypatch.setattr(bps, "PLANNER_EXPECTED", planner)
        assert not applies()


def test_a_plan_that_cannot_be_scored_here_is_the_milp_s(planned, monkeypatch):
    import exact_exchange

    monkeypatch.setattr(exact_exchange.Polish, "run", lambda self, whole, deal: None)
    got = planned(SOLO)
    assert got.improver.board is None
    plain = planned(SOLO, "milp")
    assert got.whole == plain.whole and got.score == plain.score
    # and its candidates are the MILP's too: nothing of the attempt is left in what is held
    assert got.held[2] is plain.held[2]


def test_a_plan_that_breaks_the_request_is_never_answered(planned, monkeypatch):
    """Whatever a step does, the plan of the search is checked before it is the answer."""
    import exact_exchange

    def cut(self):
        nodes = self.whole["chr-04003"]["nodes"]
        self.whole = {**self.whole, "chr-04003": {"nodes": [n for n in nodes if n != "R-001"]}}

    monkeypatch.setattr(exact_exchange.Polish, "trim", cut)
    got = planned(SOLO)
    assert got.improver.board is None and not _broken(got)
    assert got.whole == planned(SOLO, "milp").whole


def test_a_cancelled_search_stops_between_two_steps_of_a_plan():
    import board_plan_solver as bps
    import exact_exchange

    polish = object.__new__(exact_exchange.Polish)
    polish.plan = NS(should_stop=lambda: True, reset_penalty=0.0, owned={})
    polish.log = []
    polish.value = lambda whole, deal, **_k: (1.0, {})  # type: ignore[method-assign]
    with pytest.raises(bps.PlanStopped):
        polish.run({"chr-1": {"nodes": ["ROOT"]}}, {})


@pytest.mark.parametrize(
    ("retry_score", "last_score", "expected"),
    [(108, 102, (108, 1)), (104, 102, (102, 0)), (103, 101, (101, 0)), (104, 99, (100, 0))],
)
def test_reset_loser_can_return_one_or_more_nodes_before_comparison(
    monkeypatch, retry_score, last_score, expected
):
    """The dearer plan's own prices reveal a cheaper route. Keep the highest net score."""
    import board_plan_fast as fast
    import exact_exchange

    def board(*nodes):
        return {"c": {"nodes": list(nodes)}}

    p = object.__new__(exact_exchange.Polish)
    p.plan = NS(reset_penalty=5, owned={"c": ["A", "B"]}, _fast_static=None, should_stop=None)
    p.whole, p.best, p.deal = board("A", "B"), 100, {}
    p.log, p.seen, p.waiting, p.asked, p.deferred = [], set(), [], set(), {}
    scores = {("X",): 109, ("A", "X"): retry_score, ("A", "B", "X"): last_score}
    p.value = lambda whole, *_a, **_kw: (scores[tuple(whole["c"]["nodes"])], {})
    monkeypatch.setattr(fast, "violations", lambda *_a: [])
    attempts = []

    def measure(whole, _deal):
        attempts.append(p.resets(whole))
        return NS(boards={"c": {"coef": {}, "owned": {"A", "B"}}}), {}

    def solve(_static, _tables, whole, _tries):
        # A fresh step has to be measured at the intermediate plan to see the last return.
        nodes = whole["c"]["nodes"]
        return [(1, board("A", "X") if nodes == ["X"] else board("A", "B", "X"))]

    p.measured, p._solve, p.finish = measure, solve, lambda: None
    assert not p._step("again", [(1, "offer", board("X"))], NS(), {}, p.SAME)
    p.cheaper()
    assert attempts == [2, 1]
    assert (p.best, p.resets(p.whole)) == expected


def test_reset_loser_rechecks_the_finished_candidate_before_adoption(monkeypatch):
    """A provisional winner is not a license to replace the served plan."""
    import exact_exchange

    p = object.__new__(exact_exchange.Polish)
    p.plan = NS(reset_penalty=5, owned={"c": ["A", "B"]}, should_stop=None)
    p.whole, p.best, p.deal = {"c": {"nodes": ["A", "B"]}}, 100, {}
    p.asked, p.deferred = set(), {}
    p.measured = lambda *_: (None, None)
    for score, nodes in [(98, ["B"]), (108, ["X"])]:
        board = {"c": {"nodes": nodes}}
        p.remember(p.rank(score, board), score, board, {})
    finished = []

    def spare(trial, *, fewer_than):
        assert trial.best != 98  # a lower gross score was never a contender
        if fewer_than == 1:
            return False
        trial.best, trial.whole = 106, {"c": {"nodes": ["A", "X"]}}
        return True

    def finish(trial):
        finished.append(trial.best)
        trial.best = 104  # final net 99 instead of the provisional 101

    monkeypatch.setattr(exact_exchange.Polish, "spare", spare)
    monkeypatch.setattr(exact_exchange.Polish, "finish", finish)
    p.cheaper()
    assert finished == [106]
    assert (p.best, p.resets(p.whole)) == (100, 0)


def test_reset_loser_stops_at_an_equal_rank_with_the_incumbents_reset_count(monkeypatch):
    import exact_exchange

    p = object.__new__(exact_exchange.Polish)
    p.plan = NS(reset_penalty=5, owned={"c": ["A", "B"]}, should_stop=None)
    p.whole, p.best, p.deal = {"c": {"nodes": ["A"]}}, 100, {}
    p.asked, p.deferred = set(), {}
    p.measured = lambda *_: (None, None)
    board = {"c": {"nodes": []}}
    p.remember(p.rank(104, board), 104, board, {})
    steps = []

    def spare(trial, *, fewer_than):
        steps.append(fewer_than)
        if fewer_than == 1:
            return False
        trial.best, trial.whole = 100, {"c": {"nodes": ["B"]}}
        return True

    monkeypatch.setattr(exact_exchange.Polish, "spare", spare)
    monkeypatch.setattr(exact_exchange.Polish, "finish", lambda _: pytest.fail("finished a tie"))
    p.cheaper()
    assert steps == [2]


def test_reset_loser_retains_the_best_offer_per_count_and_only_descends(monkeypatch):
    import board_plan_fast as fast
    import exact_exchange

    p = object.__new__(exact_exchange.Polish)
    p.plan = NS(reset_penalty=5, owned={"c": ["A", "B"]}, _fast_static=None)
    p.whole, p.best, p.deal = {"c": {"nodes": ["A", "B"]}}, 100, {}
    p.log, p.seen, p.waiting, p.asked, p.deferred = [], set(), [], set(), {}
    monkeypatch.setattr(fast, "violations", lambda *_: [])
    scores = {"X": 106, "Y": 109, "Z": 107, "D": 115, "A": 108}
    p.value = lambda whole, *_a, **_kw: (scores[whole["c"]["nodes"][0]], {})

    def options(nodes):
        return [(1, n, {"c": {"nodes": [n]}}) for n in nodes]

    assert not p._step("near", options("XYZ"), NS(), {}, p.NEAR)
    assert p.deferred[2][1:3] == (109, {"c": {"nodes": ["Y"]}})
    assert p._step("spare", options("DA"), NS(), {}, p.SAME, fewer_than=2)
    assert (p.best, p.resets(p.whole)) == (108, 1)


def test_a_step_keeps_the_best_candidate_and_at_the_same_score_the_fewest_resets(monkeypatch):
    """`Polish._step` on a stand-in score: the higher score net of the resets' price wins, the same
    score with fewer resets too, and the same plan is never scored twice."""
    import board_plan_fast as fast
    import exact_exchange

    monkeypatch.setattr(fast, "violations", lambda plan, tables, board: [])
    values = {("A",): 100.0, ("A", "B"): 100.0, ("C",): 103.0, ("B", "C"): 103.0, ("D",): 90.0}
    asked = []

    def polish(penalty):
        p = object.__new__(exact_exchange.Polish)
        p.plan = NS(reset_penalty=penalty, owned={"chr-1": ["A", "B"]}, _fast_static=None)
        p.log, p.seen, p.waiting, p.asked = [], set(), [], set()
        p.whole, p.best, p.deal = {"chr-1": {"nodes": ["A"]}}, 100.0, {}

        def value(whole, deal, **_k):
            nodes = tuple(whole["chr-1"]["nodes"])
            asked.append(nodes)
            return values[nodes], {("chr-1", "S"): nodes[0]}

        p.value = value
        return p

    def options(*nodes):
        return [(float(k), str(k), {"chr-1": {"nodes": list(n)}}) for k, n in enumerate(nodes)]

    p = polish(0.0)
    assert p._step("t", options(("D",)), NS(), {}, p.NEAR) is False
    # one reset less at the same score
    assert p._step("t", options(("A", "B")), NS(), {}, p.NEAR) and p.whole["chr-1"]["nodes"] == ["A", "B"]
    assert p._step("t", options(("C",), ("B", "C")), NS(), {}, p.NEAR)
    assert (p.whole["chr-1"]["nodes"], p.best, p.deal) == (["B", "C"], 103.0, {("chr-1", "S"): "B"})
    count = len(asked)
    assert p._step("t", options(("C",), ("B", "C")), NS(), {}, p.NEAR) is False and len(asked) == count
    # a reset that must earn 5 does not for 3
    dear = polish(5.0)
    assert dear._step("t", options(("C",)), NS(), {}, dear.NEAR) is False
    # A reset already in the plan also has to earn its price.
    dear.best = 101.0
    assert dear._step("t", options(("A", "B")), NS(), {}, dear.NEAR)
    assert dear.best == 100.0 and dear.resets(dear.whole) == 0
    free = polish(0.0)
    free.best = 101.0
    assert not free._step("t", options(("A", "B")), NS(), {}, free.NEAR)
    # a higher score without a node the request asks for does not stand
    wants = polish(0.0)
    wants.asked = {("chr-1", "A"), ("chr-1", "Z")}
    assert wants._step("t", options(("C",)), NS(), {}, wants.NEAR) is False
    assert wants._step("t", options(("A", "B")), NS(), {}, wants.NEAR)


def test_the_planner_leaves_a_cooldown_count_for_what_its_points_buy_elsewhere(planned):
    """A team whose best plan holds one cooldown node fewer than the plan the search reaches first,
    and other nodes for its points: bought on the values around the first plan, it looks worse."""
    team = (
        "card-00002-5-uniq-0104-00",
        "card-00031-5-uniq-0105-00",
        "card-03005-5-uniq-0037-00",
        "card-04003-5-uniq-0044-00",
        "card-04013-4-cmmn-0000-00",
    )
    case = ("m0405", "card-04003-5-uniq-0044-00", team)
    got = planned(case)
    assert got.again == got.score and got.cost["affordable"] is True and not _broken(got)
    assert got.score >= planned(case, "milp").score


def test_song_bonuses_past_the_cap_come_off_while_the_score_stays(monkeypatch):
    """`Polish.trim` on a stand-in score: on a singer's board off the team the outermost bonuses go
    while the score is the same, and a bonus that counts, the account's own, one under a card, one a
    path goes through and the team's boards stay."""
    import board_plan_fast as fast
    import exact_exchange

    def board(names, *, owned=()):
        path = ["ROOT", *names]
        near = {
            n: [m for m in (path[i - 1] if i else None, *path[i + 1 : i + 2]) if m]
            for i, n in enumerate(path)
        }
        return {"adj": near, "owned": set(owned), "fix1": {"ROOT"}}

    boards = {
        "chr-1": board(["Y-1"]),  # of the team
        "chr-2": board(["Y-1", "Y-2", "Y-3"]),
        "chr-3": board(["Y-1", "Y-2"], owned=["Y-1", "Y-2"]),
        "chr-4": board(["Y-1", "YS-1"]),
        "chr-5": board(["Y-1", "Y-2", "Y-3"]),  # the request asks for Y-2
    }
    monkeypatch.setattr(fast, "_static", lambda plan: NS(boards=boards))

    class Handle:
        """Only chr-2's first bonus counts."""

        state = (100.0, 0)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return None

        def trial(self, nodes):
            return (90.0 if nodes[0][0] == index["chr-2", "Y-1"] else 100.0, 0)

        def keep(self):
            return None

    every = [(c, n) for c, b in boards.items() for n in b["adj"] if n != "ROOT"]
    index = {key: i for i, key in enumerate(every)}
    p = object.__new__(exact_exchange.Polish)
    p.plan = NS()
    p.exact = NS(handle=lambda whole, deal: Handle(), index=index)
    p.spares, p.asked = frozenset({"chr-2", "chr-3", "chr-4", "chr-5"}), {("chr-5", "Y-2")}
    p.whole = {c: {"nodes": sorted(b["adj"])} for c, b in boards.items()}
    p.best, p.deal = 100.0, {("chr-4", "YS-1"): "card"}
    p.trim()
    assert {c: b["nodes"] for c, b in p.whole.items()} == {
        "chr-1": ["ROOT", "Y-1"],
        "chr-2": ["ROOT", "Y-1"],
        "chr-3": ["ROOT", "Y-1", "Y-2"],
        "chr-4": ["ROOT", "Y-1", "YS-1"],
        "chr-5": ["ROOT", "Y-1", "Y-2"],
    }
    assert p.best == 100.0


# the song of SOLO with its one singer (chr-04003) off the team
OFF = ("m0112", "card-00019-5-uniq-0108-00", MEMBERS)


def test_a_node_asked_for_on_a_singer_s_board_off_the_team_is_bought(planned):
    plain = planned(OFF)
    import board_plan_fast as fast

    b = fast._static(plain.solver).boards["chr-04003"]
    free = [n for n in sorted(b["nodes"]) if n[0] == "Y" and n not in b["owned"] and n not in b["fix0"]]
    wanted = free[:3]
    got = planned(OFF, targets=[{"chr": "chr-04003", "node": n, "mode": "buy"} for n in wanted])
    milp = planned(OFF, "milp", targets=[{"chr": "chr-04003", "node": n, "mode": "buy"} for n in wanted])
    held = {n for n in wanted if n in milp.whole["chr-04003"]["nodes"]}
    assert held and held <= set(got.whole["chr-04003"]["nodes"])
    assert got.again == got.score and got.cost["affordable"] is True and not _broken(got)


@pytest.mark.parametrize(
    "case",
    [
        # the song bonuses, the socket and the card that multiply them in place of reds
        (
            "m0069",
            "card-06003-4-cmmn-0000-00",
            (
                "card-00031-5-uniq-0105-00",
                "card-03001-5-uniq-0033-00",
                "card-03002-5-uniq-0034-00",
                "card-03005-5-uniq-0037-00",
                "card-03006-5-uniq-0107-00",
            ),
        ),
        # the same in place of the whole cooldown and rate branch of a leader who is a member too
        (
            "m0115",
            "card-03005-5-uniq-0037-00",
            (
                "card-00031-5-uniq-0105-00",
                "card-00034-5-uniq-0027-00",
                "card-03005-5-uniq-0037-00",
                "card-03006-5-uniq-0038-00",
                "card-06005-5-uniq-0061-00",
            ),
        ),
    ],
    ids=["reds", "act"],
)
def test_the_one_singer_s_board_is_filled_the_other_way_when_that_pays(planned, case):
    got = planned(case)
    assert got.again == got.score and got.cost["affordable"] is True and not _broken(got)
    assert got.score >= planned(case, "milp").score


def test_a_card_and_the_nodes_it_multiplies_come_in_together(planned):
    """The one singer leads, off the members: with another card in the yellow socket of the leader's
    board other song bonuses pay, and neither the card nor its nodes pay alone."""
    team = (
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-00034-5-uniq-0027-00",
        "card-03002-5-uniq-0034-00",
        "card-03003-5-uniq-0035-00",
    )
    case = ("m0116", "card-03006-5-uniq-0038-00", team)
    got, milp = planned(case, reset_min_gain=0.01), planned(case, "milp", reset_min_gain=0.01)
    price = got.solver.reset_penalty
    assert got.again == got.score and got.cost["affordable"] is True and not _broken(got)
    assert got.score - price * got.cost["resets"] >= milp.score - price * milp.cost["resets"]


def test_the_other_cards_are_one_of_each_reach_and_none_of_the_team_s():
    """`Polish.other_cards` on a stand-in board: five song bonuses of 5, a socket, and cards that
    multiply some of them."""
    import exact_exchange

    nodes = ["Y-1", "Y-2", "Y-3", "Y-4", "Y-5", "R-1"]
    reach = {  # card: (the nodes it reaches from S-004, what it adds to each)
        "here": ({"Y-1", "Y-2"}, 1.5),
        "same-reach": ({"Y-1", "Y-2", "R-1"}, 2.0),  # the same bonuses as the card there
        "wide-strong": ({"Y-1", "Y-2", "Y-3", "Y-4", "Y-5"}, 1.6),  # in a socket of the team
        "wide": ({"Y-1", "Y-2", "Y-3", "Y-4", "Y-5"}, 1.1),  # in a socket of the bench
        "wide-weak": ({"Y-1", "Y-2", "Y-3", "Y-4", "Y-5"}, 0.5),
        "far": ({"Y-5"}, 2.5),
        "reds": ({"R-1"}, 3.0),
    }
    index = {("chr-1", n): i for i, n in enumerate(nodes)}

    def multipliers(deal):
        out = [1.0] * len(nodes)
        for (c, s), card in deal.items():
            if (c, s) == ("chr-1", "S-004"):
                for n in reach[card][0]:
                    out[index[c, n]] += reach[card][1]
        return out

    deal = {("chr-1", "S-004"): "here", ("chr-2", "S-001"): "wide-strong", ("chr-9", "S-001"): "wide"}
    kinds = sorted(reach, key=lambda c: -reach[c][1])
    now = multipliers(deal)
    p = object.__new__(exact_exchange.Polish)
    p.deal, p.searched = deal, {"chr-1", "chr-2"}
    p.whole = {"chr-1": {"nodes": ["ROOT", "S-004", "Y-1", "Y-2"]}}
    capn = {n: [(0, 5.0 * now[index["chr-1", n]])] for n in nodes if n[0] == "Y"}
    p.inputs = (NS(boards={"chr-1": {"capn": capn}}), {})
    sockets = {("chr-1", "S-003"): 0, ("chr-1", "S-004"): 1, ("chr-2", "S-001"): 2, ("chr-9", "S-001"): 3}
    p.exact = NS(
        index=index,
        socket=sockets,
        kinds=kinds,
        by_kind={c: [c] for c in reach},
        multipliers=multipliers,
        held={},
    )
    # S-003 is closed; the reach of the card there, the reds and the team's card are left out
    assert [(round(gain, 6), socket, card) for gain, socket, card in p.other_cards("chr-1")] == [
        (27.5, "S-004", "wide"),
        (12.5, "S-004", "far"),
    ]


def test_every_node_asked_for_that_the_milp_buys_is_bought_on_any_board(planned):
    """Buy if possible on the leader's board, a member's, a singer's off the team and a holomem's who
    neither plays nor sings, all in one request."""
    import board_plan_fast as fast

    plain = planned(OFF)
    boards = fast._static(plain.solver).boards
    bench = next(c for c in plain.solver.bench_chars if c not in plain.solver.singers and c in boards)
    wanted = []
    for cid, letters in (("chr-00019", "RG"), ("chr-03005", "BG"), ("chr-04003", "Y"), (bench, "G")):
        b, held = boards[cid], set(plain.whole[cid]["nodes"])
        free = [n for n in b["nodes"] if n[0] in letters and n not in held and n not in b["fix0"]]
        # a node the plan is next to, the cheapest: one it could have bought
        near = [n for n in free if any(m in held for m in b["adj"][n])]
        if near:
            wanted.append((cid, min(near, key=lambda n: (b["pts"][n], n))))
    assert len({c for c, _n in wanted}) >= 3
    targets = [{"chr": c, "node": n, "mode": "buy"} for c, n in wanted]
    got, milp = planned(OFF, targets=targets), planned(OFF, "milp", targets=targets)
    bought = {(c, n) for c, n in wanted if n in milp.whole[c]["nodes"]}
    assert bought and all(n in got.whole[c]["nodes"] for c, n in bought)
    assert got.again == got.score and got.cost["affordable"] is True and not _broken(got)


def test_nodes_asked_for_in_a_branch_that_pays_nothing_off_the_team_are_bought(planned):
    """The far end of a bench holomem's blue and red branches, asked for as the page asks: bought with
    the path when its points pay for it, by every planner; the farthest red of a holomem whose points
    do not reach it is not, and the plan is served all the same."""
    import board_plan_fast as fast

    plain = planned(OFF).solver
    boards, prices, spare = fast._static(plain).boards, plain.prices, {}
    for c in plain.bench_chars:
        free = int(plain.points[c]) - sum(prices.get(n, {}).get("points", 0) for n in boards[c]["owned"])
        if c not in plain.singers and not any(n[0] in "BR" for n in boards[c]["owned"]):
            spare[c] = free
    rich, poor = max(spare, key=lambda c: spare[c]), min(spare, key=lambda c: spare[c])
    far = {c: max(n for n in plain.graphs[c] if n[0] == "R") for c in (rich, poor)}
    whole_red = sum(prices[n]["points"] for n in plain.graphs[poor] if n[0] == "R")
    wanted = [(rich, "B-031"), (rich, far[rich])]
    assert spare[rich] > 100, "the account has a bench holomem with points to spare"
    for planner in ("exact", "fast", "milp"):
        targets = [{"chr": c, "node": n, "mode": "buy"} for c, n in wanted]
        got = planned(OFF, planner, targets=targets)
        assert all(n in got.whole[c]["nodes"] for c, n in wanted), planner
        assert got.cost["affordable"] is True and not _broken(got)
        if whole_red > int(plain.points[poor]):
            # every red of a board that cannot hold them all: as many as fit, and a plan still
            reds = [n for n in plain.graphs[poor] if n[0] == "R"]
            got = planned(OFF, planner, targets=[{"chr": poor, "node": n, "mode": "buy"} for n in reds])
            held = sum(n in got.whole[poor]["nodes"] for n in reds)
            assert 0 < held < len(reds) and got.cost["affordable"] is True and not _broken(got), planner


def test_nodes_asked_for_that_just_fit_a_board_are_all_bought(planned):
    """Ten nodes that leave their board no points to spare: the fast planner's first plan is one short,
    and the row is served with all of them."""
    asked = "B-031 G-019 G-024 R-001 R-006 R-019 R-054 R-062 R-064 Y-005".split()
    targets = [{"chr": "chr-03006", "node": n, "mode": "buy"} for n in asked]
    milp = planned(SOLO, "milp", targets=targets, reset_min_gain=0.01)
    if not set(asked) <= set(milp.whole["chr-03006"]["nodes"]):
        pytest.skip("this account's board has no room for the ten")
    got = planned(SOLO, targets=targets, reset_min_gain=0.01)
    assert set(asked) <= set(got.whole["chr-03006"]["nodes"])
    assert got.again == got.score
    assert got.cost["affordable"] is True and not _broken(got)


def test_what_the_resets_buy_is_told_by_the_row_s_own_planner(monkeypatch):
    """`row_detail.reset_price`: a row of the exact planner is compared with plans made as the row's was,
    with other options; a plan the wallet cannot fund is told, and another planner's row keeps the
    plain plans."""
    import board_plan_solver as bps
    import materials_plan as mp
    import ondemand
    import row_detail

    import hbuilder.solver.parallel_refine as pr

    monkeypatch.setattr(pr, "plan_context", lambda ctx, team, bench: (team, bench))
    monkeypatch.setattr(
        row_detail, "leaf_detail", lambda b, *_a, **_k: {"song_est": b["ctx"][0], "song_max": 0}
    )
    monkeypatch.setattr(
        row_detail, "CAPTURED_BOARD", NS(read_text=lambda _e: '{"chr-1": {"nodes": ["A", "B"]}}')
    )
    monkeypatch.setattr(mp, "plan_optimal", lambda *_a: None)
    plain: list = []

    def another(_leader, _members, _song, opts):
        plain.append(opts["reset_min_gain"])
        return 70.0, {}, {"chr-1": {"nodes": ["A"]}}

    monkeypatch.setattr(mp, "plan_for", another)
    asked: list = []

    def own(*, override):
        asked.append(override)
        if override["max_resets"] == 0:
            raise ValueError("the wallet cannot fund a plan for this team")
        return (90.0 + len(asked), {}, {"chr-1": {"nodes": ["A"]}}), True, False

    team = NS(leader=NS(id="l"), members=[NS(id="m")])
    a = ondemand.parse_assumptions(PLAN)

    def price():
        return row_detail.reset_price(
            {"ctx": None}, team, "m0112", a, refine=False, current=(5, 100.0), for_max=False, plan=own
        )["points"]

    monkeypatch.setattr(bps, "PLANNER_EXPECTED", "exact")
    got = {p["label"]: (p["resets"], p["score"]) for p in price()}
    assert not plain and asked == [o for _label, o in row_detail.RESET_PRICE_POINTS]
    assert got == {
        "This plan": (5, 100.0),
        "No resets": (None, None),
        "Each reset earns 0.2 %": (1, 92.0),
        "Each reset earns 0.05 %": (1, 93.0),
    }
    monkeypatch.setattr(bps, "PLANNER_EXPECTED", "milp")
    assert {p["score"] for p in price()} == {100.0, 70.0}
    assert len(asked) == len(plain) == len(row_detail.RESET_PRICE_POINTS)


def test_exact_boards_give_the_leaf_s_number(planned):
    """The program over every node a plan may hold, at a plan and its cards: the leaf's score."""
    import exact_exchange

    got = planned(SOLO)
    side = got.improver
    from hbuilder.domain.team import Team

    team = Team(leader=side.by_id[side.ids[0]], members=tuple(side.by_id[c] for c in side.ids[1:]))
    nodes = {c: set(v["nodes"]) | {"G-001", "S-001"} for c, v in got.whole.items()}
    from hbuilder.solver.parallel_refine import RefinePool

    with RefinePool(side.leaf, workers=1) as helper:
        exact = exact_exchange.ExactBoards(
            dataclasses.replace(side.leaf), team, side.chart, helper._tree_for, helper._budget_for, nodes
        )
        handle = exact.handle(got.whole, side.deal)
        assert handle.state[0] == got.score
        handle.close()
