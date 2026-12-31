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


def _settle(monkeypatch, scores, other_at, *, draw=None, fever=0.0, tops=None):
    """`settle` on fake scores: `scores[chart][order]` is the team's score there; `tops` its Max there,
    the row ranked by them."""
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
        active_all_fire: bool = False

    monkeypatch.setattr(pool_board, "Scorer", Scorer)
    monkeypatch.setattr(
        song_rank,
        "score_team_orders",
        lambda _team, chart, cfg, team_setup=None: (tops if cfg.active_all_fire else scores)[chart.k],
    )
    monkeypatch.setattr(song_rank, "score_team_ceiling", lambda *_a, **_k: 1000.0)
    charts = [SimpleNamespace(k=k) for k in range(len(scores))]
    leaf = SimpleNamespace(cfg=Cfg(), charts=charts, chart_draw=draw)
    return pool_board.settle(
        leaf, None, "a board", len(scores) - len(other_at), other_at, by_max=tops is not None
    )


def test_one_slot_order_is_chosen_for_the_pool_and_each_songs_chart_at_it(monkeypatch):
    """Song 0 is best at A, song 1 at B; song 1's other chart (2) is worth more than its own at B and less
    at A. One order plays both songs: B, with song 1 on its other chart."""
    scores = [{A: 100.0, B: 98.0}, {A: 90.0, B: 94.0}, {A: 89.0, B: 99.0}]
    got = _settle(monkeypatch, scores, {1: (2,)})
    assert (got.order, got.played, got.mean) == (B, (0, 2), 98.5)
    assert got.solo is None and got.top is None
    # song 1 on both charts at that order: its own, then its other one
    assert got.both == ((1, 94.0, 99.0),)
    # the pairs are the chosen order's, whichever order is tried last
    got = _settle(monkeypatch, [{B: s[B], A: s[A]} for s in scores], {1: (2,)})
    assert (got.order, got.both) == (B, ((1, 94.0, 99.0),))
    # the draw's weights decide: with song 0 drawn 90 % of the time its own order is the pool's
    got = _settle(monkeypatch, scores, {1: (2,)}, draw=(0.9, (True, False, False)))
    assert (got.order, got.played, got.mean) == (A, (0, 1), pytest.approx(99.0))


def test_ranked_by_max_the_order_and_charts_are_the_maxs_and_the_expectation_is_read_there(monkeypatch):
    """By the expectation the pool plays B; by the Max, A with song 1 on its other chart (2)."""
    scores = [{A: 100.0, B: 98.0}, {A: 90.0, B: 94.0}, {A: 89.0, B: 99.0}]
    tops = [{A: 110.0, B: 120.0}, {A: 100.0, B: 101.0}, {A: 130.0, B: 90.0}]
    got = _settle(monkeypatch, scores, {1: (2,)}, tops=tops)
    assert (got.order, got.played, got.mean, got.top) == (A, (0, 2), 120.0, 120.0)
    assert got.expected == 94.5 and got.solo is None
    assert got.both == ((1, 100.0, 130.0),)


def test_in_multi_live_the_score_without_the_fever_is_read_at_the_same_order_and_charts(monkeypatch):
    got = _settle(monkeypatch, [{A: 100.0}, {A: 200.0}], {}, fever=1.5)
    assert (got.mean, got.solo, got.top) == (150.0, 148.5, 1000.0)


