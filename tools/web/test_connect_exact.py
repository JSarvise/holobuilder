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


def test_donors_chains_and_both_short_cycles_against_an_independent_optimum(monkeypatch):
    from itertools import permutations

    monkeypatch.setattr(connect_exact, "EXACT_DEALS", 0)
    monkeypatch.setattr(connect_exact, "BEAM", 0)
    names = {f"chr-{i}": f"chr-{i}" for i in range(1, 8)}
    opened = [(c, SOCKET) for c in names]
    cards = {card: (card, 10) for card in "XYZDEFG"}
    first = dict(zip(opened, cards))
    team = NS(leader=NS(id="card-1"), members=[NS(id="card-2")])

    def run(value):
        got = connect_exact._search(value, team, names, cards, opened, first, None, {}, lambda: 0)
        # All weights are nonnegative, so any partial assignment can be
        # completed without loss. Include the reserve when it is present.
        optimum = max(value(dict(zip(opened, p))) for p in permutations(cards, len(opened)))
        assert value(first) < optimum
        assert value(first if got is None else got) == optimum

    def cycle(d, order="YZX"):
        return sum(
            5 if d.get(k) == first[k] else 7 if d.get(k) == new else 0 for k, new in zip((A, B, C), order)
        )

    run(cycle)
    run(lambda d: cycle(d, "ZXY"))
    cards["Z"] = cards["Y"]
    cards["D"] = cards["X"]  # D precedes X, Y precedes Z: both first donors are wrong
    team.members = []

    def donors(d):
        return sum(10 for s, group in zip(opened[:4], ("YZ", "YZ", "DX", "DX")) if d.get(s, "-") in group)

    run(donors)

    cards = {card: (card, 10) for card in "XYZDEFGH"}

    def chain(d):
        return {"X": 5, "H": 4}.get(d.get(A), 0) + {"Y": 5, "X": 7}.get(d.get(B), 0)

    run(chain)


def test_exact_budget_counts_classes_and_multiplicity():
    assert connect_exact._fits(6, [1] * 6)
    assert not connect_exact._fits(6, [1] * 7)
    assert connect_exact._fits(7, [3, 5])
    assert not connect_exact._fits(48, [89])


def test_exact_ties_keep_the_incumbent_then_visit_empty_first():
    cards = {"X": ("x", 100), "Y": ("y", 100)}
    home = {A: "X", B: "Y"}
    first = {A: "Y", B: "X"}

    def value(d):
        return int(d in ({A: "Y"}, {B: "X"}))

    finish = connect_exact._finish
    assert finish([A, B], cards, first, 0, home, value) == ({B: "X"}, 1)
    assert finish([A, B], cards, {A: "Y"}, 1, home, value) == ({A: "Y"}, 1)


def test_shared_shortlist_checks_projection_losses_and_the_whole_account():
    home = {s: f"old{i}" for i, s in enumerate("abcdef")}
    deal = {s: f"new{i}" for i, s in enumerate(home)}

    def model(d):
        return -sum(i + 1 for i, s in enumerate(home) if d[s] == home[s])

    def score(d):
        same = {s for s in home if d[s] == home[s]}
        return 2 if same == {"a", "b"} else int(not same)

    got, value = connect_exact.given_back(deal, home, home, model, score, 1, complete=True, shortlist=3)
    assert value == 2 and got == {**deal, "a": "old0", "b": "old1"}
    assert connect_exact.given_back(
        deal, home, home, model, lambda d: int(d == home), 1, complete=True, shortlist=3
    ) == (home, 1)


def test_complete_restoration_ignores_the_projection_and_retries_pairs():
    home = {A: "X", B: "Y", C: "Z"}
    first = {A: "U", B: "V", C: "W"}

    def value(d):
        # A first fails alone. C pays, and A and B have to go home together.
        return int(d.get(C) == "W" and ((d.get(A) == "X") == (d.get(B) == "Y")))

    assert connect_exact.given_back(
        first, home, home, lambda d: float(d == first), value, 1, complete=True
    ) == ({A: "X", B: "Y", C: "W"}, 1)

    def all_or_none(d):
        return int(d in (home, first))

    assert connect_exact._restore(first, 1, sorted(home), home, all_or_none)[:2] == (home, 1)


