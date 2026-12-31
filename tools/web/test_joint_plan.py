"""Which plans the joint planner (`joint_plan`) answers and how `materials_plan.plan_for` serves its
plan: the cards stated, the score the joint planner's own, held without Act levels, no candidate
after it; and how a rate card is valued with the cooldown vector it is screened at (`couplings`)
and priced in a purchase (`_purchases`, on one small board with HiGHS); and which Act tables
`rates` measures. Elsewhere no solver: the planner and the screen are stubbed.

    python -m pytest tools/web/test_joint_plan.py
"""

from __future__ import annotations

import math
import random
import time
from types import SimpleNamespace

import materials_plan
import pytest


@pytest.mark.parametrize(
    ("opts", "song", "joint"),
    [
        ({"objective": "max"}, "m0020", True),
        ({"objective": "max", "max_resets": 3}, "m0020", True),
        ({"objective": "expected", "max_resets": 6}, "m0020", True),
        ({"objective": "expected", "max_resets": 0}, "m0020", True),
        ({"objective": "expected"}, "m0020", True),
        # the first purchase of a plan is a joint plan too
        ({"objective": "max", "opening": True}, "m0020", True),
        # a pool, no song
        ({"objective": "max", "song_pool": [("m0020", 1.0)]}, "m0020", False),
        ({"objective": "max"}, None, False),
        # a branch left as it is, no refund for what comes off
        ({"objective": "expected", "max_resets": 2, "branches": "GBR"}, "m0020", True),
        ({"objective": "expected", "no_refund": True}, "m0020", True),
        ({"objective": "expected", "branches": "GBR"}, "m0020", True),
    ],
)
def test_the_joint_planner_answers_every_plan_on_a_song(opts, song, joint):
    assert materials_plan._joint_plans(opts, song) is joint


def test_a_plan_judged_on_a_few_charts_is_the_pools_climb(monkeypatch):
    """One setup for a few songs (Holomem Rating, up to eight) is climbed on every one of them, equal
    shares: the same planner as one chart's, whatever their number."""
    import pool_climb

    monkeypatch.setattr(materials_plan, "_read", lambda name: name)

    def joint(n, charts):
        leaf = SimpleNamespace(charts=tuple(f"chart {i}" for i in range(n)), chart_draw=None)
        opts = {"objective": "max"}
        return materials_plan._joint(leaf, {}, None, None, "card-1", (), charts, opts, "m1")

    for n, charts in ((2, (0, 1)), (2, None), (materials_plan.POOL_PLAN_CHARTS, None), (7, None), (8, None)):
        got = joint(n, charts)
        assert isinstance(got, pool_climb.PoolClimb)
        assert got.charts == [(f"chart {i}", 1.0) for i in range(n)] and got.by_max and not got.priced


def test_a_joint_plan_is_served_stated_with_the_joint_planners_score(monkeypatch):
    import board_plan_solver
    import connect_exact

    whole = {
        "chr-00001": {"nodes": ["S-001", "R-001"], "slots": {"S-001": "card-c"}},
        "chr-00009": {"nodes": ["S-001", "G-001"], "slots": {}},
    }
    monkeypatch.setattr(materials_plan, "_PLANS", {})
    monkeypatch.setattr(materials_plan, "_plan_stamp", lambda: ("stamp",))
    monkeypatch.setattr(
        materials_plan, "bench_from_plan", lambda solved, team: {"bench": list(solved["chr-00009"]["nodes"])}
    )
    asked: list = []

    def solve(**k):
        asked.append(k)
        return k["joint"](None)

    monkeypatch.setattr(board_plan_solver, "solve_team_board", solve)
    stated: list = []

    def state(leaf, team_state, bench, cards, team):
        stated.append((leaf, cards, team))
        return {c: {**v, "dealt": True} for c, v in team_state.items()}, {**bench, "dealt": True}

    monkeypatch.setattr(connect_exact, "stated", state)

    class Joint:
        leaf = "leaf"
        value = None
        deal: dict = {}

        def __call__(self, _plan):
            self.value, self.deal = 7.5, {("chr-00001", "S-001"): "card-c"}
            return whole

    scored: dict = {}
    out = materials_plan.plan_for(
        "card-00001-5-a-0000-00",
        ["card-00002-5-b-0000-00"],
        "m0020",
        {"objective": "max", "candidates": materials_plan.FIRST},
        judge=lambda state, bench: pytest.fail("a joint plan is scored by the joint planner"),
        scored=scored,
        joint=Joint(),
    )
    assert len(asked) == 1
    assert scored == {"score": 7.5}
    assert stated == [("leaf", {("chr-00001", "S-001"): "card-c"}, {"chr-00001", "chr-00002"})]
    assert out[0] == {"chr-00001": {**whole["chr-00001"], "dealt": True}}
    assert out[1] == {"bench": ["S-001", "G-001"], "dealt": True} and out[2] is whole
    # held as the plan it is
    (entry,) = materials_plan._PLANS.values()
    assert len(entry) == 3 and entry[1] == out and entry[2] is False


def test_a_rate_card_is_valued_with_the_cooldown_vector_it_is_screened_at(monkeypatch):
    """A card on a member's rate node changes how often her ACTIVE fires, and so what each
    cooldown vector is worth: the purchase values a vector at the plan's cards, and `couplings`
    gives the card's whole change on every vector, the plan's own among them. Here the screen is
    the rate multiplier times the activations, `1000 * m * (v + 1)`."""
    import joint_plan

    # one socket of board A covers its rate node r1; its card (kind 0, 50 permil) reaches it, a card
    # of kind 1 (another shape) does not, and is "none" for that node
    kinds = [(0, 50, {"card-r"}), (1, 30, {"card-o"})]
    monkeypatch.setattr(joint_plan, "_reach", lambda ex: ({("A", "r1"): [(("A", "S-1"), 0)]}, kinds))
    screened = []

    def vectors(q, static, tables, mult=None):
        screened.append(list(mult))
        return ["A"], {(v,): 1000.0 * mult[0] * (v + 1) for v in (0, 1)}

    monkeypatch.setattr(joint_plan, "vectors", vectors)
    ex = SimpleNamespace(
        held=set(), index={("A", "r1"): 0, ("A", "d1"): 1}, multipliers=lambda deal: [1.05, 1.0]
    )
    q = SimpleNamespace(exact=ex, deal={("A", "S-1"): "card-r"}, whole={"A": {"nodes": ["r1"]}})
    static = SimpleNamespace(boards={"A": {"probs": {"r1": 0.1}, "cds": ["d1"]}})
    base = {(v,): 1050.0 * (v + 1) for v in (0, 1)}
    coupled, terms = joint_plan.couplings(q, static, {"A": None}, (["A"], base))
    # the only other option on the rate node is no card: the node at 1000 permil
    assert screened == [[1.0, 1.0]]
    assert coupled == [(1,), (0,)]
    ((socket, rate_kinds, here, change, given),) = terms
    assert (socket, rate_kinds, here) == (("A", "S-1"), [0], 0)
    assert given == {None: {("A", "r1"): 0}, 0: {("A", "r1"): 50}}
    # without the card, each activation loses its 50
    assert change == {None: {(1,): pytest.approx(-100.0), (0,): pytest.approx(-50.0)}}