def _planned(monkeypatch, made, asked) -> None:
    """The pool's plans as `made` (index -> (its Settled, whether it is optimal)) has them, a team it lacks
    not funded; a second plan leaves the first. `asked` receives each item's inputs."""
    import materials_plan

    def dispatch(pool, pending, cancel, more, arrivals=(), most=None):
        waiting = list(pending)
        while waiting:
            task, it = waiting.pop()
            assert task is pool_board.plan_pool
            settled, optimal = made.get(it[0][1], (None, None))
            if "first" in it[3]:
                out = (it[0], None, None, None, None)
            elif settled is None:
                out = (it[0], None, None, "the wallet cannot fund a plan for this team", None)
            else:
                out = (it[0], settled.mean, {"plan_optimal": optimal}, None, settled)
            asked.setdefault(it[0][1], it[3:])
            waiting += more(task, out)
            yield out

    monkeypatch.setattr(materials_plan, "_dispatch_tasks", dispatch)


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

    made = {
        0: (pool_board.Settled(A, (0, 1), 3_000_000.0, 2_900_000.0, 3_500_000.0), True),
        1: (
            pool_board.Settled(
                B, (0, 2), 2_500_000.0, 2_400_000.0, 3_100_000.0, both=((1, 2_480_000.0, 2_520_000.0),)
            ),
            False,
        ),
    }
    _planned(monkeypatch, made, asked)
    pool = SimpleNamespace(
        ctx=SimpleNamespace(charts=(1, 2, 3), cfg=SimpleNamespace(fever_weight=0.25, member_power_up=None))
    )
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
        {1: (2,)},
        progress=lambda k, n: seen.append((k, n)),
        singers=frozenset(),
        cancel=threading.Event(),
        room=None,
    )
    # every option of the plan reaches it, with the charts the search played and the songs' other ones
    options, played, other_at, common_order, objective = asked[0]
    assert not common_order and objective == "expected"
    assert (
        options == materials_plan.first_opts(a.plan_opts("expected"))
        and options["max_resets"] == 5
        and options["branches"] == "GB"
    )
    assert (played, other_at, asked[1][1]) == ((0, 2), ((1, (2,)),), (0, 1))
    # the second team scores less and its members' bonus gives more Event Pt
    assert [r["leader"].member for r in out] == ["m1", "m0"] and failed == [
        "m2: the wallet cannot fund a plan for this team"
    ]
    best = out[0]
    assert best["objective"] == mar.event_objective(
        2_500_000.0, objective="event_points", live_permil=1000, song_permil=0
    )
    assert (best["member_order"], best["played"], best["plan_optimal"]) == (list(B), (0, 2), False)
    # what the song played at its other chart scores there and at its own, on the row's own setup
    assert best["pool_both"] == {1: (2_480_000.0, 2_520_000.0)}
    # the row's Multi figures as `row_split` gives them
    assert best["song_solo"] == 2_400_000.0 and best["song_max"] == 3_100_000.0
    assert best["multi_score"] == pytest.approx(2_400_000 + 1.5 * 100_000 / 0.25)
    assert seen[-1] == (3, 3)