def test_restore_retries_an_earlier_donor_after_a_later_return():
    first, home = {A: "Z", B: "X"}, {A: "X", B: "Y"}

    def value(d):
        return int(d.get(B) != "Z") + int(d == home)

    assert connect_exact._restore(first, 1, [A, B], home, value) == (home, 2, 2)


@pytest.mark.parametrize("seed", [6401, 7777])
def test_small_deals_against_every_partial_injection(seed):
    import itertools
    import random

    rng = random.Random(seed)
    for _ in range(60):
        size = rng.randint(2, 5)
        keys = [(f"chr-{n}", SOCKET) for n in range(size)]
        names = {c: c for c, _ in keys}
        ids = [f"card-{n}" for n in range(rng.randint(2, 5))]
        cards = {card: (rng.randrange(3), rng.choice([100, 200])) for card in ids}
        team = NS(leader=NS(id="card-0"), members=[NS(id="card-1")])
        options = [
            dict(zip(slots, held))
            for n in range(min(size, len(ids)) + 1)
            for slots in itertools.combinations(keys, n)
            for held in itertools.permutations(ids, n)
        ]
        first, home = rng.choices(options, k=2)
        account = {c: {"slots": {s: card}} for (c, s), card in home.items()}
        for _objective in ("expected", "max"):
            # A nonlinear score with ties, distinct shapes at the same permil and vice versa.
            totals = {tuple(cards.get(d.get(s)) for s in keys): rng.randint(0, 20) for d in options}

            def value(d, keys=keys, cards=cards, totals=totals):
                assert len(d) == len(set(d.values()))
                return totals[tuple(cards.get(d.get(s)) for s in keys)]

            result = connect_exact._search(value, team, names, cards, keys, first, account, {}, lambda: 0)
            got = first if result is None else result
            assert (value(got), -_unlike(got, home)) == max((value(d), -_unlike(d, home)) for d in options)
            changed = [s for s in keys if got.get(s) != home.get(s)]
            for n in (1, 2):
                for undo in itertools.permutations(changed, n):
                    trial = got
                    for socket in undo:
                        trial = connect_exact._put_back(trial, home, socket)
                    assert value(trial) < value(got)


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
    lossy = {"chr-2": {"slots": {SOCKET: "X"}}, "chr-3": {"slots": {SOCKET: "Y"}}}
    assert connect_exact._restored({A: "X", C: "Y"}, 1.0, {A, B, C}, lossy, cards, value)[0] == {
        A: "X",
        C: "Y",
    }
    # a card the account has in a socket the plan does not open stays where the deal put it
    assert connect_exact._restored({A: "X", C: "Y"}, 1.0, {A, C}, account, cards, value)[0] == {A: "X"}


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


def test_purchase_mask_keeps_unplanned_bench_boards():
    keys = [("A", "B-1"), ("A", "G-2"), ("B", "G-2"), ("C", "G-2")]
    names = {"chr-1": "A", "chr-2": "B", "chr-3": "C"}
    whole = {"chr-1": {"nodes": ["G-2"]}, "chr-2": {"nodes": []}}
    assert connect_exact._bought(keys, names, whole) == [False, True, False, True]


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


