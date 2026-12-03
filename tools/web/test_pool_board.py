"""A Highlight team within the account's materials (`pool_board`): one purchase, one Connect deal and one
slot order for the whole pool, with each song at the chart worth more to the team.

The choice of order and charts, and how the rows are ranked, are checked on fakes; the setup itself on
the real account (legal, within the wallet, and the row, its pool view and its songs the same number),
which SKIPS when it is absent. Read-only."""

from __future__ import annotations

import dataclasses
import threading
from types import SimpleNamespace

import event_mode as em
import pool_board
import pytest

from hbuilder.domain import marathon as mar
from hbuilder.domain import song_rank

A, B = ("a", "b", "c", "d", "e"), ("b", "a", "c", "d", "e")


def _settle(monkeypatch, scores, other_at, *, draw=None, fever=0.0):
    """`settle` on fake scores: `scores[chart][order]` is the team's score there."""
    # loaded with the real functions: a module first imported while they are replaced keeps the fakes
    import row_detail  # noqa: F401

    from hbuilder.solver import parallel_refine  # noqa: F401

    class Scorer:
        def __init__(self, team, cfg):
            assert not cfg.fever_weight
            self.power = "the team's power"

        def score(self, chart, order):
            return SimpleNamespace(total_score=scores[chart.k][order] - fever)

    @dataclasses.dataclass(frozen=True)
    class Cfg:
        board: object = None
        fever_weight: float = fever

    monkeypatch.setattr(pool_board, "Scorer", Scorer)
    monkeypatch.setattr(song_rank, "score_team_orders", lambda _team, chart, _cfg: scores[chart.k])
    monkeypatch.setattr(song_rank, "score_team_ceiling", lambda *_a, **_k: 1000.0)
    charts = [SimpleNamespace(k=k) for k in range(len(scores))]
    leaf = SimpleNamespace(cfg=Cfg(), charts=charts, chart_draw=draw)
    return pool_board.settle(leaf, None, "a board", len(scores) - len(other_at), other_at)


def test_one_slot_order_is_chosen_for_the_pool_and_each_songs_chart_at_it(monkeypatch):
    """Song 0 is best at A, song 1 at B; song 1's other chart (2) is worth more than its own at B and less
    at A. One order plays both songs: B, with song 1 on its other chart."""
    scores = [{A: 100.0, B: 98.0}, {A: 90.0, B: 94.0}, {A: 89.0, B: 99.0}]
    got = _settle(monkeypatch, scores, {1: 2})
    assert (got.order, got.played, got.mean) == (B, (0, 2), 98.5)
    assert got.solo is None and got.top is None
    # the draw's weights decide: with song 0 drawn 90 % of the time its own order is the pool's
    got = _settle(monkeypatch, scores, {1: 2}, draw=(0.9, (True, False, False)))
    assert (got.order, got.played, got.mean) == (A, (0, 1), pytest.approx(99.0))


def test_in_multi_live_the_score_without_the_fever_is_read_at_the_same_order_and_charts(monkeypatch):
    got = _settle(monkeypatch, [{A: 100.0}, {A: 200.0}], {}, fever=1.5)
    assert (got.mean, got.solo, got.top) == (150.0, 148.5, 1000.0)


