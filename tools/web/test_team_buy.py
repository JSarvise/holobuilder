"""A team's boards and cards bought from exact tables (`team_buy`): the plan served scores what the purchase said,
is paid and breaks no rule; what the tables do not read is declined; and the tables an account keeps are never
another account's.

The first half needs the account's own data (it skips without it, `planned`); the second none."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE / "kernel", HERE.parent / "refresh"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from test_joint_plan_account import CAPPED, EVERYONE, SHARED, SOLO, planned  # noqa: E402, F401

BOTH = pytest.mark.parametrize("objective", ["max", "expected"])


@pytest.fixture
def fresh(monkeypatch):
    """No tables kept from another test."""
    import team_buy

    monkeypatch.setattr(team_buy, "_KEPT", [None, None])


def _legal(got) -> bool:
    import board_plan_fast as fast

    cards = [card for b in got.whole.values() for card in b["slots"].values()]
    return (
        got.cost["affordable"] is True
        and not fast.violations(got.solver, None, got.whole)
        and len(set(cards)) == len(cards)
        and all(s in b["nodes"] for b in got.whole.values() for s in b["slots"])
    )


@BOTH
@pytest.mark.parametrize("case", [SOLO, SHARED, CAPPED], ids=["solo", "shared", "capped"])
def test_the_plan_served_scores_what_the_purchase_said(planned, fresh, case, objective):  # noqa: F811
    got = planned(case, "tables", objective=objective)
    assert got.joint.value == got.score == got.again
    assert _legal(got)
    # a plan of its own: whole, with no other candidate after it
    assert len(got.held) == 3 and got.held[2] is False
    # and as good as the joint planner's, but for what the second plan finds
    assert got.score >= 0.995 * planned(case, objective=objective).score


@BOTH
def test_the_second_plan_is_never_worse_than_the_first(planned, fresh, objective):  # noqa: F811
    first = planned(CAPPED, "tables", objective=objective)
    second = planned(CAPPED, "tables", objective=objective, first={"team": first.whole})
    assert second.score >= first.score and second.again == second.score and _legal(second)


@BOTH
def test_a_tie_keeps_the_nodes_of_the_account(planned, fresh, monkeypatch, objective):  # noqa: F811
    """The plan served has fewer resets than the one it was bought from, and not a point less."""
    import team_buy

    first = planned(SOLO, "tables", objective=objective)
    got = planned(SOLO, "tables", objective=objective, first={"team": first.whole})
    monkeypatch.setattr(team_buy.Buyer, "_tied", lambda self, whole, value: whole)
    plain = planned(SOLO, "tables", objective=objective, first={"team": first.whole})
    assert got.score >= plain.score >= first.score and _legal(got)
    assert got.cost["resets"] < first.cost["resets"]
    # by the Max the joint purchase alone may leave nothing to change
    assert got.cost["resets"] < plain.cost["resets"] + (objective == "max")


def test_a_finished_plan_that_would_lose_a_point_stays_as_it_is(monkeypatch):
    import team_buy

    buyer = _buyer({"a": (LEAF, []), "b": (LEAF, ["G-006"])}, {"m": 80}, power=ALIKE)
    whole = {"a": {"nodes": ["G-006", team_buy.ROOT]}, "b": {"nodes": [team_buy.ROOT]}}
    buyer.deal = {}
    monkeypatch.setattr(buyer, "_check", lambda *_a: None)
    for value, moved in ((4.0, False), (5.0, True), (6.0, True)):
        monkeypatch.setattr(buyer, "scored", lambda *_a, value=value: value)
        buyer.value = 5.0
        got = buyer._tied(whole, 5.0)
        assert ("G-006" in got["b"]["nodes"]) is moved and buyer.value == max(value, 5.0)


@BOTH
def test_a_finished_purchase_leaves_out_no_node_of_the_account_that_fits(planned, fresh, objective):  # noqa: F811
    """Neither the first plan nor the one served: what is left pays for none of those beside the plan."""
    first = planned(SOLO, "tables", objective=objective)
    served = planned(SOLO, "tables", objective=objective, first={"team": first.whole})
    for got in (first, served):
        boards, left = got.joint.static.boards, dict(got.solver.wallet)
        held = {c: set(v["nodes"]) for c, v in got.whole.items()}
        for c, board in boards.items():
            for n in held[c]:
                for what, k in board["mats"][n].items():
                    left[what] -= k
        timed = {key for some in got.joint.factors.cooldowns for key in some}
        fit = [
            (c, n)
            for c, board in boards.items()
            for n in board["owned"] - held[c] - board["fix0"]
            if (c, n) not in timed
            and held[c] & set(board["adj"][n])
            and board["pts"][n] + sum(board["pts"][m] for m in held[c]) <= board["budget"]
            and all(left[what] >= k for what, k in board["mats"][n].items())
        ]
        assert fit == []


def test_a_request_at_another_bloom_buys_as_if_it_were_the_first(planned, fresh):  # noqa: F811
    """The cards lift more at another Bloom: nothing the process keeps of one request reaches the next."""
    import team_buy

    said = []
    for changes in ({"bloom": "max"}, {}, {"bloom": "max"}):
        got = planned(SOLO, "tables", objective="max", **changes)
        said.append((got.whole, got.score))
    assert said[0] == said[2] and said[0][1] > said[1][1]
    team_buy._KEPT[:] = None, None
    alone = planned(SOLO, "tables", objective="max")
    assert (alone.whole, alone.score) == said[1]


def test_the_same_team_after_others_gets_the_same_plan(planned, fresh):  # noqa: F811
    """The tables the account keeps change nothing of a plan."""
    alone = planned(SOLO, "tables", objective="max")
    planned(CAPPED, "tables", objective="max")
    planned(SHARED, "tables", objective="expected")
    after = planned(SOLO, "tables", objective="max")
    assert after.whole == alone.whole and after.score == alone.score


@pytest.mark.parametrize(
    "changes",
    [
        {"max_resets": 6},
        {"reset_min_gain": 0.1},
        {"targets": [{"chr": "chr-04003", "node": "R-001", "mode": "keep"}]},
    ],
    ids=["cap", "price", "node"],
)
def test_a_request_the_tables_do_not_price_is_declined(planned, fresh, changes):  # noqa: F811
    import team_buy

    with pytest.raises(team_buy.Declined):
        planned(SOLO, "tables", objective="max", **changes)


def test_a_plan_that_breaks_a_rule_is_declined_and_never_returned(planned, fresh, monkeypatch):  # noqa: F811
    """A purchase that deals one card twice, and one with a node no path reaches."""
    import team_buy

    read = team_buy.Buyer._read

    def twice(self, bought):
        whole, deal = read(self, bought)
        first, second = sorted(deal)[:2]
        return whole, {**deal, second: deal[first]}

    def loose(self, bought):
        whole, deal = read(self, bought)
        c = self.chars[0]
        near, held = self.static.boards[c]["adj"], set(whole[c]["nodes"])
        far = next(n for n in self.static.boards[c]["nodes"] if n not in held and not held & set(near[n]))
        whole[c]["nodes"] = sorted({*held, far})
        return whole, deal

    monkeypatch.setattr(team_buy.Buyer, "_kept", lambda self, whole, worths=None: dict(whole))
    for wrong in (twice, loose):
        monkeypatch.setattr(team_buy.Buyer, "_read", wrong)
        with pytest.raises(team_buy.Declined):
            planned(SOLO, "tables", objective="max")


@pytest.mark.parametrize("name", ["POINTS", "BOARDS", "SLOTS", "CLASSES", "DIGITS", "SINGERS", "PLACES"])
def test_what_passes_a_bound_of_the_kernel_is_declined_before_it(planned, fresh, monkeypatch, name):  # noqa: F811
    import team_buy

    monkeypatch.setattr(team_buy.kernel, name, 0 if name in ("DIGITS", "SINGERS") else 1)
    monkeypatch.setattr(team_buy.kernel, "buy", lambda *_a: pytest.fail("the kernel was called"))
    with pytest.raises(team_buy.Declined):
        planned(CAPPED, "tables", objective="max")


def test_a_song_of_every_holomem_is_declined(planned, fresh):  # noqa: F811
    """Every board gives a song bonus: more sockets with something to give than one purchase deals."""
    import team_buy

    with pytest.raises(team_buy.Declined, match="sockets"):
        planned(EVERYONE, "tables", objective="max")


def test_a_cancelled_search_stops_before_the_next_purchase(planned, fresh, monkeypatch):  # noqa: F811
    import board_plan_solver as bps
    import team_buy

    calls: list = []
    buy, call = team_buy.kernel.buy, team_buy.Buyer.__call__
    monkeypatch.setattr(team_buy.kernel, "buy", lambda *a: (calls.append(1), buy(*a))[1])

    def asked(self, plan):
        plan.should_stop = lambda: bool(calls)
        return call(self, plan)

    monkeypatch.setattr(team_buy.Buyer, "__call__", asked)
    with pytest.raises(bps.PlanStopped):
        planned(SOLO, "tables", objective="expected")
    assert len(calls) == 1


# ---------------------------------------------------------------------------- without the account's data


def test_a_plan_from_tables_is_a_plan_of_its_own(monkeypatch):
    """Its key is not the joint planner's: neither is ever answered for the other."""
    import materials_plan as mp

    opts = {"objective": "max", "max_resets": None}
    assert mp.table_opts(opts) == {**opts, "planner": mp.TABLES} and "planner" not in opts
    one, other = (mp._plan_key("l", ("a", "b"), "m1|EXPERT", o) for o in (opts, mp.table_opts(opts)))
    assert one != other
    # the solver is never handed who buys
    assert "planner" not in mp._solver_args("l", ("a", "b"), "m1|EXPERT", mp.table_opts(opts))