@pytest.mark.parametrize("by_max", [True, False])
@pytest.mark.parametrize("music", ["m0135", "m0001"])
def test_a_whole_roster_song_is_dealt_by_its_score(monkeypatch, music, by_max):
    """A song nobody is credited in: its bonus is the `all` yellows of every board, and its cards are
    dealt by the row's exact score as on any other song -- on the account's boards, a deal worth at
    least the leaf's and above the same boards with their sockets empty, worth in the leaf what the
    search says, and the same one by the plain batch."""
    import dataclasses

    import leaf_inputs
    import materials_plan
    import ondemand

    from hbuilder.domain.board import STAT_NAMES
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr
    from hbuilder.solver.objective import Objective

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions({"boards": "plan"}), "EXPERT")
        account = materials_plan._read("board_state.json")
        charts = leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT")
        chart = next(c for c in charts if c.music_id == music)
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    assert not chart.singers
    leaf = dataclasses.replace(built["ctx"], charts=(chart,), refine_activation=False)
    if by_max:
        leaf = pr.objective_leaf(leaf, Objective.MAX)
    by_member: dict = {}
    for card in sorted(leaf.cards, key=lambda c: (-sum(c.stat(s) for s in STAT_NAMES), c.id)):
        by_member.setdefault(card.member, card.id)
    leader, *members = list(by_member.values())[:6]
    team_chrs = {"chr-" + c.split("-")[1] for c in (leader, *members)}
    team_state = {c: {"nodes": list(account[c]["nodes"]), "slots": {}} for c in team_chrs if c in account}
    bench = materials_plan.bench_of({c: v for c, v in account.items() if c not in team_chrs})
    whole = {c: {"nodes": list(v["nodes"]), "slots": {}} for c, v in account.items()}
    # "check": the trial handle's search and the batch's, compared deal for deal
    monkeypatch.setattr(connect_exact, "TRIAL", "check")
    with pr.RefinePool(leaf, workers=1) as pool:
        by_id, side = pool._by_id, (pool._tree_for, pool._budget_for)
        team = Team(leader=by_id[leader], members=tuple(by_id[m] for m in members))
        ctx = pr.plan_context(leaf, team_state, bench)
        dealt = pr.develop_team

        def undealt(*args, **kwargs):
            return dataclasses.replace(dealt(*args, **kwargs), sockets=())

        # from the leaf's own cards, which can already be the best by either objective, and from
        # empty sockets, which any deal improves
        for start in (dealt, undealt):
            info: dict = {}
            with monkeypatch.context() as patched:
                patched.setattr(pr, "develop_team", start)
                got = connect_exact.deal(ctx, team, chart, *side, whole, account, info)
            assert got is not None and info["value"] >= info["start"]
            assert start is dealt or info["value"] > info["start"]
            # the leaf scores the stated deal at the value the search kept it for
            state, stated_bench = connect_exact.stated(leaf, team_state, bench, got, team_chrs)
            stated = pr.plan_context(leaf, state, stated_bench)
            score = pr.evaluate(stated, by_id, *side, (leader, tuple(members), None), plan_cache=None)
            assert score == info["value"]


@pytest.mark.parametrize(("joint", "target"), [(11, [2, 3, 4]), (10, [0, 1, 4]), (9, [0, 1, 4])])
def test_fresh_flow_can_take_two_reserves_but_must_beat_the_chain(monkeypatch, joint, target):
    import connect_flow
    import score_batch as batch

    # Neither reserve alone improves the incumbent. Both look promising
    # from empty, but the joint effect depends on the full score.
    def score(cards):
        x, y = cards[:2]
        if (x, y) == (0, 1):
            return 10
        if (x, y) == (2, 3):
            return joint
        return 4 * (x == 2) + 4 * (y == 3)

    layout = batch.Layout.build([[(i % 2, i)] for i in range(4)] + [[(2, 4)]], 3, range(5), [550] * 5)
    monkeypatch.setattr(
        batch.Layout, "place", lambda layout, occ: [layout.shape[c] if c >= 0 else -1 for c in occ]
    )
    monkeypatch.setattr(batch, "score", lambda moves: [(score(m), ()) for m in moves])
    program = NS(read_nodes=lambda: frozenset(range(4)), move=lambda x: x)
    first = [0, 1, 4]
    result, total, _, _ = connect_flow.improve(
        program, layout, [[i] for i in range(5)], [0, 1, 2], dict(enumerate(first)), first, 10, plain=True
    )
    assert result == target  # includes the inert socket's original occupant
    assert total == score(result) == max(joint, 10)


@pytest.mark.parametrize("pays", [0, 3])
def test_the_flow_leaves_the_card_of_a_socket_it_does_not_deal(monkeypatch, pays):
    import connect_flow
    import score_batch as batch

    # socket 2 is closed to the deal and holds card 4, which pays or not: the flow's own deal
    # keeps it, in the score and in the answer
    def score(cards):
        return 4 * (cards[0] == 2) + 4 * (cards[1] == 3) + pays * (cards[2] == 4)

    layout = batch.Layout.build([[(i % 2, i)] for i in range(4)] + [[(2, 4)]], 3, range(5), [550] * 5)
    monkeypatch.setattr(
        batch.Layout, "place", lambda layout, occ: [layout.shape[c] if c >= 0 else -1 for c in occ]
    )
    monkeypatch.setattr(batch, "score", lambda moves: [(score(m), ()) for m in moves])
    program = NS(read_nodes=lambda: frozenset(range(4)), move=lambda x: x)
    for first in ([0, 1, 4], [2, 3, 4]):
        result, total, _, _ = connect_flow.improve(
            program, layout, [[i] for i in range(4)], [0, 1], {}, first, score(first), plain=True
        )
        assert result == [2, 3, 4]
        assert total == 8 + pays


