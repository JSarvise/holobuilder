"""The constructive board planner (`board_plan_fast`): a plan it returns breaks no constraint of
the MILP's, a node on a cycle of the board can be given up to pay for a better one, a material
the wallet lacks is taken back from the board that loses the least, and the reset cap holds."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import board_plan_fast as fast  # noqa: E402
import tree_optimise as to  # noqa: E402

ROOT = to.ROOT
CUBE = to.CURRENCIES[0]


def _plan(graphs, values, points, prices, owned, wallet=None, max_resets=None, team=("chr-1",)):
    """The planner's inputs for boards given as `{chr: {node: [neighbours]}}` (one way is enough)."""
    whole = {}
    for cid, half in graphs.items():
        g: dict = {ROOT: []}
        for n, linked in half.items():
            for m in linked:
                g.setdefault(n, []).append(m)
                g.setdefault(m, []).append(n)
        whole[cid] = {n: sorted(set(v)) for n, v in g.items()}
    chars = list(whole)
    return SimpleNamespace(
        graphs=whole,
        prices=prices,
        owned=owned,
        charged_free=lambda _cid, _node: False,
        oracle=SimpleNamespace(scenario="full-collection-maxed"),
        targets={},
        reset_penalty=0.0,
        all_chars=chars,
        team_chars=list(team),
        bench_set={c for c in chars if c not in team},
        bench_chars=[c for c in chars if c not in team],
        song_mode=False,
        constrained=False,
        branches="GBRY",
        values=values,
        leader_chr=team[0],
        member_chrs=set(team[1:]),
        singers=frozenset(),
        yellow_keys=set(),
        yellow_list=[],
        grouping_terms={},
        points=points,
        act_kind={},
        act_value={},
        wallet=wallet,
        max_resets=max_resets,
        clock={},
        statuses=[],
    )


# a board with a cycle: the root, R-001 and R-002 are joined to one another
CYCLE = {"chr-1": {ROOT: ["R-001", "R-002"], "R-001": ["R-002", "R-003"], "R-002": ["R-004"]}}
VALUES = {"R-001": 5.0, "R-002": 5.0, "R-003": 20.0, "R-004": 30.0}
PRICES = {n: {"points": p} for n, p in (("R-001", 1), ("R-002", 1), ("R-003", 1), ("R-004", 2))}


@pytest.mark.parametrize("start", [(ROOT,), (ROOT, "R-003")])
def test_missing_or_unreachable_required_node_names_the_board_and_node(start):
    plan = _plan(CYCLE, VALUES, {"chr-1": 4}, PRICES, {"chr-1": ["R-001", "R-003"]})
    plan.act_start = {"chr-1": start}
    plan.act_chars = ["chr-1"]
    plan.constrained = True
    plan.branches = "GBY"
    with pytest.raises(fast.ActReservationError, match="chr-1.*act_start.*R-003"):
        fast.solve(plan, {"chr-1": {(0, 0): 0.0}})


def test_a_held_node_on_a_cycle_is_given_up_for_a_better_one():
    """Three points, all spent on R-001, R-002 and R-003 (30). R-004 (30, two points) with R-002
    (35) is better and needs R-003 off and then R-001, which has two held neighbours but cuts
    nothing off once R-003 is gone."""
    plan = _plan(CYCLE, VALUES, {"chr-1": 3}, PRICES, {"chr-1": ["R-001", "R-002", "R-003"]})
    board = fast.solve(plan)
    assert board is not None and fast.violations(plan, None, board) == []
    assert set(board["chr-1"]["nodes"]) == {ROOT, "R-002", "R-004"}
    assert plan.statuses == ["kFast"]


def test_the_reset_cap_keeps_what_the_account_holds():
    plan = _plan(CYCLE, VALUES, {"chr-1": 3}, PRICES, {"chr-1": ["R-001", "R-002", "R-003"]}, max_resets=0)
    board = fast.solve(plan)
    assert board is not None and set(board["chr-1"]["nodes"]) == {ROOT, "R-001", "R-002", "R-003"}


