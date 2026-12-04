"""The exact Connect deal (`connect_exact`): at the same exact value the cards the account has in
its sockets go back to them, from a socket the deal left empty too, on one chart (`deal`) and on
the walk the setup for several charts shares with it (`_restored`); and the cards of a plan for many
charts go back as the account has them, checked together (`given_back`)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import connect_exact
import pytest

HERE = Path(__file__).resolve().parent
# the board score batch's binding, and the board planner
for folder in (HERE / "kernel", HERE.parent / "refresh"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

SOCKET = "S-001"
A, B, C = ("chr-1", SOCKET), ("chr-2", SOCKET), ("chr-3", SOCKET)


def test_a_card_goes_back_to_the_socket_the_deal_left_empty():
    """The deal moved X from B to A (worth it) and holds Y in C; the account has Y in B, which
    the deal left empty. At the same value Y goes back to B: nothing but X's own move is left."""
    account = {"chr-1": {"slots": {SOCKET: "X"}}, "chr-2": {"slots": {SOCKET: "Y"}}}
    cards = {"X": ("boost", 100), "Y": ("neutral", 10)}
    seen: list = []

    def value(deal):
        assert len(set(deal.values())) == len(deal)  # each card in one socket
        seen.append(dict(deal))
        return float(deal.get(A) == "X")

    current, best, kept = connect_exact._restored({A: "X", C: "Y"}, 1.0, {A, B, C}, account, cards, value)
    assert (current, best, kept) == ({A: "X", B: "Y"}, 1.0, 1)
    # a move back that would cost value is not made
    lossy = {"chr-2": {"slots": {SOCKET: "X"}}}
    assert connect_exact._restored({A: "X", C: "Y"}, 1.0, {A, B, C}, lossy, cards, value)[0] == {
        A: "X",
        C: "Y",
    }
    # a card the account has in a socket the plan does not open stays where the deal put it
    assert connect_exact._restored({A: "X", C: "Y"}, 1.0, {A, C}, account, cards, value)[2] == 0


def _unlike(deal, account):
    return sum(deal.get(s) != account.get(s) for s in set(deal) | set(account))


def test_a_card_that_pays_nothing_goes_back_and_the_socket_it_took_is_left_empty():
    """X pays in A, Y pays nowhere: Y goes back to B, and C, empty in the account, is left empty. One
    exact check does for both; where the exact value falls, only what costs it stays as it was."""
    account, opened = {A: "Y", B: "Z"}, [A, B, C]
    deal = {A: "X", B: "Y", C: "Z"}
    asked: list = []

    def value(d):
        asked.append(d)
        return float(d.get(A) == "X")

    got = connect_exact.given_back(deal, account, opened, lambda d: float(d.get(A) == "X"), value, 1.0)
    assert got == ({A: "X", B: "Z"}, 1.0) and len(asked) == 1
    assert connect_exact.given_back({B: "Y"}, {}, opened, lambda d: 0.0, lambda d: 0.0, 0.0) == ({}, 0.0)
    # a difference the cheap value does not see keeps the card where it pays
    picky = {"X": 5.0}
    got = connect_exact.given_back(
        {A: "X", C: "Y"}, {}, opened, lambda d: 0.0, lambda d: sum(picky.get(c, 0.0) for c in d.values()), 5.0
    )
    assert got == ({A: "X"}, 5.0)


def test_cards_given_back_never_lower_the_value_nor_change_more_sockets():
    import random

    rng = random.Random(5)
    sockets = [(f"chr-{i}", SOCKET) for i in range(12)]
    cards = [f"card-{i}" for i in range(14)]
    fewer = checks = 0
    for _ in range(200):
        # a card's worth in a socket, and what the exact score sees besides
        worth = {(s, c): rng.choice([0, 0, 0, rng.randint(1, 9)]) for s in sockets for c in cards}
        noise = {(s, c): rng.choice([0, 0, 0, 0, 1, -1]) / 16 for s in sockets for c in cards}

        def linear(d, worth=worth):
            return float(sum(worth[k] for k in d.items()))

        def exact(d, linear=linear, noise=noise):
            nonlocal checks
            checks += 1
            assert len(set(d.values())) == len(d) and set(d) <= set(sockets)
            return linear(d) + sum(noise[k] for k in d.items())

        deal, account = (
            dict(zip(rng.sample(sockets, n), rng.sample(cards, n)))
            for n in (rng.randint(6, 12), rng.randint(4, 12))
        )
        start = exact(deal)
        got, value = connect_exact.given_back(deal, account, sockets, linear, exact, start)
        assert value == exact(got) >= start
        assert _unlike(got, account) <= _unlike(deal, account)
        fewer += _unlike(got, account) < _unlike(deal, account)
    assert fewer > 150
    assert checks < 200 * 14


