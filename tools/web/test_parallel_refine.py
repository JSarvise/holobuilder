"""`solver/parallel_refine.RefinePool`: the refine's exact stage across
processes must return the SAME floats the in-process path computes, in order,
and fall back to serial when the pool cannot stand up.

Uses the real dumps (skilltree + master + charts, gitignored) and SKIPS when
they are absent — the same first-class-absence contract the develop routes
have. Small on purpose: three teams, two workers, one chart."""

from __future__ import annotations

import dataclasses

import pytest
from hbweb import config

from hbuilder.domain.board_plan import node_effect_ids_from_master
from hbuilder.domain.song import load_charts
from hbuilder.domain.team import Team
from hbuilder.inputs import apply_collection, load_inputs
from hbuilder.solver.parallel_refine import RefineContext, RefinePool


def _context():
    skilltree = config.read_json(config.SKILLTREE_PATH)
    node_master = config.read_json(config.NODE_MASTER_PATH)
    library = load_charts(str(config.CHARTS_PATH))
    if not skilltree or not node_master or library is None:
        pytest.skip("skilltree/master/charts dumps absent (gitignored)")
    chart = next((library.get(m) for m in library.music_ids), None)
    if chart is None:
        pytest.skip("no chart in the library")
    cards, owned, cfg, _ = load_inputs(config.CARDS_PATH, config.OWNED_PATH)
    cards, cb = apply_collection(cards, None, owned_ids=[c.id for c in owned], maxed=True)
    if cb.bonuses is not None:
        cfg = dataclasses.replace(cfg, account=cb.bonuses)
    ctx = RefineContext(
        cards=tuple(cards),
        cfg=dataclasses.replace(cfg, board=None),
        charts=(chart,),
        skilltree=skilltree,
        node_master=node_master,
        node_effect_ids=node_effect_ids_from_master(node_master),
        connect_cards=None,
        bench_characters=None,
        name_by_chr={"chr-" + c.id.split("-")[1]: c.member for c in cards},
        flat_budget=453,
        granted={},
    )
    five = [c for c in cards if c.rarity.startswith("5")]
    teams = []
    for k in range(3):
        leader = five[k]
        members = []
        for c in five[k + 1 :]:
            if c.member != leader.member and c.member not in {m.member for m in members}:
                members.append(c)
            if len(members) == 5:
                break
        teams.append(Team(leader=leader, members=tuple(members)))
    return ctx, teams


def test_pool_scores_match_the_serial_path_in_order():
    ctx, teams = _context()
    with RefinePool(ctx, workers=1) as serial:
        expect = serial.batch_score(teams)
    with RefinePool(ctx, workers=2) as pool:
        assert pool._pool is not None  # the pool really stood up
        got = pool.batch_score(teams)
    assert len(got) == len(teams) == 3
    assert got == expect  # same floats, same order — not approx
    assert all(v > 0 for v in got)


def test_pool_that_cannot_start_falls_back_to_serial(monkeypatch):
    ctx, teams = _context()
    import multiprocessing

    def boom(*_a, **_k):
        raise RuntimeError("no pool for you")

    monkeypatch.setattr(multiprocessing, "get_context", boom)
    notes = []
    with RefinePool(ctx, workers=4, on_fallback=notes.append) as pool:
        got = pool.batch_score(teams)
    with RefinePool(ctx, workers=1) as serial:
        expect = serial.batch_score(teams)
    assert got == expect
    assert notes and "failed to start" in notes[0]


@pytest.mark.parametrize("workers", [1, 2])
def test_board_levels_reuse_the_activation_step_without_changing_either_score(workers):
    ctx, teams = _context()
    with RefinePool(dataclasses.replace(ctx, flat_budget=120), workers=workers) as pool:
        separate = [pool.batch_score_and_ceiling(teams, (0,), level) for level in (False, True, 2)]
        assert pool.batch_board_levels(teams, 0) == list(zip(*separate))


# A budget the plans cannot fill (an account's levels): the points a dropped frequency
# node frees can buy what the plan left out (`board_refine.respend_freed_points`)
TIGHT_BUDGET = 120


@pytest.mark.parametrize("use_cache", [False, True])
@pytest.mark.parametrize("refine", [False, True, 2])
@pytest.mark.parametrize("budget", [453, TIGHT_BUDGET])
def test_develop_team_board_scores_to_the_leaf_float(use_cache, refine, budget):
    """`develop_team` (the DETAIL path: board, plan, sockets) must be the board
    behind `evaluate`'s float, or the detail view shows another number than the
    row it explains -- on a tight budget too, where the refinement spends the
    points it frees."""
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team, evaluate, new_plan_cache

    if refine == 2 and (budget != TIGHT_BUDGET or not use_cache):
        pytest.skip("the count search is slow: once, cached, where it spends the freed points")
    ctx, teams = _context()
    ctx = dataclasses.replace(ctx, flat_budget=budget)
    team = teams[0]
    if use_cache:
        ctx = dataclasses.replace(
            ctx, use_plan_cache=True, plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members))
        )
    ctx = dataclasses.replace(ctx, refine_activation=refine)
    with RefinePool(ctx, workers=1) as pool:
        by_id = pool._by_id
        cache = new_plan_cache(ctx, by_id) if use_cache else None
        leaf = evaluate(
            ctx,
            by_id,
            pool._tree_for,
            pool._budget_for,
            (team.leader.id, tuple(m.id for m in team.members)),
            plan_cache=cache,
        )
        bt = develop_team(ctx, team, pool._tree_for, pool._budget_for, ctx.charts[0], plan_cache=cache)
    got = score_team_on_chart(team, ctx.charts[0], dataclasses.replace(ctx.cfg, board=bt.board))
    assert got.total_score == leaf


@pytest.mark.parametrize("refine", [False, True])
def test_develop_team_plans_the_off_team_singers_boards_as_the_leaf_does(refine):
    """With every board planned (`plan_singer_bench`, Unlimited Cubes and Hexas) the leaf
    plans the song's off-team singers' boards for the song, so their yellows pay on it;
    the detail must develop the same bench, or it shows a lower number than its row
    (-3.6 % on m0342)."""
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team, evaluate, new_plan_cache

    ctx, teams = _context()
    team = teams[0]
    on_team = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
    library = load_charts(str(config.CHARTS_PATH))
    chart = next(
        (library.get(m) for m in sorted(library.music_ids) if set(library.get(m).singers or ()) - on_team),
        None,
    )
    if chart is None:
        pytest.skip("no chart sung by a holomem off the team")
    ctx = dataclasses.replace(
        ctx,
        charts=(chart,),
        refine_activation=refine,
        use_plan_cache=True,
        plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members)),
        bench_characters={"(no captured board)": []},
        plan_singer_bench=True,
    )
    ids = (team.leader.id, tuple(m.id for m in team.members))
    with RefinePool(ctx, workers=1) as pool:
        by_id = pool._by_id
        cache = new_plan_cache(ctx, by_id)
        leaf = evaluate(ctx, by_id, pool._tree_for, pool._budget_for, ids, plan_cache=cache)
        unplanned = evaluate(
            dataclasses.replace(ctx, plan_singer_bench=False),
            by_id,
            pool._tree_for,
            pool._budget_for,
            ids,
            plan_cache=cache,
        )
        bt = develop_team(ctx, team, pool._tree_for, pool._budget_for, chart, plan_cache=cache)
    assert leaf > unplanned, "the case must have an off-team singer whose yellows pay"
    got = score_team_on_chart(team, chart, dataclasses.replace(ctx.cfg, board=bt.board))
    assert got.total_score == leaf


