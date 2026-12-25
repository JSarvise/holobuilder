"""A common board (`hbuilder.solver.common_board`): ONE stated setup of the account -- the team's
nodes and the card in every socket, team and bench -- scored on every chart on one assembled board.

- Stated, a setup scores each chart exactly as the per-context path scores that same setup, and
  every singer context assembles the same board (one assembly serves all charts).
- A chart's own develop, stated, reproduces that chart's score in the per-context evaluation (the
  stated form loses nothing of the dealt one).
- `problems` names what an account could not hold.

Real dumps (skilltree, master, charts, catalogue) on the maxed basis; skips when they are absent."""

from __future__ import annotations

import dataclasses

import pytest

# the #1 of the golden's In general maxed EXPERT (Luna / Regal Fluff Pastel)
LEADER = "card-00028-5-uniq-0121-00"
MEMBERS = (
    "card-00013-5-uniq-0002-00",
    "card-00015-5-uniq-0120-00",
    "card-00027-5-uniq-0092-00",
    "card-00028-5-uniq-0121-00",
    "card-03009-5-uniq-0041-00",
)
# charts kept per test: enough to span solo, group and team-singer contexts
CHARTS = 36


def _spanning(charts, n):
    """The first `n` charts, plus the first chart of each kind they lack: a song of the whole
    cast, a group song and a solo song a team holomem sings."""
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    kinds = {
        "all": lambda c: not c.singers,
        "group": lambda c: c.singer_type == "group",
        "team solo": lambda c: c.singer_type == "solo" and bool(team_chrs & set(c.singers)),
    }
    out = list(charts[:n])
    for test in kinds.values():
        if not any(test(c) for c in out):
            out.append(next(c for c in charts if test(c)))
    return tuple(out)


@pytest.fixture(scope="module")
def maxed():
    import leaf_inputs
    from leaf_inputs import MissingInput

    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    try:
        built = leaf_inputs.leaf_inputs("maxed", "EXPERT")
        charts = tuple(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"))
    except (OSError, MissingInput, KeyError) as exc:
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    by_id = {c.id: c for c in built["ctx"].cards}
    if any(c not in by_id for c in (LEADER, *MEMBERS)):
        pytest.skip("the catalogue lacks the test team's card")
    ctx = dataclasses.replace(
        built["ctx"], charts=_spanning(charts, CHARTS), board_per_chart=True, refine_activation=False
    )
    pool = pr.RefinePool(ctx, workers=1)
    cache = pr.new_plan_cache(ctx, pool._by_id)
    team = Team(leader=by_id[LEADER], members=tuple(by_id[m] for m in MEMBERS))
    return ctx, pool, cache, team


def _first_of_each_context(ctx):
    from hbuilder.solver.common_board import chart_contexts

    return [idx[0] for idx in chart_contexts(ctx.charts).values()]


def test_contexts_group_the_charts_by_cast_and_singer_type(maxed):
    from hbuilder.solver.common_board import chart_contexts

    ctx, *_ = maxed
    contexts = chart_contexts(ctx.charts)
    assert sorted(i for idx in contexts.values() for i in idx) == list(range(len(ctx.charts)))
    for (singers, scope), idx in contexts.items():
        assert all(frozenset(ctx.charts[i].singers) == singers for i in idx)
        assert all((ctx.charts[i].singer_type or "") == scope for i in idx)
    assert 1 < len(contexts) < len(ctx.charts)


def test_one_stated_setup_scores_every_chart_as_the_per_context_path(maxed):
    """The per-context path, given a stated setup, assembles the same board for every context:
    the same floats chart by chart, and one board fingerprint."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    firsts = _first_of_each_context(ctx)
    boards = [
        cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[i])
        for i in firsts[:6]
    ]
    board = cb.CommonBoard.of(cb.union_nodes(boards), dict(boards[0].deal))
    assert cb.problems(ctx, team, board, pool._tree_for, pool._budget_for) == []
    ids = (LEADER, MEMBERS)
    one = cb.judge(ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, board, "expected")
    per_context = dataclasses.replace(cb.stated_context(ctx, board), board_per_chart=True)
    each = pr.evaluate(
        per_context, pool._by_id, pool._tree_for, pool._budget_for, (LEADER, MEMBERS), per_chart=True
    )
    assert one == each
    assert pr.evaluate(
        cb.stated_context(ctx, board), pool._by_id, pool._tree_for, pool._budget_for, ids
    ) == pr.chart_mean(one)
    from hbuilder.domain.board_plan import SongCast

    team_chrs = frozenset(cb._chr(c) for c in (team.leader, *team.members))
    prints = {
        pr.develop_team(
            per_context,
            team,
            pool._tree_for,
            pool._budget_for,
            ctx.charts[i],
            sings=SongCast(team_chrs & frozenset(ctx.charts[i].singers), ctx.charts[i].singer_type),
        ).board.fingerprint()
        for i in firsts
    }
    assert len(prints) == 1
    assert (
        cb.assembled(ctx, pool._by_id, pool._tree_for, pool._budget_for, team, board).fingerprint() in prints
    )


def test_a_charts_own_develop_stated_reproduces_its_score(maxed):
    """A chart's plain develop (its plan, its joint deal with the bench), stated as a common board,
    scores that chart exactly as the per-context evaluation does."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    variable = pr.evaluate(
        ctx,
        pool._by_id,
        pool._tree_for,
        pool._budget_for,
        (LEADER, MEMBERS),
        plan_cache=cache,
        per_chart=True,
    )
    for i in _first_of_each_context(ctx)[:4]:
        board = cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[i])
        (got,) = cb.judge(
            ctx,
            pool._by_id,
            pool._tree_for,
            pool._budget_for,
            (LEADER, MEMBERS),
            board,
            "expected",
            chart_indices=[i],
        )
        assert got == pytest.approx(variable[i], rel=0, abs=1e-6)


