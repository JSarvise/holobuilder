"""The plan a row is served on, for the expectation and for the Max, with or without a cap: the
joint planner's (`joint_plan`) on the account's own data. It scores what its judge says and never
less than the two-stage MILP's plan, it is paid and breaks no permission, the same request gives
the same plan, and a plan that breaks the request is never the answer.

Real data (the account's cards, boards and wallet, the charts); the tests that need it skip
without it. Read-only."""

from __future__ import annotations

import dataclasses
import json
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
# a team whose best plan under a reset cap is far from the plan its climb starts at
CAPPED = (
    "m0090",
    "card-00023-5-uniq-0019-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00019-5-uniq-0108-00",
        "card-00023-5-uniq-0019-00",
        "card-00031-5-uniq-0105-00",
        "card-03002-5-uniq-0034-00",
    ),
)
# one a better plan is found for, near the whole width of the wider purchase
WIDE = (
    "m0111",
    "card-00019-5-uniq-0016-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00015-3-nrml-0003-00",
        "card-03003-5-uniq-0035-00",
        "card-03005-5-uniq-0037-00",
        "card-03006-5-uniq-0107-00",
    ),
)


@pytest.fixture
def planned(monkeypatch):
    """`(case, planner, objective, difficulty, changed plan options) -> what the row's own route plans`: the plan, its
    score, the planner's `_Plan` and what the plan costs. `planner` "joint" is the row's own
    (`materials_plan._joint`); "tables" the one that buys from tables (`table_opts`), `first` the plan it goes on
    from; "milp" the two-stage MILP, the plan a pool or a screen is made by."""
    if shutil.which("gcc") is None:
        pytest.skip("requires kernel compiler")
    from support import kernels

    dumps = HERE.parent / "recon/proxy/dumps"
    if not all(
        (dumps / n).exists()
        for n in ("board_state.json", "inventory.json", "charts.json", "card_params.json")
    ):
        pytest.skip("dumps/ not on this checkout")
    import board_plan_solver as bps
    import joint_plan
    import materials_plan as mp
    import ondemand
    import row_detail
    import team_buy

    from hbuilder.solver.parallel_refine import RefinePool

    seen: dict = {}
    solve = bps._solve_milp

    def capture(plan, *a, **k):
        seen["plan"] = plan
        return solve(plan, *a, **k)

    def told(call):
        def asked(self, plan):
            seen["plan"] = plan
            return call(self, plan)

        return asked

    monkeypatch.setattr(bps, "_solve_milp", capture)
    for some in (joint_plan.Planner, team_buy.Buyer):
        monkeypatch.setattr(some, "__call__", told(some.__call__))

    def run(case, planner="joint", *, objective="expected", difficulty="EXPERT", first=None, **changes):
        song, leader, members = case
        mp._PLANS.clear()
        a = ondemand.parse_assumptions({**PLAN, **changes})
        built = row_detail._leaf_inputs("account", song, difficulty, a, ("mobile", False))
        if any(c not in built["by_id"] for c in (leader, *members)):
            pytest.skip("the team is not in this account's pool")
        opts = mp.judged_opts(a.plan_opts(objective), a, difficulty, built["ctx"])
        if planner == "tables":
            opts = mp.table_opts(opts)
        chart = mp.chart_song(song, difficulty)
        with RefinePool(built["ctx"], workers=1) as helper:
            leaf = mp.objective_leaf(built["ctx"], opts)
            side = (leaf, built["by_id"], helper._tree_for, helper._budget_for, leader, members, None)
            judge = mp.leaf_judge(*side)
            joint = mp._joint(*side, opts, chart, first) if planner != "milp" else None
            assert (joint is None) == (planner == "milp")
            scored: dict = {}
            plan = mp.plan_for(
                leader,
                members,
                chart,
                opts,
                judge=judge,
                scored=scored,
                dealer=mp._dealer(*side, opts),
                joint=joint,
            )
            again = judge(plan[0], plan[1])
        held = mp.held_plan(leader, members, chart, opts)
        mp._PLANS.clear()
        return NS(
            whole=plan[2],
            score=scored["score"],
            again=again,
            joint=joint,
            solver=seen["plan"],
            held=held,
            cost=row_detail._whole_plan_cost(plan[2], built["ctx"]),
            captured=mp._read("board_state.json"),
        )

    # the compiled kernels the server runs on, for this test only
    with kernels.as_the_server():
        yield run