def test_scores_over_several_singer_benches_do_not_depend_on_how_many_are_held(monkeypatch):
    """With every board planned, a team scored on several charts develops one board per
    singer context, each on its own bench (`_with_singer_bench`). Holding those benches
    (and their contexts) between charts and teams is a memo of pure functions: the scores
    are the ones a cache of ONE bench gives, which rebuilds each bench as it comes, and a
    second pass finds every context again instead of copying it."""
    from hbuilder.domain import board_plan
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    library = load_charts(str(config.CHARTS_PATH))
    charts, seen = [], set()
    for music_id in sorted(library.music_ids):
        chart = library.get(music_id)
        for team in teams:
            on_team = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
            key = (frozenset(on_team & set(chart.singers or ())), chart.singer_type)
            if key[0] and key not in seen:
                seen.add(key)
                charts.append(chart)
                break
        if len(charts) == 6:
            break
    if len(charts) < 3:
        pytest.skip("fewer than three charts sung by these teams' holomems")
    team = teams[0]
    ctx = dataclasses.replace(
        ctx,
        charts=tuple(charts),
        board_per_chart=True,
        use_plan_cache=True,
        plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members)),
        bench_characters={"(no captured board)": []},
        plan_singer_bench=True,
    )
    ids = [(t.leader.id, tuple(m.id for m in t.members)) for t in teams]

    def scores(held: int):
        monkeypatch.setattr(board_plan, "_BENCHES_HELD", held)
        monkeypatch.setattr(pr, "SINGER_CONTEXTS_HELD", held)
        for memo in (
            board_plan._SINGER_BENCH,
            board_plan._BENCH_BOUGHT,
            board_plan._GREEN_HOLDERS,
            pr._SINGER_CTX,
        ):
            memo.clear()
        with RefinePool(ctx, workers=1) as pool:
            cache = pr.new_plan_cache(ctx, pool._by_id)
            out = [
                pr.evaluate(
                    ctx,
                    pool._by_id,
                    pool._tree_for,
                    pool._budget_for,
                    team_ids,
                    plan_cache=cache,
                    per_chart=True,
                )
                for _ in range(2)
                for team_ids in ids
            ]
            counts = len(cache._benches), len(pr._SINGER_CTX)
        # a closed pool's context takes the entries that hold it with it, and a discarded
        # plan cache its singer benches (`forget_context`)
        assert not pr._SINGER_CTX
        assert any(v[1] is cache for v in board_plan._SINGER_BENCH.values())
        pr.forget_context(ctx, cache)
        assert not any(v[1] is cache for v in board_plan._SINGER_BENCH.values())
        return (out, *counts)

    one, benches_one, contexts_one = scores(1)
    many, benches_many, contexts_many = scores(128)
    assert many == one  # the same floats, chart by chart
    assert many[: len(ids)] == many[len(ids) :]  # and the same on the second pass
    assert benches_one == contexts_one == 1
    # one bench and one context per singer context met, each made once (the bench as
    # captured is one more when some chart has no singer on some team)
    assert contexts_many >= 3 and benches_many in (contexts_many, contexts_many + 1)


@pytest.mark.parametrize("use_cache", [False, True])
@pytest.mark.parametrize("budget", [453, TIGHT_BUDGET])
def test_develop_team_rebuilds_the_one_board_several_charts_share(use_cache, budget):
    """ONE board for several charts (`board_per_chart` off, a `board_cast`: the Holomem Rating
    team for every song of a holomem): `evaluate` develops one board for the cast and scores
    every chart on it. `develop_team` on one of those charts with `sings=shared_sings(ctx)` must
    be that board, or a row's detail on a chart shows another number than the row there (on
    the chart's own cast it develops that chart's board, 2.5..6.8 % higher on Momosuzu Nene's
    songs)."""
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team, evaluate, new_plan_cache, shared_sings

    ctx, teams = _context()
    library = load_charts(str(config.CHARTS_PATH))
    team, charts = None, ()
    for t in teams:
        lead = "chr-" + t.leader.id.split("-")[1]
        sung = tuple(
            library.get(m) for m in sorted(library.music_ids) if lead in (library.get(m).singers or ())
        )
        if len(sung) >= 2:
            team, charts = t, sung[:3]
            break
    if team is None:
        pytest.skip("no test team's leader sings two charts of the library")
    scopes = {c.singer_type for c in charts}
    cast = SongCast(
        frozenset({"chr-" + team.leader.id.split("-")[1]}), scopes.pop() if len(scopes) == 1 else ""
    )
    ctx = dataclasses.replace(ctx, charts=charts, board_per_chart=False, board_cast=cast, flat_budget=budget)
    if use_cache:
        ctx = dataclasses.replace(
            ctx, use_plan_cache=True, plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members))
        )
    ids = (team.leader.id, tuple(m.id for m in team.members))
    with RefinePool(ctx, workers=1) as pool:
        cache = new_plan_cache(ctx, pool._by_id) if use_cache else None
        per_chart = evaluate(
            ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, plan_cache=cache, per_chart=True
        )
        assert shared_sings(ctx) == cast
        for k, chart in enumerate(charts):
            one = dataclasses.replace(ctx, charts=(chart,))
            bt = develop_team(
                one, team, pool._tree_for, pool._budget_for, chart, plan_cache=cache, sings=shared_sings(ctx)
            )
            got = score_team_on_chart(team, chart, dataclasses.replace(ctx.cfg, board=bt.board))
            assert got.total_score == per_chart[k], chart.music_id
    # with no cast the one board is song-agnostic
    assert shared_sings(dataclasses.replace(ctx, board_cast=None)) is False


@pytest.mark.parametrize("refine", [False, True])
def test_the_ceiling_is_the_all_fire_score_on_the_leaf_board(refine):
    """`evaluate`'s ceiling mode (a ranking sorted by Max): the run if every ACTIVE fires,
    at the slot order the expectation plays, on the very board the expectation is scored
    on -- what the row detail shows as Max -- and never below the expectation."""
    from hbuilder.domain.song_rank import score_team_ceiling, score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team, evaluate

    ctx, teams = _context()
    ctx = dataclasses.replace(ctx, refine_activation=refine)
    with RefinePool(ctx, workers=1) as pool:
        by_id = pool._by_id
        for team in teams[:3]:
            ids = (team.leader.id, tuple(m.id for m in team.members))
            leaf = evaluate(ctx, by_id, pool._tree_for, pool._budget_for, ids)
            ceiling = evaluate(ctx, by_id, pool._tree_for, pool._budget_for, (*ids, None, refine, True, None))
            bt = develop_team(ctx, team, pool._tree_for, pool._budget_for, ctx.charts[0])
            cfg = dataclasses.replace(ctx.cfg, board=bt.board)
            order = score_team_on_chart(team, ctx.charts[0], cfg).member_order
            assert ceiling == score_team_ceiling(team, ctx.charts[0], cfg, order)
            assert ceiling >= leaf
            assert pool.batch_ceiling([team], [0], [refine], [None]) == [ceiling]