def test_problems_name_what_an_account_cannot_hold(maxed):
    from hbuilder.solver import common_board as cb

    ctx, pool, cache, team = maxed
    board = cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[0])
    assert cb.problems(ctx, team, board, pool._tree_for, pool._budget_for) == []
    deal = dict(board.deal)
    (k1, card), (k2, _other) = list(deal.items())[:2]
    twice = cb.CommonBoard.of(board.nodes, {**deal, k2: card})
    assert any("in two sockets" in p for p in cb.problems(ctx, team, twice, pool._tree_for, pool._budget_for))
    leader_chr = cb._chr(team.leader)
    team_socket = next(((c, s) for (c, s) in deal if c == leader_chr and s != "S-001"), None)
    if team_socket is not None:
        unbought = cb.CommonBoard.of(
            {**board.nodes, leader_chr: board.nodes[leader_chr] - {team_socket[1]}}, deal
        )
        found = cb.problems(ctx, team, unbought, pool._tree_for, pool._budget_for)
        assert any("not bought" in p for p in found)
    stray = cb.CommonBoard.of({**board.nodes, leader_chr: frozenset({"S-001", "Y-029"})}, {})
    assert any("not connected" in p for p in cb.problems(ctx, team, stray, pool._tree_for, pool._budget_for))
    unknown = cb.CommonBoard.of(board.nodes, {("chr-00028", "S-001"): "card-no-such"})
    assert any(
        "not a Connect card" in p for p in cb.problems(ctx, team, unknown, pool._tree_for, pool._budget_for)
    )


def test_context_shares_take_each_contexts_song_bonus_out(maxed):
    from hbuilder.solver import common_board as cb

    ctx, pool, cache, team = maxed
    board = cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[0])
    scores = cb.judge(
        ctx, pool._by_id, pool._tree_for, pool._budget_for, (LEADER, MEMBERS), board, "expected"
    )
    model = cb.assembled(ctx, pool._by_id, pool._tree_for, pool._budget_for, team, board)
    shares = cb.context_shares(ctx.charts, scores, model)
    assert sum(shares.values()) == pytest.approx(1.0)
    contexts = cb.chart_contexts(ctx.charts)
    g = {
        k: sum(scores[i] for i in idx) / (1 + min(cb.context_song_bonus(model, k), 0.1))
        for k, idx in contexts.items()
    }
    for k, share in shares.items():
        assert share == pytest.approx(g[k] / sum(g.values()))


def test_the_deals_own_song_bonus_is_the_assembled_boards(maxed):
    """`deal_song_bonus` (each context's song bonus from the deal problem, nothing assembled) is
    the song bonus the assembled board gives every context."""
    from hbuilder.domain.common_deal import solve
    from hbuilder.solver import common_board as cb

    ctx, pool, cache, team = maxed
    nodes = cb.planned_union(ctx, team, pool._tree_for, pool._budget_for, cache)
    shares = {k: len(idx) / len(ctx.charts) for k, idx in cb.chart_contexts(ctx.charts).items()}
    problem = cb.deal_problem_for(ctx, team, nodes, shares)
    result = solve(problem)
    board = cb.CommonBoard.of(nodes, result.deal)
    assert cb.problems(ctx, team, board, pool._tree_for, pool._budget_for) == []
    model = cb.assembled(ctx, pool._by_id, pool._tree_for, pool._budget_for, team, board)
    for key, y in cb.deal_song_bonus(problem, result.lifts).items():
        assert y == pytest.approx(min(cb.context_song_bonus(model, key), 0.1), abs=1e-12)


