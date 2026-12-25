"""A board for a row ranked by the Max values its nodes and its Connect cards as the Max does: every
ACTIVE fires, so a raised activation chance pays nothing (`board_plan.all_fire_recipes`). The two
objectives' plans live side by side in one process, and in one store shared by several, and
neither is ever served to the other (`PlanCache.valued`, `parallel_refine.plans_for`).

Real dumps (skilltree, master, charts, catalogue); skips when they are absent."""

from __future__ import annotations

import dataclasses
import itertools

import pytest
from test_max_boards import _maxed

SONG = "m0342"
OBJECTIVES = ("expected", "max")


@pytest.fixture(scope="module")
def one(compiled_kernels):
    built, team = _maxed(SONG)
    return built["ctx"], team


def _rate_nodes(ctx) -> frozenset[str]:
    return frozenset(
        n
        for n, meta in ctx.skilltree["nodes"].items()
        if ((meta or {}).get("e") or {}).get("t") == "Act.Prob"
    )


def _answers(ctx, pool, team, cache, objective, refine) -> tuple:
    """Everything a row of `objective` reads off the plans: its figures, and its detail's board."""
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    side = (pool._tree_for, pool._budget_for)
    ids = (team.leader.id, tuple(m.id for m in team.members))
    flag = pr.BOTH_MAX if objective == "max" else "both"
    leaf = pr.objective_leaf(ctx, objective)
    shown = pr.develop_team(
        ctx, team, *side, ctx.charts[0], plan_cache=cache, refine=refine, objective=objective
    )
    if refine == pr.COUNTS:  # chosen on the score of the leaf they are asked on, one figure
        pair = (pr.evaluate(leaf, pool._by_id, *side, (*ids, None, refine), plan_cache=cache),) * 2
        cfg = dataclasses.replace(leaf.cfg, board=shown.board)
        assert score_team_on_chart(team, ctx.charts[0], cfg).total_score == pair[0]
    else:
        pair = pr.evaluate(ctx, pool._by_id, *side, (*ids, None, refine, flag), plan_cache=cache)
    nodes = {c: tuple(sorted(p.selected)) for c, p in shown.plan.per_character.items()}
    deal = tuple(sorted((p.chr, p.socket, p.card) for p in shown.sockets if p.card))
    union = cb.planned_union(leaf, team, *side, cache)
    return pair, nodes, deal, {c: tuple(sorted(n)) for c, n in union.items()}


@pytest.mark.parametrize("refine", [False, True, 2, "counts"])
def test_both_objectives_in_one_process_and_one_store_answer_as_each_alone(one, tmp_path, refine):
    """In any order, on one plan cache or on several over one store: what each objective gets is
    what it gets on a cache no one else has used."""
    from hbuilder.solver import parallel_refine as pr

    ctx, team = one
    ctx = dataclasses.replace(ctx, board_per_chart=True)
    with pr.RefinePool(ctx, workers=1) as pool:
        alone = {
            o: _answers(ctx, pool, team, pr.new_plan_cache(ctx, pool._by_id), o, refine) for o in OBJECTIVES
        }
        assert alone["max"][0][1] > alone["expected"][0][1]
        assert alone["max"][1:3] != alone["expected"][1:3]
        stored = dataclasses.replace(ctx, plan_store=str(tmp_path))
        for order in itertools.permutations(OBJECTIVES):
            cache = pr.new_plan_cache(stored, pool._by_id)
            for o in (*order, *order):
                assert _answers(stored, pool, team, cache, o, refine) == alone[o]
        # a cache that starts on the Max's leaf, over the same store
        leaf = pr.objective_leaf(stored, "max")
        cache = pr.new_plan_cache(leaf, pool._by_id)
        assert cache.all_fire and cache.valued(False).valued(True) is cache
        (_same, top), *board = _answers(leaf, pool, team, cache, "max", refine)
        assert [top, *board] == [alone["max"][0][1], *alone["max"][1:]]
        # handed over as it is, a row by the expectation still gets its own plans, and the Max's after
        assert _answers(stored, pool, team, cache, "expected", refine) == alone["expected"]
        assert _answers(stored, pool, team, cache, "max", refine) == alone["max"]


def test_the_max_pays_no_activation_chance_and_the_expectation_does(one):
    """The values the two objectives read a board's nodes at differ in the nodes that raise an
    activation chance, and in no other."""
    from hbuilder.domain.board_plan import node_values_from_recipes
    from hbuilder.solver import parallel_refine as pr

    ctx, team = one
    rate = _rate_nodes(ctx)
    assert rate
    with pr.RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        chr_id = "chr-" + team.leader.id.split("-")[1]
        plain, top = (
            node_values_from_recipes(
                c.recipes_for(chr_id, ctx.node_effect_ids, ctx.skilltree),
                is_leader=True,
                own_card=team.leader,
                member_cards=team.members,
                bonus_permil=c.bonus_permil,
                overall_power=c.overall_power,
                k_constant=c.k_constant,
                active_pool_rate=c.active_pool_rate,
            )
            for c in (cache, cache.valued(True))
        )
    apart = {n for n in plain if plain[n] != top.get(n)}
    assert apart and apart <= rate
    assert all(not top.get(n) and plain[n] > 0.0 for n in apart)


def test_the_singers_boards_are_one_for_both_objectives(one):
    """A holomem off the team fires no ACTIVE: her board is planned once."""
    from hbuilder.domain.board_plan import _SINGER_BENCH
    from hbuilder.solver import parallel_refine as pr

    ctx, team = one
    ctx = dataclasses.replace(ctx, plan_singer_bench=True)
    with pr.RefinePool(ctx, workers=1) as pool:
        cache = pr.new_plan_cache(ctx, pool._by_id)
        side = (pool._tree_for, pool._budget_for)
        for o in OBJECTIVES:
            pr.develop_team(ctx, team, *side, ctx.charts[0], plan_cache=cache, refine=False, objective=o)
        mine = [k for k, hit in _SINGER_BENCH.items() if hit[1] in (cache, cache._other)]
        assert len(mine) <= 1
        pr.forget_context(ctx, cache.valued(True))
        assert not [k for k, hit in _SINGER_BENCH.items() if hit[1] is cache]


def test_a_highlight_board_made_in_the_detail_is_refined_on_what_its_row_is_ranked_by(one, monkeypatch):
    """`pool_detail` of a row that carries no setup: the activation nodes of the pool's one board are
    chosen on the Max for a row ranked by it, on the expectation for any other."""
    import row_detail

    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.solver import parallel_refine as pr

    _ctx, team = one
    seen: list = []
    refine = pr.develop_refined_team

    def watched(of, cfg, score, **kw):
        got = refine(of, cfg, score, **kw)
        seen.append((score(got[0].board), got[0].board))
        return got

    monkeypatch.setattr(pr, "develop_refined_team", watched)
    songs = [SONG, "m0365"]
    ids = (team.leader.id, [m.id for m in team.members])
    for objective in OBJECTIVES:
        seen.clear()
        view = row_detail.pool_detail("maxed", songs, "EXPERT", *ids, objective=objective)
        ((value, board),) = seen
        cfg = dataclasses.replace(
            row_detail._leaf_inputs("maxed", SONG, "EXPERT", None, None)["ctx"].cfg,
            board=board,
            active_all_fire=objective == "max",
        )
        _songs, by_music = row_detail._pool_songs(songs, "EXPERT", None)
        want = [score_team_on_chart(team, by_music[m], cfg).total_score for m in songs]
        assert value == pytest.approx(sum(want) / len(want), abs=1e-6)
        assert view["song_max" if objective == "max" else "song_est"] > 0