def test_a_search_by_max_scores_and_serves_at_the_order_best_for_the_max():
    """A ranking by Max with nothing planned: the value the search ranks on (`batch_score` with
    `ceiling` and `max_order`), each of the three boards a row may be served on
    (`batch_board_levels`) and the pair of a developed row (`batch_score_and_ceiling`) are all at
    the slot order that is best when every ACTIVE fires -- the floats `batch_both(max_order=True)`
    gives. Without `max_order` each is what it was."""
    ctx, teams = _context()
    with RefinePool(ctx, workers=1) as pool:
        some = teams[:3]
        pairs = pool.batch_both(
            some, [(0,)] * len(some), [False] * len(some), [None] * len(some), max_order=True
        )
        assert pool.batch_score(some, chart_indices=(0,), ceiling=True, max_order=True) == [
            top for _e, top in pairs
        ]
        assert pool.batch_score_and_ceiling(some, (0,), False, max_order=True) == pairs
        levels = pool.batch_board_levels(some, 0, max_order=True)
        assert [tuple(map(float, per[0])) for per in levels] == pairs
        for level, flag in enumerate((False, True, 2)):
            want = pool.batch_score_and_ceiling(some, (0,), flag, max_order=True)
            assert [tuple(map(float, per[level])) for per in levels] == want
        # as before without it
        plain = pool.batch_both(some, [(0,)] * len(some), [False] * len(some), [None] * len(some))
        assert pool.batch_score(some, chart_indices=(0,), ceiling=True) == [top for _e, top in plain]
        assert [tuple(map(float, per[0])) for per in pool.batch_board_levels(some, 0)] == plain


def test_a_plan_that_states_its_cards_is_scored_as_stated():
    """`plan_context`: on a plan's boards the leaf deals the Connect cards, the bench's root
    sockets with the team's -- unless the plan states them (its team boards marked `dealt`),
    when the boards' own `slots` are scored and nothing is dealt."""
    from hbuilder.solver.parallel_refine import plan_context

    ctx, _teams = _context()
    bench = {"Someone": []}
    left = plan_context(ctx, {"chr-00001": {"nodes": ["S-001"], "slots": {}}}, bench)
    assert left.socket_bench and not left.board_state_slots and left.bench_characters is bench
    stated = {"chr-00001": {"nodes": ["S-001"], "slots": {"S-001": "card"}, "dealt": True}}
    kept = plan_context(ctx, stated, bench)
    assert not kept.socket_bench and kept.board_state_slots and kept.board_state is stated


def test_a_row_planned_for_the_max_plays_the_order_best_for_the_max():
    """`batch_both(max_order=True)`, the figures of a row on a board planned for the Max: the
    ceiling is the all-fire score of the board made for the Max at the slot order that is best when
    every ACTIVE fires (never below the ceiling of the expectation's board and order), the
    expectation is read there too (never above the expectation's own), and the row detail's
    figures are the same floats and that order (`row_detail.figures(max_order=True)`). Without
    `max_order` both figures are the expectation's board's."""
    import row_detail

    from hbuilder.domain.song_rank import score_team_at_order, score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team

    ctx, teams = _context()
    chart = ctx.charts[0]
    with RefinePool(ctx, workers=1) as pool:
        for team in teams[:3]:
            ((plain_e, plain_top),) = pool.batch_both([team], [(0,)], [False], [None])
            ((e, top),) = pool.batch_both([team], [(0,)], [False], [None], max_order=True)
            plain, cfg = (
                dataclasses.replace(
                    ctx.cfg,
                    board=develop_team(
                        ctx, team, pool._tree_for, pool._budget_for, chart, objective=objective
                    ).board,
                )
                for objective in ("expected", "max")
            )
            best = score_team_on_chart(team, chart, dataclasses.replace(cfg, active_all_fire=True))
            assert top == best.total_score
            assert e == score_team_at_order(team, chart, cfg, best.member_order)
            assert top >= plain_top and e <= plain_e
            fig = row_detail.figures(team, chart, cfg, max_order=True)
            assert (fig["song_est"], fig["song_max"], fig["member_order"]) == (
                e,
                top,
                list(best.member_order),
            )
            as_before = row_detail.figures(team, chart, plain)
            assert (as_before["song_est"], as_before["song_max"]) == (plain_e, plain_top)


@pytest.mark.parametrize("per_chart", [False, True])
def test_the_expectation_and_ceiling_of_one_develop_are_the_two_passes_floats(per_chart):
    """`batch_score_and_ceiling` at level 1: the refined expectation `batch_score` gives and the
    ceiling `batch_ceiling` gives on that refined board, bit for bit, from one develop (the song
    search serves its level-1 rows' Max from it)."""
    ctx, teams = _context()
    ctx = dataclasses.replace(ctx, board_per_chart=per_chart)
    with RefinePool(ctx, workers=1) as pool:
        both = pool.batch_score_and_ceiling(teams, [0], True)
        expect = pool.batch_score(teams, chart_indices=[0], refine_activation=True)
        ceiling = pool.batch_ceiling(teams, [0], [1] * len(teams), [None] * len(teams))
    assert both == list(zip(expect, ceiling))


@pytest.mark.parametrize("per_chart", [False, True])
def test_a_multi_split_is_the_weighted_expectation_its_ceiling_and_the_solo_at_its_order(per_chart):
    """`batch_split` on a Multi Live context: the expectation `batch_score` gives, the ceiling
    `batch_ceiling` gives, and the score without the fever weight at the expectation's slot order
    on that board (`score_team_at_order`), from one develop."""
    from hbuilder.domain.song_rank import score_team_at_order, score_team_on_chart
    from hbuilder.solver.parallel_refine import develop_team

    ctx, teams = _context()
    chart = ctx.charts[0]
    if chart.fever is None:
        pytest.skip("the chart file has no fever sections")
    ctx = dataclasses.replace(
        ctx, board_per_chart=per_chart, cfg=dataclasses.replace(ctx.cfg, fever_weight=0.25)
    )
    with RefinePool(ctx, workers=1) as pool:
        split = pool.batch_split(teams[:3], [0], [0] * 3, [None] * 3)
        expect = pool.batch_score(teams[:3], chart_indices=[0], refine_activation=False)
        ceiling = pool.batch_ceiling(teams[:3], [0], [0] * 3, [None] * 3)
        for team, (e, top, solo), want_e, want_top in zip(teams[:3], split, expect, ceiling):
            assert (e, top) == (want_e, want_top)
            bt = develop_team(ctx, team, pool._tree_for, pool._budget_for, chart)
            cfg = dataclasses.replace(ctx.cfg, board=bt.board)
            order = score_team_on_chart(team, chart, cfg).member_order
            assert solo == score_team_at_order(team, chart, dataclasses.replace(cfg, fever_weight=0.0), order)
            assert solo < e


@pytest.mark.parametrize("per_chart", [False, True])
def test_a_draw_over_the_charts_makes_the_mean_its_weighted_mean(per_chart):
    """`RefineContext.chart_draw` (a Highlight pool): the score a batch gives is the draw's
    weighted mean of each chart's score (`marathon.highlight_weights`), over all the charts or
    over the ones selected, where each group keeps its share; without it, the plain mean."""
    from hbuilder.domain.marathon import HIGHLIGHT_EVENT_SHARE as share
    from hbuilder.domain.marathon import highlight_weights

    ctx, teams = _context()
    library = load_charts(str(config.CHARTS_PATH))
    others = [library.get(m) for m in sorted(library.music_ids) if m != ctx.charts[0].music_id][:2]
    if len(others) < 2:
        pytest.skip("fewer than three charts in the library")
    flags = (True, False, False)
    ctx = dataclasses.replace(
        ctx, charts=(ctx.charts[0], *others), board_per_chart=per_chart, chart_draw=(share, flags)
    )
    with RefinePool(ctx, workers=1) as pool:
        per = pool.batch_score_per_chart(teams[:2])
        got = pool.batch_score(teams[:2])
        two = pool.batch_score(teams[:2], chart_indices=[0, 2])
    w = highlight_weights(flags)
    for row, mean, sub in zip(per, got, two):
        assert mean == pytest.approx(sum(x * y for x, y in zip(row, w)), rel=1e-12)
        assert mean != pytest.approx(sum(row) / 3, rel=1e-9)
        # the selected event chart keeps its share of the draw
        assert sub == pytest.approx(share * row[0] + (1 - share) * row[2], rel=1e-12)