@pytest.mark.parametrize("first_buys", ["the next plan", "a worse plan", "nothing"])
def test_an_opening_is_the_first_rounds_of_the_climb(monkeypatch, first_buys):
    """`climb` stopped after its opening rounds has made the first purchases of the whole climb, and its
    plan is one of the climb's, never above its end. An opening whose first purchase raises nothing
    goes on until one does: it is never the account's boards as they are while the climb has a
    purchase to make."""
    import joint_plan as jp

    monkeypatch.setattr(jp, "rates", lambda q, static, held: ({}, {}))
    monkeypatch.setattr(jp, "by_count", lambda full, lv: (full, lv))
    monkeypatch.setattr(jp, "_held_buys", lambda q, static, full: [])
    monkeypatch.setattr(jp, "check", lambda *a: None)
    bought: list = []

    def purchases(q, plan, exact, static, full, whole, deal, cap, lv, vecs, extra, mode, couple, still):
        at = whole["A"]["nodes"][0]
        bought.append((mode, at))
        if mode == "first" and first_buys != "the next plan":
            if first_buys == "a worse plan":
                yield {"A": {"nodes": [-1]}}, dict(deal)
            return
        # each purchase finds the next plan, until the fourth
        yield {"A": {"nodes": [min(at + 1, q.last)]}}, dict(deal)

    monkeypatch.setattr(jp, "_purchases", purchases)
    exact = SimpleNamespace(leaf_deal=lambda whole: {})

    def climb(last, **k):
        q = SimpleNamespace(
            last=last,
            quick=False,
            ring=("fast", "all"),
            by_max=True,
            couple=False,
            rank=lambda value, whole, deal: (value,),
            value=lambda whole, deal, **_k: (1000.0 * (1 + whole["A"]["nodes"][0]), dict(deal)),
            common=lambda whole, deal: None,
            measured=lambda whole, deal, rates: (None, {}),
            check_stop=lambda: None,
            _solve=lambda *a: [],
        )
        bought.clear()
        top = jp.climb(q, SimpleNamespace(targets={}), exact, {"A": {"nodes": [0]}}, {}, None, **k)
        return top, list(bought)

    whole, all_bought = climb(4)
    assert whole[1] == 5000.0 and len(all_bought) > 2
    first, opening = climb(4, opening=True)
    assert first[1] == 2000.0 and opening == all_bought[: len(opening)]
    assert (len(opening) == jp.OPENING) == (first_buys == "the next plan")


def test_a_cancelled_search_stops_the_joint_planner():
    """The climb asks between two steps (`Polish.check_stop`): the search that asked for the plan
    is cancelled, and the plan with it."""
    import board_plan_solver
    import exact_exchange

    polish = object.__new__(exact_exchange.Polish)
    polish.plan = SimpleNamespace(should_stop=lambda: False)
    polish.check_stop()
    polish.plan = SimpleNamespace(should_stop=lambda: True)
    with pytest.raises(board_plan_solver.PlanStopped):
        polish.check_stop()


def _rate_purchase(
    monkeypatch,
    change,
    *,
    competitor=0.0,
    reached=("B-007", "B-017"),
    green=1,
    cap=None,
    still=(),
    by_count=False,
):
    """One `_purchases` "all" on a member board A: root S-001, the socket S-003 covering its two rate
    nodes B-007 (60) and B-017 (20), and a bench-free green G-001 worth `competitor` that the
    budget lets in only by selling a rate node (`green` its points: at 2 the relaxation buys half of
    it, and the board is cut). Two cards of one shape can sit in S-003:
    card-p (1500 permil, there now) and card-q (500). `extra`, the rates' share node by node,
    says the higher permil is worth 3000 a unit on each node; `change` is the coupling's screen
    of each card (None: no card) at the plan's vector. `reached`: the rate nodes the two cards
    multiply; the socket reaches both, with another shape. `still`: the sockets whose card stays.
    `by_count`: as the Max buys, by a table of cooldown counts, with no share and no coupling.
    Returns the purchase's plan."""
    import joint_plan

    kinds = [(0, 1500, ["card-p"]), (0, 500, ["card-q"])]
    sock = ("A", "S-003")
    reaches = {("A", n): [(sock, 0 if n in reached else 1)] for n in ("B-007", "B-017")}
    monkeypatch.setattr(joint_plan, "_reach", lambda ex: (reaches, kinds))
    nodes = ["S-001", "S-003", "B-007", "B-017", "G-001"]
    owned = {"S-001", "S-003", "B-007", "B-017"}
    board = {
        "nodes": nodes,
        "cds": [],
        "probs": {"B-007": 60, "B-017": 20},
        "coef": {"S-003": 1.0, "B-007": 1.0, "B-017": 1.0, "G-001": competitor},
        "owned": owned,
        "fix0": set(),
        "fix1": set(),
        "mats": {n: {} for n in nodes},
        "capn": {},
        "pts": {"S-001": 0, "S-003": 1, "B-007": 1, "B-017": 1, "G-001": green},
        "budget": 2 + green,
        "adj": {"S-001": ["S-003", "B-007", "B-017", "G-001"], **{n: ["S-001"] for n in nodes[1:]}},
    }
    static = SimpleNamespace(boards={"A": board}, root="S-001", currencies=[], caps=[], fixed_rows={})
    index = {("A", n): i for i, n in enumerate(nodes[1:])}
    mult = [1.0, *(2.5 if n in reached else 1.0 for n in ("B-007", "B-017")), 1.0]  # with card-p
    exact = SimpleNamespace(index=index, held={}, multipliers=lambda deal: mult)
    plan = SimpleNamespace(reset_penalty=0.0, targets={}, owned={"A": sorted(owned)}, wallet=None, clock={})
    tables = {"A": {(0, 80): 10000.0, (0, 60): 9000.0, (0, 20): 5000.0, (0, 0): 4000.0}}
    whole = {"A": {"nodes": sorted(owned)}}
    deal = {sock: "card-p"}
    extra = {("A", "B-007"): 3000.0, ("A", "B-017"): 3000.0}
    vecs = (["A"], {(0,): 0.0})
    given = {
        j: {("A", n): permil if n in reached else 0 for n in ("B-007", "B-017")}
        for j, permil in ((None, 0), (0, 1500), (1, 500))
    }
    couple = ([(0,)], [(sock, [0, 1], 0, change, given)])
    levels = {"A": (0, 80)}
    if by_count:
        (tables, levels), extra, couple = joint_plan.by_count(tables, levels), {}, None
    got = joint_plan._purchases(
        None,
        plan,
        exact,
        static,
        tables,
        whole,
        deal,
        cap,
        levels,
        vecs,
        extra,
        "all",
        couple,
        still,
    )
    return next(got)


def test_the_rows_kept_of_a_board_are_its_points_and_what_joins_it():
    """`_board_rows` written from any first column is the rows node by node: the points within the
    budget, then `board_plan_solver._connectivity`'s, in its order; and `spent`, the nodes' prices."""
    import board_plan_solver
    import joint_plan

    rng = random.Random(41)
    for size in (1, 2, 5, 12, 40):
        for _ in range(20):
            nodes = ["S-001", *(f"G-{i:03}" for i in range(size))]
            adj: dict = {n: set() for n in nodes}
            # a tree but for a few nodes left out, and up to three more edges, as a board is
            edges = [(n, rng.choice(nodes[:i])) for i, n in enumerate(nodes) if i and rng.random() < 0.95]
            for a, b in edges + [(rng.choice(nodes), rng.choice(nodes)) for _more in range(rng.randrange(4))]:
                if a != b:
                    adj[a].add(b)
                    adj[b].add(a)
            board = {
                "nodes": nodes,
                "adj": {n: sorted(near) for n, near in adj.items()},
                "pts": {n: rng.randrange(3) for n in nodes},
                "mats": {n: {c: rng.randrange(1, 9) for c in "ab" if rng.random() < 0.5} for n in nodes},
                "budget": rng.randrange(40),
            }
            unreach, prec, sep = board_plan_solver._connectivity(board["adj"], nodes)
            want = [([(n, board["pts"][n]) for n in nodes if board["pts"][n]], board["budget"])]
            want += [([(w, 1), (u, -1)], 0) for w, u in prec]
            want += [([(v, 1), *((t, -1) for t in some)], 0) for v, some in sep]
            rows = joint_plan._Rows()
            rows.add([3], [1.0], 0, 2)
            fixed = joint_plan._board_rows(board)
            for first in (7, 7 + len(nodes)):
                rows.board(fixed, first)
            start, index, value, low, high = rows.arrays()
            got = [
                (list(zip(index[a:b].tolist(), value[a:b].tolist())), lo, hi)
                for a, b, lo, hi in zip(start, start[1:], low.tolist(), high.tolist())
            ]
            assert got[0] == ([(3, 1.0)], 0.0, 2.0)
            assert got[1:] == [
                ([(first + nodes.index(n), a) for n, a in cells], -math.inf, top)
                for first in (7, 7 + len(nodes))
                for cells, top in want
            ]
            assert [nodes[i] for i in fixed[0]] == unreach
            spent = {(c, nodes[i]): a for c, ix, amounts in fixed[-1] for i, a in zip(ix, amounts)}
            assert spent == {(c, n): a for n in nodes for c, a in board["mats"][n].items()}