def test_a_material_the_wallet_lacks_comes_back_from_the_board_that_loses_least():
    """The wallet pays for two green nodes and the bench holds two of little worth: the team's
    green node, worth more, is paid by giving up the bench node that loses the least."""
    graphs = {
        "chr-1": {ROOT: ["G-001"]},
        "chr-2": {ROOT: ["G-001"]},
        "chr-3": {ROOT: ["G-002"]},
    }
    values = {"G-001": 50.0, "G-002": 80.0}
    prices = {"G-001": {"points": 1, CUBE: 10}, "G-002": {"points": 1, CUBE: 10}}
    owned = {"chr-2": ["G-001"], "chr-3": ["G-002"]}
    plan = _plan(
        graphs,
        values,
        {"chr-1": 1, "chr-2": 1, "chr-3": 1},
        prices,
        owned,
        wallet=dict.fromkeys(to.CURRENCIES, 0) | {CUBE: 20},
    )
    plan.values = values
    board = fast.solve(plan)
    assert board is not None and fast.violations(plan, None, board) == []
    # G-001 is worth 50 on any board: moving it from chr-2 to chr-1 gains nothing, so it stays
    assert set(board["chr-2"]["nodes"]) == {ROOT, "G-001"}
    assert set(board["chr-3"]["nodes"]) == {ROOT, "G-002"}

    # the team's own node worth more than the least of the bench: that one is given up
    graphs["chr-1"] = {ROOT: ["G-003"]}
    values["G-003"] = 70.0
    prices["G-003"] = {"points": 1, CUBE: 10}
    plan = _plan(
        graphs,
        values,
        {"chr-1": 1, "chr-2": 1, "chr-3": 1},
        prices,
        owned,
        wallet=dict.fromkeys(to.CURRENCIES, 0) | {CUBE: 20},
    )
    board = fast.solve(plan)
    assert board is not None and fast.violations(plan, None, board) == []
    assert set(board["chr-1"]["nodes"]) == {ROOT, "G-003"}
    assert set(board["chr-2"]["nodes"]) == {ROOT}
    assert set(board["chr-3"]["nodes"]) == {ROOT, "G-002"}


def test_several_small_nodes_are_given_up_for_a_large_one():
    """Eight points, all spent, and a node of four points worth 26.7 thousand. Taken one at a time by
    what each loses per point, the last of those that pay for it is a node of four points worth 26.9
    thousand; three small ones of 19.4 thousand between them cover it."""
    values = {"R-001": 700.0, "R-002": 11500.0, "R-003": 7200.0, "R-004": 26900.0, "R-005": 26700.0}
    prices = {n: {"points": p} for n, p in zip(sorted(values), (1, 1, 2, 4, 4))}
    plan = _plan({"chr-1": {ROOT: sorted(values)}}, values, {"chr-1": 8}, prices, {"chr-1": []})
    held = {"chr-1": {"nodes": [ROOT, "R-001", "R-002", "R-003", "R-004"]}}

    def loaded():
        model = fast._Model(plan, None)
        model.load(held)
        b = model.boards["chr-1"]
        path = model.paths(b)["R-005"]
        return model, b, path, fast.FORCE_LOSS * model.value_of(b, path)

    model, b, path, limit = loaded()
    assert path == ["R-005"] and model.short(b, path) == (4, {})
    assert model._fund(b, path, limit, 4, {}) is None
    assert model._cover(b, path, 4, limit)
    assert set(b.sel) == {ROOT, "R-004"}
    # what it would lose is not under the limit: nothing is taken
    model, b, path, _limit = loaded()
    assert not model._cover(b, path, 4, 10000.0) and set(b.sel) == set(held["chr-1"]["nodes"])

    model, b, path, _limit = loaded()
    before = model.objective()
    assert model.force() == 1 and model.objective() > before
    assert set(b.sel) == {ROOT, "R-004", "R-005"}


def test_violations_names_every_broken_constraint():
    plan = _plan(
        CYCLE, VALUES, {"chr-1": 3}, PRICES, {"chr-1": ["R-001"]}, wallet=dict.fromkeys(to.CURRENCIES, 0)
    )
    over = {"chr-1": {"nodes": [ROOT, "R-001", "R-002", "R-004"], "slots": {}}}
    assert any("points over a budget" in v for v in fast.violations(plan, None, over))
    apart = {"chr-1": {"nodes": [ROOT, "R-004"], "slots": {}}}
    assert any("not connected to the root" in v for v in fast.violations(plan, None, apart))
    plan.prices = {**PRICES, "R-002": {"points": 1, CUBE: 5}}
    del plan._fast_static
    paid = {"chr-1": {"nodes": [ROOT, "R-002"], "slots": {}}}
    assert any("over a wallet" in v for v in fast.violations(plan, None, paid))
    assert fast.objective_of(plan, None, {"chr-1": {"nodes": [ROOT, "R-001"], "slots": {}}}) > 0