def test_each_chart_s_pair_on_the_boards_made_for_the_played_charts():
    """`batch_both_per_chart`: the boards are the ones an evaluation of the played charts alone
    develops (refined on them, the draw's weights of them), so the played charts' pairs add up to
    `batch_both`'s expectation bit for bit; a chart outside them (a song's other chart, the same
    cast) is scored on its song's board, here a copy of a played chart scoring as it does."""
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights, evaluate

    ctx, teams = _context()
    library = load_charts(str(config.CHARTS_PATH))
    others = [library.get(m) for m in sorted(library.music_ids) if m != ctx.charts[0].music_id][:2]
    if len(others) < 2:
        pytest.skip("fewer than three charts in the library")
    first = ctx.charts[0]
    twin = dataclasses.replace(first, difficulty="HARD")
    ctx = dataclasses.replace(
        ctx,
        charts=(first, *others, twin),
        board_per_chart=True,
        chart_draw=(0.5, (True, False, False, True)),
    )
    played = (0, 1, 2)
    some = teams[:2]
    with RefinePool(ctx, workers=1) as pool:
        for level in (1, 0):
            pairs = pool.batch_both_per_chart(
                some, [(*played, 3)] * len(some), [played] * len(some), [level] * len(some)
            )
            want = pool.batch_both(some, [played] * len(some), [level] * len(some), [None] * len(some))
            weights = draw_weights(ctx, played)
            for got, (e, top) in zip(pairs, want):
                assert len(got) == 4
                assert chart_mean([got[k][0] for k in played], weights) == e
                assert chart_mean([got[k][1] for k in played], weights) == pytest.approx(top, rel=1e-12)
                assert got[3] == got[0]
        # outside a per-chart pair evaluation the charts to develop on are refused
        team = some[0]
        ids = (team.leader.id, tuple(m.id for m in team.members), (0, 1), 1, "both", None, (0,))
        with pytest.raises(ValueError):
            evaluate(pool.ctx, pool._by_id, pool._tree_for, pool._budget_for, ids)


def test_two_contexts_on_one_shared_pool_score_as_their_own_pools():
    """Two engines' contexts on ONE set of workers (`SharedPool`), batches interleaved so
    each worker switches between them: the same floats, in order, as each context alone."""
    from hbuilder.solver.parallel_refine import SharedPool

    ctx, teams = _context()
    library = load_charts(str(config.CHARTS_PATH))
    chart = next(
        library.get(m) for m in sorted(library.music_ids) if library.get(m).music_id != ctx.charts[0].music_id
    )
    other = dataclasses.replace(ctx, charts=(chart,))
    with RefinePool(ctx, workers=1) as a1, RefinePool(other, workers=1) as b1:
        expect_a, expect_b = a1.batch_score(teams), b1.batch_score(teams)
        per_chart_b = b1.batch_score_per_chart(teams)
    assert expect_a != expect_b
    shared = SharedPool(2)
    try:
        with RefinePool(ctx, shared=shared) as a, RefinePool(other, shared=shared) as b:
            assert a._pool is not None and a._pool is b._pool
            for _ in range(2):
                assert a.batch_score(teams) == expect_a
                assert b.batch_score(teams) == expect_b
            assert b.batch_score_per_chart(teams) == per_chart_b
        # a view closed leaves the workers to the next context
        with RefinePool(other, shared=shared) as c:
            assert c._pool is shared._pool and c.batch_score(teams) == expect_b
    finally:
        shared.close()


def _a_worker_says(pool, generation):
    """`stopped(generation)` as a worker of `pool` reads it, on the pool's own context."""
    import threading

    from hbuilder.solver import parallel_refine as pr

    said: list = []
    answered = threading.Event()

    def answer(value):
        said.append(value)
        answered.set()

    pool.submit(pr.stopped, generation, callback=answer, error_callback=answer)
    assert answered.wait(300), "no worker answered"
    return said[0]


def test_a_stop_stops_its_own_batch_and_no_other_of_the_context():
    """Two searches on one context (an engine's pool) each send batches: stopping one batch
    leaves the batches sent before it and after it running, on a shared pool's workers and
    on a pool's own."""
    from hbuilder.solver.parallel_refine import SharedPool

    ctx, _teams = _context()
    shared = SharedPool(2)
    try:
        with RefinePool(ctx, shared=shared) as on_shared, RefinePool(ctx, workers=2) as own:
            for pool in (on_shared, own):
                before, cancelled, after = (pool.new_generation() for _ in range(3))
                pool.stop_through(cancelled)
                assert _a_worker_says(pool, cancelled) is True
                assert _a_worker_says(pool, before) is False
                assert _a_worker_says(pool, after) is False
                # the earlier one cancelled in its turn: the later one still runs
                pool.stop_through(before)
                assert _a_worker_says(pool, before) is True
                assert _a_worker_says(pool, after) is False
    finally:
        shared.close()


def _holds(item, local=None):
    """A dispatch task that says it runs (`started-<k>` in its folder) and holds until the
    folder has `go` or its batch is stopped: `(k, which of the two ended it)`."""
    import time
    from pathlib import Path

    from hbuilder.solver import parallel_refine as pr

    k, folder, generation = item
    Path(folder, f"started-{k}").touch()
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if pr.stopped(generation):
            return k, "stopped"
        if Path(folder, "go").exists():
            return k, "done"
        time.sleep(0.02)
    return k, "left waiting"


@pytest.mark.parametrize("first", ["the one that is read", "the one that is cancelled"])
def test_a_cancelled_search_stops_no_plan_of_another_on_the_same_context(tmp_path, first):
    """Two searches plan on one engine's pool at once and one is cancelled: its plans stop,
    and the other's run to their end, whichever of the two began first."""
    import threading
    import time

    import materials_plan

    from hbuilder.solver.parallel_refine import SharedPool

    ctx, _teams = _context()
    shared = SharedPool(4)
    got: dict[str, list] = {}

    def search(pool, name, cancel):
        folder = tmp_path / name
        folder.mkdir()
        tasks = [(_holds, (k, str(folder))) for k in range(2)]
        got[name] = sorted(
            out for _task, out in materials_plan._dispatch_tasks(pool, tasks, cancel, settle=True)
        )

    def begin(pool, name, cancel):
        thread = threading.Thread(target=search, args=(pool, name, cancel), daemon=True)
        thread.start()
        deadline = time.monotonic() + 120
        while len(list((tmp_path / name).glob("started-*"))) < 2:
            assert time.monotonic() < deadline, f"the plans of {name} did not start"
            time.sleep(0.02)
        return thread

    try:
        with RefinePool(ctx, shared=shared) as pool:
            cancel = threading.Event()
            if first == "the one that is read":
                read = begin(pool, "read", threading.Event())
                cancelled = begin(pool, "cancelled", cancel)
            else:
                cancelled = begin(pool, "cancelled", cancel)
                read = begin(pool, "read", threading.Event())
            cancel.set()
            cancelled.join(120)
            assert not cancelled.is_alive() and got["cancelled"] == []
            (tmp_path / "read" / "go").touch()
            read.join(120)
            assert not read.is_alive()
            assert got["read"] == [(0, "done"), (1, "done")]
    finally:
        for folder in tmp_path.iterdir():
            (folder / "go").touch()
        shared.close()