def _broken(got) -> list[str]:
    import board_plan_fast as fast

    return fast.violations(got.solver, None, got.whole)


@pytest.mark.parametrize("case", [SOLO, EVERYONE], ids=["solo", "everyone"])
def test_the_plan_served_scores_what_its_search_said_and_no_less_than_the_others(planned, case):
    got = planned(case)
    assert got.joint.value == got.score
    # the score the search ended on is the leaf's on the very boards and cards served
    assert got.again == got.score
    assert got.cost["affordable"] is True and not _broken(got)
    # a first plan and a whole one are one plan: no other candidate follows it
    assert len(got.held) == 3 and got.held[2] is False
    assert got.score >= planned(case, "milp").score
    # every card stands in one socket of the plan
    cards = [(c, s, card) for c, b in got.whole.items() for s, card in b["slots"].items()]
    assert len({card for _c, _s, card in cards}) == len(cards)
    assert all(s in got.whole[c]["nodes"] for c, s, _card in cards)


def test_a_purchase_its_callback_count_stops_still_ends_above_the_two_stage_plan(planned, monkeypatch):
    """For the Max under a reset cap: whole, or cut after a hundred callbacks, the full purchase leaves
    a legal plan that keeps the cap and scores no less than the two-stage MILP's."""
    import joint_plan

    request = {"objective": "max", "difficulty": "HARD", "max_resets": 6, "reset_min_gain": 0.01}
    floor = planned(CAPPED, "milp", **request)
    whole = planned(CAPPED, **request)
    monkeypatch.setattr(joint_plan, "CALLS", 100)
    cut = planned(CAPPED, **request)
    assert whole.solver.clock["joint"]["stopped"] == 0
    assert cut.solver.clock["joint"]["stopped"] > 0
    for got in (whole, cut):
        assert got.cost["resets"] <= 6 and got.cost["affordable"] is True and not _broken(got)
        assert got.again == got.score >= floor.score


def test_the_same_request_gives_the_same_plan(planned):
    first, second = planned(SOLO), planned(SOLO)
    assert first.whole == second.whole and first.score == second.score


def test_the_core_and_its_reference_make_every_solve_of_the_plan(planned, monkeypatch):
    """`HB_FAST_NATIVE=check` raises at the first put that differs."""
    import board_plan_fast as fast

    monkeypatch.setattr(fast, "NATIVE", "check")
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
    for planner in ("joint", "milp"):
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
    """`row_detail.reset_price`: a row is compared with plans made as the row's was, with other
    options, and never with a plan of another planner; a plan the wallet cannot fund is told."""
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

    got = {p["label"]: (p["resets"], p["score"]) for p in price()}
    assert not plain and asked == [o for _label, o in row_detail.RESET_PRICE_POINTS]
    assert got == {
        "This plan": (5, 100.0),
        "No resets": (None, None),
        "Each reset earns 0.2 %": (1, 92.0),
        "Each reset earns 0.05 %": (1, 93.0),
    }


def test_exact_boards_give_the_leaf_s_number(planned):
    """The program over every node a plan may hold, at a plan and its cards: the leaf's score."""
    import exact_exchange

    got = planned(SOLO)
    side = got.joint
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


def test_a_plan_that_breaks_the_request_is_never_answered(planned):
    """Every rule of the request is checked on the plan that comes out (`joint_plan.check`): a node
    to keep dropped, a card twice."""
    import joint_plan

    got = planned(SOLO)
    side = got.joint
    c, kept = min(
        (c, n)
        for c, v in got.whole.items()
        for n in set(v["nodes"]) & set(got.solver.owned.get(c) or ())
        if n != joint_plan.ROOT
    )
    q = NS(exact=NS(cards=frozenset(side.deal.values())))
    joint_plan.check(q, got.solver, None, {(c, kept)}, got.whole, side.deal)
    dropped = {**got.whole, c: {**got.whole[c], "nodes": [n for n in got.whole[c]["nodes"] if n != kept]}}
    with pytest.raises(joint_plan.IllegalPlan, match="a node to keep was dropped"):
        joint_plan.check(q, got.solver, None, {(c, kept)}, dropped, side.deal)
    assert len(side.deal) > 1, "the plan deals two cards"
    first, second = sorted(side.deal)[:2]
    with pytest.raises(joint_plan.IllegalPlan, match="a card twice"):
        joint_plan.check(q, got.solver, None, set(), got.whole, {**side.deal, second: side.deal[first]})


