"""Score one team on one chart: the per-song figure every web route reports.

`score_team_on_chart` is the per-song number (the same call the ranking leaf makes),
`score_team_orders` its value at every slot order, `score_team_notes` its note-by-note
breakdown and `score_team_ceiling` the run score if every ACTIVE fires at a given order.
"Expected" is exact: the ACTIVE roll is an exact expectation (`song._ratio_at`) and the
SPECIAL term is deterministic.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import replace

from hbuilder.domain.scoring_config import ScoringConfig
from hbuilder.domain.song import (
    OverallPower,
    SongChart,
    SongScore,
    overall_power_for,
    score_song_detailed,
)
from hbuilder.domain.team import Team

__all__ = [
    "score_team_on_chart",
    "score_team_notes",
    "score_team_orders",
    "score_team_ceiling",
]


def _score_one(team: Team, chart: SongChart, cfg: ScoringConfig) -> SongScore:
    """`score_song_detailed` for a team whose leader is already fixed.

    Every per-song ranking path (one chart, across charts, serial, parallel) funnels
    through here, so this is the one place that reads `cfg.song_absolute_deck_power`.

    The Overall Power is recomputed per (team, chart) although it does not depend on the
    chart (about +8 % per score): `score_teams_on_chart` replaces the board per team and
    Overall Power includes the board's power, so a cache keyed by team alone would be
    wrong. Cache by (team, board) if it ever matters."""
    deck_power = (
        overall_power_for(tuple(team.members), team.leader, cfg) if cfg.song_absolute_deck_power else None
    )
    scores = score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg,
        deck_power=deck_power,
        # the AUTO judgement column (`cfg.song_auto` explains the combo half)
        auto=cfg.song_auto,
    )
    return scores[0]


def score_team_on_chart(team: Team, chart: SongChart, cfg: ScoringConfig) -> SongScore:
    """The per-song figure for a (leader, members) team on `cfg`'s board.

    Public name for `_score_one`, for callers outside the ranking paths (the web detail
    routes), so a detail view gets the number the row was ranked by. Calling
    `score_song_detailed` bare (on the modelled stat pool) scores about 1 % lower."""
    return _score_one(team, chart, cfg)


def score_team_at_order(
    team: Team,
    chart: SongChart,
    cfg: ScoringConfig,
    member_order: Sequence[str],
    *,
    deck_power: OverallPower | None = None,
    team_setup: dict | None = None,
) -> float:
    """The expected score of `team` played at `member_order` on `cfg`'s board.

    For the figures of a setup chosen under another objective: a Multi row's slot order is
    the best for `S + w x F`, and its plain score must be read at that same order, not at
    the order best for `S` alone. One walk of that order (`score_song_detailed(only_order=)`);
    where it cannot be walked alone, the order's total among the 120, the same figure.
    `deck_power` / `team_setup`: `score_team_ceiling`'s (the setup is read for `team.members`
    itself, the tuple it was made for)."""
    order = tuple(member_order)
    if deck_power is None and cfg.song_absolute_deck_power:
        deck_power = overall_power_for(tuple(team.members), team.leader, cfg)
    one = score_song_detailed(
        team.members,
        (team.leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=cfg.song_auto,
        team_setup=team_setup,
        only_order=order,
    )
    if one and tuple(one[0].member_order) == order and one[0].total_score != float("-inf"):
        return float(one[0].total_score)
    totals: dict = {}
    score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=cfg.song_auto,
        order_totals=totals,
    )
    return float(totals[(team.leader.id, order)])


def score_team_notes(team: Team, chart: SongChart, cfg: ScoringConfig) -> tuple[SongScore, list]:
    """`score_team_on_chart` and its note-by-note breakdown at the best slot order
    (`song.NoteRow`s, `score_song_detailed(note_rows=)`): the same deck power and AUTO
    premise, so the rows' `expected_value`s add up to the row's `total_score` exactly (in
    Multi Live plus `fever_weight / 1.5` x the rows' `fever_bonus`). It walks the 120 orders in
    Python: for an export, not a search."""
    deck_power = (
        overall_power_for(tuple(team.members), team.leader, cfg) if cfg.song_absolute_deck_power else None
    )
    rows: dict = {}
    (score,) = score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=cfg.song_auto,
        note_rows=rows,
    )
    return score, rows[team.leader.id]


def score_team_orders(
    team: Team,
    chart: SongChart,
    cfg: ScoringConfig,
    *,
    team_setup: dict | None = None,
) -> dict[tuple[str, ...], float]:
    """The team's total on `chart` at every slot order, `{member_order: total}`, on the
    same terms as `score_team_on_chart` (whose total is the max). Used to select a common
    order over several songs.

    The orders come in `itertools.permutations` order of `team.members`' ids, the order the
    walk tries them in, so a caller that keeps the first maximum breaks a tie as the scorer
    does. The walk records them in another order when a tie splits the orders among
    outcomes (a count-limited support, a PASSIVE Activation Rate UP). `team_setup`:
    `score_song_detailed`'s, for a caller that scores the team on several charts with one `cfg` and
    one `team.members` tuple; the Overall Power of the last `team` is kept in it too."""
    held = None if team_setup is None else team_setup.get(("power", id(cfg)))
    if held is not None and held[0] is cfg and held[1] is team:
        deck_power = held[2]
    else:
        deck_power = (
            overall_power_for(tuple(team.members), team.leader, cfg) if cfg.song_absolute_deck_power else None
        )
        if team_setup is not None:
            team_setup["power", id(cfg)] = (cfg, team, deck_power)
    got: dict = {}
    score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=cfg.song_auto,
        order_totals=got,
        team_setup=team_setup,
    )
    leader_id = team.leader.id
    return {order: got[leader_id, order] for order in itertools.permutations(c.id for c in team.members)}


def score_team_ceiling(
    team: Team,
    chart: SongChart,
    cfg: ScoringConfig,
    member_order: Sequence[str],
    *,
    deck_power: OverallPower | None = None,
    team_setup: dict | None = None,
) -> float:
    """The run score if every ACTIVE fires, at `member_order` (the order the row plays):
    the top of that row's own run-score law.

    It is the all-fire walk of that one order (`score_song_detailed(only_order=)`): the
    best order for the all-fire case can differ from the row's (SPECIAL cues land on other
    members) and would report a ceiling the row cannot reach. `deck_power`: the team's
    Overall Power on `cfg`'s board when the caller holds it (the all-fire switch moves only
    the skills' chances, not the power); `team_setup`: `score_song_detailed`'s. When the one
    order cannot be walked alone, the all-fire expectation rebuilt at the row's order (`run_expected_total`) gives the same figure."""
    from hbuilder.domain.song_distribution import run_expected_total  # noqa: PLC0415

    cfg_max = replace(cfg, active_all_fire=True)
    order = tuple(member_order)
    if deck_power is None and cfg.song_absolute_deck_power:
        deck_power = overall_power_for(tuple(team.members), team.leader, cfg_max)
    forced = score_song_detailed(
        tuple(team.members),
        (team.leader,),
        chart,
        cfg_max,
        deck_power=deck_power,
        auto=cfg.song_auto,
        team_setup=team_setup,
        only_order=order,
    )
    if forced and tuple(forced[0].member_order) == order and forced[0].total_score != float("-inf"):
        return forced[0].total_score
    free = _score_one(team, chart, cfg_max)
    if tuple(free.member_order) == tuple(member_order):
        return free.total_score
    return run_expected_total(tuple(team.members), team.leader, chart, cfg_max, member_order, free.deck_power)