def test_a_coupled_rate_card_is_priced_by_its_screen_not_by_the_nodes_share(monkeypatch):
    """Where the coupling screens a rate socket's cards, the card is its screened change at the
    plan's vector against no card, and its rate nodes carry no share of their own (`rates`
    measured one node at a time misses how the activations flatten): the nodes' share would keep
    the 1500 permil card (+3000 on each node), the screen says the 500 one is worth 500 more."""
    boards, cards = _rate_purchase(monkeypatch, {None: {(0,): -6000.0}, 1: {(0,): 500.0}})
    assert cards == {("A", "S-003"): "card-q"}
    assert boards["A"]["nodes"] == ["B-007", "B-017", "S-001", "S-003"]
    # the screen agreeing with the share, nothing beats the plan: the card stays
    got = _rate_purchase(monkeypatch, {None: {(0,): -6000.0}, 1: {(0,): -2000.0}})
    assert got is None or got[1] == {("A", "S-003"): "card-p"}


@pytest.mark.parametrize(("green", "cap"), [(1, None), (2, None), (2, 6)])
def test_a_rate_node_sold_takes_its_part_of_the_cards_screened_gain(monkeypatch, green, cap):
    """The card's 26000 over no card come from B-007 (60) and B-017 (20) by their rates: selling
    B-017 for a green leaves a quarter of it unearned (6500, and the 1000 the rate table loses), so
    a green worth 5000 is not bought and one worth 15000 is, with the card kept on B-007."""
    import joint_plan

    change = {None: {(0,): -6000.0}, 1: {(0,): 20000.0}}
    cut = []
    build = joint_plan._Board.__init__
    monkeypatch.setattr(joint_plan._Board, "__init__", lambda b, *a: cut.append(b) or build(b, *a))
    boards, cards = _rate_purchase(monkeypatch, change, competitor=5000.0, green=green, cap=cap)
    assert bool(cut) is (green == 2)
    assert boards["A"]["nodes"] == ["B-007", "B-017", "S-001", "S-003"]
    assert cards == {("A", "S-003"): "card-q"}
    boards, cards = _rate_purchase(monkeypatch, change, competitor=15000.0, green=green, cap=cap)
    assert boards["A"]["nodes"] == ["B-007", "G-001", "S-001", "S-003"]
    assert cards == {("A", "S-003"): "card-q"}


def test_a_rate_node_the_card_does_not_multiply_is_sold_without_its_gain(monkeypatch):
    """A socket reaches B-017 with another shape than its card's: selling B-017 costs what the rate
    table loses (1000) and nothing of the card's gain on B-007, so a green worth 2000 is bought."""
    change = {None: {(0,): -6000.0}, 1: {(0,): -3000.0}}
    boards, cards = _rate_purchase(monkeypatch, change, competitor=2000.0, reached=("B-007",))
    assert boards["A"]["nodes"] == ["B-007", "G-001", "S-001", "S-003"]
    assert cards == {("A", "S-003"): "card-p"}


class _Levels:
    """A team stub for `rates`: `levels` gives a table named after the cards it is measured with
    and records each call."""

    def __init__(self, deal, empty=()):
        self.deal, self.empty, self.calls, self.by_max = deal, set(empty), [], False
        self.whole = {c: {"nodes": ["B-007"]} for c in "ABC"}

        class Handle:
            state = 1

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def measure(self, nodes=None):
                return 100.0 if nodes is None else 90.0

        reach = {("A", "B-007"): [(("A", "S-003"), 0)], ("C", "B-007"): [(("C", "S-002"), 0)]}
        self.exact = SimpleNamespace(
            multipliers=lambda _deal: [1.0, 1.0],
            index={("A", "B-007"): 0, ("C", "B-007"): 1},
            handle=lambda _w, _d: Handle(),
            _joint_reach=(reach, []),
        )

    def levels(self, cid):
        bare = ("A", "S-003") not in self.deal
        self.calls.append((cid, bare))
        return {} if (cid, bare) in self.empty else {(0, 0): f"{cid}{'-bare' if bare else ''}"}


def test_a_members_act_table_is_measured_once_at_its_rates():
    """`rates` measures a member whose rate node a card covers without that card, and with the
    cards where they are only when that table comes out empty; every other member once, with
    the cards where they are; a member with no table keeps the one it holds."""
    import joint_plan

    static = SimpleNamespace(
        boards={"A": {"probs": {"B-007": 20}}, "B": {"probs": {}}, "C": {"probs": {"B-007": 20}}}
    )
    held = {"A": {"held": "A"}, "B": {"held": "B"}, "C": {"held": "C"}}
    deal = {("A", "S-003"): "card-p"}
    q = _Levels(dict(deal))
    full, extra = joint_plan.rates(q, static, held)
    assert list(full) == ["A", "B", "C"]
    assert full == {"A": {(0, 0): "A-bare"}, "B": {(0, 0): "B"}, "C": {(0, 0): "C"}}
    assert q.calls == [("A", True), ("B", False), ("C", False)]
    assert q.deal == deal
    assert extra == {("A", "B-007"): 10.0, ("C", "B-007"): 10.0}
    # no table without the card: the one with the cards where they are; neither: the one held
    q = _Levels(dict(deal), empty=[("A", True)])
    assert joint_plan.rates(q, static, held)[0]["A"] == {(0, 0): "A"}
    assert q.calls[:2] == [("A", True), ("A", False)]
    q = _Levels(dict(deal), empty=[("A", True), ("A", False)])
    assert joint_plan.rates(q, static, held)[0]["A"] == {"held": "A"}
    # by the Max no chance is worth anything: the cards stay, and add nothing
    q = _Levels(dict(deal))
    q.by_max = True
    assert joint_plan.rates(q, static, held) == ({c: {(0, 0): c} for c in "ABC"}, {})
    assert q.calls == [("A", False), ("B", False), ("C", False)]


def test_the_max_reads_a_level_by_its_cooldown_count_alone():
    """Every rate of a count is worth the same by the Max: one entry each, the plan's rate's."""
    import joint_plan

    tables = {"A": {(0, 0): 1.0, (0, 20): 2.0, (1, 0): 5.0, (1, 20): 5.0}, "B": {(0, 0): 3.0}}
    got = joint_plan.by_count(tables, {"A": (1, 20), "B": (0, 0)})
    assert got == ({"A": {(0, 0): 2.0, (1, 0): 5.0}, "B": {(0, 0): 3.0}}, {"A": (1, 0), "B": (0, 0)})


def test_a_table_of_one_rate_sells_any_rate_node(monkeypatch):
    """With one rate in the table no row ties it to the rate nodes: they are held or sold for what
    they are worth themselves, here next to nothing."""
    boards, _cards = _rate_purchase(monkeypatch, {}, competitor=50.0, by_count=True)
    assert "G-001" in boards["A"]["nodes"]
    assert len({"B-007", "B-017"} & set(boards["A"]["nodes"])) == 1