def test_the_priced_construction_gives_up_what_the_account_holds_for_two_better_buys():
    """The wallet pays 20 cubes. The account holds a node worth 30 for 20; two nodes worth 25
    for 10 each are worth more together, but neither alone pays for giving the held one up. The
    construction from empty boards on shadow prices buys by value per cube and finds them; a
    screening plan keeps the account's."""
    graphs = {
        "chr-1": {ROOT: []},
        "chr-2": {ROOT: ["G-005"]},
        "chr-3": {ROOT: ["G-001"]},
        "chr-4": {ROOT: ["G-001"]},
    }
    values = {"G-001": 25.0, "G-005": 30.0}
    prices = {"G-001": {"points": 1, CUBE: 10}, "G-005": {"points": 1, CUBE: 20}}
    points = dict.fromkeys(graphs, 1)
    wallet = dict.fromkeys(to.CURRENCIES, 0) | {CUBE: 20}
    plan = _plan(graphs, values, points, prices, {"chr-2": ["G-005"]}, wallet=wallet)
    board = fast.solve(plan)
    assert board is not None and fast.violations(plan, None, board) == []
    assert [set(board[c]["nodes"]) for c in ("chr-2", "chr-3", "chr-4")] == [
        {ROOT},
        {ROOT, "G-001"},
        {ROOT, "G-001"},
    ]

    plan = _plan(graphs, values, points, prices, {"chr-2": ["G-005"]}, wallet=wallet)
    plan.fast_depth = "screen"
    board = fast.solve(plan)
    assert board is not None and set(board["chr-2"]["nodes"]) == {ROOT, "G-005"}


def _tie_plan():
    """A hub with five leaves of the account, all worth the same, and the points all spent: the
    node worth more is paid by giving up one leaf, any of them at the same loss. The graph gives
    each node's neighbours as a SET, as the account's graphs do."""
    leaves = [f"R-{k:03d}" for k in range(2, 12)]
    half = {ROOT: ["R-001"], "R-001": [*leaves, "R-012"]}
    values = {"R-001": 1.0, **dict.fromkeys(leaves, 1.0), "R-012": 100.0}
    prices = {n: {"points": 1} for n in values}
    plan = _plan({"chr-1": half}, values, {"chr-1": 11}, prices, {"chr-1": ["R-001", *leaves]})
    plan.graphs = {c: {n: set(v) for n, v in g.items()} for c, g in plan.graphs.items()}
    return plan