def test_by_max_a_card_is_dealt_nothing_for_an_activation_rate(maxed):
    """Every ACTIVE fires in the Max, so a higher activation rate adds nothing there: the deal by the Max
    values the nodes that raise it at zero and every other node as the deal by the expectation does,
    whichever leaf the caller holds, and its exact Max is above the other's. A memo that has dealt for
    one objective deals again for the other."""
    from hbuilder.domain.board_node_values import compile_node_recipes
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    side = (pool._by_id, pool._tree_for, pool._budget_for)
    all_fire = pr.objective_leaf(ctx, "max")
    nodes = cb.planned_union(ctx, team, pool._tree_for, pool._budget_for, cache)
    shares = cb.chart_shares(ctx.charts)
    plain, by_max = (cb.deal_problem_for(leaf, team, nodes, shares) for leaf in (ctx, all_fire))
    assert (plain.rows, plain.groups, plain.lift, plain.covered) == (
        by_max.rows,
        by_max.groups,
        by_max.lift,
        by_max.covered,
    )
    rate: dict = {}
    for chr_id in {row[0] for row in plain.rows}:
        for node, _grouping, effects in compile_node_recipes(
            ctx.node_effect_ids, ctx.skilltree["nodes"], chr_id
        ):
            rate[chr_id, node] = {e.kind for e in effects} == {"activation_rate_up"}
    lower = 0
    for i, (chr_id, _socket) in enumerate(plain.rows):
        for j, covered in enumerate(plain.covered[i]):
            raising = [n for n in covered if rate[chr_id, n]]
            if not raising:
                assert by_max.plain[i][j] == plain.plain[i][j]
            elif len(raising) == len(covered):
                assert by_max.plain[i][j] == 0.0
            lower += by_max.plain[i][j] < plain.plain[i][j]
    assert lower, "no socket reaches a node that raises the activation rate: nothing is tested"
    purchase = cb.Purchase(nodes)
    ours = cb.common_deal(ctx, *side, team, purchase, "max", passes=1)
    assert ours.board == cb.common_deal(all_fire, *side, team, purchase, "max", passes=1).board
    memo = cb.SetupMemo()
    dealt = {
        k: cb.common_deal(ctx, *side, team, purchase, k, passes=1, memo=memo) for k in ("expected", "max")
    }
    assert dealt["max"].board == ours.board != dealt["expected"].board
    other = cb.CommonBoard.of(nodes, cb.solve_deal(ctx, team, purchase, shares).deal)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    scores = cb.judge(ctx, *side, ids, other, "max")
    assert ours.mean > sum(scores) / len(scores)


def test_every_active_of_the_catalogue_is_a_score_up():
    """The deal by the Max gives an activation rate no value, which is true of an ACTIVE Score UP. One of
    another family reads its rate in the Max too: a card that brings it needs its rate valued there."""
    from pathlib import Path

    from hbuilder.domain.loader import load_cards

    cards = load_cards(Path(__file__).resolve().parents[2] / "data" / "cards.json")
    assert {s.family for c in cards for s in c.skills if s is not None and s.kind == "ACTIVE"} == {
        "conditional_score_up"
    }


def test_the_plan_caches_union_is_the_union_of_every_charts_develop(maxed):
    from hbuilder.solver import common_board as cb

    ctx, pool, cache, team = maxed
    developed = [
        cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, chart) for chart in ctx.charts
    ]
    assert cb.planned_union(ctx, team, pool._tree_for, pool._budget_for, cache) == cb.union_nodes(developed)