def test_the_cards_on_the_rate_nodes_stay_when_the_levels_are_read_with_them():
    """`worn_rates`: a rate node is at the chance its card gives it, the table is measured at those
    chances with the cards on, and the sockets that reach a rate node are the ones that stay. None
    without a card on a rate node held, or without a table: the purchase then has `rates`'."""
    import joint_plan

    static = SimpleNamespace(
        boards={"A": {"probs": {"B-007": 20}}, "B": {"probs": {}}, "C": {"probs": {"B-007": 20}}}
    )
    held = {"A": {"held": "A"}, "B": {"held": "B"}, "C": {"held": "C"}}
    q = _Levels({("A", "S-003"): "card-p"})
    q.inputs = (static, held)
    assert joint_plan.worn_rates(q, static, held) is None and q.calls == []
    q.exact.multipliers = lambda _deal: [1.32, 1.0]
    worn, tables, still = joint_plan.worn_rates(q, static, held)
    assert {c: b["probs"] for c, b in worn.boards.items()} == {
        "A": {"B-007": 26},
        "B": {},
        "C": {"B-007": 20},
    }
    assert static.boards["A"]["probs"] == {"B-007": 20}
    assert tables == {c: {(0, 0): c} for c in "ABC"} and q.inputs == (worn, held)
    assert still == {("A", "S-003"), ("C", "S-002")}
    q = _Levels({("A", "S-003"): "card-p"}, empty=[("B", False)])
    q.inputs = (static, held)
    q.exact.multipliers = lambda _deal: [1.32, 1.0]
    assert joint_plan.worn_rates(q, static, held) is None and q.inputs == (static, held)
    # the card there is multiplying nothing the plan holds
    q.whole["A"]["nodes"] = []
    assert joint_plan.worn_rates(q, static, held) is None


def test_a_socket_whose_card_stays_keeps_it_whatever_another_is_worth(monkeypatch):
    change = {None: {(0,): -6000.0}, 1: {(0,): 20000.0}}
    sock = ("A", "S-003")
    assert _rate_purchase(monkeypatch, change)[1] == {sock: "card-q"}
    got = _rate_purchase(monkeypatch, change, still={sock})
    assert got is None or got[1] == {sock: "card-p"}


@pytest.mark.parametrize("by_max", [False, True])
def test_the_check_of_the_team_reads_the_levels_with_the_cards_on(monkeypatch, by_max):
    """The first and the full purchase move the cards on the rate nodes, and price them apart; the
    team's leaves them, except for the Max, that no chance moves: it buys by cooldown counts."""
    import joint_plan

    boards = [{"A": {"nodes": ["S-001", *(f"G-{i:03d}" for i in range(1, k + 1))]}} for k in range(3)]
    bought = {"first": iter(boards[1:2]), "all": iter(boards[2:])}
    modes, tables = [], []
    rate = {"A": {(0, 0): 1.0, (0, 20): 1.0}}

    def purchases(*a):
        modes.append((a[11], a[3], a[10], a[13]))
        tables.append((a[4], a[8]))
        got = next(bought.get(a[11], iter(())), None)
        yield (got, {}) if got else None

    monkeypatch.setattr(joint_plan, "_purchases", purchases)
    monkeypatch.setattr(joint_plan, "level", lambda *a: (0, 20))
    monkeypatch.setattr(joint_plan, "rates", lambda *a: (rate, {"share": 1.0}))
    monkeypatch.setattr(joint_plan, "worn_rates", lambda *a: ("worn", rate, {"stays"}))
    monkeypatch.setattr(joint_plan, "check", lambda *a: None)
    plan = SimpleNamespace(targets={}, clock={})
    q = SimpleNamespace(
        plan=plan,
        by_max=by_max,
        quick=False,
        ring=("fast", "all"),
        common=lambda boards, deal: None,
        check_stop=lambda: None,
        measured=lambda whole, deal, **how: ("bare", {"A": {}}),
        value=lambda whole, deal, **how: (1e6 * len(whole["A"]["nodes"]), dict(deal)),
        rank=lambda value, whole, deal: (value,),
        levels=lambda cid: {},
        _solve=lambda *a: [],
    )
    joint_plan.climb(q, plan, SimpleNamespace(leaf_deal=lambda w: {}), boards[0], {}, None)
    bare = ("bare", {"share": 1.0}, set())
    assert {m: tuple(rest) for m, *rest in modes} == {
        "first": bare,
        "all": bare,
        "team": bare if by_max else ("worn", {}, {"stays"}),
    }
    bought_by = ({"A": {(0, 0): 1.0}}, {"A": (0, 0)}) if by_max else (rate, {"A": (0, 20)})
    assert all(t == bought_by for t in tables)


def test_the_solver_takes_every_option_of_the_purchases():
    """An option the installed HiGHS does not know is refused without an exception, and the purchase
    would run slower with nothing said."""
    import highspy
    import joint_plan

    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    for name, value in joint_plan.HIGHS_OPTIONS.items():
        assert h.setOptionValue(name, value) == highspy.HighsStatus.kOk, name


def test_a_milp_after_an_interrupted_one_is_solved(monkeypatch):
    """HiGHS keeps an interrupt on the solver object: the model's next MILP (a team purchase sent
    again) would stop at its first callback, with nothing searched."""
    import highspy
    import joint_plan
    import numpy as np

    n = 40
    weight = np.array([7 + (i * 37) % 23 for i in range(n)], float)
    value = np.array([5 + (i * 53) % 29 for i in range(n)], float)
    model = joint_plan._Model(highspy)
    lp = highspy.HighsLp()
    lp.num_col_, lp.num_row_ = n, 1
    lp.col_cost_, lp.sense_ = value, highspy.ObjSense.kMaximize
    lp.col_lower_, lp.col_upper_ = np.zeros(n), np.ones(n)
    lp.row_lower_, lp.row_upper_ = np.array([-np.inf]), np.array([weight.sum() / 2 + 0.5])
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_ = np.array([0, n])
    lp.a_matrix_.index_ = np.arange(n)
    lp.a_matrix_.value_ = weight
    lp.integrality_ = [highspy.HighsVarType.kInteger] * n
    model.h.passModel(lp)
    with monkeypatch.context() as few:
        few.setattr(model, "limit", 1)
        model.run()
    assert model.h.getModelStatus().name == "kInterrupt" and model.stopped == 1
    model.run()
    assert model.h.getModelStatus().name == "kOptimal" and model.stopped == 1


def test_a_purchase_s_model_goes_with_its_last_reference():
    """The model and its HiGHS model are freed when the purchase ends, without the cyclic collector:
    a search worker sets what it holds aside from that collector, and a cycle would stay for good."""
    import gc
    import weakref

    import highspy
    import joint_plan

    was = gc.isenabled()
    gc.disable()
    try:
        model = joint_plan._Model(highspy)
        ours, solver = weakref.ref(model), weakref.ref(model.h)
        del model
        assert ours() is None and solver() is None
    finally:
        if was:
            gc.enable()


def test_a_boards_cut_keeps_every_plan_and_lowers_the_bound(monkeypatch):
    """Two boards of three nodes, each under its own points, and a wallet both spend: the relaxation
    buys part of a node, a cut takes that part away, and no plan of whole nodes breaks a cut."""
    import itertools

    import highspy
    import joint_plan
    import numpy as np

    monkeypatch.setattr(joint_plan, "CUT_LEAST", 1.0)
    monkeypatch.setattr(joint_plan, "CUT_GAP", 0.0)
    value = np.array([900.0, 500.0, 480.0, 700.0, 650.0, 300.0])
    points = np.array([5.0, 3.0, 3.0, 4.0, 4.0, 2.0])
    price = np.array([2.0, 1.0, 1.0, 2.0, 2.0, 1.0])
    owner = np.array([0, 0, 0, 1, 1, 1])
    rows_of = (
        np.array([0, 3, 6, 12]),
        np.array([0, 1, 2, 3, 4, 5, 0, 1, 2, 3, 4, 5]),
        np.concatenate([points, price]),
        np.full(3, -np.inf),
        np.array([7.0, 7.0, 6.0]),
    )
    low, high, whole = np.zeros(6), np.ones(6), np.ones(6, bool)
    lp = highspy.HighsLp()
    lp.num_col_, lp.num_row_ = 6, 3
    lp.col_cost_, lp.sense_ = value, highspy.ObjSense.kMaximize
    lp.col_lower_, lp.col_upper_ = low, high
    lp.row_lower_, lp.row_upper_ = rows_of[3:]
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_, lp.a_matrix_.index_, lp.a_matrix_.value_ = rows_of[:3]
    model = joint_plan._Model(highspy)
    h = model.h
    h.passModel(lp)
    h.run()
    loose = h.getInfo().objective_function_value

    z, x, _rc = joint_plan._relaxed(highspy, model, rows_of, value, owner, low, high, whole, {})

    got = h.getLp()
    a = np.zeros((got.num_row_, 6))
    for j in range(6):
        for c in range(got.a_matrix_.start_[j], got.a_matrix_.start_[j + 1]):
            a[got.a_matrix_.index_[c], j] = got.a_matrix_.value_[c]
    plans = np.array(list(itertools.product((0.0, 1.0), repeat=6)))
    fits = (plans @ a[:3].T <= rows_of[4] + 1e-9).all(axis=1)
    assert got.num_row_ > 3
    assert (plans[fits] @ a[3:].T <= np.array(got.row_upper_)[3:] + 1e-6).all()
    assert max(plans[fits] @ value) - 1e-6 <= z < loose - 1.0