def test_a_shared_pool_stops_one_contexts_tasks_only(monkeypatch):
    """`stop_through` on one context stops that batch: another context's batch of a later or
    earlier generation runs on. A context that is closed stops every batch it had, and its
    slot handed out again does not stop the new holder's batches."""
    from hbuilder.solver import parallel_refine as pr
    from hbuilder.solver.parallel_refine import SharedPool

    ctx, _teams = _context()
    shared = SharedPool(2)

    def reads(slot, generation):
        # what a worker on the context of `slot` reads: the same array, the same test
        with monkeypatch.context() as patch:
            patch.setattr(pr, "_STOP", shared._stop)
            patch.setattr(pr, "_SLOT", slot)
            return pr.stopped(generation)

    try:
        with RefinePool(ctx, shared=shared) as a, RefinePool(ctx, shared=shared) as b:
            early = b.new_generation()
            ga, gb = a.new_generation(), b.new_generation()
            assert early < ga < gb  # generations are counted across the contexts
            a.stop_through(ga)
            slot_a, slot_b = a._token[1], b._token[1]
            assert _a_worker_says(a, ga) is True
            assert _a_worker_says(b, gb) is False and _a_worker_says(b, early) is False
            assert reads(slot_a, ga) and not reads(slot_b, gb) and not reads(slot_b, early)
            left = a.new_generation()  # a batch of `a` that nobody stops
            assert not reads(slot_a, left)
        # both closed: what they had out is stopped, whichever context takes the slot next
        assert reads(slot_a, left) and reads(slot_b, gb) and reads(slot_b, early)
        held: list = []
        try:
            # every slot handed out again, the two that were released among them
            while not {slot_a, slot_b} <= set(held):
                held.append(shared.acquire())
                assert held[-1] is not None
            for slot in held:
                assert not reads(slot, shared.new_generation())
            assert reads(slot_a, left) and reads(slot_b, gb)
        finally:
            for slot in held:
                shared.release(slot)
    finally:
        shared.close()


def test_a_stop_mark_is_one_batchs_however_many_were_stopped(monkeypatch):
    """The marks are a ring: a batch reads as stopped only by its own generation, never by
    one that shares its entry, and a mark written over lets only the older batch run on."""
    from hbuilder.solver import parallel_refine as pr

    marks = [0] * pr.STOP_MARKS
    monkeypatch.setattr(pr, "_STOP", marks)
    monkeypatch.setattr(pr, "_SLOT", None)
    pool = RefinePool.__new__(RefinePool)
    pool._token, pool._stop = None, marks
    assert not any(pr.stopped(g) for g in (1, 7, pr.STOP_MARKS, pr.STOP_MARKS + 7))
    pool.stop_through(7)
    assert pr.stopped(7)
    assert not pr.stopped(6) and not pr.stopped(8) and not pr.stopped(7 + pr.STOP_MARKS)
    pool.stop_through(7 + pr.STOP_MARKS)
    assert pr.stopped(7 + pr.STOP_MARKS) and not pr.stopped(7)
    assert not pr.stopped(None)


def test_a_context_scores_the_same_on_replaced_workers(monkeypatch):
    """The shared workers replaced between two searches (they held too much): a context kept
    through it (an engine's, `leased=False`) reaches the new processes with its own file and
    slot and scores the same floats, in order; a pool whose life is one search (`with`,
    leased) keeps the workers until it closes."""
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    held = [0.3]
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: held[0])
    with RefinePool(ctx, workers=1) as alone:
        expect = alone.batch_score(teams)
        per_chart = alone.batch_score_per_chart(teams)
    shared = pr.SharedPool(2)
    try:
        with RefinePool(ctx, shared=shared, leased=False) as kept:
            kept.lease()
            assert kept.batch_score(teams) == expect
            kept.unlease()  # the workers' first search
            kept.lease()
            assert kept.batch_score(teams) == expect
            first = pr.worker_pids(kept._pool)
            # another search's context comes and goes while this one runs: nothing is replaced
            with RefinePool(ctx, shared=shared) as other:
                held[0] = 2.0
                assert other.batch_score(teams) == expect
            assert shared.recycles == 0 and pr.worker_pids(kept._pool) == first
            kept.unlease()  # the search ended: now they are replaced
            assert shared.recycles == 1 and not [p for p in first if pr.pid_alive(p)]
            kept.lease()
            assert kept.batch_score(teams) == expect
            assert kept.batch_score_per_chart(teams) == per_chart
            assert not (pr.worker_pids(kept._pool) & first)
            assert kept.take_warnings() == []  # no batch fell back to this process
            kept.unlease()
    finally:
        shared.close()


def test_a_context_scores_here_while_the_workers_cannot_start(monkeypatch):
    """The shared workers fail to start after a replacement: a context that holds their handle
    scores its batches and runs its dispatched tasks in this process, the same floats, and says
    each once for the search; the next search finds the workers again."""
    import materials_plan

    from hbuilder.solver import parallel_refine as pr

    def no_start(method=None):
        raise OSError("no room for a process")

    ctx, teams = _context()
    held = [0.3]
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: held[0])
    with RefinePool(ctx, workers=1) as alone:
        expect = alone.batch_score(teams)
        per_chart = alone.batch_score_per_chart(teams)
    shared = pr.SharedPool(2)
    try:
        with RefinePool(ctx, shared=shared, leased=False) as kept:
            kept.lease()
            assert kept.batch_score(teams) == expect
            kept.unlease()
            held[0] = 5.0
            kept.lease()
            kept.unlease()
            assert shared.recycles == 1 and kept.take_warnings() == []
            held[0] = 0.3
            kept.lease()
            with monkeypatch.context() as patch:
                patch.setattr(pr.multiprocessing, "get_context", no_start)
                assert kept.batch_score(teams) == expect
                assert kept.batch_score_per_chart(teams) == per_chart
                # a dispatch of the same search (`RefinePool.submit`): its tasks run here, once
                ran: list = []
                tasks = [
                    (lambda it, local: ran.append(it[0]) or (it[0], local[0] is kept.ctx), (k,))
                    for k in range(3)
                ]
                for _ in range(2):
                    got = [out for _task, out in materials_plan._dispatch_tasks(kept, tasks)]
                    assert got == [(0, True), (1, True), (2, True)]
                assert ran == [0, 1, 2, 0, 1, 2]
            said = kept.take_warnings()
            assert len(said) == 2 and all("not available" in s and "no room for a process" in s for s in said)
            assert "scored in a single process" in said[0] and "planned in a single process" in said[1]
            assert shared._tasks == 0 and shared._batches == 0
            kept.unlease()
            kept.lease()
            assert kept.batch_score(teams) == expect
            assert kept.batch_score_per_chart(teams) == per_chart
            assert kept.take_warnings() == [] and len(pr.worker_pids(kept._pool)) == 2
            kept.unlease()
    finally:
        shared.close()


def _sung_charts(teams, count: int = 6):
    """Charts sung by some holomem of `teams`, one per (team singers, scope) met: the singer
    contexts a team's boards are developed for."""
    library = load_charts(str(config.CHARTS_PATH))
    charts, seen = [], set()
    for music_id in sorted(library.music_ids):
        chart = library.get(music_id)
        for team in teams:
            on_team = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
            key = (frozenset(on_team & set(chart.singers or ())), chart.singer_type)
            if key[0] and key not in seen:
                seen.add(key)
                charts.append(chart)
                break
        if len(charts) == count:
            break
    if len(charts) < 3:
        pytest.skip("fewer than three charts sung by these teams' holomems")
    return charts