def test_the_tables_kept_are_those_of_the_files_the_leaf_was_read_from(monkeypatch):
    import materials_plan as mp
    import team_buy

    monkeypatch.setattr(team_buy, "_KEPT", [None, None])
    now = [("a", 1), ("b", 2)]
    monkeypatch.setattr(mp, "_plan_stamp", lambda: tuple(now))
    tree = {"card_connect": {"c": 1, "d": 2}, "connect": {1: {"area": "cross"}, 2: {"area": "row"}}}

    def leaf_of(**cards):
        return NS(made_from=tuple(now), skilltree=tree, connect_cards=cards)

    leaf = leaf_of(c=("chr", 550))
    first = team_buy.account(leaf)
    assert team_buy.account(leaf) is first
    # the account's files change: a leaf read before them has tables of its own, kept for nobody
    now[0] = ("a", 3)
    old = team_buy.account(leaf)
    assert old is not first and team_buy.account(leaf) is not old
    # and one read after them starts anew
    new = team_buy.account(leaf_of(c=("chr", 550)))
    assert new is not first and team_buy.account(leaf_of(c=("chr", 550))) is new
    assert team_buy.account(NS()) is not new
    # the same files with a card at another Bloom, and with another card
    for cards in ({"c": ("chr", 1050)}, {"d": ("chr", 1050)}, {}):
        other = team_buy.account(leaf_of(**cards))
        assert other is not new and team_buy.account(leaf_of(**cards)) is other
        new = other