def _stuck(monkeypatch, runs):
    """`runs` of the relaxations (counted from 0) stop at their first iteration, as if they went
    round: every other solve as it is. Returns the runs seen, each `(relaxation, it held a basis)`."""
    import joint_plan

    seen: list = []
    run = joint_plan._run

    def _run(h, clock=None, **how):
        relaxation = not any(int(t) for t in h.getLp().integrality_)
        if relaxation:
            if len([1 for r, _b in seen if r]) in runs:
                h.setOptionValue("simplex_iteration_limit", 0)
            else:
                h.setOptionValue("simplex_iteration_limit", joint_plan.STEPS)
        assert how.get("relaxed", False) is relaxation  # its clock is counted another way
        seen.append((relaxation, h.getBasis().valid))
        run(h, clock, **how)

    monkeypatch.setattr(joint_plan, "_run", _run)
    return seen


def _knapsack(joint_plan, n=40):
    """A `_Model` with the relaxation of one row of `n` columns."""
    import highspy
    import numpy as np

    weight = np.array([7 + (i * 37) % 23 for i in range(n)], float)
    value = np.array([5 + (i * 53) % 29 for i in range(n)], float)
    model = joint_plan._Model(highspy)
    lp = highspy.HighsLp()
    lp.num_col_, lp.num_row_ = n, 1
    lp.col_cost_, lp.sense_ = value, highspy.ObjSense.kMaximize
    lp.col_lower_, lp.col_upper_ = np.zeros(n), np.ones(n)
    lp.row_lower_, lp.row_upper_ = np.array([-np.inf]), np.array([weight.sum() / 2 + 0.5])
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_ = np.array([0, n])
    lp.a_matrix_.index_ = np.arange(n)
    lp.a_matrix_.value_ = weight
    lp.integrality_ = [highspy.HighsVarType.kContinuous] * n
    model.h.passModel(lp)
    return model


def test_a_relaxation_that_goes_round_is_solved_again_from_nothing(monkeypatch):
    """From the basis of the solve before it a relaxation may never end: at `STEPS` iterations it
    starts again without that basis, and the solves after it have no limit of iterations."""
    import joint_plan

    model = _knapsack(joint_plan)
    limits, run = [], joint_plan._run
    with monkeypatch.context() as noted:
        noted.setattr(
            joint_plan,
            "_run",
            lambda h, **how: limits.append(h.getOptionValue("simplex_iteration_limit")[1]) or run(h, **how),
        )
        assert model.relax() is not None and model.stuck == 0
    assert limits == [joint_plan.STEPS]
    model.h.changeColCost(0, 500.0)
    seen = _stuck(monkeypatch, {0})
    got = model.relax()
    assert got is not None and got.col_value[0] == 1.0
    assert seen == [(True, True), (True, False)] and model.stuck == 1
    assert model.h.getOptionValue("simplex_iteration_limit")[1] == joint_plan.UNLIMITED


def test_a_relaxation_that_never_ends_leaves_none_and_the_purchase_goes_on(monkeypatch):
    """Stopped twice, the relaxation is none: the purchase is made with nothing fixed by it, the same
    plan here, and the tally says how many relaxations stopped. So when the one that stops is the one
    after the boards' cuts."""
    import joint_plan

    change = {None: {(0,): -6000.0}, 1: {(0,): 20000.0}}
    answer = _rate_purchase(monkeypatch, change, competitor=5000.0, green=2)
    tallies = []
    count = joint_plan._count
    monkeypatch.setattr(
        joint_plan, "_count", lambda plan, model: count(plan, model) or tallies.append(plan.clock["joint"])
    )
    given = []
    relaxed = joint_plan._relaxed
    monkeypatch.setattr(joint_plan, "_relaxed", lambda *a: given.append(relaxed(*a)) or given[-1])
    for runs in ({0, 1}, {1, 2}):  # the first relaxation, the one after the cuts
        with monkeypatch.context() as m:
            _stuck(m, runs)
            assert _rate_purchase(m, change, competitor=5000.0, green=2) == answer
        assert given[-1] is None and tallies[-1]["stuck"] == 2 and tallies[-1]["stopped"] == 0


def test_the_search_under_a_cap_is_kept_for_its_tables(monkeypatch):
    """A round asks for the same search once per start: it is made once, and again for other tables,
    the caller's own changed since included."""
    import joint_plan

    made = []
    monkeypatch.setattr(joint_plan._Capped, "_search", lambda self, t: made.append(t) or [len(made)])
    ctx = joint_plan._Capped.__new__(joint_plan._Capped)
    ctx.last = None
    tables = {"A": {(0, 0): 1.0}}
    assert ctx.search(tables) == ctx.search({"A": {(0, 0): 1.0}}) == [1]
    tables["A"][0, 0] = 2.0
    assert ctx.search(tables) == [2]


def test_every_milp_counts_its_callbacks_from_zero(monkeypatch):
    """A model solves several MILPs (a team purchase sent again, a short purchase around a leaf):
    one that starts on the count another left would stop at its first callback."""
    import highspy
    import joint_plan

    model = joint_plan._Model(highspy)
    seen = []

    def run(_h, _clock):
        seen.append(model.calls)
        model.calls += joint_plan.CALLS

    monkeypatch.setattr(joint_plan, "_run", run)
    model.run()
    model.run()
    assert seen == [0, 0]
    # the tally is of MILPs, however many callbacks each went on for
    plan = SimpleNamespace(clock={})
    joint_plan._count(plan, model)
    assert plan.clock["joint"] == {"milps": 2, "stopped": 2, "stuck": 0}
    assert model.milps == model.stopped == 0


def _asked_purchase(monkeypatch, mode, *, bench_owned=False, cap=None, banned=()):
    """The `mode` purchase of two boards, member A and bench B, with G-001 of A asked for and not
    held. Each node costs 4 of a budget of 7: G-001 (worth 100) comes in only by dropping R-001
    (5000), held. B's G-001 is asked for too, and with `bench_owned` its budget is held by R-001.
    `banned`: the `(board, node)` the request forbids."""
    import board_plan_solver as bps
    import joint_plan

    monkeypatch.setattr(joint_plan, "_reach", lambda ex: ({}, []))
    nodes = ["S-001", "R-001", "G-001"]
    held = {"A": ["R-001", "S-001"], "B": ["R-001", "S-001"] if bench_owned else ["S-001"]}
    boards = {
        c: {
            "nodes": nodes,
            "cds": [],
            "probs": {},
            "coef": {"R-001": 5000.0, "G-001": 100.0 + bps.TARGET_BONUS},
            "owned": set(own),
            "fix0": {n for b, n in banned if b == c},
            "fix1": set(),
            "mats": {n: {} for n in nodes},
            "capn": {},
            "pts": {"S-001": 0, "R-001": 4, "G-001": 4},
            "budget": 7,
            "adj": {"S-001": ["R-001", "G-001"], "R-001": ["S-001"], "G-001": ["S-001"]},
        }
        for c, own in held.items()
    }
    plan = SimpleNamespace(
        reset_penalty=0.0, targets={c: {"G-001": "buy"} for c in held}, owned=held, wallet=None, clock={}
    )
    got = joint_plan._purchases(
        None,
        plan,
        SimpleNamespace(index={}, held={}, multipliers=lambda deal: []),
        SimpleNamespace(boards=boards, root="S-001", currencies=[], caps=[], fixed_rows={}),
        {"A": {(0, 0): 0.0}},
        {c: {"nodes": own} for c, own in held.items()},
        {},
        cap,
        {"A": (0, 0)},
        None,
        None,
        mode,
    )
    bought = next(got)
    return bought and {c: b["nodes"] for c, b in bought[0].items()}


