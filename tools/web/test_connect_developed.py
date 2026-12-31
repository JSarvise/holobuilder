"""The Connect cards of a row served without materials (every card maxed, or unlimited materials):
chosen by the row's own score on the boards its search developed (`connect_exact.developed_plan`),
as a plan within the materials chooses its own.

The rows on real teams need the real dumps (skilltree, master, charts, catalogue); they skip when
those are absent."""

from __future__ import annotations

import dataclasses
import threading
from types import SimpleNamespace as NS

import connect_exact
import ondemand
import pytest
from test_max_boards import TEAMS, _maxed


def test_a_row_says_the_boards_and_the_cards_it_is_served_on():
    assert [connect_exact.dealt_level(r) for r in (False, True, 2, "common", None)] == [
        (False, False),
        (True, False),
        (2, False),
        (False, False),
        (False, False),
    ]
    for level in (False, True, 2):
        got, dealt = connect_exact.dealt_level(f"deal-{int(level)}")
        assert (got, type(got), dealt) == (level, type(level), True)


def test_only_boards_nothing_is_planned_for_are_dealt_here():
    """The boards as they are keep their cards, and a plan deals its own, unlimited materials or not."""
    assert connect_exact.deals(None)
    for boards in ({"boards": "as_is"}, {"boards": "plan"}, {"boards": "plan", "infinite": True}):
        assert not connect_exact.deals(ondemand.parse_assumptions(boards))


def test_the_walk_goes_as_far_as_its_caller_asks():
    """Four sockets, the first three the team's. The passes give the bench nothing; one card at a time in
    every socket does, and puts back what pays nothing; three cards that only pay moved together are the
    full walk's."""
    a, b, c, bench = sockets = [("chr-1", "S-1"), ("chr-2", "S-1"), ("chr-3", "S-1"), ("chr-4", "S-1")]
    cards = {name: (name, 1) for name in "XYZW"}
    first = {a: "X", b: "Y", c: "Z"}
    turned = {a: "Y", b: "Z", c: "X"}

    def value(deal):
        together = 10.0 * all(deal.get(k) == card for k, card in turned.items())
        apart = 2.0 * sum(deal.get(k) == card for k, card in first.items())
        return apart + together + (deal.get(bench) == "W")

    def walk(reach):
        return connect_exact._walk(value, sockets[:3], cards, first, value(first), first, sockets, reach)[:2]

    assert walk("passes") == (first, 6.0)
    assert walk("moves") == ({**first, bench: "W"}, 7.0)
    assert walk("all") == ({**turned, bench: "W"}, 11.0)


def test_a_card_moved_where_it_reaches_nothing_the_score_reads_is_left_out():
    """A card stays where it reaches a node that is read and bought, or where it already was."""
    from score_batch import Layout

    # node 0 from the first two sockets, node 1 (not read) from the third, node 2 (not bought) from the last
    layout = Layout.build([[(0, 0), (1, 0)], [(2, 0)], [(3, 0)]], 4, [0, 1], [500, 500])
    atlas = NS(
        layout=layout, sockets=tuple(("Name", f"S-{i}") for i in range(4)), cards={"near": 0, "far": 1}
    )
    programs = [NS(read_nodes=lambda: frozenset({0})), NS(read_nodes=lambda: frozenset({2}))]

    def left(deal, home=None, bought=(True, True, False)):
        placed = {("chr", f"S-{i}"): card for i, card in deal.items()}
        stay = {("chr", f"S-{i}"): card for i, card in (home or {}).items()}
        got = connect_exact._adding(placed, stay, {"chr": "Name"}, atlas, programs, bought)
        return {int(s[-1]): card for (_c, s), card in got.items()}

    assert left({0: "near", 1: "far"}) == {0: "near"}
    assert left({2: "near"}) == {} == left({3: "near"})
    assert left({3: "near"}, bought=None) == {3: "near"}
    assert left({2: "near", 1: "far"}, home={2: "near", 1: "near"}) == {2: "near"}


def _engine(better: dict, asked: list):
    """An engine of four one-card teams whose deals are worth `better[leader]`."""
    eng = object.__new__(ondemand.Engine)
    eng.assumptions = eng.board_cast = None
    eng.by_id = {c: NS(id=c) for c in "abcdm"}
    eng.pool = NS(ctx=NS(connect_cards={"card": ((), 1)}))

    def dealt(teams, boards, chart_indices, objective, cancel=None, failed=None):
        asked.append([t.leader.id for t in teams])
        return [better.get(t.leader.id) for t in teams]

    eng._dealt = dealt
    return eng


@pytest.fixture
def one_member(monkeypatch):
    """A team is its leader: the legality of a real one is not what these tests are about."""
    from hbuilder.domain import team

    monkeypatch.setattr(team, "Team", lambda leader, members: NS(leader=leader, members=members))


def _rows():
    return [
        dict(leader=c, members=["m"], refined=2, best=v, song_max=2 * v) for c, v in zip("abcd", (9, 8, 7, 6))
    ]


