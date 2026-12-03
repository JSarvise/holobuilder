"""A Highlight team within the account's materials: ONE setup for every song of the pool.

The song of a Highlight Live is drawn after the team is set, so what the player prepares is one
purchase on the Holomem Boards, one card in every Connect socket and one slot order; only the
difficulty is picked once the song is known. `plan_pool` makes that setup for one team, with In
general's own pieces on the pool's charts and the draw's weights (`RefineContext.chart_draw`):

1. one purchase valued on the pool, played as one setup (`materials_plan.pool_setup`);
2. the slot order and the chart of each song with the highest mean of the draw there (`settle`).

Every figure is the team's exact score on that one setup, so the row's value is the weighted sum of
its songs', and a detail or a `.hbteam` scores the setup the row carries."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import chart_check

from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    from hbuilder.domain.scoring_config import ScoringConfig
    from hbuilder.domain.song_chart import SongChart
    from hbuilder.domain.team import Team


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
    the one if every ACTIVE fires."""

    order: tuple[str, ...]
    played: tuple[int, ...]
    mean: float
    solo: float | None = None
    top: float | None = None


def settle(leaf: Any, team: Team, board: Any, count: int, other_at: Mapping[int, int]) -> Settled:
    """The slot order and the chart of each of the pool's `count` songs with the highest mean of the draw
    on `board` (an assembled `BoardModel`). `other_at`: the songs' other charts (song index -> chart
    index). Every slot order is tried, each song at whichever of its charts is worth more at it."""
    from hbuilder.domain.song_rank import score_team_ceiling, score_team_orders  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import chart_mean, draw_weights  # noqa: PLC0415

    cfg = dataclasses.replace(leaf.cfg, board=board)
    asked = [*range(count), *sorted(other_at.values())]
    totals = {k: score_team_orders(team, leaf.charts[k], cfg) for k in asked}
    best: Settled | None = None
    for order in totals[asked[0]]:
        value = {k: totals[k][order] for k in asked}
        played = chart_check.best_charts(count, other_at, value)
        mean = chart_mean([value[k] for k in played], draw_weights(leaf, played))
        if best is None or mean > best.mean:
            best = Settled(order, played, mean)
    assert best is not None
    if not cfg.fever_weight:
        return best
    weights = draw_weights(leaf, best.played)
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
    other charts (song index -> chart index)[, generation])` -> `(index, Settled or None, the row's setup
    (`common_board.payload`, with its slot `order` and `plan_optimal`) or None, reason)`. Worker and
    one-worker pool as `materials_plan.plan_and_score`."""
    index, leader_id, member_ids, opts, played, other_at, *rest = item
    try:
        import materials_plan  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415
        from hbuilder.solver import common_board as cb  # noqa: PLC0415

        if obj.received(obj.CONNECT, obj.of(opts)).by_max:
            raise ValueError("a pool is ranked by its mean: one setup for it is planned for the expectation")
        everything, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, None, "the search was cancelled"
        got = materials_plan.pool_setup(
            leader_id,
            member_ids,
            opts,
            cb.on_charts(everything, played),
            by_id,
            tree_for,
            budget_for,
            materials_plan._plan_cache_of(everything, by_id, local),
            should_stop=should_stop,
        )
        if got is None:
            return index, None, None, "the wallet cannot fund a plan for this team"
        setup, planned, optimal = got
        team = Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids))
        model = cb.assembled(everything, by_id, tree_for, budget_for, team, setup.board)
        settled = settle(everything, team, model, len(played), dict(other_at))
        team_chrs = {"chr-" + c.split("-")[1] for c in (leader_id, *member_ids)}
        bench_nodes = {c: frozenset(v["nodes"]) for c, v in planned[2].items() if c not in team_chrs}
        data = cb.payload(setup.board, setup.counts, bench_nodes)
        data.update(order=list(settled.order), plan_optimal=optimal)
        return index, settled, data, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - one team failing is a row note, not a dead search
        return index, None, None, f"{type(exc).__name__}: {exc}"