def test_a_purchase_that_fits_more_of_the_nodes_asked_for_is_made_at_a_lower_worth(monkeypatch):
    """The start holds fewer of the nodes asked for than fit, so it breaks the purchase's own row:
    its worth is no bound, and none of its columns is fixed."""
    assert _asked_purchase(monkeypatch, "all") == {"A": ["G-001", "S-001"], "B": ["G-001", "S-001"]}


def test_a_team_purchase_counts_what_fits_without_dropping_the_benchs_nodes(monkeypatch):
    """The bench drops nothing in a team purchase: a node asked for that needs it is not counted."""
    got = _asked_purchase(monkeypatch, "team", bench_owned=True)
    assert got == {"A": ["G-001", "S-001"], "B": ["R-001", "S-001"]}


def test_a_purchase_drops_no_more_owned_nodes_than_the_reset_cap(monkeypatch):
    """The node asked for on A needs a reset, B's does not: with no reset only B's is bought."""
    got = _asked_purchase(monkeypatch, "all", cap=0)
    assert got == {"A": ["R-001", "S-001"], "B": ["G-001", "S-001"]}


def test_a_purchase_leaves_out_the_nodes_the_request_forbids(monkeypatch):
    """A forbidden node is not bought, though it is asked for; one held is dropped."""
    got = _asked_purchase(monkeypatch, "all", banned=[("A", "G-001")])
    assert got == {"A": ["R-001", "S-001"], "B": ["G-001", "S-001"]}
    got = _asked_purchase(monkeypatch, "all", banned=[("A", "G-001"), ("A", "R-001")])
    assert got == {"A": ["S-001"], "B": ["G-001", "S-001"]}


def test_every_solve_of_a_purchase_runs_on_one_thread_from_the_same_seed(monkeypatch):
    """Where two plans tie, HiGHS's seed and its threads decide which one it returns: the same
    request gives the same plan because both stay fixed, on the purchase's model and its boards'."""
    import joint_plan

    seen = []
    run = joint_plan._run

    def noted(h, clock=None, **how):
        seen.append(tuple(h.getOptionValue(k)[1] for k in ("random_seed", "threads")))
        run(h, clock, **how)

    monkeypatch.setattr(joint_plan, "_run", noted)
    cut = []
    build = joint_plan._Board.__init__
    monkeypatch.setattr(joint_plan._Board, "__init__", lambda b, *a: cut.append(b) or build(b, *a))
    _asked_purchase(monkeypatch, "all")
    _rate_purchase(monkeypatch, {None: {(0,): -6000.0}, 1: {(0,): 500.0}}, competitor=5000.0)
    assert cut and set(seen) == {(0, 1)}


def test_a_node_to_keep_may_make_room_for_more_nodes_asked_for_but_not_for_score(monkeypatch):
    """The nodes asked for weigh the same, as in the plans without the joint planner: a plan holds
    at least as many of them as the account does, whichever they are."""
    import board_plan_fast
    import joint_plan

    nodes = ["S-001", "R-001", "G-001", "Y-001", "B-001"]
    board = {
        "nodes": nodes,
        "adj": {"S-001": nodes[1:], **{n: ["S-001"] for n in nodes[1:]}},
        "pts": {"S-001": 0, "R-001": 7, "G-001": 3, "Y-001": 3, "B-001": 3},
        "budget": 7,
        "fix0": set(),
        "fix1": set(),
        "mats": {n: {} for n in nodes},
        "owned": {"S-001", "R-001"},
    }
    static = SimpleNamespace(root="S-001", boards={"A": board})
    monkeypatch.setattr(board_plan_fast, "_static", lambda plan: static)
    monkeypatch.setattr(joint_plan.ee, "_keeps_pins", lambda *a: True)
    plan = SimpleNamespace(owned={"A": ["R-001", "S-001"]}, wallet=None)
    q = SimpleNamespace(exact=SimpleNamespace(cards={}))
    asked = [("A", "R-001"), ("A", "G-001"), ("A", "Y-001")]

    def judged(*held, cap=1):
        joint_plan.check(q, plan, cap, asked, {"A": {"nodes": ["S-001", *held]}}, {})

    judged("R-001")
    judged("G-001", "Y-001")
    judged("G-001", "B-001")
    with pytest.raises(joint_plan.IllegalPlan, match="a node to keep was dropped"):
        judged("B-001")
    with pytest.raises(joint_plan.IllegalPlan, match="resets 1 > 0"):
        judged("G-001", "Y-001", cap=0)


def test_a_plan_made_somewhere_else_is_answered_only_when_it_is_one_of_the_request(monkeypatch):
    import board_plan_fast
    import joint_plan

    nodes = ["S-001", "R-001", "B-001"]
    board = {
        "nodes": nodes,
        "adj": {"S-001": nodes[1:], **{n: ["S-001"] for n in nodes[1:]}},
        "pts": dict.fromkeys(nodes, 0),
        "budget": 0,
        "fix0": set(),
        "fix1": set(),
        "mats": {n: {} for n in nodes},
        "owned": {"S-001", "R-001"},
    }
    static = SimpleNamespace(root="S-001", boards={"A": board})
    monkeypatch.setattr(board_plan_fast, "_static", lambda plan: static)
    plan = SimpleNamespace(owned={"A": ["R-001"]}, graphs={"A": None}, targets={}, wallet=None, max_resets=0)
    leaf = SimpleNamespace(connect_cards={"card": ((), 0)})

    def stated(*held, slots=None, **more):
        whole = {"A": {"nodes": ["S-001", *held], "slots": slots or {}}, **more}
        return joint_plan.Stated(leaf, {"whole": whole, "optimal": False})

    got = stated("R-001", slots={"S-001": "card"})
    assert got(plan) == {"A": {"nodes": ["S-001", "R-001"], "slots": {"S-001": "card"}}}
    assert got.deal == {("A", "S-001"): "card"} and got.optimal is False
    # the reset cap, a branch the request does not touch, a card the account lacks, a board too many
    with pytest.raises(joint_plan.IllegalPlan, match="resets 1 > 0"):
        stated("B-001")(plan)
    board["fix0"] = {"B-001"}
    with pytest.raises(joint_plan.IllegalPlan, match="a banned node bought"):
        stated("R-001", "B-001")(plan)
    with pytest.raises(joint_plan.IllegalPlan, match="foreign card other"):
        stated("R-001", slots={"S-001": "other"})(plan)
    with pytest.raises(joint_plan.IllegalPlan, match="other boards"):
        stated("R-001", B={"nodes": ["S-001"], "slots": {}})(plan)


@pytest.mark.parametrize(
    "served",
    [
        "x",
        [],
        {},
        {"whole": {}},
        {"whole": [], "optimal": True},
        {"whole": {"A": []}, "optimal": True},
        {"whole": {"A": {"nodes": ["S-001"]}}, "optimal": True},
        {"whole": {"A": {"nodes": [1], "slots": {}}}, "optimal": True},
        {"whole": {"A": {"nodes": ["S-001"], "slots": {"S-001": ["card"]}}}, "optimal": True},
        {"whole": {"A": {"nodes": ["S-001", "S-001"], "slots": {}}}, "optimal": True},
        {"whole": {"A": {"nodes": ["R-001"], "slots": {}}}, "optimal": True},
        {"whole": {"A": {"nodes": ["S-001", "R-001"], "slots": {"R-001": "card"}}}, "optimal": True},
    ],
)
def test_a_plan_that_is_not_well_formed_is_refused_by_its_name(served):
    import joint_plan

    with pytest.raises(joint_plan.IllegalPlan):
        joint_plan.Stated(None, served)