def test_a_plan_does_not_depend_on_the_hash_seed():
    """The same plan in three processes with three hash seeds: the neighbours of a node come as
    a set, and a planner that walked them in the set's own order, or compared two plans by a
    total added in it, would settle its ties differently in each."""
    import os
    import subprocess

    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import test_board_plan_fast as t; "
        "print(sorted(t.fast.solve(t._tie_plan())['chr-1']['nodes']))"
    )
    answers = {
        subprocess.run(
            [sys.executable, "-c", code, str(HERE)],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(answers) == 1 and "R-012" in answers.pop()


def test_rebuild_gives_up_the_arm_a_better_path_hangs_from():
    """R-004 (10) is two nodes past R-002, the end of the account's arm, and the board has one
    point left. Funding never gives up the node a path hangs from, so growing from the account's
    boards keeps the arm; `rebuild` takes it off, and the path comes in by the other way round."""
    graph = {
        "chr-1": {
            ROOT: ["R-001", "R-005"],
            "R-001": ["R-002"],
            "R-002": ["R-003"],
            "R-003": ["R-004", "R-005"],
        }
    }
    values = {"R-001": 1.0, "R-002": 1.0, "R-003": 0.0, "R-004": 10.0, "R-005": 0.0}
    prices = {n: {"points": 1} for n in values}
    plan = _plan(graph, values, {"chr-1": 3}, prices, {"chr-1": ["R-001", "R-002"]})
    model = fast._Model(plan, None)
    assert model.start("owned", None)
    model.grow()
    assert model.boards["chr-1"].sel == {ROOT, "R-001", "R-002"}
    tried: list = []
    assert model.rebuild(log=tried) == 1
    assert model.boards["chr-1"].sel == {ROOT, "R-003", "R-004", "R-005"}
    assert tried and tried[-1][2] is True
    # ... and the plan the planner returns holds it too
    board = fast.solve(plan)
    assert board is not None and fast.violations(plan, None, board) == []
    assert set(board["chr-1"]["nodes"]) == {ROOT, "R-003", "R-004", "R-005"}


def test_rebuild_takes_back_a_reset_made_for_nothing():
    """Two nodes of the same worth and one point: the board holds the bought one and has reset
    the account's. `rebuild` gives the bought one up for it, and nothing is reset."""
    graph = {"chr-1": {ROOT: ["B-001", "B-002"]}}
    values = {"B-001": 5.0, "B-002": 5.0}
    prices = {n: {"points": 1} for n in values}
    plan = _plan(graph, values, {"chr-1": 1}, prices, {"chr-1": ["B-002"]})
    plan.reset_penalty = 1.0
    model = fast._Model(plan, None)
    model.load({"chr-1": {"nodes": [ROOT, "B-001"]}})
    assert model.resets() == 1
    assert model.rebuild() == 1
    assert model.boards["chr-1"].sel == {ROOT, "B-002"} and model.resets() == 0
    # under a reset cap a move that would pass it is not kept
    capped = _plan(
        graph, {"B-001": 9.0, "B-002": 5.0}, {"chr-1": 1}, prices, {"chr-1": ["B-002"]}, max_resets=0
    )
    held = fast._Model(capped, None)
    assert held.start("owned", None)
    assert held.rebuild() == 0 and held.boards["chr-1"].sel == {ROOT, "B-002"}


def settle_cases() -> dict:
    """`{move: (plan, Act tables, the nodes a solve starts from, the nodes it settles on, the
    moves kept)}`: for each settling move, a plan that growing leaves as it starts and the move
    takes to more of the account's nodes at no less worth."""
    one = {"points": 1}
    out = {}
    # The level is one cooldown node. The board holds the bought one, of three points; the
    # account's, of one, makes the same level and leaves room for a node the account had.
    plan = _plan(
        {"chr-1": {ROOT: ["B-001", "B-002", "R-001"]}},
        {},
        {"chr-1": 3},
        {"B-001": {"points": 3}, "B-002": one, "R-001": {"points": 2}},
        {"chr-1": ["B-002", "R-001"]},
    )
    plan.act_kind = {"B-001": "Act.CD", "B-002": "Act.CD"}
    out["acts"] = (
        plan,
        {"chr-1": {(1, 0): 100.0}},
        {ROOT, "B-001"},
        {ROOT, "B-002", "R-001"},
        {"acts": 1, "back": 1},
    )
    # Two points hold one node of the account where they would hold two: funding gives up a
    # node only for a path that adds more than it loses, and each of the two adds as much.
    plan = _plan(
        {"chr-1": {ROOT: ["R-001", "R-002", "R-003", "R-004"]}},
        {"R-004": 50.0},
        {"chr-1": 4},
        {"R-001": {"points": 2}, "R-002": one, "R-003": one, "R-004": {"points": 2}},
        {"chr-1": ["R-001", "R-002", "R-003"]},
    )
    out["trade"] = (plan, None, {ROOT, "R-001", "R-004"}, {ROOT, "R-002", "R-003", "R-004"}, {"trade": 1})
    # A node of the account lacks ten of a material. Funding gives up the cheapest refund per
    # unit first (R-002, five) and stops at the next, the two losing more than the node adds;
    # R-003 alone returns the ten for less.
    plan = _plan(
        {"chr-1": {ROOT: ["R-001", "R-002", "R-003"]}},
        {"R-002": 1.25, "R-003": 1.875},
        {"chr-1": 5},
        {"R-001": {"points": 1, CUBE: 10}, "R-002": {"points": 1, CUBE: 5}, "R-003": {"points": 1, CUBE: 10}},
        {"chr-1": ["R-001"]},
        wallet=dict.fromkeys(to.CURRENCIES, 0) | {CUBE: 15},
    )
    out["pay"] = (plan, None, {ROOT, "R-002", "R-003"}, {ROOT, "R-001", "R-002"}, {"pay": 1})
    # Eight points. R-003 hangs from R-002; every other node from the root. The board holds the
    # account's two nodes of two points and the bought R-007. The first trade gives up R-001 for
    # R-003 and R-004; R-002, which the board could give up alone before, now joins R-003 to the
    # root, and giving it up for two more nodes would leave R-003 cut off.
    plan = _plan(
        {"chr-1": {ROOT: ["R-001", "R-002", "R-004", "R-005", "R-006", "R-007"], "R-002": ["R-003"]}},
        {"R-007": 100.0},
        {"chr-1": 8},
        {
            n: {"points": p}
            for n, p in zip(
                ("R-001", "R-002", "R-003", "R-004", "R-005", "R-006", "R-007"), (2, 2, 1, 1, 1, 1, 4)
            )
        },
        {"chr-1": ["R-001", "R-002", "R-003", "R-004", "R-005", "R-006"]},
    )
    out["bridge"] = (
        plan,
        None,
        {ROOT, "R-001", "R-002", "R-007"},
        {ROOT, "R-002", "R-003", "R-004", "R-007"},
        {"trade": 1},
    )
    return out


def test_settling_takes_back_the_nodes_of_the_account_given_up_for_nothing():
    """Each settling move on a plan growing leaves alone: the plan ends on more of the
    account's nodes, with an objective that is not lower, and is the one the solve answers."""
    for name, (plan, tables, start, end, moves) in settle_cases().items():
        warm = {"chr-1": {"nodes": sorted(start)}}
        model = fast._Model(plan, tables)
        assert model.start("warm", warm), name
        model.grow()
        assert model.boards["chr-1"].sel == start, name
        before, resets = model.objective(), model.resets()
        kept: dict = {}
        assert model.settle(kept) == sum(moves.values()) and kept == moves, (name, kept)
        assert model.boards["chr-1"].sel == end, name
        assert model.objective() >= before and model.resets() < resets, name
        board = fast.solve(plan, tables, warm)
        assert board is not None and fast.violations(plan, tables, board) == [], name
        assert set(board["chr-1"]["nodes"]) == end, name
        assert plan.clock["fast_starts"] == ["settled"], name


def test_a_settled_plan_the_plan_s_judge_scores_lower_is_not_the_answer():
    """The settling moves are kept on the planner's objective; the plan's own judge (the score
    it is served with) has the last word. A settled plan it scores lower gives way to the plan
    it was made from; one it scores the same, or higher, stands; a plan without a judge is
    settled as before. The judge is asked once for each of the two plans."""
    for score_of_settled, answer in ((9.0, "warm"), (10.0, "settled"), (11.0, "settled"), (None, "warm")):
        plan, tables, start, end, _moves = settle_cases()["trade"]
        asked: list = []

        def served(boards, score_of_settled=score_of_settled, asked=asked):
            nodes = set(boards["chr-1"]["nodes"])
            asked.append(nodes)
            return 10.0 if "R-001" in nodes else score_of_settled

        plan.served = served
        board = fast.solve(plan, tables, {"chr-1": {"nodes": sorted(start)}})
        assert board is not None and fast.violations(plan, tables, board) == []
        assert set(board["chr-1"]["nodes"]) == (end if answer == "settled" else start), score_of_settled
        assert plan.clock["fast_starts"] == [answer], score_of_settled
        assert asked == [start, end]
        assert plan.clock["settle_judged"] == 1
        assert plan.clock.get("settle_turned_down", 0) == (0 if answer == "settled" else 1)
    plan, tables, start, end, _moves = settle_cases()["trade"]
    board = fast.solve(plan, tables, {"chr-1": {"nodes": sorted(start)}})
    assert board is not None and set(board["chr-1"]["nodes"]) == end and "settle_judged" not in plan.clock


def test_settling_compares_the_objective_exactly():
    """A bought node of two points against two nodes of the account of one: at the very same
    objective the plan with fewer resets is kept; at an objective lower by less than any
    tolerance the planner uses elsewhere, it is not."""
    for worth, kept in ((3.0, True), (3.0000000001, False)):
        plan = _plan(
            {"chr-1": {ROOT: ["R-001", "R-002", "R-003"]}},
            {"R-003": worth},
            {"chr-1": 2},
            {"R-001": {"points": 1}, "R-002": {"points": 1}, "R-003": {"points": 2}},
            {"chr-1": ["R-001", "R-002"]},
        )
        model = fast._Model(plan, None)
        model.load({"chr-1": {"nodes": [ROOT, "R-003"]}})
        before = model.objective()
        assert model.settle() == (1 if kept else 0), worth
        if kept:
            assert model.boards["chr-1"].sel == {ROOT, "R-001", "R-002"}
            assert model.objective() == before and model.resets() == 0
        else:
            assert model.boards["chr-1"].sel == {ROOT, "R-003"}
            assert model.objective() == before and model.resets() == 2
            # the plan it turned down is worth less by far less than `_EPS`
            model.load({"chr-1": {"nodes": [ROOT, "R-001", "R-002"]}})
            assert 0 < before - model.objective() < fast._EPS


def test_settling_never_passes_a_reset_cap_nor_touches_a_screening_plan():
    """Every move it keeps resets fewer nodes, so a cap that held still holds; a screening plan
    is not settled."""
    plan, tables, start, _end, _moves = settle_cases()["trade"]
    plan.max_resets = 2
    model = fast._Model(plan, tables)
    assert model.start("warm", {"chr-1": {"nodes": sorted(start)}}) and model.resets() == 2
    assert model.settle() == 1 and model.resets() == 1
    plan, tables, start, _end, _moves = settle_cases()["trade"]
    plan.fast_depth = "screen"
    board = fast.solve(plan, tables, {"chr-1": {"nodes": sorted(start)}})
    assert board is not None and set(board["chr-1"]["nodes"]) == start


def _locked_plan(target: bool):
    """One board, its one node worth a lot, with points to spare, behind a player level the
    account has not reached; `target`: the player asks for that very node."""
    import board_plan_solver as bps

    plan = _plan(
        {"chr-1": {ROOT: ["R-001"]}}, {"R-001": 100.0}, {"chr-1": 5}, {"R-001": {"points": 1}}, {"chr-1": []}
    )
    plan.oracle = SimpleNamespace(
        scenario="account",
        collection={"player": {"level": 9}},
        skilltree={"nodes": {"R-001": {"req": "cd-player_level-10"}}},
    )
    plan.develop_bench = True
    plan.team_score = lambda _state: 0.0
    bps._set_buy_filters(plan, "GBRY", {"chr-1": {"R-001": "buy"}} if target else None, False)
    return plan


def test_no_plan_buys_a_node_above_the_player_level(monkeypatch):
    """A node the account's player level has not unlocked is in no plan: not as the best buy
    of the constructions, not as the player's target, and not through the fill of what is left
    over. The constructions in Python and compiled, and the board model the MILP solves."""
    import board_plan_solver as bps

    for native in ("", "1"):
        for target in (False, True):
            monkeypatch.setattr(fast, "NATIVE", native)
            plan = _locked_plan(target)
            assert bps._locked_nodes(plan) == {"R-001"}
            assert "R-001" not in bps._board_nodes(plan, "chr-1", plan.graphs["chr-1"])
            board = fast.solve(plan)
            assert board is not None and set(board["chr-1"]["nodes"]) == {ROOT}, (native, target)
            bps._fill_leftovers(plan, board)
            assert set(board["chr-1"]["nodes"]) == {ROOT}, (native, target)
            assert fast.violations(plan, None, board) == []
    # at the level that unlocks it the same plan buys it
    plan = _locked_plan(False)
    plan.oracle.collection["player"]["level"] = 10
    assert set(fast.solve(plan)["chr-1"]["nodes"]) == {ROOT, "R-001"}


def test_a_locked_node_the_account_holds_is_kept():
    """The player level stops a purchase, not what is already bought."""
    import board_plan_solver as bps

    plan = _locked_plan(False)
    plan.owned = {"chr-1": ["R-001"]}
    bps._set_buy_filters(plan, "GBRY", None, False)
    assert "R-001" in bps._board_nodes(plan, "chr-1", plan.graphs["chr-1"])
    assert set(fast.solve(plan)["chr-1"]["nodes"]) == {ROOT, "R-001"}


def test_without_the_compiled_core_the_python_constructions_plan(monkeypatch, capsys, tmp_path):
    """A tree with neither the core's library nor its source (or a source that does not
    compile): the planner says so once and plans in Python, the same plan."""
    import shutil

    kernel = str(HERE.parent / "web" / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    import planfast

    def cycle():
        return _plan(CYCLE, VALUES, {"chr-1": 3}, PRICES, {"chr-1": []})

    monkeypatch.setattr(fast, "NATIVE", "")
    reference = fast.solve(cycle())
    monkeypatch.setattr(fast, "NATIVE", "1")
    monkeypatch.setattr(fast, "_core_said", False)
    monkeypatch.setattr(planfast, "_lib", None)
    monkeypatch.setattr(planfast, "_failed", None)
    monkeypatch.setattr(planfast, "SOURCE", tmp_path / "planfast.c")
    monkeypatch.setattr(planfast, "LIBRARY", tmp_path / "planfast.dll")
    for _ in range(2):
        again = cycle()
        assert fast.solve(again) == reference and "fast_native" not in again.clock
    said = capsys.readouterr().err
    assert said.count("the compiled core is not available") == 1
    assert "planfast.c is not in this tree" in said
    # a source the compiler refuses is the same clean way back
    if shutil.which("gcc") is not None:
        (tmp_path / "planfast.c").write_text("this is not C\n", "ascii")
        monkeypatch.setattr(fast, "_core_said", False)
        monkeypatch.setattr(planfast, "_failed", None)
        assert fast.solve(cycle()) == reference
        assert "does not compile" in capsys.readouterr().err
    # the binding that failed stays off; another one (this checkout's own) is asked again
    assert planfast._failed is not None


def test_the_milp_buys_nothing_above_the_player_level_either():
    """The MILP solved end to end on a board whose best node (and the one behind it) is above
    the player level: it buys the node it may, with the locked one as a buy target too, and the
    fill of the leftovers adds nothing; at the level that unlocks it, it buys them all. The
    constructions give the same boards."""
    import board_plan_solver as bps
    import pytest

    highspy = pytest.importorskip("highspy")

    def plan_of(target: bool, level: int, by_fast: bool):
        plan = _plan(
            {"chr-1": {ROOT: ["R-001", "R-002"], "R-001": ["R-003"]}},
            {"R-001": 100.0, "R-002": 5.0, "R-003": 50.0},
            {"chr-1": 5},
            {n: {"points": 1} for n in ("R-001", "R-002", "R-003")},
            {"chr-1": []},
        )
        plan.oracle = SimpleNamespace(
            scenario="account",
            collection={"player": {"level": level}},
            skilltree={"nodes": {"R-001": {"req": "cd-player_level-10"}}},
        )
        plan.develop_bench = True
        plan.team_score = lambda _state: 0.0
        bps._set_buy_filters(plan, "GBRY", {"chr-1": {"R-001": "buy"}} if target else None, False)
        plan.should_stop, plan.fast, plan.hs = None, by_fast, highspy
        return plan

    for target in (False, True):
        for level, want in ((9, {ROOT, "R-002"}), (10, {ROOT, "R-001", "R-002", "R-003"})):
            for by_fast in (False, True):
                plan = plan_of(target, level, by_fast)
                board = bps._solve_milp(plan)
                assert board is not None and set(board["chr-1"]["nodes"]) == want, (target, level, by_fast)
                bps._fill_leftovers(plan, board)
                assert set(board["chr-1"]["nodes"]) == want, (target, level, by_fast)


def _bench_plan(targets: dict | None, points: int, cubes: int, owned=(), **options):
    """A team board with nothing to buy and a bench board whose blue and red branches pay nothing for the
    team: two ways to B-003, a red one behind another, and a green beside them."""
    import board_plan_solver as bps

    nodes = {ROOT: ["G-001", "B-001", "B-002", "R-001"], "B-003": ["B-001", "B-002"], "R-001": ["R-002"]}
    prices = {n: {"points": 1, CUBE: 10} for n in ("G-001", "B-001", "B-003", "R-001", "R-002")}
    prices["B-002"] = {"points": 2, CUBE: 10}
    plan = _plan(
        {"chr-1": {ROOT: ["R-001"]}, "chr-2": nodes},
        {"G-001": 5.0},
        {"chr-1": 0, "chr-2": points},
        prices,
        {"chr-1": [], "chr-2": list(owned)},
        wallet=dict.fromkeys(to.CURRENCIES, 0) | {CUBE: cubes},
    )
    bps._set_buy_filters(plan, options.get("branches", "GBRY"), targets, False)
    plan.should_stop, plan.stamp = None, "bench plan"
    return plan


def _bench_planners(monkeypatch):
    """The constructions in Python and compiled, and the MILP: `plan -> its boards`."""
    import board_plan_solver as bps
    import pytest

    highspy = pytest.importorskip("highspy")

    def by(fast_: bool, native: str):
        def solve(plan):
            monkeypatch.setattr(fast, "NATIVE", native)
            plan.fast, plan.hs = fast_, highspy
            return bps._solve_milp(plan)

        return solve

    return {"python": by(True, ""), "compiled": by(True, "1"), "milp": by(False, "")}


def test_a_node_asked_for_on_a_bench_board_is_bought_with_its_path(monkeypatch):
    """Buy if possible, on a holomem who is not in the team: a node of a branch that pays nothing
    there is bought with the path to it whenever the board's points and the wallet pay for both,
    the cheaper way when there are two; one that is not payable is left out and the rest of the
    plan stays; one the account holds is kept, its path with it. Every planner the same."""
    ask = {"chr-2": {"B-003": "buy"}}
    cases = {
        "payable": (_bench_args(ask, 3, 30), {ROOT, "G-001", "B-001", "B-003"}),
        "instead of what scores": (_bench_args(ask, 2, 30), {ROOT, "B-001", "B-003"}),
        "no points for the path": (_bench_args(ask, 1, 30), {ROOT, "G-001"}),
        "no cubes for the path": (_bench_args(ask, 3, 10), {ROOT, "G-001"}),
        "red": (_bench_args({"chr-2": {"R-002": "buy"}}, 3, 30), {ROOT, "G-001", "R-001", "R-002"}),
        "held": (_bench_args(ask, 4, 40, ("B-002", "B-003")), {ROOT, "G-001", "B-002", "B-003"}),
        # both fit only if the one it holds is reached the cheaper way, with a node it does not hold
        "held, and one to buy": (
            _bench_args({"chr-2": {"B-003": "buy", "R-001": "buy"}}, 3, 30, ("B-002", "B-003")),
            {ROOT, "B-001", "B-003", "R-001"},
        ),
        "kept, and one to buy": (
            _bench_args({"chr-2": {"B-003": "keep", "R-001": "buy"}}, 3, 30, ("B-002", "B-003")),
            {ROOT, "B-001", "B-003", "R-001"},
        ),
        "keep only": (_bench_args({"chr-2": {"B-003": "keep"}}, 3, 30), {ROOT, "G-001"}),
        "branch off": (_bench_args(ask, 3, 30, branches="GRY"), {ROOT, "G-001"}),
        "nothing asked": (_bench_args(None, 3, 30), {ROOT, "G-001"}),
    }
    for planner, solve in _bench_planners(monkeypatch).items():
        for name, ((args, options), want) in cases.items():
            plan = _bench_plan(*args, **options)
            board = solve(plan)
            assert board is not None and fast.violations(plan, None, board) == [], (planner, name)
            assert set(board["chr-2"]["nodes"]) == want, (planner, name)


def _bench_args(*args, **options):
    return args, options


def test_only_a_node_to_buy_opens_its_branch_on_a_bench_board():
    """The bench's boards are kept small: a branch that pays nothing there is in the model only for
    a node to buy on that very board. Nothing asked, or asked elsewhere, leaves it as it was."""
    import board_plan_solver as bps

    def nodes(targets, owned=(), branches="GBRY"):
        plan = _bench_plan(targets, 3, 30, owned, branches=branches)
        got = bps._board_nodes(plan, "chr-2", plan.graphs["chr-2"])
        assert fast._static(plan).boards["chr-2"]["nodes"] == got
        return got

    frame = [ROOT, "G-001"]
    assert sorted(nodes(None)) == sorted(frame)
    assert nodes({"chr-1": {"R-001": "buy"}}) == nodes(None)
    assert nodes({"chr-2": {"G-001": "buy"}}) == nodes(None)
    assert sorted(nodes({"chr-2": {"B-003": "buy"}})) == sorted([*frame, "B-001", "B-002", "B-003"])
    assert "B-001" not in nodes({"chr-2": {"B-003": "keep"}})
    assert "B-001" not in nodes({"chr-2": {"B-003": "buy"}}, branches="GRY")
    assert "B-001" not in nodes({"chr-2": {"B-003": "buy"}}, owned=("B-002", "B-003"))
    # with one to buy on the board, the branches of those it holds come too
    both = {"chr-2": {"B-003": "buy", "R-001": "buy"}}
    assert {"B-001", "R-001"} <= set(nodes(both, owned=("B-002", "B-003")))


def test_a_material_no_node_costs_does_not_stop_the_milp():
    """A wallet names every material, and a board may have no node that costs one of them: below
    player level 25 nothing unlocked costs the Red Star Cube. The MILP has no row for it, and still
    spends no more than the wallet of the others; with `no_refund` the same when the account holds
    every node that costs it."""
    import board_plan_solver as bps
    import pytest

    highspy = pytest.importorskip("highspy")
    cube, star = to.CURRENCIES[0], to.CURRENCIES[-1]

    def solve(star_cost: int, owned=(), free=False, by_fast=False):
        prices = {n: {"points": 1, cube: 20} for n in ("R-001", "R-002", "R-003")}
        prices["R-003"][star] = star_cost
        plan = _plan(
            {"chr-1": {ROOT: ["R-001", "R-002", "R-003"]}},
            {"R-001": 100.0, "R-002": 50.0, "R-003": 10.0},
            {"chr-1": 3},
            prices,
            {"chr-1": list(owned)},
            wallet={**dict.fromkeys(to.CURRENCIES, 0), cube: 40},
        )
        if free:
            plan.charged_free = lambda cid, node: node in owned
        plan.should_stop, plan.fast, plan.hs = None, by_fast, highspy
        rows: list = []
        add = bps._add_wallet

        def counted(plan, h, *args):
            before = h.getNumRow()
            add(plan, h, *args)
            rows.append(h.getNumRow() - before)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(bps, "_add_wallet", counted)
            board = bps._solve_milp(plan)
        assert board is not None and fast.violations(plan, None, board) == []
        return set(board["chr-1"]["nodes"]), rows

    # nothing costs the star: two cubes' worth of nodes, the best two, and the cube's row alone
    assert solve(0) == ({ROOT, "R-001", "R-002"}, [1])
    assert solve(0, by_fast=True)[0] == {ROOT, "R-001", "R-002"}
    # a node costs it: its row is there, and the empty wallet keeps the node out
    assert solve(1) == ({ROOT, "R-001", "R-002"}, [2])
    # the account holds the only node that costs it and keeps it at no cost
    assert solve(1, owned=("R-003",), free=True) == ({ROOT, "R-001", "R-002", "R-003"}, [1])


def test_a_holowork_node_kept_only_is_never_reset_for_a_node_that_scores(monkeypatch):
    """Protect on the Holowork page asks Keep only for the Holowork nodes a holomem holds. Here
    the board holds Y-010, which adds nothing to the song, and has points for one node: without
    the target every planner resets it for G-001, which scores; with it, Y-010 stays."""
    import board_plan_solver as bps

    def plan(targets):
        p = _plan(
            {"chr-1": {ROOT: ["R-001"]}, "chr-2": {ROOT: ["G-001", "Y-010"]}},
            {"G-001": 5.0},
            {"chr-1": 0, "chr-2": 1},
            {n: {"points": 1, CUBE: 10} for n in ("G-001", "Y-010", "R-001")},
            {"chr-1": [], "chr-2": ["Y-010"]},
            wallet=dict.fromkeys(to.CURRENCIES, 0) | {CUBE: 30},
        )
        bps._set_buy_filters(p, "GBRY", targets, False)
        p.should_stop, p.stamp = None, "holowork keep"
        return p

    for planner, solve in _bench_planners(monkeypatch).items():
        for targets, want in ((None, {ROOT, "G-001"}), ({"chr-2": {"Y-010": "keep"}}, {ROOT, "Y-010"})):
            p = plan(targets)
            board = solve(p)
            assert board is not None and fast.violations(p, None, board) == [], (planner, targets)
            assert set(board["chr-2"]["nodes"]) == want, (planner, targets)