def test_a_dealt_row_takes_its_place_and_one_without_a_better_deal_keeps_its_own(one_member):
    asked: list = []
    eng = _engine({"c": ("deal-2", 10.0, 21.0)}, asked)
    got = eng._deal_served(_rows(), (0,), "expected", None, None, [])
    assert [(r["leader"], r["refined"], r["best"], r["song_max"]) for r in got] == [
        ("c", "deal-2", 10.0, 21.0),
        ("a", 2, 9, 18),
        ("b", 2, 8, 16),
        ("d", 2, 6, 12),
    ]
    assert asked == [["a", "b", "c", "d"]]


def test_a_caller_that_reads_its_best_rows_gets_only_those_and_a_margin_dealt(one_member, monkeypatch):
    monkeypatch.setattr(ondemand, "DEAL_EXTRA", 1)
    asked: list = []
    eng = _engine({"b": ("deal-0", 1.0, 30.0)}, asked)
    got = eng._deal_served(_rows(), (0,), "max", 1, None, [])
    assert asked == [["a", "b"]] and [r["leader"] for r in got] == ["b", "a", "c", "d"]


def test_the_boards_of_a_dealt_row_are_kept_for_who_works_out_more_of_it(one_member, monkeypatch):
    """A stage of Challenge Live reads the law of its rows on the boards the search dealt them, and not
    on a second deal of the same cards; a row on its develop's cards, or one that buys nodes, has none."""
    import tower_mode

    eng = _engine({}, [])
    del eng._dealt
    monkeypatch.setattr(eng, "_deals", lambda _charts: True, raising=False)
    boards = {c: ({c: "state"}, {}, {c: "whole"}) for c in "abcd"}
    given = {"a": ((10.0, 21.0), boards["a"]), "b": ((1.0, 2.0), boards["b"]), "c": None, "d": None}
    asked: list = []

    def rows(pool, ask, *_a, **_k):
        asked.append([r[0] for r in ask])
        return [given[r[0]] for r in ask]

    monkeypatch.setattr(connect_exact, "deal_rows", rows)
    served = eng._deal_served(_rows(), (0,), "expected", None, None, [])
    kept = {r["leader"]: eng.dealt_plan(r, 0, "expected") for r in served}
    # `b`'s deal is below its develop: the row is not served on it
    assert kept == {"a": boards["a"], "b": None, "c": None, "d": None}
    row = next(r for r in served if r["leader"] == "a")
    assert eng.dealt_plan(row, 0, "max") is None and eng.dealt_plan(row, 1, "expected") is None

    eng.index = {"m1/EXPERT": 0}
    part = NS(engine=eng, replan=False)
    assert tower_mode._Part._dealt_boards(part, "m1/EXPERT", row, ("expected",)) == boards["a"]
    part.replan = True
    assert tower_mode._Part._dealt_boards(part, "m1/EXPERT", row, ("expected",)) is None

    # no more boards than the limit, the oldest out first
    monkeypatch.setattr(ondemand, "DEVELOPED_HELD", 1)
    eng.deals_held.clear()
    eng._deal_served(_rows(), (0,), "expected", None, None, [])
    assert len(eng.dealt_held) == 1 and asked == [["a", "b", "c", "d"]] * 2


def test_a_cancelled_deal_ends_the_search(one_member, monkeypatch):
    stop = threading.Event()
    stop.set()
    eng = _engine({}, [])
    del eng._dealt
    monkeypatch.setattr(connect_exact, "deal_rows", lambda pool, rows, *a, **k: [None] * len(rows))
    with pytest.raises(ondemand.Cancelled):
        eng._deal_served(_rows(), (0,), "expected", None, stop, [])


@pytest.mark.parametrize("by_max", [False, True])
@pytest.mark.parametrize("song", sorted(TEAMS))
def test_the_dealt_row_is_the_develop_with_better_cards(compiled_kernels, monkeypatch, song, by_max):
    """The trial handle's search and the batch's are the same, deal for deal ("check"). Its boards are the develop's; each card is in one socket and each socket one of a board that
    buys it; the figures are the leaf's on the stated setup, never below the develop's; and the
    develop handed over gives the same row as one made again."""
    from hbuilder.solver.parallel_refine import BOTH_MAX, RefinePool

    monkeypatch.setattr(connect_exact, "TRIAL", "check")
    built, team = _maxed(song)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    aim = "max" if by_max else "expected"
    with RefinePool(built["ctx"], workers=1) as pool:
        (levels,) = pool.batch_board_levels([team], 0, max_order=by_max, stated=True)
        assert [pair for pair, _board in levels] == list(
            pool.batch_board_levels([team], 0, max_order=by_max)[0]
        )
        assert levels[0][1] is None
        for level, (pair, board) in zip((True, 2), levels[1:]):
            why: list = []
            figures = BOTH_MAX if by_max else "both"
            ask = (pool, [(*ids, level), (*ids, level, board)], 0, aim, figures)
            again, given = connect_exact.deal_rows(*ask, failed=why)
            assert not why and again == given
            if given is None:
                continue
            scored, (state, _bench, whole) = given
            assert scored[by_max] > pair[by_max]
            assert {c: frozenset(v["nodes"]) for c, v in state.items()} == dict(board.nodes)
            placed = [(c, s, card) for c, v in whole.items() for s, card in v.get("slots", {}).items()]
            assert len({card for _c, _s, card in placed}) == len(placed)
            assert all(s in whole[c]["nodes"] for c, s, _card in placed)
            # the cards that end where they reach nothing are left out, and only those: neither figure moves
            with monkeypatch.context() as m:
                m.setattr(connect_exact, "_adding", lambda deal, *_a: deal)
                ((every_card, (_state, _bench, kept)),) = connect_exact.deal_rows(
                    *ask[:1], ask[1][:1], *ask[2:]
                )
            assert every_card == scored
            assert set(placed) <= {(c, s, x) for c, v in kept.items() for s, x in v.get("slots", {}).items()}