class _Solves:
    """A solver whose runs take the processor's seconds of `took`, one after another, and end inside the
    clock they are given or stop at it."""

    def __init__(self, monkeypatch, took, ends):
        import joint_plan

        self.took, self.ends, self.set, self.spent, self.clocks = list(took), list(ends), {}, 0.0, []
        self.seeds: list = []
        self.presolves: list = []
        self.starts: list = []
        monkeypatch.setattr(joint_plan.time, "thread_time", lambda: self.spent)

    def setOptionValue(self, name, value):  # noqa: N802
        self.set[name] = value

    def getSolution(self):  # noqa: N802
        return SimpleNamespace(value_valid=True, plan="reached" if self.clocks else "start")

    def clearSolver(self):  # noqa: N802
        self.starts.append(None)

    def setSolution(self, solution):  # noqa: N802
        self.starts[-1] = solution.plan

    def run(self):
        self.spent += self.took.pop(0)
        self.ended = self.ends.pop(0)
        self.clocks.append(self.set["time_limit"])
        self.seeds.append(self.set.get("random_seed", 0))
        self.presolves.append(self.set.get("presolve", "choose"))

    def getModelStatus(self):  # noqa: N802
        return SimpleNamespace(name="kOptimal" if self.ended else "kTimeLimit")


def _solved(monkeypatch, took, ends):
    import highspy
    import joint_plan

    model = joint_plan._Model(highspy)
    model.h = _Solves(monkeypatch, took, ends)
    return model


def test_a_solve_is_given_up_by_the_work_it_took_not_by_the_clock(monkeypatch):
    """One that got little of the processor inside the clock is solved again as it was: the same seed and
    the same start, with twice the clock. No share of the processor at all fails the plan in the end."""
    import board_plan_solver
    import joint_plan

    h = joint_plan.HUNG
    slow = _solved(monkeypatch, [h / 10, h / 5, h / 5], [False, False, True])
    slow.run()
    assert slow.h.clocks == [h, 2 * h, 4 * h] and slow.h.seeds == [0, 0, 0]
    assert slow.h.starts == ["start", "start"] and set(slow.h.presolves) == {"choose"}
    held = _solved(monkeypatch, [0.0] * 9, [False] * 9)
    with pytest.raises(board_plan_solver.SolverHung):
        held.run()
    assert set(held.h.seeds) == {0} and held.h.clocks[-1] > board_plan_solver.MILP_HANG


def test_a_purchase_that_goes_round_is_solved_from_another_seed_without_presolve(monkeypatch):
    """From the same start, and every later solve of the model, a relaxation too, is the first try's again."""
    import joint_plan

    model = _solved(monkeypatch, [joint_plan.HUNG, 1.0, 1.0], [False, True, True])
    model.run()
    assert model.h.starts == ["start"]
    assert model.h.set["random_seed"] == 0 and model.h.set["presolve"] == "choose"
    model.run()
    assert model.h.seeds == [0, 1, 0] and model.milps == 2
    assert model.h.presolves == ["choose", "off", "choose"]
    # one that got little of the processor is solved again as it was: without presolve too
    h = joint_plan.HUNG
    beside = _solved(monkeypatch, [h, h / 10, 1.0], [False, False, True])
    beside.run()
    assert beside.h.presolves == ["choose", "off", "off"] and beside.h.clocks == [h, h, 2 * h]


def test_a_purchase_slow_on_every_seed_ends_on_the_first_with_the_whole_clock(monkeypatch):
    """A processor several times slower takes more than `HUNG` for a purchase that advances: the last try
    has the clock of any other solve. Only past that one does the plan fail."""
    import board_plan_solver
    import joint_plan

    h, whole = joint_plan.HUNG, board_plan_solver.MILP_HANG
    slow = _solved(monkeypatch, [h, h, 5 * h], [False, False, True])
    slow.run()
    assert slow.h.seeds == [0, 1, 0] and slow.h.clocks == [h, h, whole] and slow.milps == 1
    never = _solved(monkeypatch, [h, h, whole], [False] * 3)
    with pytest.raises(board_plan_solver.SolverHung):
        never.run()
    assert never.h.clocks == [h, h, whole] and never.h.presolves == ["choose", "off", "choose"]


