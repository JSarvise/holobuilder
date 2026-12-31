"""A Highlight team on one setup for every song of the pool.

The song of a Highlight Live is drawn after the team is set, so what the player prepares is one
purchase on the Holomem Boards, one card in every Connect socket and one slot order; only the
difficulty is picked once the song is known. `plan_pool` makes that setup for one team, with In
general's own pieces on the pool's charts and the draw's weights (`RefineContext.chart_draw`):

1. the captured boards, one purchase within the wallet (`materials_plan.pool_setup`), or
   one set of developed boards (`common_board.solve_setup`), as the request specifies.
   For Event Song Score without FEVER, each candidate deal and set of counts is valued at
   the common slot order and eligible chart per song that it would actually play. The rows shown
   on developed boards then try the Connect deals the score of the draw itself prefers;
2. the slot order and the chart of each song with the highest mean of the draw there (`settle`).

A row ranked by Max has it made for the Max (every ACTIVE fires): the purchase within the wallet,
the deal and counts, the slot order and each song's chart, its expectation read at that order.
Developed boards (no wallet) take their nodes, deal and counts for the Max too; captured boards
stay as they are.

Every figure is the team's exact score on that one setup, so the row's value is the weighted sum of
its songs', and a detail or a `.hbteam` scores the setup the row carries."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import chart_check

from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    from hbuilder.domain.scoring_config import ScoringConfig
    from hbuilder.domain.song_chart import SongChart
    from hbuilder.domain.team import Team
    from hbuilder.solver.common_board import CommonBoard


class Scorer:
    """One team on one assembled board (`cfg.board`): its score on any chart, at its best slot order or
    at a given one. The team is prepared once for every chart."""

    def __init__(self, team: Team, cfg: ScoringConfig) -> None:
        from hbuilder.domain.song import overall_power_for  # noqa: PLC0415

        self.team, self.cfg = team, cfg
        self.members = tuple(team.members)
        self.power = (
            overall_power_for(self.members, team.leader, cfg) if cfg.song_absolute_deck_power else None
        )
        self.setup: dict = {}

    def score(self, chart: SongChart, order: Sequence[str] | None = None) -> Any:
        from hbuilder.domain.song import score_song_detailed  # noqa: PLC0415

        return score_song_detailed(
            self.members,
            (self.team.leader,),
            chart,
            self.cfg,
            deck_power=self.power,
            auto=self.cfg.song_auto,
            team_setup=self.setup,
            only_order=order,
        )[0]


@dataclasses.dataclass(frozen=True)
class Settled:
    """One board played on the whole pool: the slot order, the chart of each song (indices into the
    leaf's charts), the draw's mean there and, in Multi Live, the mean without the fever weight and
    the one if every ACTIVE fires. `both`: each song with another chart, `(song, its own chart's score,
    its other chart's)` at that order.

    Settled for the Max (`settle(by_max=True)`): `mean`, `scores`, `both` and `top` are the Max (every
    ACTIVE fires) and `expected` is the expectation at the same order and charts."""

    order: tuple[str, ...]
    played: tuple[int, ...]
    mean: float
    solo: float | None = None
    top: float | None = None
    scores: tuple[float, ...] = ()
    both: tuple[tuple[int, float, float], ...] = ()
    expected: float | None = None


def settle(
    leaf: Any, team: Team, board: Any, count: int, other_at: chart_check.Others, by_max: bool = False
) -> Settled:
    """The slot order and the chart of each of the pool's `count` songs with the highest mean of the draw
    on `board` (an assembled `BoardModel`). `other_at`: the songs' other charts (song index -> chart
    indices). Every slot order is tried, each song at whichever of its charts is worth most at it.
    `by_max`: the order and the charts with the highest mean of the Max (every ACTIVE fires), the
    expectation read there."""
    from hbuilder.domain.song_rank import score_team_ceiling, score_team_orders  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights  # noqa: PLC0415

    cfg = dataclasses.replace(leaf.cfg, board=board)
    asked = [*range(count), *chart_check.others_of(other_at)]
    ranked = dataclasses.replace(cfg, active_all_fire=True) if by_max else cfg
    held: dict = {}  # the team prepared once for every chart
    totals = {k: score_team_orders(team, leaf.charts[k], ranked, team_setup=held) for k in asked}
    weights = draw_weights(leaf, range(count))  # the draw picks the song before its difficulty
    best: Settled | None = None
    for order in totals[asked[0]]:
        value = {k: totals[k][order] for k in asked}
        played = chart_check.best_charts(count, other_at, value)
        mean = chart_mean([value[k] for k in played], weights)
        if best is None or mean > best.mean:
            pairs = chart_check.own_and_other(other_at, value, played)
            both = tuple((k, *pair) for k, pair in pairs.items())
            best = Settled(order, played, mean, scores=tuple(value[k] for k in played), both=both)
    assert best is not None
    if by_max:
        charts = [leaf.charts[k] for k in best.played]
        scorer = Scorer(team, cfg)
        expected = chart_mean([scorer.score(c, best.order).total_score for c in charts], weights)
        best = dataclasses.replace(best, top=best.mean, expected=expected)
        if not cfg.fever_weight:
            return best
        plain = Scorer(team, dataclasses.replace(cfg, fever_weight=0.0))
        return dataclasses.replace(
            best, solo=chart_mean([plain.score(c, best.order).total_score for c in charts], weights)
        )
    if not cfg.fever_weight:
        return best
    charts = [leaf.charts[k] for k in best.played]
    plain = Scorer(team, dataclasses.replace(cfg, fever_weight=0.0))
    tops = [score_team_ceiling(team, c, cfg, best.order, deck_power=plain.power) for c in charts]
    return dataclasses.replace(
        best,
        solo=chart_mean([plain.score(c, best.order).total_score for c in charts], weights),
        top=chart_mean(tops, weights),
    )


def plan_pool(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, plan options, the charts the search played (one a song), the songs'
    other charts (song index -> chart indices), judge boards at one order, the objective the row is ranked
    by[, generation])` -> `(index, the row's mean or None, its setup (`common_board.payload`, with its slot
    `order` and `plan_optimal`) or None, reason, Settled or None)`. Worker and one-worker pool as
    `materials_plan.plan_and_score`. Plan options request a constrained purchase, made for the row's
    objective, and may ask for its second plan (`materials_plan.second_plan`); None uses the leaf's
    captured boards or its boards developed on their available points, whose second plan is the same
    boards on the Connect deal the draw's own score prefers (`connect_exact.pool_deal`).
    The setup, its slot order and each song's chart are chosen for the objective: by the Max, the
    figures are the Max (`settle(by_max=True)`)."""
    index, leader_id, member_ids, opts, played, other_at, common_order, objective, *rest = item
    try:
        import connect_exact  # noqa: PLC0415
        import materials_plan  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415
        from hbuilder.solver import common_board as cb  # noqa: PLC0415
        from hbuilder.solver.parallel_refine import chart_mean, draw_weights, objective_leaf  # noqa: PLC0415

        objective = obj.parse(objective)
        first = None
        if opts is not None and set(opts) == {"first"}:
            first, opts = opts["first"], None
        if opts is not None and obj.received(obj.CONNECT, obj.of(opts)) != objective:
            raise ValueError("a pool's setup is planned for the objective its row is ranked by")
        everything, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, None, materials_plan.CANCELLED, None
        team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
        leaf = cb.on_charts(everything, played)
        alternatives = dict(other_at)
        judged: list[tuple[CommonBoard, Settled]] = []

        def play(board: CommonBoard) -> Settled:
            for tried, result in judged:
                if tried == board:
                    return result
            model = cb.assembled(everything, by_id, tree_for, budget_for, team, board)
            result = settle(everything, team, model, len(played), alternatives, by_max=objective.by_max)
            judged.append((board, result))
            return result

        def scores(board: CommonBoard) -> tuple[float, ...]:
            return play(board).scores

        cache = materials_plan._plan_cache_of(everything, by_id, local)
        if opts is not None:
            got = materials_plan.pool_setup(
                leader_id,
                member_ids,
                opts,
                leaf,
                by_id,
                tree_for,
                budget_for,
                cache,
                should_stop=should_stop,
                score_board=scores if common_order else None,
            )
            if got is None:
                return index, None, None, materials_plan.UNFUNDED, None
            setup, planned, optimal = got
            board = setup.board
            team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
            bench_nodes = {c: frozenset(v["nodes"]) for c, v in planned[2].items() if c not in team_chrs}
            data = cb.payload(board, setup.counts, bench_nodes)
            data["plan_optimal"] = optimal
        elif first is not None:
            value, data = first
            weights = draw_weights(everything, range(len(played)))
            dealt = (
                connect_exact.pool_deal(
                    leaf,
                    tree_for,
                    budget_for,
                    team,
                    cb.from_payload(data),
                    objective,
                    lambda each: chart_mean(each, weights),
                )
                if leaf.board_state is None
                else None
            )
            if dealt is None or play(dealt).mean <= value:
                return index, None, None, None, None
            board = dealt
            data = cb.payload(board, tuple(data["counts"].items()))
        elif leaf.board_state is not None:
            made_on = objective_leaf(leaf, objective)
            board = cb.developed_board(
                made_on, team, tree_for, budget_for, cache, leaf.charts[0], sings=False
            )
            data = cb.payload(board)
        else:
            nodes = cb.planned_union(objective_leaf(leaf, objective), team, tree_for, budget_for, cache)
            setup = cb.solve_setup(
                objective_leaf(leaf, objective),
                by_id,
                tree_for,
                budget_for,
                team,
                cb.Purchase(nodes),
                objective,
                score_board=scores if common_order else None,
            )
            board = setup.board
            data = cb.payload(board, setup.counts)
        settled = play(board)
        data["order"] = list(settled.order)
        if not materials_plan.better_than_first(opts or {}, settled.mean, data):
            return index, None, None, None, None
        return index, settled.mean, data, None, settled
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row note, not a dead search
        return index, None, None, f"{type(exc).__name__}: {exc}", None