def test_the_planned_rows_are_ranked_by_the_event_value_and_carry_their_setup(monkeypatch):
    import materials_plan
    import ondemand

    reps = [SimpleNamespace(id=f"card-0100{k}-5-a-0000-00", member=f"p{k}") for k in range(6)]
    rows = [
        {
            "leader": SimpleNamespace(id=f"card-0000{k}-5-a-0000-00", member=f"m{k}"),
            "members": m,
            "score": 1.0,
        }
        for k, m in enumerate([(0, 1, 2, 3, 4), (0, 1, 2, 3, 5), (0, 1, 2, 4, 5)])
    ]
    rows[0]["played"] = (0, 2)
    bonus = [(0, 0)] * 5 + [(1000, 0)]  # the last card doubles the Event Pt
    asked = {}

    def dispatch(pool, items, cancel, task):
        assert task is pool_board.plan_pool
        asked.update({it[0]: it[3:] for it in items})
        yield 2, None, None, "the wallet cannot fund a plan for this team"
        yield (
            0,
            pool_board.Settled(A, (0, 1), 3_000_000.0, 2_900_000.0, 3_500_000.0),
            {"plan_optimal": True},
            None,
        )
        yield (
            1,
            pool_board.Settled(B, (0, 2), 2_500_000.0, 2_400_000.0, 3_100_000.0),
            {"plan_optimal": False},
            None,
        )

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    pool = SimpleNamespace(ctx=SimpleNamespace(charts=(1, 2, 3), cfg=SimpleNamespace(fever_weight=0.25)))
    a = ondemand.Assumptions(boards="plan", max_resets=5, branches="GB")
    seen = []
    out, failed = em._plan_pool_rows(
        rows,
        reps,
        bonus,
        "event_points",
        a,
        pool,
        lambda: None,
        (0, 1),
        {1: 2},
        progress=lambda k, n: seen.append((k, n)),
        singers=frozenset(),
        cancel=threading.Event(),
        room=None,
    )
    # every option of the plan reaches it, with the charts the search played and the songs' other ones
    options, played, other_at = asked[0]
    assert (
        options == materials_plan.first_opts(a.plan_opts("expected"))
        and options["max_resets"] == 5
        and options["branches"] == "GB"
    )
    assert (played, other_at, asked[1][1]) == ((0, 2), ((1, 2),), (0, 1))
    # the second team scores less and its members' bonus gives more Event Pt
    assert [r["leader"].member for r in out] == ["m1", "m0"] and failed == [
        "m2: the wallet cannot fund a plan for this team"
    ]
    best = out[0]
    assert best["objective"] == mar.event_objective(
        2_500_000.0, objective="event_points", live_permil=1000, song_permil=0
    )
    assert (best["member_order"], best["played"], best["plan_optimal"]) == (list(B), (0, 2), False)
    # the row's Multi figures as `row_split` gives them
    assert best["song_solo"] == 2_400_000.0 and best["song_max"] == 3_100_000.0
    assert best["multi_score"] == pytest.approx(2_400_000 + 1.5 * 100_000 / 0.25)
    assert seen[-1] == (3, 3)


@pytest.fixture(scope="module")
def account():
    """The account's leaf on a pool of five songs (two of them the chapter's) and their HARD charts."""
    pytest.importorskip("highspy")
    import leaf_inputs
    import ondemand

    plan = {
        "level": "account",
        "bloom": "account",
        "sp_training": "account",
        "branches": "GBRY",
        "boards": "plan",
    }
    try:
        a = ondemand.parse_assumptions(plan)
        built = ondemand.build_inputs(a, "EXPERT")
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD"))
        songs = ["m0034", "m0342", "m0408", "m0459", "m0001"]
        charts = [library.get(m, "EXPERT") for m in songs]
        others = [library.get(m, "HARD") for m in ("m0408", "m0459")]
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    if any(c is None for c in (*charts, *others)):
        pytest.skip("the charts are not on disk")
    ctx, charts, lost = em.highlight_context(built["ctx"], charts, songs, ["m0408", "m0001"], others)
    assert not lost
    ids = (
        "card-00002-5-uniq-0104-00",
        (
            "card-00002-5-uniq-0104-00",
            "card-00019-5-uniq-0108-00",
            "card-00031-5-uniq-0105-00",
            "card-00034-5-uniq-0027-00",
            "card-03006-5-uniq-0038-00",
        ),
    )
    if any(c not in {c.id for c in ctx.cards} for c in (ids[0], *ids[1])):
        pytest.skip("the account lacks the test team's card")
    return a, dict(built, ctx=ctx), charts, ids