def test_one_overall_power_serves_the_boards_that_agree_on_what_it_reads(monkeypatch):
    """A team scored on several charts has one board per singer context; the boards that
    agree on `overall_power_board_key` share one Overall Power. The scores are the floats
    of a run that computes every board's own, and two boards with one key have one power."""
    monkeypatch.setenv("HB_LENS_LEAVES", "0")  # the Python path, whose Overall Powers are counted
    from hbuilder.domain import song
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    charts = _sung_charts(teams)
    team = teams[0]
    # ... and one chart per scope that none of the first team's holomems sings: contexts
    # that differ in the scope alone, whose boards are the same plans
    library = load_charts(str(config.CHARTS_PATH))
    on_team = {"chr-" + c.id.split("-")[1] for c in (team.leader, *team.members)}
    unsung: dict = {}
    for music_id in sorted(library.music_ids):
        chart = library.get(music_id)
        if not on_team & set(chart.singers or ()):
            unsung.setdefault(chart.singer_type, chart)
    if len(unsung) < 2:
        pytest.skip("fewer than two scopes among the charts this team does not sing")
    charts = [*charts, *unsung.values()]
    ctx = dataclasses.replace(
        ctx,
        charts=tuple(charts),
        board_per_chart=True,
        use_plan_cache=True,
        plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members)),
        bench_characters={"(no captured board)": []},
    )
    ids = [(t.leader.id, tuple(m.id for m in t.members)) for t in teams]
    seen: list = []  # (team ids, key, power) of every Overall Power computed
    real_power, real_key = pr.overall_power_for, song.overall_power_board_key

    def counted(members, leader, cfg):
        power = real_power(members, leader, cfg)
        seen.append(
            (
                (leader.id, *(m.id for m in members)),
                real_key(members, leader, cfg.board),
                (power.value, power.power_up_bases),
            )
        )
        return power

    monkeypatch.setattr(pr, "overall_power_for", counted)

    def scores():
        seen.clear()
        with RefinePool(ctx, workers=1) as pool:
            cache = pr.new_plan_cache(ctx, pool._by_id)
            return [
                pr.evaluate(
                    ctx,
                    pool._by_id,
                    pool._tree_for,
                    pool._budget_for,
                    team_ids,
                    plan_cache=cache,
                    per_chart=True,
                )
                for team_ids in ids
            ]

    shared = scores()
    computed_shared = len(seen)
    # no two boards share: every board's own Overall Power
    monkeypatch.setattr(pr, "overall_power_board_key", lambda members, leader, board: object())
    own = scores()
    assert shared == own  # the same floats, chart by chart
    assert computed_shared < len(seen)  # and fewer Overall Powers computed
    by_key: dict = {}
    for team_ids, key, power in seen:
        assert by_key.setdefault((team_ids, key), power) == power


def test_a_teams_board_off_point_is_computed_once_for_all_its_boards(monkeypatch):
    """`_cached_board` assembles every board of a team at the team scored with no board;
    given the caller's `off_point` list it computes that once and assembles the same boards."""
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    charts = _sung_charts(teams)
    team = teams[0]
    ctx = dataclasses.replace(
        ctx,
        use_plan_cache=True,
        bench_characters={"(no captured board)": []},
        plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members)),
    )
    calls = []
    real = pr.score_with_breakdown
    monkeypatch.setattr(pr, "score_with_breakdown", lambda t, cfg: (calls.append(cfg.board), real(t, cfg))[1])
    with RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        on_team = frozenset("chr-" + c.id.split("-")[1] for c in (team.leader, *team.members))
        casts = [SongCast(on_team & frozenset(c.singers or ()), c.singer_type) for c in charts]
        each = [pr._cached_board(ctx, team, pool._tree_for, pool._budget_for, cache, cast) for cast in casts]
        assert len(calls) == len(casts)
        calls.clear()
        point: list = []
        once = [
            pr._cached_board(ctx, team, pool._tree_for, pool._budget_for, cache, cast, point)
            for cast in casts
        ]
    assert calls == [None]  # one board-off score for them all
    assert once == each


def test_a_team_prepared_once_scores_each_chart_as_a_fresh_call_does():
    """`score_song_detailed(team_setup=...)`: the part of the team no chart moves is prepared
    by the first call with a config and read back by the next ones. Same scores, same slot
    orders, with a board and without, one entry per config."""
    from hbuilder.domain.song import overall_power_for, score_song_detailed
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    charts = _sung_charts(teams)
    with RefinePool(ctx, workers=1) as pool:
        for team in teams:
            board = pr.develop_team(ctx, team, pool._tree_for, pool._budget_for, charts[0]).board
            setup: dict = {}
            for cfg in (ctx.cfg, dataclasses.replace(ctx.cfg, board=board)):
                power = overall_power_for(tuple(team.members), team.leader, cfg)
                for chart in charts:
                    fresh = score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power)
                    held = score_song_detailed(
                        team.members, (team.leader,), chart, cfg, deck_power=power, team_setup=setup
                    )
                    assert held == fresh
                assert setup[id(cfg)][0] is cfg and team.leader.id in setup[id(cfg)][3]
            assert len([kept for kept in setup if kept != "shared"]) == 2


def _per_chart_context(charts, team):
    ctx, _teams = _context()
    return dataclasses.replace(
        ctx,
        charts=tuple(charts),
        board_per_chart=True,
        use_plan_cache=True,
        plan_cache_seed=(team.leader.id, tuple(m.id for m in team.members)),
        bench_characters={"(no captured board)": []},
    )


def test_counts_chosen_per_chart_are_scores_of_real_boards_never_below_the_plain_ones(monkeypatch):
    """`evaluate` with COUNTS: each chart's score with the members' activation-frequency
    node counts chosen for that chart. Every such score is the exact score of a board that
    is the plain develop's with frequency nodes dropped (nothing else moved), or the plain
    score itself; the mean is the mean of those; COUNTS_BOTH is `(plain mean, that mean)`."""
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.board_refine import cooldown_node_ids
    from hbuilder.domain.song import overall_power_for, score_song_detailed
    from hbuilder.solver import parallel_refine as pr

    # the greedy rounds: these properties hold for any choice of counts, and without the C
    # screen (`cdvar`) every combination of a full screen is scored exactly (minutes)
    monkeypatch.setattr(pr, "COUNT_SCREEN_ALL", 0)
    _ctx, teams = _context()
    charts = _sung_charts(teams)
    ctx = _per_chart_context(charts, teams[0])
    family = cooldown_node_ids(ctx.skilltree)
    lifted = 0
    with RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        for team in teams:
            ids = (team.leader.id, tuple(m.id for m in team.members))
            run = lambda *sel, **kw: pr.evaluate(  # noqa: E731
                ctx,
                pool._by_id,
                pool._tree_for,
                pool._budget_for,
                (*ids, *sel),  # noqa: B023
                plan_cache=cache,
                **kw,
            )
            plain = run(per_chart=True)
            counted = run(None, pr.COUNTS, per_chart=True)
            assert all(c >= p for p, c in zip(plain, counted))
            assert run(None, pr.COUNTS) == sum(counted) / len(counted)
            assert run(None, pr.COUNTS_BOTH) == (sum(plain) / len(plain), sum(counted) / len(counted))
            # chart by chart: the plain develop's board and plan, then the choice
            on_team = frozenset("chr-" + c.id.split("-")[1] for c in (team.leader, *team.members))
            for chart, p, c in zip(charts, plain, counted):
                cast = SongCast(on_team & frozenset(chart.singers or ()), chart.singer_type)
                plan, board, assemble = pr._planned_board(
                    ctx, team, pool._tree_for, pool._budget_for, cache, cast
                )
                cfg = dataclasses.replace(ctx.cfg, board=board)
                power_of = lambda cfg_b: overall_power_for(tuple(team.members), team.leader, cfg_b)  # noqa: B023, E731
                chooser = pr.ChartCounts(
                    team,
                    cfg,
                    plan,
                    assemble,
                    tree_for=pool._tree_for,
                    budget_for=pool._budget_for,
                    skilltree=ctx.skilltree,
                    power_of=power_of,
                )
                assert chooser.choose(chart)[:2] == (p, c)
                combo = chooser.choose(chart)[2]
                if combo is None:
                    assert c == p
                    continue
                lifted += 1
                assert c > p
                cfg_v = chooser.config_at(combo)
                exact = score_song_detailed(
                    team.members, (team.leader,), chart, cfg_v, deck_power=power_of(cfg_v)
                )[0].total_score
                assert c == exact
                chosen = pr.plan_with_counts(
                    plan, chooser.axes, combo, {x.id: x for x in (team.leader, *team.members)}, pool._tree_for
                )
                for card_id, before in plan.per_character.items():
                    after = chosen.per_character[card_id].selected
                    assert after <= before.selected and before.selected - after <= family
    if not lifted:
        pytest.skip("no chart of these teams gains from a frequency count drop")