def test_the_boards_a_screen_reads_are_those_of_its_plan_and_cards(planned, monkeypatch):
    """`ExactBoards.boards_under` takes from the screen before it every board neither the plan's nodes nor
    its cards changed: over a plan's screens the boards, their order and their digests are those looked
    for with nothing held, whatever screen came before."""
    import copy

    import exact_exchange as ee

    real, seen = ee.ExactBoards.boards_under, []

    def checked(self, whole, mult):
        alone = copy.copy(self)
        alone._under, alone._screened = None, {}
        before = self._under
        boards, digests = real(self, whole, mult)
        plain, _digests = real(alone, whole, mult)
        assert list(boards) == list(plain) == list(digests) and boards == plain
        assert all(digests[name].board is board for name, board in boards.items())
        if before is not None:
            seen.append(sum(boards[name] is board for name, board in before[2].items()) / len(boards))
        return boards, digests

    monkeypatch.setattr(ee.ExactBoards, "boards_under", checked)
    planned(SOLO)
    # most boards are the screen's before, and some are not
    assert seen and min(seen) < 1 and sum(seen) / len(seen) > 0.8


# a team whose climb ends past the group bonus's cap: a better plan changes nodes of several boards at
# once, each of them dearer alone than a purchase of the climb moves
SHARED = ("m0342", "card-00006-4-cmmn-0000-00", MEMBERS)


def _group_bonus(solver, whole) -> float:
    """What the greens of the plan `whole` add to the group bonus they fill the most, before its cap."""
    import board_plan_fast as fast
    import board_plan_solver as bps

    static = fast._static(solver)
    got = [0.0] * len(static.caps)
    for c, b in static.boards.items():
        for n in whole[c]["nodes"]:
            for term, amount in b["capn"].get(n, ()):
                got[term] += amount
    return max(g for g, (_slope, cap) in zip(got, static.caps) if cap == bps.GROUPING_ALL_CAP)


def test_a_row_shown_is_served_on_the_wider_purchase_from_its_finished_plan(planned, monkeypatch, tmp_path):
    """The funnel of one song buys once more, and wider, from the plan of a row it shows. The same request
    asked again starts from the plan served and answers the same, and so does the row's detail in a server
    that holds no plan yet."""
    import kept
    import materials_plan as mp
    import ondemand
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    first = planned(SHARED, objective="max")
    monkeypatch.setenv(kept.ENV_FOLDER, str(tmp_path))
    monkeypatch.setenv(kept.ENV_CODE, "test")
    song, leader, members = SHARED
    a = ondemand.parse_assumptions(PLAN)
    built = row_detail._leaf_inputs("account", song, "EXPERT", a, ("mobile", False))
    opts = mp.judged_opts(a.plan_opts("max"), a, "EXPERT", built["ctx"])

    def served():
        held = mp.carried_plan(leader, members, song, opts)
        funnel = mp.Funnel(
            [(0, leader, members, song, None, opts, held)],
            rank=lambda k, value: (-value, k),
            on_plan=lambda out: mp.remember(leader, members, song, opts, out[4]),
        )
        with RefinePool(built["ctx"], workers=1) as pool:
            mp.run_funnels(pool, [funnel])
        assert not funnel.failed
        return funnel

    once = served()
    assert once.first[0][1] == first.score < once.got[0][1]
    whole = once.got[0][4][1][2]
    assert _group_bonus(first.solver, first.whole) > 900 >= _group_bonus(first.solver, whole)
    assert row_detail._whole_plan_cost(whole, built["ctx"])["affordable"] is True
    again = served()
    assert again.got[0][1] == once.got[0][1] and again.got[0][4][1][2] == whole
    assert not again.started
    mp._PLANS.clear()
    detail = mp.plan_for(leader, members, song, opts, made_from=built["ctx"].made_from)
    assert detail is not None and detail[2] == whole

    def opened(**kw):
        row = row_detail.two_stage_detail(
            "account", song, "EXPERT", leader, members, assumptions=a, objective="max", **kw
        )
        mp._PLANS.clear()
        return row

    # a team file has the plan its row is served on: read elsewhere, with no plan kept, it gives the same row
    shown = opened(want_plan=True)
    monkeypatch.setattr(kept, "active", lambda: None)
    plan = json.loads(json.dumps(shown.pop("served_plan")))
    assert plan["whole"] == whole and opened(served_plan=plan) == shown
    # whether its solves ended is the file's word too
    assert shown["plan_optimal"] is True
    assert opened(served_plan={**plan, "optimal": False}) == {**shown, "plan_optimal": False}
    # without it the row is planned again, on its first plan
    again = opened()
    assert again["song_max"] < shown["song_max"]
    # and so it is with a plan that breaks a rule of the request, or that is not one
    name = next(c for c, b in whole.items() if len(b["slots"]) > 1)
    first, second = sorted(whole[name]["slots"])[:2]
    twice = {**whole[name], "slots": {**whole[name]["slots"], second: whole[name]["slots"][first]}}
    for wrong, why in (
        ({**plan, "whole": {**whole, name: twice}}, "a card twice"),
        ({**plan, "whole": {c: b for c, b in whole.items() if c != name}}, name),
        ({"whole": whole}, "not a plan"),
        ("x", "not a plan"),
    ):
        got = opened(served_plan=wrong)
        assert why in got.pop("plan_refused") and got == again


