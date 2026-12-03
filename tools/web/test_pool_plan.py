"""A Highlight row on the whole pool (`pool_board`, `row_detail.pool_detail`): ONE board and ONE set of
Connect cards play whatever song is drawn, so the plan and the cards are valued over the
pool, not on one of its songs.

What the planner is told of the pool is checked on fakes (no account data). Its Oracle over a pool is
checked on the real account, and SKIPS when it is absent.
Read-only (test_no_writes.py)."""

from __future__ import annotations

import pytest


def test_the_planners_oracle_scores_a_pool_as_the_shares_sum_of_its_songs():
    """`tree_optimise.Oracle(pool_songs=...)`: one team under one board is worth the shares'
    sum of its score on each pool song, so a node's value is its value over the pool."""
    pytest.importorskip("highspy")
    import board_plan_solver as bps
    import tree_optimise as to

    assert bps.pool_shares(None) == ()
    assert bps.pool_shares(
        [
            {"music_id": "m0002", "share": 0.25, "slope": 1.0},
            {"music_id": "m0001", "share": 0.75},
            {"music_id": "m0003", "share": 0.0},
            {"singers": ["chr-00001"], "singer_type": "solo", "slope": 2.0},
        ]
    ) == (("m0001", 0.75), ("m0002", 0.25))
    if not (to.DUMPS / "charts.json").exists() or not (to.DUMPS / "board_state.json").exists():
        pytest.skip("dumps/ not on this checkout")
    probe = to.Oracle(pool_size=1, scenario="account", quiet=True, uptime_model="finite")
    songs = ["m0034", "m0156"]  # a solo song and a group song
    team: list = []
    for card in probe.pool:  # six cards of six holomems
        if all(card.id.split("-")[1] != held.split("-")[1] for held in team):
            team.append(card.id)
        if len(team) == 6:
            break
    if len(team) < 6:
        pytest.skip("the account owns cards of fewer than six holomems")
    state = probe._board_state()
    try:
        single = [
            to.Oracle(pool_size=1, scenario="account", quiet=True, uptime_model="finite", song=m).score_team(
                team[0], team[1:], state
            )
            for m in songs
        ]
    except to.MissingInput:
        pytest.skip("the charts of the probe songs are not on disk")
    pooled = to.Oracle(
        pool_size=1,
        scenario="account",
        quiet=True,
        uptime_model="finite",
        song=songs[0],
        pool_songs=((songs[0], 0.25), (songs[1], 0.75)),
    ).score_team(team[0], team[1:], state)
    assert pooled == pytest.approx(0.25 * single[0] + 0.75 * single[1])
    assert single[0] != single[1]
