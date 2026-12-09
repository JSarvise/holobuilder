""" "In general" — the best team over many songs: the charts a search ranks on
(`two_stage.chart_sample`) and the leaf it stands on, one pool scoring a
chosen subset of its charts with the board rebuilt per song
(`RefineContext.board_per_chart`, `RefinePool.batch_score(chart_indices=)`).

The synthetic test holds the sample to its shape; the real-data tests hold the
leaf to `==` against single-song contexts."""

from __future__ import annotations

import random
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
for extra in (HERE, HERE / "kernel"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="no gcc to build the screen")

import two_stage  # noqa: E402


def test_chart_sample_is_proportional_spread_and_deterministic():
    charts = (
        [
            SimpleNamespace(music_id=f"s{i:03d}", singer_type="solo", notes=[0] * (300 + 7 * i))
            for i in range(158)
        ]
        + [
            SimpleNamespace(music_id=f"g{i:03d}", singer_type="group", notes=[0] * (400 + 11 * i))
            for i in range(43)
        ]
        + [SimpleNamespace(music_id=f"n{i:03d}", singer_type=None, notes=[0] * (200 + i)) for i in range(14)]
    )
    random.Random(3).shuffle(charts)
    sample = two_stage.chart_sample(charts, 16)
    kinds = [c.singer_type for c in sample]
    assert len(sample) == len({c.music_id for c in sample}) == 16
    assert (kinds.count("solo"), kinds.count("group"), kinds.count(None)) == (12, 3, 1)
    solo = sorted(len(c.notes) for c in sample if c.singer_type == "solo")
    assert solo[0] < 300 + 7 * 20 and solo[-1] > 300 + 7 * 137  # both ends of the range
    again = list(charts)
    random.Random(4).shuffle(again)
    assert [c.music_id for c in two_stage.chart_sample(again, 16)] == [c.music_id for c in sample]
    assert two_stage.chart_sample(charts[:5], 16) == charts[:5]  # nothing to sample


def test_one_pool_scores_a_chosen_song_exactly_as_that_songs_own_context_does():
    """`batch_score(chart_indices=)` on a many-chart context with the board
    rebuilt per song, against a context holding just that chart; and the
    many-chart mean against the mean of the single-song scores."""
    import argparse
    import dataclasses

    repo = HERE.parents[1]
    refresh_dir = repo / "tools" / "refresh"
    if str(refresh_dir) not in sys.path:
        sys.path.insert(0, str(refresh_dir))
    try:
        import leaf_inputs

        built = leaf_inputs.build_maxed(
            argparse.Namespace(song="m0334", budget=453, uptime="finite", platform="mobile"),
            leaf_inputs.PROXIES["nonsinger"],
        )
        library = leaf_inputs.load_charts(str(leaf_inputs.CHARTS_PATH))
        charts = tuple(c for c in (library.get(m) for m in ("m0334", "m0144", "m0001")) if c)
    except Exception as exc:  # noqa: BLE001 - no dumps on this machine
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    if len(charts) != 3:
        pytest.skip("the three charts this test uses are not all in the library")
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    reps, proxy = built["reps"], built["proxy"]
    rng = random.Random(7)
    singer = next(c for c in reps if "chr-" + c.id.split("-")[1] in charts[0].singers)
    teams = []
    while len(teams) < 24:
        picked = rng.sample(reps, 5)
        if len({c.member for c in picked}) == 5:
            teams.append(Team(leader=rng.choice([proxy, singer, picked[0]]), members=tuple(picked)))
    assert any(t.leader is singer for t in teams)  # a leader in a different singer context per song
    many = pr.RefinePool(dataclasses.replace(built["ctx"], charts=charts, board_per_chart=True), workers=1)
    alone = [
        pr.RefinePool(dataclasses.replace(built["ctx"], charts=(chart,)), workers=1).batch_score(teams)
        for chart in charts
    ]
    for k in range(3):
        assert many.batch_score(teams, chart_indices=(k,)) == alone[k]
    means = [(alone[0][t] + alone[1][t] + alone[2][t]) / 3 for t in range(len(teams))]
    assert many.batch_score(teams) == means
    assert many.batch_score(teams, chart_indices=(0, 1, 2)) == means
    # without the flag the same context is the plain across objective: one board, sings=False
    old = pr.RefinePool(dataclasses.replace(built["ctx"], charts=charts), workers=1).batch_score(teams)
    assert old != means


def test_per_chart_scores_are_the_charts_own_and_average_to_the_batch_score():
    """`batch_score_per_chart`: each chart's score, in chart order, the same floats
    a one-chart selection gives, and their mean is exactly `batch_score`'s."""
    import argparse
    import dataclasses

    repo = HERE.parents[1]
    refresh_dir = repo / "tools" / "refresh"
    if str(refresh_dir) not in sys.path:
        sys.path.insert(0, str(refresh_dir))
    try:
        import leaf_inputs

        built = leaf_inputs.build_maxed(
            argparse.Namespace(song="m0334", budget=453, uptime="finite", platform="mobile"),
            leaf_inputs.PROXIES["nonsinger"],
        )
        library = leaf_inputs.load_charts(str(leaf_inputs.CHARTS_PATH))
        charts = tuple(c for c in (library.get(m) for m in ("m0334", "m0144", "m0001")) if c)
    except Exception as exc:  # noqa: BLE001 - no dumps on this machine
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    if len(charts) != 3:
        pytest.skip("the three charts this test uses are not all in the library")
    from hbuilder.domain.team import Team
    from hbuilder.solver import parallel_refine as pr

    reps = built["reps"]
    rng = random.Random(11)
    teams = []
    while len(teams) < 12:
        picked = rng.sample(reps, 6)
        if len({c.member for c in picked}) == 6:
            teams.append(Team(leader=picked[0], members=tuple(picked[1:])))
    ctx = dataclasses.replace(built["ctx"], charts=charts, board_per_chart=True)
    one = pr.RefinePool(ctx, workers=1)
    per = one.batch_score_per_chart(teams)
    assert [len(v) for v in per] == [3] * len(teams)
    for k in range(3):
        assert [v[k] for v in per] == one.batch_score(teams, chart_indices=(k,))
    assert [sum(v) / 3 for v in per] == one.batch_score(teams)
    with pr.RefinePool(ctx, workers=2) as two:  # the worker path: the same floats
        assert two.batch_score_per_chart(teams) == per