def test_an_account_keeps_the_last_tables_used(monkeypatch):
    import team_buy

    monkeypatch.setattr(team_buy, "MOST_ARMS", 2)
    made: list = []
    acc = team_buy.Account()
    monkeypatch.setattr(acc, "_made", lambda letter, model, *_a: made.append(model) or model)
    shape, none = object(), np.zeros(2)

    def arm(model, more=None):
        return acc.arm("B", model, shape, none, none, none, none, none, more, 9)

    for model in ("a", "b", "a", "c"):
        assert arm(model) == model
    acc.trim()
    assert made == ["a", "b", "c"]
    for model in ("a", "c", "b"):  # "b" was the longest unused
        arm(model)
    assert made == ["a", "b", "c", "b"]
    # an arm with amounts of one team alone is made for it and not kept
    arm("a", none)
    arm("a", none)
    assert made[-2:] == ["a", "a"] and len(acc._arms) == 3


def _buyer(boards: dict, wallet: dict | None, **amounts):
    """A purchase's last step on small boards: per holomem `{node: (points, material, neighbours)}` and what she has;
    the root is bought and free."""
    import team_buy

    made = {}
    for c, (nodes, owned, *asked) in boards.items():
        near = {n: set(v[2]) for n, v in nodes.items()}
        near[team_buy.ROOT] = {n for n, v in nodes.items() if team_buy.ROOT in v[2]}
        for n, v in nodes.items():
            for m in v[2]:
                near[m].add(n)
        made[c] = {
            "budget": 100,
            "pts": {n: v[0] for n, v in nodes.items()} | {team_buy.ROOT: 0},
            "mats": {n: {"m": v[1]} for n, v in nodes.items()} | {team_buy.ROOT: {}},
            "adj": near,
            "owned": {team_buy.ROOT, *owned},
            "fix0": set(),
            "fix1": set(*asked) if asked else set(),
        }
    none: dict = {"power": {}, "yellow": {}, "skill": {}, "flat": {}, "leader": {}}
    buyer = object.__new__(team_buy.Buyer)
    buyer.static, buyer.plan = NS(boards=made), NS(wallet=wallet)
    buyer.factors = NS(**{**none, "group": [], "cooldowns": [], "rates": [], **amounts})
    buyer.account = NS(classes=[], model={}, places={})
    return buyer