@pytest.mark.parametrize("budget", [453, TIGHT_BUDGET])
def test_develop_team_with_counts_is_the_board_the_leaf_scores_the_chart_on(budget, monkeypatch):
    """A row served with its frequency counts chosen per chart opens its detail on a song
    with `refine="counts"`: `develop_team` then returns the board `evaluate` scores that one
    chart on in that mode (the plain develop's when no count drop scores higher; on a tight
    budget, the one with the freed points spent again when that scores higher)."""
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver import parallel_refine as pr

    # the greedy rounds: these properties hold for any choice of counts, and without the C
    # screen (`cdvar`) every combination of a full screen is scored exactly (minutes)
    monkeypatch.setattr(pr, "COUNT_SCREEN_ALL", 0)
    _ctx, teams = _context()
    charts = _sung_charts(teams)
    moved = 0
    for chart in charts[:3]:
        ctx = dataclasses.replace(_per_chart_context([chart], teams[0]), flat_budget=budget)
        with RefinePool(ctx, workers=1) as pool:
            cache = pr.new_plan_cache(ctx, pool._by_id)
            for team in teams:
                ids = (team.leader.id, tuple(m.id for m in team.members))
                leaf = pr.evaluate(
                    ctx,
                    pool._by_id,
                    pool._tree_for,
                    pool._budget_for,
                    (*ids, None, pr.COUNTS),
                    plan_cache=cache,
                )
                plain = pr.evaluate(ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, plan_cache=cache)
                bt = pr.develop_team(
                    ctx, team, pool._tree_for, pool._budget_for, chart, plan_cache=cache, refine=pr.COUNTS
                )
                got = score_team_on_chart(team, chart, dataclasses.replace(ctx.cfg, board=bt.board))
                assert got.total_score == leaf >= plain
                moved += leaf > plain
    if not moved:
        pytest.skip("no chart of these teams gains from a frequency count drop")