def test_rows_ranked_by_max_are_planned_for_it_and_carry_their_expectation(monkeypatch):
    """By Max every setup is asked for the Max, each row ranked by its Max mean, its score the
    expectation at the same order and charts."""
    import materials_plan
    import ondemand

    reps = [SimpleNamespace(id=f"card-0100{k}-5-a-0000-00", member=f"p{k}") for k in range(6)]
    rows = [
        {
            "leader": SimpleNamespace(id=f"card-0000{k}-5-a-0000-00", member=f"m{k}"),
            "members": m,
            "score": 1.0,
        }
        for k, m in enumerate([(0, 1, 2, 3, 4), (0, 1, 2, 3, 5)])
    ]
    asked = {}

    made = {
        0: (pool_board.Settled(A, (0, 1), 3_000_000.0, top=3_000_000.0, expected=2_800_000.0), True),
        1: (pool_board.Settled(B, (0, 2), 3_200_000.0, top=3_200_000.0, expected=2_700_000.0), True),
    }
    _planned(monkeypatch, made, asked)
    pool = SimpleNamespace(
        ctx=SimpleNamespace(charts=(1, 2, 3), cfg=SimpleNamespace(fever_weight=0.0, member_power_up=None))
    )
    a = ondemand.Assumptions(boards="plan")
    out, _failed = em._plan_pool_rows(
        rows,
        reps,
        [(0, 0)] * 6,
        "event_song",
        a,
        pool,
        lambda: None,
        (0, 1),
        {1: (2,)},
        progress=lambda *_: None,
        singers=frozenset(),
        cancel=threading.Event(),
        room=None,
        by_max=True,
    )
    options, _played, _other_at, _common_order, objective = asked[0]
    assert objective == "max" and options == materials_plan.first_opts(a.plan_opts("max"))
    assert [r["leader"].member for r in out] == ["m1", "m0"]
    assert [(r["song_max"], r["score"]) for r in out] == [
        (3_200_000.0, 2_700_000.0),
        (3_000_000.0, 2_800_000.0),
    ]
    assert out[0]["objective"] == mar.event_objective(
        3_200_000.0, objective="event_song", live_permil=0, song_permil=0
    )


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
    other_at = {2: (5,), 3: (6,)}
    tried = []
    settle = pool_board.settle

    def observe(*args, **kwargs):
        trial = settle(*args, **kwargs)
        tried.append(trial.mean)
        return trial

    monkeypatch.setattr(pool_board, "settle", observe)
    # the judge that reads each song at its own best slot order, and who asks it: the planner's song
    # pool (`setup_pool`) may, the choice among purchases, deals and counts may not
    by_own_order, pooling = [], []
    judge, setup_pool = cb.judge, materials_plan.setup_pool

    def own_order_judge(*args, **kwargs):
        if not pooling:
            by_own_order.append(args[5])
        return judge(*args, **kwargs)

    def song_pool(*args, **kwargs):
        pooling.append(True)
        try:
            return setup_pool(*args, **kwargs)
        finally:
            pooling.pop()

    with pr.RefinePool(ctx, workers=1) as pool:
        local = (ctx, pool._by_id, pool._tree_for, pool._budget_for, None)
        item = (
            0,
            leader,
            members,
            a.plan_opts("expected"),
            tuple(range(5)),
            tuple(other_at.items()),
            True,
            "expected",
        )
        with monkeypatch.context() as patch:
            patch.setattr(cb, "judge", own_order_judge)
            patch.setattr(materials_plan, "setup_pool", song_pool)
            _k, _mean, setup, reason, settled = pool_board.plan_pool(item, local)
        assert reason is None, reason
        assert len(tried) > 1 and settled.mean == max(tried)
        # every board the plan chose among was valued at the one order it plays
        assert not by_own_order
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
        objective="expected",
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
        row_detail.pool_detail(
            "account", named, "EXPERT", leader, members, assumptions=a, objective="expected"
        )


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


def test_maxed_highlight_keeps_the_best_board_at_one_order(account, compiled_kernels, monkeypatch):
    """Two frequency-count candidates trade places when all three songs share their slot order."""
    import leaf_inputs
    import row_detail
    from hbweb import config

    from hbuilder.domain.team import Team
    from hbuilder.inputs import load_inputs
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    _a, _built, _charts, (leader, members) = account
    members = (leader, "card-00011-5-uniq-0011-00", *members[1:4])
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT"))
    songs = ["m0034", "m0180", "m0405"]
    charts = [library.get(s, "EXPERT") for s in songs]
    singers = sorted({s for c in charts for s in c.singers})
    chapter = mar.MarathonEvent(
        "normal-010",
        {mar.LIVE_CHANNEL: tuple(mar.MarathonBonusRow(permil=0, character_id=s) for s in singers)},
    )
    info = {
        "music_rows": [{"id": c.music_id, "characterIds": c.singers} for c in charts],
        "event_songs": songs[:1],
        "charted": songs,
    }
    cards, *_ = load_inputs(config.CARDS_PATH, None)
    opts = em.parse_event_body(
        {
            "song": "highlight",
            "objective": "event_song",
            "basis": "maxed",
            "leader_card": leader,
            "require": members,
            "top": 1,
            "exclude": [c.id for c in cards if c.id not in members],
        }
    )
    boards = []
    stated_context = cb.stated_context

    def observe(ctx, board):
        if board not in boards:
            boards.append(board)
        return stated_context(ctx, board)

    with monkeypatch.context() as patch:
        patch.setattr(cb, "stated_context", observe)
        result = em.run_account_search(
            {**opts, "difficulty": "EXPERT"},
            emit=lambda _: None,
            cancel=threading.Event(),
            event=chapter,
            collection={},
            song_info=info,
            workers=1,
        )
    (row,) = result["rows"]
    named = [s + "/EXPERT" for s in songs]
    view = row_detail.pool_detail(
        "maxed",
        named,
        "EXPERT",
        leader,
        members,
        event_songs=songs[:1],
        common_board=row["common_board"],
        objective="expected",
    )
    assert view["member_order"] == row["member_order"]
    assert view["song_est"] == row["objective"]

    ctx = leaf_inputs.leaf_inputs("maxed", "EXPERT", songs[0])
    with pr.RefinePool(ctx["ctx"], workers=1) as pool:
        team = Team(leader=pool._by_id[leader], members=tuple(pool._by_id[m] for m in members))
        playable = []
        separate = []
        for board in boards:
            assert cb.problems(pool.ctx, team, board, pool._tree_for, pool._budget_for) == []
            model = cb.assembled(pool.ctx, pool._by_id, pool._tree_for, pool._budget_for, team, board)
            cfg = dataclasses.replace(pool.ctx.cfg, board=model)
            totals = [song_rank.score_team_orders(team, c, cfg) for c in charts]
            # the first song is the event song: the draw's weights (`marathon.highlight_weights`)
            # added as the search adds them (`chart_mean`), so the row's objective matches bit for bit
            w = mar.highlight_weights([True, False, False])
            playable.append(max(pr.chart_mean([t[o] for t in totals], w) for o in totals[0]))
            separate.append(pr.chart_mean([max(t.values()) for t in totals], w))
    assert playable[separate.index(max(separate))] < max(playable)
    assert row["objective"] == max(playable)