def test_the_deal_of_one_chart_restores_through_empty_sockets():
    """`deal` end to end on a stand-in board score that only reads X in A: the leaf deals X to B
    and Y to C; the answer has X in A and Y back in the account's B."""
    import board_score_input
    import score_batch

    from hbuilder.solver import parallel_refine as pr

    names = {"chr-1": "A", "chr-2": "B", "chr-3": "C"}
    ctx = NS(
        connect_cards={"X": ("boost", 100), "Y": ("neutral", 10)},
        name_by_chr=names,
        cfg=NS(song_absolute_deck_power=False),
        skilltree={},
    )
    first = [NS(chr="chr-2", socket=SOCKET, card="X"), NS(chr="chr-3", socket=SOCKET, card="Y")]
    account = {"chr-1": {"slots": {SOCKET: "X"}}, "chr-2": {"slots": {SOCKET: "Y"}}}
    team = NS(leader=NS(id="card-1"), members=tuple(NS(id=f"card-{n}") for n in range(4, 9)))
    info: dict = {}

    def score(moves):
        return [(int(d.get(("A", SOCKET)) == "X"), ()) for d in moves]

    with (
        # the search on a stand-in score: one batch call per candidate, no trial handle
        patch.object(connect_exact, "TRIAL", "0"),
        patch.object(pr, "develop_team", return_value=NS(sockets=first, board={})),
        patch.object(board_score_input, "BoardProgram", return_value=NS(keys=[], move=lambda d: d)),
        patch.object(board_score_input, "SocketMap", return_value=NS(place=lambda d: d)),
        patch.object(score_batch, "score", side_effect=score),
    ):
        got = connect_exact.deal(
            ctx, team, None, None, None, {c: {"nodes": [SOCKET]} for c in names}, account, info
        )
    assert got == {A: "X", B: "Y"}
    assert info["restored"] == 1 and info["value"] == 1 and info["changed"] == 3


def test_a_plan_of_an_account_without_boards_is_dealt_as_the_batch_deals_it(monkeypatch):
    """An account with no board node and no material: the plan holds no node the score reads, and
    it is planned, dealt and judged all the same -- the same plan and the same score whether the
    deal is searched on the trial handle or with one batch call per candidate."""
    pytest.importorskip("highspy")
    dumps = HERE.parent / "recon/proxy/dumps"
    needed = ("board_state.json", "inventory.json", "charts.json", "skilltree.json", "card_params.json")
    if not all((dumps / name).exists() for name in needed):
        pytest.skip("dumps/ not on this checkout")
    import board_plan_solver as bps
    import materials_plan as mp
    import ondemand
    import row_detail
    import tree_optimise as to
    from board_score_input import BoardProgram

    from hbuilder.solver.parallel_refine import RefinePool

    # the account's boards and materials, empty for every reader of this test, the files untouched
    load, read, balance = to._load, mp._read, to.balance_from_disk
    monkeypatch.setattr(to, "_load", lambda path: {} if path.name == "board_state.json" else load(path))
    monkeypatch.setattr(mp, "_read", lambda name: {} if name == "board_state.json" else read(name))
    monkeypatch.setattr(to, "balance_from_disk", lambda *a: (dict.fromkeys(balance(*a)[0], 0), "none held"))
    for module, held in ((bps, "_ACCOUNT"), (bps, "_BLOCKS"), (mp, "_PLANS"), (row_detail, "_LEAF_CACHE")):
        monkeypatch.setattr(module, held, type(getattr(module, held))())
    sizes: list = []
    plain_trial = BoardProgram.trial

    def trial(self, *args, **kw):
        sizes.append(len(self.keys))
        return plain_trial(self, *args, **kw)

    monkeypatch.setattr(BoardProgram, "trial", trial)
    levers = ondemand.parse_assumptions(
        {
            "level": "max",
            "bloom": "account",
            "keep_higher": False,
            "sp_training": 4,
            "boards": "plan",
            "max_points": False,
            "infinite": False,
            "all_invited": False,
            "max_resets": None,
            "no_refund": False,
            "branches": "GBRY",
            "targets": [],
            "reset_min_gain": 0,
        }  # fmt: skip
    )
    built = row_detail._leaf_inputs("account", "m0342", "EXPERT", levers, ("mobile", False))
    team: dict = {}
    for card_id in sorted(built["by_id"]):
        team.setdefault(built["by_id"][card_id].member, card_id)
    leader, *members = list(team.values())[:6]
    for objective in ("expected", "max"):
        opts = mp.judged_opts(levers.plan_opts(objective), levers, "EXPERT", built["ctx"])
        leaf = mp.objective_leaf(built["ctx"], opts)
        answers = []
        for mode in ("0", "1"):
            monkeypatch.setattr(connect_exact, "TRIAL", mode)
            mp._PLANS.clear()
            sizes.clear()
            scored: dict = {}
            with RefinePool(built["ctx"], workers=1) as pool:
                side = (leaf, built["by_id"], pool._tree_for, pool._budget_for, leader, members)
                planned = mp.plan_for(
                    leader,
                    members,
                    mp.chart_song("m0342", "EXPERT"),
                    opts,
                    judge=mp.leaf_judge(*side),
                    scored=scored,
                    dealer=mp._dealer(*side, None, opts),
                )
            assert planned is not None and scored["score"] > 0
            answers.append((planned, scored["score"]))
        # the handle was opened, on programs without a node
        assert sizes and set(sizes) == {0}
        assert answers[0] == answers[1]