def _kept(buyer, bought: dict, deal: dict | None = None) -> dict:
    import team_buy

    whole = {c: {"nodes": [team_buy.ROOT, *nodes]} for c, nodes in bought.items()}
    got = buyer._kept(whole, buyer._worths(whole, deal or {}))
    return {c: set(v["nodes"]) - {team_buy.ROOT} for c, v in got.items()}


def _whole(near: dict, nodes: set) -> bool:
    """Every node joined to the root by the others."""
    import team_buy

    seen = {team_buy.ROOT}
    for _step in nodes:
        seen |= {n for n in nodes if near[n] & seen}
    return seen == nodes


LEAF = {"G-006": (2, 80, ["S-001"])}
ALIKE = {("a", "G-006"): 5.0, ("b", "G-006"): 5.0}


def test_a_node_the_account_has_takes_the_place_of_one_that_gives_the_same():
    boards = {"a": (LEAF, []), "b": (LEAF, ["G-006"])}
    # the materials pay one of the two
    assert _kept(_buyer(boards, {"m": 80}, power=ALIKE), {"a": ["G-006"], "b": []}) == {
        "a": set(),
        "b": {"G-006"},
    }
    other = {**ALIKE, ("b", "G-006"): 4.0}
    assert _kept(_buyer(boards, {"m": 80}, power=other), {"a": ["G-006"], "b": []}) == {
        "a": {"G-006"},
        "b": set(),
    }
    # what the members get from it counts too
    group = [{("a", "G-006"): 1.0}]
    got = _kept(_buyer(boards, {"m": 80}, power=ALIKE, group=group), {"a": ["G-006"], "b": []})
    assert got == {"a": {"G-006"}, "b": set()}


def test_a_bought_node_with_another_task_keeps_its_place():
    boards = {"a": (LEAF, []), "b": (LEAF, ["G-006"])}
    as_bought = {"a": {"G-006"}, "b": set()}
    # a node asked for, one with a card on it, and one that moves a timing
    asked = {**boards, "a": (LEAF, [], ["G-006"])}
    assert _kept(_buyer(asked, {"m": 80}, power=ALIKE), {"a": ["G-006"], "b": []}) == as_bought
    timed = _buyer(boards, {"m": 80}, power=ALIKE, cooldowns=[{("a", "G-006"): 0.1}])
    assert _kept(timed, {"a": ["G-006"], "b": []}) == as_bought
    buyer = _buyer(boards, {"m": 80}, power=ALIKE)
    buyer._lifts = lambda deal, nodes: {}
    assert _kept(buyer, {"a": ["G-006"], "b": []}, {("a", "G-006"): "card"}) == as_bought
    # and one that joins another to the root
    path = {"G-006": (2, 80, ["S-001"]), "G-007": (2, 0, ["G-006"])}
    held = _buyer({"a": (path, []), "b": (LEAF, ["G-006"])}, {"m": 80}, power={**ALIKE, ("a", "G-007"): 9.0})
    assert _kept(held, {"a": ["G-006", "G-007"], "b": []}) == {"a": {"G-006", "G-007"}, "b": set()}