def test_a_pools_setup_is_legal_within_the_wallet_and_every_view_gives_the_rows_number(account, monkeypatch):
    """`plan_pool` on the real account: the setup can be held, the wallet pays it, and the row's score is
    the pool view's and the weighted sum of its songs', each at the chart the row plays it at."""
    import materials_plan
    import row_detail

    from hbuilder.domain.team import Team
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    a, built, charts, (leader, members) = account
    ctx = built["ctx"]
    other_at = {2: 5, 3: 6}
    with pr.RefinePool(ctx, workers=1) as pool:
        local = (ctx, pool._by_id, pool._tree_for, pool._budget_for, None)
        item = (0, leader, members, a.plan_opts("expected"), tuple(range(5)), tuple(other_at.items()))
        _k, settled, setup, reason = pool_board.plan_pool(item, local)
        assert reason is None, reason
        assert setup["plan_optimal"] is True  # every solve ended by itself: the same plan when made again
        team = Team(leader=pool._by_id[leader], members=tuple(pool._by_id[m] for m in members))
        stated = cb.from_payload(setup)
        bench_nodes = {c: {"nodes": v} for c, v in setup["bench_nodes"].items()}
        whole = {**bench_nodes, **{c: {"nodes": v["nodes"]} for c, v in setup["team"].items()}}
        purchase = materials_plan.plan_purchase(leader, members, ({}, None, whole), ctx)
        stated = dataclasses.replace(stated, bench_open=purchase.bench_open)
        assert cb.problems(ctx, team, stated, pool._tree_for, pool._budget_for) == []
    cost = row_detail._common_cost(setup, ctx)
    assert cost["available"] and cost["affordable"], cost
    assert settled.played[3] == 6, "m0459 is worth more to any team on HARD"
    # the pool's view of the row, its songs named as the page names them
    named = [f"{ctx.charts[k].music_id}/{ctx.charts[k].difficulty}" for k in settled.played]
    view = row_detail.pool_detail(
        "account",
        named,
        "EXPERT",
        leader,
        members,
        assumptions=a,
        event_songs=["m0408", "m0001"],
        common_board=setup,
    )
    assert view["song_est"] == settled.mean and view["member_order"] == list(settled.order) == setup["order"]
    # what Copy writes: every board and card of the setup, off the team too
    assert view["bench_nodes"] == setup["bench_nodes"]
    assert {c: sorted(v["nodes"]) for c, v in view["board_state"].items()} == {
        c: sorted(v["nodes"]) for c, v in setup["team"].items()
    }
    total = 0.0
    for k, song in zip(settled.played, view["per_song"]):
        one = row_detail.two_stage_detail(
            "account",
            ctx.charts[k].music_id,
            ctx.charts[k].difficulty,
            leader,
            members,
            assumptions=a,
            as_is=False,
            common_board=setup,
            objective="expected",
        )
        assert one["song_est"] == song["score"] and one["member_order"] == setup["order"]
        total += song["weight"] * one["song_est"]
    assert total == pytest.approx(settled.mean, abs=1e-6)
    # a row planned within the materials is never shown on another setup
    with pytest.raises(ValueError, match="common_board"):
        row_detail.pool_detail("account", named, "EXPERT", leader, members, assumptions=a)


def test_a_songs_detail_within_the_wallet_names_the_nodes_bought_off_the_team(account):
    """`two_stage_detail` of a row planned for its song: `bench_nodes` and the team's boards are the whole
    plan it is scored on (`row_whole_plan`), so what is copied from it is what the score needs."""
    import row_detail

    a, _built, _charts, (leader, members) = account
    got = row_detail.two_stage_detail(
        "account", "m0034", "EXPERT", leader, members, assumptions=a, as_is=False, objective="expected"
    )
    whole, _optimal = row_detail.row_whole_plan(
        "account", "m0034", "EXPERT", leader, members, assumptions=a, objective="expected"
    )
    team = {"chr-" + c.split("-")[1] for c in (leader, *members)}
    assert got["bench_nodes"] == {c: sorted(v["nodes"]) for c, v in whole.items() if c not in team}
    assert any(got["bench_nodes"].values())