def test_counts_are_the_best_screened_of_every_combination_of_member_counts(monkeypatch):
    """`ChartCounts` screens EVERY combination of the members' counts (up to COUNT_SCREEN_ALL)
    and verifies the best one: the counts a chart is served at are the combination with the
    highest estimate over the whole space; with none served (the plain board kept), that
    combination is the plain board's or scores no higher than it exactly. On the C screen,
    as the server runs it (without it every combination is scored exactly: minutes)."""
    import itertools
    import shutil

    if shutil.which("gcc") is None:
        pytest.skip("no gcc to build the cooldown screen")
    import sys
    from pathlib import Path

    kernel = str(Path(__file__).resolve().parent / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    import cdvar

    from hbuilder.domain import song as song_mod

    cdvar.load()
    monkeypatch.setattr(song_mod, "COOLDOWN_SCREEN_KERNEL", cdvar.screen)

    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.song import overall_power_for, screen_song_cooldown_variants
    from hbuilder.solver import parallel_refine as pr

    _ctx, teams = _context()
    charts = _sung_charts(teams)
    ctx = _per_chart_context(charts, teams[0])
    checked = moved = 0
    with RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        for team in teams:
            on_team = frozenset("chr-" + c.id.split("-")[1] for c in (team.leader, *team.members))
            # one memo of the combinations for all the team's choosers, as `evaluate` keeps it
            memo: dict = {}
            for chart in charts:
                cast = SongCast(on_team & frozenset(chart.singers or ()), chart.singer_type)
                plan, board, assemble = pr._planned_board(
                    ctx, team, pool._tree_for, pool._budget_for, cache, cast
                )
                cfg = dataclasses.replace(ctx.cfg, board=board)
                power_of = lambda cfg_b: overall_power_for(tuple(team.members), team.leader, cfg_b)  # noqa: B023, E731
                counts = pr.ChartCounts(
                    team,
                    cfg,
                    plan,
                    assemble,
                    tree_for=pool._tree_for,
                    budget_for=pool._budget_for,
                    skilltree=ctx.skilltree,
                    power_of=power_of,
                    variants_memo=memo,
                )
                if not counts.axes:
                    continue
                space = list(itertools.product(*(range(k + 1) for k in counts.start)))
                assert len(space) <= pr.COUNT_SCREEN_ALL
                held = counts._every_combo()
                assert list(held[0]) == space and list(held[1]) == [counts._cooldowns(c) for c in space]
                # choosers that give the members the same counts and shortenings share them
                assert (
                    all(v is held or v[0] != held[0] or v[1] != held[1] for v in memo.values())
                    and held in memo.values()
                )
                est = screen_song_cooldown_variants(
                    team.members,
                    team.leader,
                    chart,
                    cfg,
                    [counts._cooldowns(c) for c in space],
                    deck_power=power_of(cfg),
                )
                best = space[max(range(len(est)), key=lambda i: (est[i], -i))]
                plain, served, combo, _respent = counts.choose(chart)
                if combo is None:
                    assert served == plain
                    if best != counts.start and counts.config_at(best) is not None:
                        assert counts._exact(chart, counts.config_at(best)) <= plain
                else:
                    assert combo == best and served > plain
                    moved += 1
                checked += 1
    assert checked
    if not moved:
        pytest.skip("no chart of these teams gains from a frequency count drop")


def test_counts_spend_the_freed_points_on_a_tight_budget_and_never_score_lower(monkeypatch):
    """With points the plans cannot fill, the points a dropped frequency node frees are spent
    again (`ChartCounts` with the plan values): each chart's served score is the counts
    chooser's without them or higher; a board served with them holds the counts' own nodes
    plus nodes bought with the freed points, never a frequency node, connected and within the
    budget; and some chart of these teams gains."""
    from hbuilder.domain.board_plan import SongCast
    from hbuilder.domain.board_refine import cooldown_node_ids, plan_values
    from hbuilder.domain.song import overall_power_for
    from hbuilder.solver import parallel_refine as pr

    # the greedy rounds: these properties hold for any choice of counts, and without the C
    # screen (`cdvar`) every combination of a full screen is scored exactly (minutes)
    monkeypatch.setattr(pr, "COUNT_SCREEN_ALL", 0)
    _ctx, teams = _context()
    charts = _sung_charts(teams)
    ctx = dataclasses.replace(_per_chart_context(charts, teams[0]), flat_budget=TIGHT_BUDGET)
    family = cooldown_node_ids(ctx.skilltree)
    gained = 0
    with RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        for team in teams:
            ids = (team.leader.id, tuple(m.id for m in team.members))
            counted = pr.evaluate(
                ctx,
                pool._by_id,
                pool._tree_for,
                pool._budget_for,
                (*ids, None, pr.COUNTS),
                plan_cache=cache,
                per_chart=True,
            )
            cards = {x.id: x for x in (team.leader, *team.members)}
            on_team = frozenset("chr-" + c.id.split("-")[1] for c in (team.leader, *team.members))
            for chart, c in zip(charts, counted):
                cast = SongCast(on_team & frozenset(chart.singers or ()), chart.singer_type)
                plan, board, assemble = pr._planned_board(
                    ctx, team, pool._tree_for, pool._budget_for, cache, cast
                )
                cfg = dataclasses.replace(ctx.cfg, board=board)
                power_of = lambda cfg_b: overall_power_for(tuple(team.members), team.leader, cfg_b)  # noqa: B023, E731
                kw = dict(
                    tree_for=pool._tree_for,
                    budget_for=pool._budget_for,
                    skilltree=ctx.skilltree,
                    power_of=power_of,
                )
                unspent = pr.ChartCounts(team, cfg, plan, assemble, **kw)
                respent = pr.ChartCounts(
                    team,
                    cfg,
                    plan,
                    assemble,
                    values_for=plan_values(plan, cards, cache, ctx.node_effect_ids, ctx.skilltree),
                    player_level=pr.player_level(ctx.cfg),
                    **kw,
                )
                plain, served, combo, flag = respent.choose(chart)
                assert served == c
                assert served >= unspent.choose(chart)[1] >= plain
                if not flag:
                    continue
                gained += served > unspent.choose(chart)[1]
                for card_id, before in respent.plan_at(combo).per_character.items():
                    after = respent.plan_at(combo, True).per_character[card_id].selected
                    added = after - before.selected
                    assert before.selected <= after and not (added & family)
                    tree = pool._tree_for(cards[card_id])
                    assert tree.reachable(after) == after
                    assert tree.cost_of(after - {"S-001"}) <= TIGHT_BUDGET
    if not gained:
        pytest.skip("no chart of these teams gains from spending the freed points")


def test_the_refinement_spends_the_points_it_frees_and_never_scores_lower(monkeypatch):
    """On a tight budget the activation refinement (levels 1 and 2) spends again the points
    it freed: each team's refined score is at least the one with them left unspent, and
    some team gains."""
    from hbuilder.domain import board_refine
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    team0 = teams[0]
    ctx = dataclasses.replace(
        ctx,
        flat_budget=TIGHT_BUDGET,
        use_plan_cache=True,
        plan_cache_seed=(team0.leader.id, tuple(m.id for m in team0.members)),
    )
    real = board_refine.respend_freed_points
    gained = 0
    with RefinePool(ctx, workers=1) as pool:
        for level in (1, 2):
            # the count search is slow: one team at level 2
            for team in teams if level == 1 else teams[:1]:
                ids = (team.leader.id, tuple(m.id for m in team.members), None, level)
                values = []
                for respend in (False, True):
                    monkeypatch.setattr(
                        board_refine,
                        "respend_freed_points",
                        real if respend else (lambda start, plan, *a, **k: (plan, [])),
                    )
                    cache = pr.new_plan_cache(ctx, pool._by_id)
                    values.append(
                        pr.evaluate(ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, plan_cache=cache)
                    )
                assert values[1] >= values[0]
                gained += values[1] > values[0]
    if not gained:
        pytest.skip("no team gains from spending the freed points")


def test_the_count_axes_are_the_ones_the_level_two_refinement_tries():
    """`cooldown_count_axes` is `refine_cooldown_counts`' own first step: with `drops_only`
    a member's counts are those of its states that only drop nodes, the same boards; and a
    memo changes nothing."""
    from hbuilder.domain.board_refine import cooldown_count_axes, cooldown_node_ids
    from hbuilder.solver import parallel_refine as pr

    ctx, teams = _context()
    chart = ctx.charts[0]
    with RefinePool(ctx, workers=1) as pool:
        for team in teams:
            bt = pr.develop_team(ctx, team, pool._tree_for, pool._budget_for, chart)
            cards = {c.id: c for c in (team.leader, *team.members)}
            kw = dict(
                tree_for=pool._tree_for,
                budget_for=pool._budget_for,
                cooldown_nodes=cooldown_node_ids(ctx.skilltree),
                member_ids=frozenset(m.id for m in team.members),
            )
            every = cooldown_count_axes(bt.plan, cards, **kw)
            memo: dict = {}
            drops = cooldown_count_axes(bt.plan, cards, drops_only=True, memo=memo, **kw)
            assert drops == cooldown_count_axes(bt.plan, cards, drops_only=True, memo=memo, **kw)
            assert drops == cooldown_count_axes(bt.plan, cards, drops_only=True, **kw)
            full = {card_id: (dict(states), here) for card_id, states, here in every}
            for card_id, states, here in drops:
                selected = bt.plan.per_character[card_id].selected
                assert here == full[card_id][1] == max(count for count, _sel in states)
                for count, nodes in states:
                    assert nodes <= selected
                    assert full[card_id][0][count] == nodes


def test_a_part_of_the_charts_scores_each_as_the_whole_evaluation_does(monkeypatch):
    """`evaluate(part=...)`: only those charts of the evaluation are scored, each with what the
    whole evaluation decides from ALL its charts (each chart's singer context, its counts
    chooser), so each value is the whole per-chart list's at that position, at any split and
    in any order -- one chart alone included (scored alone it would be keyed by its whole
    cast). COUNTS_BOTH per chart is each chart's `(plain, served)`."""
    from hbuilder.solver import parallel_refine as pr

    # the greedy rounds: the property holds for any choice of counts (minutes without the C screen)
    monkeypatch.setattr(pr, "COUNT_SCREEN_ALL", 0)
    _ctx, teams = _context()
    charts = _sung_charts(teams)
    ctx = _per_chart_context(charts, teams[0])
    n = len(charts)
    splits = [[k] for k in range(n)] + [list(range(0, n, 2)), list(range(n - 1, -1, -2)), list(range(n))]
    with RefinePool(ctx, workers=1) as pool:
        for team in teams:
            ids = (team.leader.id, tuple(m.id for m in team.members))
            wholes = {}
            for mode in (pr.COUNTS, None):
                # a fresh plan cache per evaluation: nothing carried over from the whole one
                whole = wholes[mode] = pr.evaluate(
                    ctx,
                    pool._by_id,
                    pool._tree_for,
                    pool._budget_for,
                    (*ids, None, mode),
                    plan_cache=pr.new_plan_cache(ctx, pool._by_id),
                    per_chart=True,
                )
                for part in splits:
                    got = pr.evaluate(
                        ctx,
                        pool._by_id,
                        pool._tree_for,
                        pool._budget_for,
                        (*ids, None, mode),
                        plan_cache=pr.new_plan_cache(ctx, pool._by_id),
                        per_chart=True,
                        part=tuple(part),
                    )
                    assert got == [whole[k] for k in part]
            both = pr.evaluate(
                ctx,
                pool._by_id,
                pool._tree_for,
                pool._budget_for,
                (*ids, None, pr.COUNTS_BOTH),
                plan_cache=pr.new_plan_cache(ctx, pool._by_id),
                per_chart=True,
            )
            plain = pr.evaluate(
                ctx,
                pool._by_id,
                pool._tree_for,
                pool._budget_for,
                ids,
                plan_cache=pr.new_plan_cache(ctx, pool._by_id),
                per_chart=True,
            )
            assert plain == wholes[None]
            assert both == list(zip(plain, wholes[pr.COUNTS]))
    with pytest.raises(ValueError):
        pr.evaluate(
            dataclasses.replace(ctx, board_per_chart=False),
            pool._by_id,
            pool._tree_for,
            pool._budget_for,
            (*ids, None, None),
            per_chart=True,
            part=(0,),
        )