@pytest.mark.parametrize(
    "levers, top, most",
    [({}, 20, 0), ({"max_resets": 0}, 20, 20), ({"max_resets": 3}, 5, 20), ({"max_resets": 3}, 24, 24)],
)
def test_a_reset_cap_holds_the_teams_the_quick_values_choose(
    account, compiled_kernels, monkeypatch, levers, top, most
):
    """Under a cap, 0 included, `run_account_search` has the search's own rows all planned; without one,
    none is held. A search that is not scored again hands on 20 rows, or the ones a longer list asks for."""
    from hbweb import config

    from hbuilder.inputs import load_inputs

    _a, _built, charts, (leader, members) = account
    music = [charts[k] for k in (0, 2, 3)]
    holomems = sorted({s for c in music for s in c.singers})
    chapter = mar.MarathonEvent(
        "normal-010",
        {mar.LIVE_CHANNEL: tuple(mar.MarathonBonusRow(permil=0, character_id=s) for s in holomems)},
    )
    cards, *_ = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
    keep = {*members, "card-03004-5-uniq-0036-00", "card-00011-5-uniq-0011-00"}
    opts = em.parse_event_body(
        {
            "objective": "event_points",
            "song": "highlight",
            "assumptions": {"boards": "plan", **levers},
            "top": top,
            "exclude": [c.id for c in cards if c.id not in keep],
        }
    )
    given = {}

    def plan(rows, *_args, held, **_kw):
        given.update(rows=rows, held=held)
        raise em.EventCancelled()

    monkeypatch.setattr(em, "_plan_pool_sets", plan)
    plain_picks = em._plain_picks
    heads = []
    monkeypatch.setattr(em, "_plain_picks", lambda *a: heads.append(a[-1]) or plain_picks(*a))
    with pytest.raises(em.EventCancelled):
        em.run_account_search(
            {**opts, "difficulty": "EXPERT"},
            emit=lambda _: None,
            cancel=threading.Event(),
            event=chapter,
            collection={},
            song_info={
                "music_rows": [{"id": c.music_id, "characterIds": c.singers} for c in music],
                "event_songs": [music[0].music_id],
                "charted": {c.music_id for c in music},
            },
            workers=1,
        )
    assert heads == ([most] if most else []) and bool(given["held"]) == bool(most)
    assert given["rows"][: min(most, 5)] == list(given["held"][: min(most, 5)])


