"""The account planner's Oracle scores the chart its song id names: a bare music id is the
song's EXPERT chart, `"<music>/HARD"` its HARD chart (read from `charts_all.json`). A HARD
run's plan valued on EXPERT notes buys the wrong Act levels and nodes.

    python -m pytest tools/refresh/test_tree_optimise_chart.py
"""

from __future__ import annotations

import pytest
import tree_optimise as to

from hbuilder import paths


def _needs_dumps():
    for name in ("charts.json", "charts_all.json", "skilltree.json", "card_caps.json"):
        if not (paths.DUMPS / name).exists():
            pytest.skip(f"needs dumps/{name}")


def test_a_song_id_with_its_difficulty_reads_that_chart():
    _needs_dumps()
    hard = to.Oracle(pool_size=1, song="m0365/HARD", scenario="account", quiet=True)
    expert = to.Oracle(pool_size=1, song="m0365", scenario="account", quiet=True)
    assert (hard._chart.music_id, hard._chart.difficulty) == ("m0365", "HARD")
    assert (expert._chart.music_id, expert._chart.difficulty) == ("m0365", "EXPERT")
    assert len(hard._chart.notes) < len(expert._chart.notes)


def test_an_unknown_chart_is_a_named_refusal():
    _needs_dumps()
    with pytest.raises(to.MissingInput, match="no EASYISH chart"):
        to.Oracle(pool_size=1, song="m0365/EASYISH", scenario="account", quiet=True)


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_a_pool_is_the_weighted_sum_of_its_songs_through_the_batch_or_the_scorer(monkeypatch, objective):
    """A pool's score is the shares' sum of each song's own, the same float through the exact board
    score batch and through the scorer alone, on the boards as they are and bare."""
    _needs_dumps()
    import sys

    kernel = str(paths.WEB_DIR / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    pytest.importorskip("score_batch")
    pool = [("m0365/HARD", 0.5), ("m0365", 0.3), ("m0342", 0.2)]
    oracle = to.Oracle(
        pool_size=1, song=None, scenario="account", quiet=True, pool_songs=pool, objective=objective
    )
    team = (
        "card-00002-5-uniq-0104-00",
        (
            "card-00002-5-uniq-0104-00",
            "card-00019-5-uniq-0108-00",
            "card-00031-5-uniq-0105-00",
            "card-00034-5-uniq-0027-00",
            "card-03006-5-uniq-0038-00",
        ),
    )
    if any(c not in oracle._by_id for c in (team[0], *team[1])):
        pytest.skip("the catalogue lacks the test team's card")
    owned = to._load(to.DUMPS / "board_state.json")
    chrs = {m["chr"] for m in oracle.skilltree["members"]}
    states = [
        oracle.state_from({c: sorted(v.get("nodes") or ["S-001"]) for c, v in owned.items() if c in chrs}),
        oracle.state_from({c: ["S-001"] for c in owned if c in chrs}),
    ]
    for state in states:
        monkeypatch.setattr(to, "SCORE_BATCH", "check")  # raises where the two differ
        got = oracle.score_team(*team, state)
        monkeypatch.setattr(to, "SCORE_BATCH", "")
        alone = oracle.score_team(*team, state)
        each = sum(share * oracle.for_song(song, ()).score_team(*team, state) for song, share in pool)
        assert got == alone == pytest.approx(each, rel=1e-12)