def test_the_assignment_is_the_best_by_gain_then_home_then_same():
    """`_assign` against every assignment of small random rows: within the classes' counts, the
    most gain, then the most rows on the account's class, then the most rows unchanged; on
    gains drawn from a few values, with ties everywhere, and on gains in thousands of points
    whose charges once left the flow's float costs relaxing a cycle without end."""
    import itertools
    import random

    import connect_flow

    rng = random.Random(6410)
    for case in range(400):
        nrows, nkinds = rng.randint(1, 5), rng.randint(1, 4)
        counts = [rng.randint(0, 2) for _ in range(nkinds)]
        values = [0.0, 1.0, 2.0] if case % 2 else [rng.uniform(-3000, 3000) for _ in range(4)]
        rows = []
        for _ in range(nrows):
            home, now = rng.choice([connect_flow.EMPTY, *range(nkinds)]), rng.randrange(nkinds)
            options = [connect_flow.EMPTY] + [k for k in range(nkinds) if rng.random() < 0.7 or k == now]
            rows.append({k: (rng.choice(values), int(k == home), int(k == now)) for k in options})

        def rank(x, rows=rows):
            picked = [rows[i][k] for i, k in enumerate(x)]
            return (sum(round(p[0] / connect_flow._GRAIN) for p in picked),) + tuple(
                sum(p[n] for p in picked) for n in (1, 2)
            )

        fits = [
            x
            for x in itertools.product(*(sorted(row) for row in rows))
            if all(sum(k == kind for k in x) <= counts[kind] for kind in range(nkinds))
        ]
        got = connect_flow._assign(rows, counts)
        assert tuple(got) in fits and rank(got) == max(map(rank, fits))


def test_without_the_flow_a_problem_too_large_to_enumerate_keeps_the_walk_s_deal():
    final = [3, -1, 2]
    result = NS(value=10.0, scored=0, restored=0)
    with (
        patch.object(connect_exact, "_flow_needed", lambda slots, cards: True),
        patch.object(connect_exact, "_flow", side_effect=AssertionError("flow")),
    ):
        connect_exact.refine(None, (final, result), [(0, 3), (1, -1), (2, 2)], {}, None, None, flow=False)
    assert final == [3, -1, 2] and result.value == 10.0 and result.scored == 0


def test_the_plan_options_turn_the_flow_off_for_the_deal_and_the_joint_planner_alone(monkeypatch):
    import joint_plan
    import materials_plan as mp

    seen: dict = {}
    monkeypatch.setattr(
        connect_exact, "dealer", lambda *a, **k: seen.setdefault("dealer", []).append(k["flow"])
    )
    monkeypatch.setattr(joint_plan, "Planner", lambda *a, **k: seen.setdefault("joint", []).append(k["flow"]))
    monkeypatch.setattr(mp, "_joint_plans", lambda opts, song: True)
    monkeypatch.setattr(mp, "_judged_by", lambda leaf: None)
    monkeypatch.setattr(mp, "_read", lambda name: {})
    monkeypatch.setattr(mp.obj, "of", lambda opts: NS(by_max=False))
    monkeypatch.setattr(mp.obj, "received", lambda *a: None)
    leaf = NS(charts=("chart",))
    for opts in ({"connect_flow": False}, {}):
        mp._dealer(leaf, {}, None, None, "leader", ["member"], None, opts)
        mp._joint(leaf, {}, None, None, "leader", ["member"], None, opts, "song")
    assert seen == {"dealer": [False, True], "joint": [False, True]}
    # a plan option, never the solver's
    assert "connect_flow" in mp._NOT_SOLVER_OPTS