def test_every_try_of_one_model_ends_at_its_own_clock(monkeypatch):
    """On HiGHS itself: a model no try ends is stopped after each try's clock, not after that and what the
    ones before it took."""
    import board_plan_solver
    import highspy
    import joint_plan
    import numpy as np

    n = 60
    every, rng = np.arange(n, dtype=np.int32), np.random.default_rng(5)
    model = joint_plan._Model(highspy, 10**9)
    h = model.h
    h.setOptionValue("mip_max_nodes", 10**9)
    for _ in range(n):
        h.addVar(0, 1)
    h.changeColsCost(n, every, -rng.integers(50, 99, n).astype(float))
    h.changeColsIntegrality(n, every, np.ones(n, dtype=np.uint8))
    for _ in range(7):  # half of each row's weights exactly: a search of hours
        w = rng.integers(0, 99, n).astype(float)
        h.addRow(float(w.sum() // 2), float(w.sum() // 2), n, every, w)
    clock, took, run = 0.4, [], joint_plan._run

    def timed(h, limit=None):
        began = time.perf_counter()
        try:
            run(h, limit)
        finally:
            took.append(time.perf_counter() - began)

    monkeypatch.setattr(joint_plan, "_run", timed)
    monkeypatch.setattr(joint_plan, "HUNG", clock)
    monkeypatch.setattr(board_plan_solver, "MILP_HANG", clock)
    # every try has taken its clock of the processor, however many run beside it
    ticks = iter(range(1000))
    monkeypatch.setattr(joint_plan.time, "thread_time", lambda: next(ticks))
    with pytest.raises(board_plan_solver.SolverHung):
        model.run()
    # with the clocks of the tries before added to its own, the last would take four
    assert len(took) == 3 and min(took) >= 0.9 * clock and took[-1] < 3 * clock, took


def test_a_relaxation_after_a_solve_the_clock_stopped_has_its_own_whole_clock(monkeypatch):
    """On HiGHS itself: whatever the model has run before, a relaxation is given all of its clock, and one
    that does not end inside it is stopped there."""
    import board_plan_solver
    import highspy
    import joint_plan
    import numpy as np

    def cut(n, rows):
        """The model of `n` columns, its columns continuous after a MILP the clock stopped at 0.3 s."""
        every, rng = np.arange(n, dtype=np.int32), np.random.default_rng(5)
        model = joint_plan._Model(highspy, 10**9)
        h = model.h
        h.setOptionValue("mip_max_nodes", 10**9)
        for _ in range(n):
            h.addVar(0, 1)
        h.changeColsCost(n, every, -rng.integers(50, 99, n).astype(float))
        h.changeColsIntegrality(n, every, np.ones(n, dtype=np.uint8))
        for _ in range(rows):
            w = rng.integers(0, 99, n).astype(float)
            h.addRow(float(w.sum() // 2), float(w.sum() // 2), n, every, w)
        with pytest.raises(board_plan_solver.SolverHung):
            joint_plan._run(h, 0.3)
        h.changeColsIntegrality(n, every, np.zeros(n, dtype=np.uint8))
        return model

    monkeypatch.setattr(board_plan_solver, "MILP_HANG", 0.15)
    assert cut(60, 7).relax() is not None
    slow = cut(700, 350)
    began = time.perf_counter()
    with pytest.raises(board_plan_solver.SolverHung):
        slow.relax()
    assert time.perf_counter() - began >= 0.9 * 0.15


def test_a_solve_the_clock_stops_ends_in_the_plan_of_one_left_alone(monkeypatch):
    """On HiGHS itself: a solve its node limit ends, stopped midway and solved again, has the nodes and
    the plan of the same solve never stopped."""
    import board_plan_solver
    import highspy
    import joint_plan
    import numpy as np

    n, every = 50, np.arange(50, dtype=np.int32)

    def solved(cut):
        # gone on with from what it reached, this one ends in another plan
        rng = np.random.default_rng(21)
        model = joint_plan._Model(highspy)
        h = model.h
        h.setOptionValue("mip_max_nodes", 60)
        for _ in range(n):
            h.addVar(0, 1)
        h.changeColsCost(n, every, -rng.integers(10, 99, n).astype(float))
        h.changeColsIntegrality(n, every, np.ones(n, dtype=np.uint8))
        for _ in range(20):
            w = rng.integers(5, 99, n).astype(float)
            h.addRow(-highspy.kHighsInf, float(w.sum() // 3), n, every, w)
        run, stopped = joint_plan._run, []

        def once(h, clock=None):
            if cut and not stopped:
                h.setOptionValue("mip_max_nodes", cut)
                h.run()
                h.setOptionValue("mip_max_nodes", 60)
                stopped.append(int(h.getInfo().mip_node_count))
                raise board_plan_solver.SolverHung
            run(h, clock)

        with monkeypatch.context() as clock:
            clock.setattr(joint_plan, "_run", once)
            model.run()
        assert not cut or 0 < stopped[0] < 60
        return int(h.getInfo().mip_node_count), list(h.getSolution().col_value)

    assert solved(40) == solved(0)


def test_a_boards_cut_is_its_bound_not_the_best_plan_found(monkeypatch):
    """A board's model may stop with a gap left: what it found is under its best plan, and a cut
    there would take that plan away."""
    import highspy
    import joint_plan
    import numpy as np

    n = 40
    weight = np.array([7 + (i * 37) % 23 for i in range(n)], float)
    value = np.array([5 + (i * 53) % 29 for i in range(n)], float) * 10
    top = int(weight.sum() / 2)
    best = np.zeros(top + 1)
    for w, v in zip(weight.astype(int), value):
        best[w:] = np.maximum(best[w:], best[:-w] + v)
    rows_of = (np.array([0, n]), np.arange(n), weight, np.array([-np.inf]), np.array([float(top)]))
    monkeypatch.setattr(joint_plan, "CUT_GAP", 1e6)
    one, every = np.zeros(1, int), np.arange(n)
    board = joint_plan._Board(highspy, rows_of, one, every, np.zeros(n), np.ones(n), np.ones(n, bool))
    bound = board.most(value)
    assert board.h.getInfo().objective_function_value < best[-1] <= bound + 1e-6


def test_the_plan_a_climb_answers_is_checked(monkeypatch):
    """A plan that breaks the request fails the climb: it is never answered."""
    import joint_plan

    start = {"A": {"nodes": ["S-001"]}}
    seen = []

    def check(_q, _plan, cap, _asked, whole, _deal):
        seen.append((cap, whole))
        raise joint_plan.IllegalPlan("resets 7 > 6")

    monkeypatch.setattr(joint_plan, "_purchases", lambda *a: (got for got in ()))
    monkeypatch.setattr(joint_plan, "level", lambda *a: (0, 0))
    monkeypatch.setattr(joint_plan, "rates", lambda *a: ({}, {}))
    monkeypatch.setattr(joint_plan, "check", check)
    plan = SimpleNamespace(targets={}, clock={})
    q = SimpleNamespace(
        plan=plan,
        by_max=True,
        quick=False,
        ring=("fast", "all"),
        common=lambda boards, deal: None,
        check_stop=lambda: None,
        measured=lambda whole, deal, **how: (None, {}),
        value=lambda whole, deal, **how: (1.0, dict(deal)),
        rank=lambda value, whole, deal: (value,),
        levels=lambda cid: {},
        _solve=lambda *a: [],
    )
    with pytest.raises(joint_plan.IllegalPlan):
        joint_plan.climb(q, plan, SimpleNamespace(leaf_deal=lambda w: {}), start, {}, 6)
    assert seen == [(6, start)]


@pytest.mark.parametrize("worth, answer", [(900.0, 1000.0), (1100.0, 1100.0)])
def test_a_purchase_is_taken_only_when_its_exact_score_is_higher(monkeypatch, worth, answer):
    """The purchase's model is an estimate: what it buys replaces the plan by the exact score alone."""
    import joint_plan

    start = {"A": {"nodes": ["S-001"]}}
    bought = {"A": {"nodes": ["G-001", "S-001"]}}
    monkeypatch.setattr(joint_plan, "_purchases", lambda *a: (got for got in ((bought, {}),)))
    monkeypatch.setattr(joint_plan, "level", lambda *a: (0, 0))
    monkeypatch.setattr(joint_plan, "rates", lambda *a: ({}, {}))
    monkeypatch.setattr(joint_plan, "check", lambda *a: None)
    plan = SimpleNamespace(targets={}, clock={})
    q = SimpleNamespace(
        plan=plan,
        by_max=True,
        quick=False,
        ring=("fast", "all"),
        common=lambda boards, deal: None,
        check_stop=lambda: None,
        measured=lambda whole, deal, **how: (None, {}),
        value=lambda whole, deal, **how: (worth if "G-001" in whole["A"]["nodes"] else 1000.0, dict(deal)),
        rank=lambda value, whole, deal: (value,),
        levels=lambda cid: {},
        _solve=lambda *a: [],
    )
    top = joint_plan.climb(q, plan, SimpleNamespace(leaf_deal=lambda w: {}), start, {}, None)
    assert top[1] == answer
    assert top[2] == (bought if answer == worth else start)


def test_the_purchase_from_a_finished_plan_is_one(monkeypatch):
    """Whole, of the columns within `WIDER`, and never bought again around what it reached."""
    import joint_plan

    start = {"A": {"nodes": ["S-001"]}}
    asked: list = []

    def purchases(q, *args):
        asked.append((q.near, args[10]))
        yield {"A": {"nodes": sorted([*args[4]["A"]["nodes"], f"G-{len(asked):03}"])}}, {}

    monkeypatch.setattr(joint_plan, "_purchases", purchases)
    monkeypatch.setattr(joint_plan, "level", lambda *a: (0, 0))
    monkeypatch.setattr(joint_plan, "rates", lambda *a: ({}, {}))
    monkeypatch.setattr(joint_plan, "check", lambda *a: None)
    plan = SimpleNamespace(targets={}, clock={})
    q = SimpleNamespace(
        plan=plan,
        by_max=True,
        quick=False,
        ring=("fast", "all"),
        common=lambda boards, deal: None,
        check_stop=lambda: None,
        measured=lambda whole, deal, **how: (None, {}),
        # each purchase is worth another one after it
        value=lambda whole, deal, **how: (1e6 * len(whole["A"]["nodes"]), dict(deal)),
        rank=lambda value, whole, deal: (value,),
        levels=lambda cid: {},
        _solve=lambda *a: [],
    )
    top = joint_plan.climb(
        q, plan, SimpleNamespace(leaf_deal=lambda w: {}), start, {}, None, wider=joint_plan.WIDER
    )
    assert asked == [(joint_plan.WIDER, "all")] and top[2] == {"A": {"nodes": ["G-001", "S-001"]}}


def test_a_second_plan_of_several_charts_buys_the_whole_once(monkeypatch):
    """With the fast planner alone in the ring the MILP is not bought again around what it reached."""
    import joint_plan

    start = {"A": {"nodes": ["S-001"]}}
    bought = {"A": {"nodes": ["G-001", "S-001"]}}
    modes: list = []

    def purchases(*args):
        modes.append(args[11])
        yield bought, {}

    monkeypatch.setattr(joint_plan, "_purchases", purchases)
    monkeypatch.setattr(joint_plan, "level", lambda *a: (0, 0))
    monkeypatch.setattr(joint_plan, "rates", lambda *a: ({}, {}))
    monkeypatch.setattr(joint_plan, "check", lambda *a: None)
    plan = SimpleNamespace(targets={}, clock={})
    q = SimpleNamespace(
        plan=plan,
        by_max=True,
        quick=False,
        ring=("fast",),
        common=lambda boards, deal: None,
        check_stop=lambda: None,
        measured=lambda whole, deal, **how: (None, {}),
        value=lambda whole, deal, **how: (1e6 * len(whole["A"]["nodes"]), dict(deal)),
        rank=lambda value, whole, deal: (value,),
        levels=lambda cid: {},
        _solve=lambda *a: [],
    )
    top = joint_plan.climb(q, plan, SimpleNamespace(leaf_deal=lambda w: {}), start, {}, None)
    assert top[2] == bought and modes == ["first"]