@pytest.mark.parametrize("aim", ["expected", "max"])
def test_the_setup_of_a_draw_takes_the_cards_its_mean_prefers(compiled_kernels, monkeypatch, aim):
    """One setup for several songs: the new deal is of the same boards and counts, each card in one open
    socket, and by the mean of its songs, each at its best slot order, it beats the one it started from."""
    import board_score_input
    import leaf_inputs

    from hbuilder.domain import song_rank
    from hbuilder.solver import common_board as cb
    from hbuilder.solver.objective import Objective
    from hbuilder.solver.parallel_refine import RefinePool, new_plan_cache, objective_leaf

    built, team = _maxed(sorted(TEAMS)[0])
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT"))
    charts = tuple(library.get(s, "EXPERT") for s in ("m0034", "m0180", "m0405"))
    by_max = aim == "max"

    def mean(each):
        return sum(each) / len(each)

    with RefinePool(dataclasses.replace(built["ctx"], charts=charts), workers=1) as pool:
        side = (pool._tree_for, pool._budget_for)
        leaf = objective_leaf(pool.ctx, Objective(aim))
        nodes = cb.planned_union(leaf, team, *side, new_plan_cache(leaf, pool._by_id))
        board = cb.solve_setup(leaf, pool._by_id, *side, team, cb.Purchase(nodes), Objective(aim)).board
        ask = (pool.ctx, *side, team, board, Objective(aim), mean)
        dealt = connect_exact.pool_deal(*ask)

        # a deal is left without its score only by a bound that is not below it, and the walk that
        # scores every deal ends on the same one
        kept, bounds = board_score_input.DealScores.ceilings, [0, 0]

        def checked(self, slots, standing):
            most, real = kept(self, slots, standing), self(slots)
            if most is not None:
                assert all(m == r or m == s >= r for m, r, s in zip(most, real, standing, strict=True))
                bounds[mean(most) <= mean(standing)] += 1
            return most

        with monkeypatch.context() as m:
            m.setattr(board_score_input.DealScores, "ceilings", checked)
            assert connect_exact.pool_deal(*ask) == dealt
        assert all(bounds) or dealt is None and bounds[1]
        with monkeypatch.context() as m:
            m.setattr(connect_exact, "_adding", lambda deal, *_a: deal)
            every_card = connect_exact.pool_deal(*ask)
        assert (every_card is None) == (dealt is None)
        with monkeypatch.context() as m:
            m.setattr(board_score_input.DealScores, "stand", lambda self, slots: False)
            assert connect_exact.pool_deal(*ask) == dealt
        with monkeypatch.context() as m:
            m.setattr(board_score_input.DealScores, "ceilings", lambda self, slots, standing: None)
            assert connect_exact.pool_deal(*ask) == dealt

        def worth(setup):
            model = cb.assembled(pool.ctx, pool._by_id, *side, team, setup)
            cfg = dataclasses.replace(pool.ctx.cfg, board=model, active_all_fire=by_max)
            return mean([max(song_rank.score_team_orders(team, c, cfg).values()) for c in charts])

        if dealt is None:
            pytest.skip("the setup's own deal is the best the passes find")
        assert cb.problems(pool.ctx, team, dealt, *side) == []
        assert dataclasses.replace(dealt, deal=board.deal) == board
        assert worth(dealt) > worth(board)
        assert set(dealt.deal) <= set(every_card.deal) and worth(dealt) == worth(every_card)

        # as the second plan of a Highlight row: served only above the first
        import materials_plan
        import pool_board

        local = (pool.ctx, pool._by_id, *side, None)
        ids = (team.leader.id, tuple(m.id for m in team.members))
        ask = (tuple(range(len(charts))), (), False, aim)
        _k, value, data, why, _s = pool_board.plan_pool((0, *ids, None, *ask), local)
        assert why is None
        again = materials_plan.second_plan(None, value, data)
        _k, better, setup, why, _s = pool_board.plan_pool((0, *ids, again, *ask), local)
        assert why is None and better > value
        assert setup["team"].keys() == data["team"].keys() and setup["counts"] == data["counts"]
        assert all(setup["team"][c]["nodes"] == v["nodes"] for c, v in data["team"].items())
        done = materials_plan.second_plan(None, better, setup)
        assert pool_board.plan_pool((0, *ids, done, *ask), local)[1:4] == (None, None, None)