@pytest.mark.parametrize("boards", ["as_is", "plan"])
def test_on_the_account_a_charts_develop_stated_reproduces_its_score(boards):
    """The account basis, boards as they are or planned from the account's points (the bench as
    the account holds it, no joint deal): a chart's develop stated -- the bench keeping its own
    cards -- scores that chart as the per-context evaluation does."""
    import sys
    from pathlib import Path

    kernel = str(Path(__file__).resolve().parent / "kernel")  # `ondemand` imports `surrogate` from there
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    import ondemand

    from hbuilder.domain.team import Team
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions({"boards": boards}), "EXPERT")
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    import leaf_inputs

    charts = tuple(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"))[:CHARTS]
    ctx = dataclasses.replace(built["ctx"], charts=charts, board_per_chart=True, refine_activation=False)
    by_id = {c.id: c for c in ctx.cards}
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
    if any(c not in by_id for c in (ids[0], *ids[1])):
        pytest.skip("the account lacks the test team's card")
    team = Team(leader=by_id[ids[0]], members=tuple(by_id[m] for m in ids[1]))
    pool = pr.RefinePool(ctx, workers=1)
    cache = pr.new_plan_cache(ctx, pool._by_id)
    variable = pr.evaluate(
        ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, plan_cache=cache, per_chart=True
    )
    from hbuilder.domain.board_plan import SongCast

    team_chrs = frozenset(cb._chr(c) for c in (team.leader, *team.members))

    def mults(model):
        return {
            name: {n.node_id: n.connect_multiplier for n in b.nodes} for name, b in model.characters.items()
        }

    for i in [idx[0] for idx in cb.chart_contexts(ctx.charts).values()][:4]:
        chart = ctx.charts[i]
        board = cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, chart)
        assert cb.problems(ctx, team, board, pool._tree_for, pool._budget_for) == []
        (got,) = cb.judge(
            ctx, pool._by_id, pool._tree_for, pool._budget_for, ids, board, "expected", chart_indices=[i]
        )
        stated = mults(cb.assembled(ctx, pool._by_id, pool._tree_for, pool._budget_for, team, board))
        if ctx.board_state is not None:
            assert got == variable[i]
            continue
        # the develop's board with its cards NAMED (what a detail and an export state) is the stated
        # one exactly; the evaluation's own board names none, and on a tie of the matching (two
        # assignments of one linear value) it may hold the other one
        key = SongCast(team_chrs & frozenset(chart.singers), chart.singer_type)
        cast = SongCast(frozenset(chart.singers), chart.singer_type)
        plan, unnamed, assemble = pr._planned_board(
            ctx, team, pool._tree_for, pool._budget_for, cache, key, None, cast, {}
        )
        named = assemble(plan, [])
        assert mults(named) == stated
        if mults(unnamed) == mults(named):
            assert got == variable[i]


def test_the_test_charts_span_every_kind_of_context(maxed):
    ctx, *_ = maxed
    team_chrs = {"chr-" + c.split("-")[1] for c in (LEADER, *MEMBERS)}
    assert any(not c.singers for c in ctx.charts)
    assert any(c.singer_type == "group" for c in ctx.charts)
    assert any(c.singer_type == "solo" and team_chrs & set(c.singers) for c in ctx.charts)