def test_the_wider_purchase_is_one_solve_to_its_own_gap(planned, monkeypatch):
    """Under a reset cap too, where a purchase of a climb is solved a second time with more columns."""
    import joint_plan

    got = planned(CAPPED, objective="max", difficulty="HARD", max_resets=6, reset_min_gain=0.01)
    seen: list = []
    run = joint_plan._Model.run

    def solved(self):
        seen.append(tuple(self.h.getOptionValue(k)[1] for k in ("mip_rel_gap", "mip_max_nodes")))
        run(self)

    monkeypatch.setattr(joint_plan._Model, "run", solved)
    # nothing the bound says ends it before it is solved
    relaxed = joint_plan._relaxed
    monkeypatch.setattr(
        joint_plan, "_relaxed", lambda *a: (lambda z, xs, rc: (z + 1e6, xs, rc))(*relaxed(*a))
    )
    monkeypatch.setattr(got.joint, "first", {"team": got.whole})
    assert got.joint(got.solver) is not None
    assert seen == [(joint_plan.WIDER_LEFT, joint_plan.NODES)]


def test_the_wider_purchase_moves_what_costs_up_to_its_width(planned, monkeypatch):
    """A better plan of this team holds nodes that cost between half of `WIDER` and all of it."""
    import joint_plan

    got = planned(WIDE, objective="max")
    monkeypatch.setattr(got.joint, "first", {"team": got.whole})
    assert got.joint(got.solver) is not None and got.joint.value > got.score
    monkeypatch.setattr(joint_plan, "WIDER", joint_plan.WIDER / 2)
    assert got.joint(got.solver) is not None and got.joint.value == got.score


def test_the_wider_purchase_starts_from_the_cards_of_the_finished_plan(planned, monkeypatch):
    """Not from those the leaf deals on its nodes: a plan's cards were bought with them."""
    import joint_plan

    from hbuilder.solver import common_board as cb

    got = planned(SHARED, objective="max")
    first = {c: {"nodes": list(b["nodes"]), "slots": dict(b["slots"])} for c, b in got.whole.items()}
    # the finished plan with one of its cards left out, which a deal on its nodes puts back
    name = next(c for c, b in first.items() if b["slots"])
    first[name]["slots"].popitem()
    started: list = []
    monkeypatch.setattr(
        joint_plan,
        "climb",
        lambda _q, _plan, _exact, whole, deal, _cap, **kw: started.append((whole, deal, kw)),
    )
    monkeypatch.setattr(got.joint, "first", {"team": first})
    assert got.joint(got.solver) is None
    ((whole, deal, kw),) = started
    assert kw == {"wider": joint_plan.WIDER}
    assert deal == dict(cb.from_payload({"team": first}).deal)
    assert all(set(whole[c]["nodes"]) == set(b["nodes"]) for c, b in first.items())