def test_the_path_to_a_node_is_never_given_for_it():
    """A bought node that is the only way to the account's one stays."""
    nodes = {"G-001": (1, 80, ["S-001"]), "G-002": (1, 80, ["G-001"])}
    alike = {("a", "G-001"): 5.0, ("a", "G-002"): 5.0}
    assert _kept(_buyer({"a": (nodes, ["G-002"])}, {"m": 80}, power=alike), {"a": ["G-001"]}) == {
        "a": {"G-001"}
    }


def test_what_is_left_goes_first_to_the_nodes_that_take_least_of_what_is_short():
    dear = {"G-018": (1, 160, ["S-001"])}
    cheap = {"G-006": (9, 80, ["S-001"]), "G-007": (9, 80, ["G-006"])}
    boards = {"a": (dear, ["G-018"]), "b": (cheap, ["G-006", "G-007"])}
    # points are left over on both boards: what the nodes take of them says nothing
    assert _kept(_buyer(boards, {"m": 160}), {"a": [], "b": []}) == {"a": set(), "b": {"G-006", "G-007"}}
    # with enough of everything all of them go back, and so they do where nothing is paid
    for wallet in ({"m": 320}, None):
        got = _kept(_buyer(boards, wallet), {"a": [], "b": []})
        assert got == {"a": {"G-018"}, "b": {"G-006", "G-007"}}


def test_no_plan_loses_worth_a_node_of_the_account_or_a_rule():
    """Boards drawn at random, with few amounts and prices so that many nodes tie."""
    from collections import Counter

    import team_buy

    draw = np.random.default_rng(7)
    fewer = 0
    for _case in range(300):
        boards, power, bought = {}, {}, {}
        for c in "abc":
            nodes: dict = {}
            for i in range(6):
                on = draw.choice([team_buy.ROOT, *nodes])
                nodes[f"G-{i:03}"] = (int(draw.integers(1, 3)), 80 * int(draw.integers(1, 3)), [str(on)])
                power[c, f"G-{i:03}"] = float(draw.integers(0, 2))
            picked: list = [set(), set()]  # what is bought and what the account has, each with its paths
            for some in picked:
                for n, v in nodes.items():
                    if v[2][0] in {team_buy.ROOT, *some} and draw.random() < 0.6:
                        some.add(n)
            boards[c], bought[c] = (nodes, sorted(picked[1])), sorted(picked[0])
        spent = sum(boards[c][0][n][1] for c in boards for n in bought[c])
        buyer = _buyer(boards, {"m": spent + 80 * int(draw.integers(0, 3))}, power=power)
        for c, b in buyer.static.boards.items():
            b["budget"] = sum(b["pts"][n] for n in bought[c]) + int(draw.integers(0, 3))
        got = _kept(buyer, bought)
        plain = buyer._kept({c: {"nodes": [team_buy.ROOT, *some]} for c, some in bought.items()})
        cost: Counter = Counter()
        for c, b in buyer.static.boards.items():
            cost.update({c: sum(b["pts"][n] for n in got[c]), "m": sum(b["mats"][n]["m"] for n in got[c])})
            assert cost[c] <= b["budget"] and _whole(b["adj"], got[c] | {team_buy.ROOT})
            assert b["owned"] & set(bought[c]) <= got[c] | {team_buy.ROOT}
        assert cost["m"] <= buyer.plan.wallet["m"]
        worth, before = (sum(power[c, n] for c in some for n in some[c]) for some in (got, bought))
        assert worth >= before
        away = [
            sum(len(b["owned"] - set(some[c]) - {team_buy.ROOT}) for c, b in buyer.static.boards.items())
            for some in (got, {c: v["nodes"] for c, v in plain.items()})
        ]
        assert away[0] <= away[1]
        fewer += away[0] < away[1]
    assert fewer > 60


def test_a_cooldown_node_the_plan_leaves_out_stays_out():
    boards = {"a": ({"B-013": (5, 100, ["S-001"])}, ["B-013"])}
    timed = _buyer(boards, {"m": 100}, cooldowns=[{("a", "B-013"): 0.1}])
    assert _kept(timed, {"a": []}) == {"a": set()}