def test_common_counts_never_lose_and_match_the_nearby_combinations_on_three_charts(maxed, monkeypatch):
    """On three charts: the counts served are never below the plain board's mean, and within a
    hundredth of a percent of the best combination scored exactly among the plain counts and
    every single member's drop of one (the screen orders them all, the verified best is served;
    each exact score assembles the whole bench, so the reference is kept to those)."""
    import sys
    from pathlib import Path

    from hbuilder.domain import song
    from hbuilder.domain.board_refine import cooldown_count_axes
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    # the compiled screen, as the app runs it (without it every variant is scored exactly: the
    # same choice, ~30 s here); restored after the test
    kernel = str(Path(__file__).resolve().parent / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    try:
        import cdvar

        cdvar.load()
        monkeypatch.setattr(song, "COOLDOWN_SCREEN_KERNEL", cdvar.screen)
    except Exception:  # noqa: BLE001 - no compiler: the exact screen, slower
        pass
    ctx, pool, cache, team = maxed
    three = dataclasses.replace(ctx, charts=ctx.charts[:3])
    nodes = cb.planned_union(three, team, pool._tree_for, pool._budget_for, cache)
    leaf = (three, pool._by_id, pool._tree_for, pool._budget_for)
    dealt = cb.common_deal(*leaf, team, cb.Purchase(nodes), "expected", passes=1)
    counted = cb.common_counts(*leaf, team, dealt.board, "expected")
    assert counted.mean >= dealt.mean
    assert cb.problems(three, team, counted.board, pool._tree_for, pool._budget_for) == []
    # every combination, exactly
    from hbuilder.domain.board_optimizer import BoardPlan
    from hbuilder.domain.board_plan import TeamBoardPlan

    cards = {c.id: c for c in (team.leader, *team.members)}
    per = {}
    for card in (team.leader, *team.members):
        if card.id not in per and cb._chr(card) in dealt.board.nodes:
            sel = dealt.board.nodes[cb._chr(card)]
            per[card.id] = BoardPlan(
                selected=sel, spent=pool._tree_for(card).cost_of(sel - {"S-001"}), value=0.0
            )
    axes = cooldown_count_axes(
        TeamBoardPlan(total_gain=0.0, per_character=per),
        cards,
        tree_for=pool._tree_for,
        budget_for=pool._budget_for,
        cooldown_nodes=pr._cooldown_nodes(ctx.skilltree),
        member_ids=frozenset(m.id for m in team.members),
        drops_only=True,
    )
    start = [next(k for k, (count, _s) in enumerate(states) if count == here) for _c, states, here in axes]
    best = 0.0
    nearby = [tuple(start)] + [
        tuple(k - 1 if b == a else k for b, k in enumerate(start)) for a in range(len(start)) if start[a]
    ]
    for combo in nearby:
        at = dict(dealt.board.nodes)
        for (card_id, states, _here), k in zip(axes, combo):
            at[cb._chr(cards[card_id])] = frozenset(states[k][1])
        trial = dataclasses.replace(dealt.board, nodes=at)
        best = max(best, pr.chart_mean(cb.judge(*leaf, (LEADER, MEMBERS), trial, "expected")))
    assert counted.mean >= best * (1 - 1e-4)
    # nodes a board must keep are kept: with every node kept, the plain counts stand
    kept = cb.common_counts(*leaf, team, dealt.board, "expected", keep=dict(dealt.board.nodes))
    assert kept.board == dealt.board and kept.mean == dealt.mean


def test_the_common_deal_beats_every_contexts_own_deal_on_the_same_nodes(maxed):
    """The deal made for every chart scores at least as well as any one context's own deal stated
    on the same nodes, and is a legal setup."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    nodes = cb.planned_union(ctx, team, pool._tree_for, pool._budget_for, cache)
    got = cb.common_deal(
        ctx, pool._by_id, pool._tree_for, pool._budget_for, team, cb.Purchase(nodes), "expected", passes=2
    )
    assert cb.problems(ctx, team, got.board, pool._tree_for, pool._budget_for) == []
    witness = max(
        pr.chart_mean(
            cb.judge(
                ctx,
                pool._by_id,
                pool._tree_for,
                pool._budget_for,
                (LEADER, MEMBERS),
                cb.CommonBoard(
                    nodes=nodes,
                    deal=cb.developed_board(
                        ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[i]
                    ).deal,
                ),
                "expected",
            )
        )
        for i in _first_of_each_context(ctx)[:8]
    )
    assert got.mean >= witness


@pytest.mark.parametrize("draw", [None, (0.7, 5)], ids=["one-vote", "draw"])
@pytest.mark.parametrize("objective", ["expected", "max"])
def test_one_purchase_for_every_song_is_a_setup_the_account_can_hold_and_pay(
    objective, draw, compiled_kernels, monkeypatch
):
    """`materials_plan.pool_setup` on the account within its wallet, for either objective and on a
    draw's weights too: the board is legal, its number is the judge's on it, every node is the plan's
    (nothing bought beyond it), no node the account holds is dropped by the counts (no reset beyond
    the plan's own) and the wallet pays the plan; a song's singers off the team are bought yellows.
    The cards moved for nothing are back where the account has them, at no lower a mean, and the deal's
    bisection is served only where the exact mean says so: never below the first round's own setup."""
    import sys
    from pathlib import Path

    pytest.importorskip("highspy")
    kernel = str(Path(__file__).resolve().parent / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    import leaf_inputs
    import materials_plan
    import ondemand

    from hbuilder.domain.team import Team
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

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
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    charts = tuple(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"))
    chosen = _spanning(charts, 24)
    leaf = dataclasses.replace(
        built["ctx"],
        charts=chosen,
        refine_activation=False,
        chart_draw=None if draw is None else (draw[0], tuple(k < draw[1] for k in range(len(chosen)))),
    )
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
    by_id = {c.id: c for c in leaf.cards}
    if any(c not in by_id for c in (ids[0], *ids[1])):
        pytest.skip("the account lacks the test team's card")
    pool = pr.RefinePool(leaf, workers=1)
    opts = materials_plan.judged_opts(a.plan_opts(objective), a, "EXPERT", leaf)
    side = (pool._by_id, pool._tree_for, pool._budget_for)
    cache = pr.new_plan_cache(leaf, pool._by_id)
    got = materials_plan.pool_setup(*ids, opts, leaf, *side, cache)
    if got is None:
        pytest.skip("the wallet funds no plan for the test team")
    setup, (_state, _bench, whole), _optimal = got
    team = Team(leader=by_id[ids[0]], members=tuple(by_id[m] for m in ids[1]))
    assert cb.problems(leaf, team, setup.board, *side[1:]) == []
    scores = cb.judge(leaf, *side, ids, setup.board, objective)
    assert setup.mean == pr.chart_mean(scores, pr.draw_weights(leaf)) or setup.mean == sum(scores) / len(
        scores
    )
    with monkeypatch.context() as patched:
        patched.setattr(materials_plan, "_given_back", lambda got, *_: got)
        before = materials_plan.pool_setup(*ids, opts, leaf, *side, cache)[0]
    assert (before.board.nodes, before.counts) == (setup.board.nodes, setup.counts)
    has = {
        (c, s): card
        for c, v in materials_plan._read("board_state.json").items()
        for s, card in (v.get("slots") or {}).items()
        if card
    }
    moved, moved_before = (
        sum(dict(b.deal).get(s) != has.get(s) for s in {*dict(b.deal), *has})
        for b in (setup.board, before.board)
    )
    assert moved <= moved_before and setup.mean >= before.mean
    purchase = materials_plan.plan_purchase(*ids, got[1], leaf)
    alone = cb.solve_setup(
        leaf, *side, team, purchase, objective, verify=materials_plan.PLAN_VERIFY, rounds=1
    )
    assert before.mean >= alone.mean
    real = cb.solve_deal

    def worse(ctx, team, purchase, shares, rounds=None, incumbent=None):
        dealt = real(ctx, team, purchase, shares, rounds, incumbent)
        return dealt if rounds == 1 else dealt._replace(deal={})

    with monkeypatch.context() as patched:
        patched.setattr(cb, "solve_deal", worse)
        patched.setattr(materials_plan, "_given_back", lambda got, *_: got)
        kept = materials_plan.pool_setup(*ids, opts, leaf, *side, cache)[0]
    assert (kept.board, kept.mean) == (alone.board, alone.mean)
    owned = {c: frozenset(v.get("nodes") or ()) for c, v in materials_plan._read("board_state.json").items()}
    for chr_id, nodes in setup.board.nodes.items():
        bought = frozenset(whole[chr_id]["nodes"])
        assert nodes <= bought
        assert owned.get(chr_id, frozenset()) & bought <= nodes
    import row_detail

    cost = row_detail._whole_plan_cost(whole, leaf)
    assert cost.get("available") is not True or cost["affordable"]
    team_chrs = set(setup.board.nodes)
    assert any(
        n.startswith("Y")
        for c, v in whole.items()
        if c not in team_chrs
        for n in set(v["nodes"]) - owned.get(c, frozenset())
    )


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_a_requested_node_is_bought_and_stays_on_the_served_setup(objective, compiled_kernels):
    """ "Buy if possible" on every frequency node of four members' boards, which the search of the counts
    would rather leave out: the plan buys those it can pay, the counts keep them, and so do a setup for
    every song and a Holomem Rating's (both made of `plan_purchase`). Without the request the same team
    is served without some of them, or the test proves nothing."""
    import leaf_inputs
    import materials_plan
    import ondemand

    from hbuilder.solver import parallel_refine as pr

    leader = "card-00002-5-uniq-0104-00"
    members = (
        "card-00002-5-uniq-0104-00",
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-00034-5-uniq-0027-00",
        "card-03006-5-uniq-0038-00",
    )
    frequency = ("B-013", "B-020", "B-031")
    wanted = {c: set(frequency) for c in ("chr-00019", "chr-00031", "chr-00034", "chr-03006")}
    base = {
        "level": "account",
        "bloom": "account",
        "sp_training": "account",
        "branches": "GBRY",
        "boards": "plan",
    }
    asked = {
        **base,
        "targets": [
            {"chr": c, "node": n, "mode": "buy"} for c, nodes in wanted.items() for n in sorted(nodes)
        ],
    }
    try:
        levers = {name: ondemand.parse_assumptions(raw) for name, raw in (("free", base), ("asked", asked))}
        built = ondemand.build_inputs(levers["free"], "EXPERT")
        charts = tuple(leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT"))
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    leaf = dataclasses.replace(built["ctx"], charts=_spanning(charts, 12), refine_activation=False)
    if any(c not in {x.id for x in leaf.cards} for c in (leader, *members)):
        pytest.skip("the account lacks the test team's card")
    served = {}
    with pr.RefinePool(leaf, workers=1) as pool:
        side = (pool._by_id, pool._tree_for, pool._budget_for)
        cache = pr.new_plan_cache(leaf, pool._by_id)
        for name, a in levers.items():
            opts = materials_plan.judged_opts(a.plan_opts(objective), a, "EXPERT", leaf)
            got = materials_plan.pool_setup(leader, members, opts, leaf, *side, cache)
            if got is None:
                pytest.skip("the wallet funds no plan for the test team")
            setup, planned, _optimal = got
            records = ()
            _k, rated, _data, why = materials_plan.rating_on_plan(
                (0, leader, members, planned, records, objective, opts.get("targets")), (leaf, *side, None)
            )
            assert why is None
            served[name] = (planned[2], setup.board.nodes, rated.board.nodes)
    whole, common, rating = served["asked"]
    for c, nodes in wanted.items():
        assert nodes <= set(whole[c]["nodes"]), "the plan can pay them and leaves one out"
        assert nodes <= common[c] and nodes <= rating[c]
    assert any(not nodes <= served["free"][1][c] for c, nodes in wanted.items())


def test_the_workers_solve_the_common_setup_as_this_process_does(maxed):
    """`RefinePool.batch_common` in two workers gives a team the mean and the board `solve_setup`
    gives it in this process, for either objective, asked one after the other on the same workers
    (two charts: the workers start without the compiled kernels). The quick estimate's first deal
    changes nothing of what the full solve answers from it."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    small = dataclasses.replace(ctx, charts=ctx.charts[:2])
    local = pr.RefinePool(small, workers=1)
    side = (local._by_id, local._tree_for, local._budget_for)
    here, quick = {}, {}
    for objective in ("expected", "max"):
        leaf = pr.objective_leaf(small, objective)
        fresh = pr.new_plan_cache(small, local._by_id)
        purchase = cb.Purchase(cb.planned_union(leaf, team, local._tree_for, local._budget_for, fresh))
        here[objective] = cb.solve_setup(leaf, *side, team, purchase, objective)
        quick[objective] = cb.quick_common(leaf, *side, team, fresh, (1,), objective)
    with pr.RefinePool(small, workers=2) as two:
        want = {k: [(got.mean, got.board, got.counts)] for k, got in here.items()}
        assert two.batch_common([team], "expected") == want["expected"]
        # the quick estimate of the same setup (`batch_quick`), on one chart of the two, and the full
        # solve from its deal
        estimated = two.batch_quick([team], (1,), "max")
        assert estimated == [quick["max"]]
        assert two.batch_common([team], "max", first_deals=[estimated[0][1]]) == want["max"]
        assert two.batch_quick([team], (1,), "expected") == [quick["expected"]]
    assert here["max"].mean > here["expected"].mean


@pytest.mark.parametrize("play", ["solo", "multi", "auto"])
def test_the_all_fire_leaf_is_the_judge_by_the_max(maxed, play):
    """`judge` by the Max reads each chart's expectation on the all-fire leaf: bit for bit the score
    of the run in which every ACTIVE fires at the slot order best for it (`evaluate` with MAX), the
    second figure of `both`, on every chart, on some of them and through a `SetupMemo`; and asked
    after it the expectation is the plain one."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, pool, cache, team = maxed
    cfg = dataclasses.replace(
        ctx.cfg, song_auto=play == "auto", fever_weight=1.5 if play == "multi" else ctx.cfg.fever_weight
    )
    ctx = dataclasses.replace(ctx, cfg=cfg)
    side = (pool._by_id, pool._tree_for, pool._budget_for)
    ids = (LEADER, MEMBERS)
    board = cb.developed_board(ctx, team, pool._tree_for, pool._budget_for, cache, ctx.charts[0])
    every = tuple(range(len(ctx.charts)))

    def asked(flag, indices=every):
        return pr.evaluate(cb.stated_context(ctx, board), *side, (*ids, indices, False, flag), per_chart=True)

    plain, top = asked(False), asked(pr.MAX)
    assert cb.judge(ctx, *side, ids, board, "max") == top
    assert cb.judge(ctx, *side, ids, board, "expected") == plain
    assert cb.judge(pr.objective_leaf(ctx, "max"), *side, ids, board, "max") == top
    some = [5, 2]
    assert cb.judge(ctx, *side, ids, board, "max", chart_indices=some) == [top[i] for i in some]
    both = cb.judge(ctx, *side, ids, board, "max", both=True)
    assert [m for _e, m in both] == top and [e for e, _m in both] == asked(pr.EXPECTED_AT_MAX)
    assert cb.judge(pr.objective_leaf(ctx, "max"), *side, ids, board, "max", both=True) == both
    own = cb.judge(ctx, *side, ids, board, "expected", both=True)
    assert [e for e, _m in own] == plain and [m for _e, m in own] == asked(True)
    assert any(a != b for a, b in zip(both, own)), "the two slot orders agree on every chart"
    # through the memory of one team's setups, one figure after another, the sets' charts drawn
    # from the same universe
    memo = cb.SetupMemo()
    memo.universe = {memo.kind(ctx): ctx}
    few = dataclasses.replace(ctx, charts=ctx.charts[3:6])
    for _ in range(2):
        assert cb.judge(few, *side, ids, board, "max", memo=memo) == top[3:6]
        assert cb.judge(few, *side, ids, board, "expected", memo=memo) == plain[3:6]
        assert cb.judge(few, *side, ids, board, "max", both=True, memo=memo) == both[3:6]


def test_the_counts_screen_reads_the_all_fire_leaf(maxed, monkeypatch):
    """The screen of the frequency counts by Max reads the all-fire leaf: the compiled
    estimate of a board's own counts is its Max, and each member's drop of one is its own board's
    Max, to the screen's error."""
    import sys
    from pathlib import Path

    from hbuilder.domain import song
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    kernel = str(Path(__file__).resolve().parent / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    cdvar = pytest.importorskip("cdvar")
    try:
        cdvar.load()
    except Exception as exc:  # noqa: BLE001 - no compiler
        pytest.skip(f"no compiled screen: {exc!r}")
    monkeypatch.delenv(song.COOLDOWN_SCREEN_KERNEL_ENV, raising=False)
    ctx, pool, cache, team = maxed
    leaf = pr.objective_leaf(dataclasses.replace(ctx, charts=ctx.charts[:2]), "max")
    side = (pool._by_id, pool._tree_for, pool._budget_for)
    purchase = cb.Purchase(cb.planned_union(leaf, team, pool._tree_for, pool._budget_for, cache))
    dealt = cb.common_deal(leaf, *side, team, purchase, "max", passes=1)

    def screened(compiled, leaf=leaf):
        monkeypatch.setattr(song, "COOLDOWN_SCREEN_KERNEL", cdvar.screen if compiled else None)
        return cb.common_counts(leaf, *side, team, dealt.board, "max", plain_mean=dealt.mean)

    got, exact = screened(True), screened(False)
    assert got.mean >= dealt.mean
    want = dict((counts, total) for total, counts in exact.screened)
    shared = [(total, want[counts]) for total, counts in got.screened if counts in want]
    assert shared
    for estimate, true in shared:
        assert estimate == pytest.approx(true, rel=1e-3)
    # the objective's leaf, whichever one the caller holds
    held = screened(True, leaf=pr.objective_leaf(leaf, "expected"))
    assert held.screened == got.screened and held.mean == got.mean


def test_a_common_rows_detail_needs_its_common_board():
    """A detail asked for a row served on its common setup (`refine` "common") without the row's
    `common_board` is refused: it would score another board than the row's number was taken on.
    With one, or for any other row, the request stands."""
    from hbweb import basis
    from hbweb import search as routes

    body = {"song": "m0099", "difficulty": "EXPERT", "cards": [LEADER, *MEMBERS], "refine": "common"}
    with pytest.raises(basis.HttpError) as refused:
        routes.row_request(body)
    assert refused.value.code == 400 and "common_board" in refused.value.obj["error"]
    board = {"team": {"chr-00028": {"nodes": [], "slots": {}}}, "bench_slots": {}, "counts": {}}
    assert routes.row_request({**body, "common_board": board})["common"] == board
    assert routes.row_request({**body, "refine": False})["common"] is None


def test_the_workers_rating_setup_is_this_process_answer(maxed):
    """`RefinePool.batch_rating` in two workers gives a team the setup `solve_rating` gives in
    this process: the same value, board and per-chart scores (two songs, a record on one of
    them: the workers start without the compiled kernels)."""
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    ctx, _pool, _cache, team = maxed
    songs = {}
    for chart in ctx.charts:
        songs.setdefault(chart.music_id, chart)
    small = dataclasses.replace(ctx, charts=tuple(songs.values())[:2])
    current = {small.charts[0].music_id: 10_000}
    local = pr.RefinePool(small, workers=1)
    here = cb.solve_rating(
        small,
        local._by_id,
        local._tree_for,
        local._budget_for,
        team,
        pr.new_plan_cache(small, local._by_id),
        current,
        True,
    )
    assert here.subsets == 0 and here.solved == 3  # both songs, and each alone
    with pr.RefinePool(small, workers=2) as two:
        (there,) = two.batch_rating([team], current, True)
    assert (there.value, there.board, there.counts) == (here.value, here.board, here.counts)
    assert (there.expected, there.maxima, there.played) == (here.expected, here.maxima, here.played)
    assert there.subsets == here.subsets


def test_a_max_ranked_rows_detail_carries_its_objective():
    """A row of a search ranked by Max is planned for the Max: its detail request says so, and the
    plan it opens on is that one; any other value is the expectation's."""
    from hbweb import search as routes

    body = {"song": "m0099", "difficulty": "EXPERT", "cards": [LEADER, *MEMBERS]}
    assert routes.row_request(body)["objective"] == "expected"
    assert routes.row_request({**body, "objective": "max"})["objective"] == "max"
    assert routes.row_request({**body, "objective": "rating"})["objective"] == "expected"