@pytest.mark.parametrize(
    "basis,board_options",
    [
        ("account", {"boards": "as_is"}),
        ("account", {"boards": "plan"}),
        ("account", {"boards": "plan", "infinite": True}),
        ("maxed", None),
    ],
)
def test_highlight_song_score_ranks_the_playable_pool_setup(
    account, compiled_kernels, basis, board_options, monkeypatch
):
    """Two legal teams, three real songs. Re-score every song on the stated order and boards.
    With captured boards the teams change places on FEVER contribution and on Event Points.
    Ranked by Max, each row's Max is its pool view's and the weighted sum of its songs' Max, on
    the setup made for the Max, and never below its expectation. No answer reads or leaves a team in the
    memory of served teams: it is of one song."""
    import row_detail
    import search_steps
    from hbweb import config, search

    from hbuilder.inputs import load_inputs

    if board_options == {"boards": "as_is"}:
        # the captured-boards case is built so that FEVER and Event Points swap the two teams; that
        # swap holds with the event song at half the draw, so this case draws at 0.5 (the share is
        # read at call time from these two places)
        monkeypatch.setattr(mar, "HIGHLIGHT_EVENT_SHARE", 0.5)
        monkeypatch.setattr(mar.highlight_weights, "__defaults__", (0.5,))
    monkeypatch.setattr(search_steps, "SERVED", None)
    _a, built, charts, (leader, members) = account
    own_score_card = "card-03004-5-uniq-0036-00"
    bonus_card = "card-00011-5-uniq-0011-00"
    keep = {*members[:4], own_score_card, bonus_card}
    cards, *_ = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
    if not keep.issubset({c.id for c in built["ctx"].cards}):
        pytest.skip("the account lacks the alternative card")
    music = [charts[k] for k in (0, 2, 3)]
    favoured = music[1].music_id
    holomems = sorted({s for c in music for s in c.singers})
    chapter = mar.MarathonEvent(
        "normal-010",
        {
            mar.LIVE_CHANNEL: tuple(mar.MarathonBonusRow(permil=0, character_id=s) for s in holomems)
            + (mar.MarathonBonusRow(permil=1000, card_id=bonus_card),),
            mar.MUSIC_CHANNEL: (mar.MarathonBonusRow(permil=100, music_id=favoured, card_id=bonus_card),),
        },
    )
    songs = {
        "music_rows": [{"id": c.music_id, "characterIds": c.singers} for c in music],
        "event_songs": [favoured],
        "charted": {c.music_id for c in music},
    }
    # each song's chance in the draw: the event song's share, the others the rest equally
    draw = mar.highlight_weights([c.music_id == favoured for c in music])
    weight_of = dict(zip((c.music_id for c in music), draw)).__getitem__

    def run(goal, multi=False, rank="expected"):
        opts = em.parse_event_body(
            {
                "objective": goal,
                "rank": rank,
                "song": "highlight",
                "basis": basis,
                "assumptions": board_options,
                "leader_card": leader,
                "require": list(members[:4]),
                "exclude": [c.id for c in cards if c.id not in keep],
                "multi": multi,
                "top": 2,
            }
        )
        return em.run_account_search(
            {**opts, "difficulty": "EXPERT", "max_level": 30, "pool_check": True},
            emit=lambda _: None,
            cancel=threading.Event(),
            event=chapter,
            collection={},
            song_info=songs,
            workers=1,
        )

    result = run("event_song")
    assert len(result["rows"]) == 2 and not result.get("multi") and not result.get("multi_points")
    actual, reached = [], []
    for row in result["rows"]:
        assert row["song_permil"] == 0 and "multi_score" not in row
        setup = row["common_board"]
        keys = [
            s["music_id"] + "/" + row.get("pool_charts", {}).get(s["music_id"], s["difficulty"])
            for s in result["highlight"]["pool"]
        ]
        body = {
            "basis": basis,
            "assumptions": board_options,
            "difficulty": "EXPERT",
            "song": music[0].music_id,
            "cards": [leader] + [m["id"] for m in row["members"]],
            "multi": False,
            "pool": keys,
            "pool_event": [favoured],
            "common_board": setup,
            "max_level": 30,
        }
        req = search.row_request(body)
        whole = search.row_figures(req, body)
        assert whole["member_order"] == setup["order"] == row["member_order"]
        # the Max of the row's own setup, for the search by Max to reach
        at_max = {**body, "objective": "max"}
        reached.append(search.row_figures(search.row_request(at_max), at_max)["song_max"])
        total = 0.0
        for key in keys:
            song, difficulty = key.split("/")
            single = row_detail.two_stage_detail(
                basis,
                song,
                difficulty,
                leader,
                body["cards"][1:],
                assumptions=req["assumptions"],
                as_is=False,
                common_board=setup,
                objective="expected",
            )
            assert single["member_order"] == setup["order"]
            total += single["song_est"] * weight_of(song)
        assert total == pytest.approx(whole["song_est"], abs=1e-6)
        assert row["objective"] == pytest.approx(total, abs=1e-6)
        assert round(total) == row["event_song_score"] == row["score"]
        actual.append(total)
    assert actual[0] > actual[1]
    assert result["best_score"] == pytest.approx(actual[0], abs=1e-6)
    by_max = run("event_song", rank="max")
    tops = []
    for row in by_max["rows"]:
        setup = row["common_board"]
        keys = [
            s["music_id"] + "/" + row.get("pool_charts", {}).get(s["music_id"], s["difficulty"])
            for s in by_max["highlight"]["pool"]
        ]
        body = {
            "basis": basis,
            "assumptions": board_options,
            "difficulty": "EXPERT",
            "song": music[0].music_id,
            "cards": [leader] + [m["id"] for m in row["members"]],
            "multi": False,
            "pool": keys,
            "pool_event": [favoured],
            "common_board": setup,
            "max_level": 30,
            "objective": "max",
        }
        req = search.row_request(body)
        whole = search.row_figures(req, body)
        assert whole["member_order"] == setup["order"] == row["member_order"]
        top = expected = 0.0
        for key in keys:
            song, difficulty = key.split("/")
            single = row_detail.two_stage_detail(
                basis,
                song,
                difficulty,
                leader,
                body["cards"][1:],
                assumptions=req["assumptions"],
                as_is=False,
                common_board=setup,
                objective="max",
            )
            weight = weight_of(song)
            top += single["song_max"] * weight
            expected += single["song_est"] * weight
        assert row["song_max"] == pytest.approx(whole["song_max"], abs=1e-6)
        assert row["song_max"] == pytest.approx(top, abs=1e-6)
        assert row["score"] == round(expected) and expected <= top
        assert row["objective"] == pytest.approx(top, abs=1e-6)
        assert row["event_song_score_max"] == round(top) and row["event_song_score"] == round(expected)
        tops.append(top)
    assert tops == sorted(tops, reverse=True)
    assert tops[0] >= max(reached) - 1e-6
    # ranked by the Max contribution: the Max each row is ranked by is the one its split reads, on
    # the boards it is served on (a row planned within the materials carries its split already)
    split, spied = em.row_split, []

    def spy(rows, reps, pool, charts, weight, planned, with_max=True, *, max_order, replanned):
        todo = [r for r in rows if r.get("song_solo") is None]
        again = [{k: v for k, v in r.items() if k != "song_max"} for r in todo]
        split(again, reps, pool, charts, weight, planned, True, max_order=max_order, replanned=replanned)
        spied.extend((r["song_max"], a["song_max"]) for r, a in zip(todo, again))
        split(rows, reps, pool, charts, weight, planned, with_max, max_order=max_order, replanned=replanned)

    with monkeypatch.context() as patch:
        patch.setattr(em, "row_split", spy)
        fever_max = run("event_song", multi=True, rank="max")["rows"]
    assert [ranked for ranked, _ in spied] == pytest.approx([read for _, read in spied], abs=1e-6)
    assert bool(spied) == (board_options is None or board_options.get("boards") == "as_is")
    assert [r["song_max"] for r in fever_max] == sorted((r["song_max"] for r in fever_max), reverse=True)
    assert all(r["song_max"] >= r["multi_score"] for r in fever_max)
    if board_options == {"boards": "as_is"}:
        assert own_score_card in {m["id"] for m in result["rows"][0]["members"]}
        with_fever = run("event_song", multi=True)
        assert with_fever["multi"]
        first, second = with_fever["rows"]
        assert bonus_card in {m["id"] for m in first["members"]}
        assert first["event_song_score"] == round(first["multi_score"]) > round(second["multi_score"])
        assert fever_max[0]["song_max"] >= max(first["song_max"], second["song_max"])
        by_points = run("event_points")["rows"]
        assert by_points[0]["live_permil"] > by_points[1]["live_permil"]
        assert {m["id"] for m in by_points[0]["members"]} == {m["id"] for m in result["rows"][1]["members"]}
