"""`common_board.rating_setup`: ONE setup for a holomem's rating, on synthetic setups whose
scores are given. The rating sees only the best three songs above their records, so the setup
with the highest sum of scores can lose to one that wins on fewer songs; every set of up to three
songs is solved and the answer is the best of them, exactly rated."""

from __future__ import annotations

import itertools

from hbuilder.domain import rating
from hbuilder.solver.common_board import CommonBoard, played_charts, rating_setup

U = rating.RATING_DENOMINATOR


def _board(name: str) -> CommonBoard:
    return CommonBoard.of({"chr-00001": (name,)}, {})


def _setups(scores: dict[str, tuple[float, ...]]):
    """`rate` over named setups: each one's per-chart scores (expected = Max here)."""
    boards = {name: _board(name) for name in scores}

    def rate(board):
        (name,) = board.nodes["chr-00001"]
        return scores[name], scores[name]

    return boards, rate


def _value(scores, music_ids, current):
    played = played_charts(scores, music_ids)
    songs = list(dict.fromkeys(music_ids))
    return rating.merged_value([scores[played[m]] for m in songs], songs, current)


def test_a_record_makes_the_highest_sum_lose_and_the_subset_finds_the_better_setup():
    """With a record of 20 on song a (units of 5000), the setup with the highest sum (10, 4, 4)
    rates 28 and one with a lower sum (1, 8, 8) rates 36. Each song alone favours another setup
    (9 on b, 9 on c, both rating 29): only the set {b, c} finds the 36."""
    music = ("a", "b", "c")
    scores = {
        "sum": (10 * U, 4 * U, 4 * U),
        "bc": (1 * U, 8 * U, 8 * U),
        "b": (0.0, 9 * U, 0.0),
        "c": (0.0, 0.0, 9 * U),
        "a": (10 * U, 0.0, 0.0),
    }
    boards, rate = _setups(scores)
    by_charts = {
        (0, 1, 2): "sum",
        (0,): "a",
        (1,): "b",
        (2,): "c",
        (1, 2): "bc",
        (0, 1): "sum",
        (0, 2): "sum",
    }
    asked = []

    def solve(charts):
        asked.append(charts)
        return boards[by_charts[charts]], ()

    current = {"a": 20}
    got = rating_setup(music, current, False, solve, rate)
    assert got.board == boards["bc"]
    assert rating.merged_rating(got.value) == 36
    assert rating.merged_rating(_value(scores["sum"], music, current)) == 28
    # every song, each song alone and the three pairs: each solved once
    assert sorted(asked) == [(0,), (0, 1), (0, 1, 2), (0, 2), (1,), (1, 2), (2,)]
    assert (got.solved, got.rated, got.subsets) == (7, 7, 3)
    # the answer is the best of every set enumerated
    best = max(
        _value(scores[by_charts[c]], music, current)
        for k in (1, 2, 3)
        for c in itertools.combinations(range(3), k)
    )
    assert got.value == best


def test_a_start_is_kept_on_an_equal_value_and_a_song_is_played_at_its_best_chart():
    """A start setup is rated first and kept when nothing rates higher; a song with two charts
    (its difficulties) counts the one that scores more on the setup, and is solved there."""
    music = ("a", "a", "b")  # song a: two charts
    scores = {"start": (3 * U, 5 * U, 4 * U), "other": (3 * U, 5 * U, 4 * U)}
    boards, rate = _setups(scores)
    asked = []

    def solve(charts):
        asked.append(charts)
        return boards["other"], ()

    got = rating_setup(music, {}, True, solve, rate, start=[(boards["start"], ())])
    assert got.board == boards["start"]
    assert got.played == {"a": 1, "b": 2}
    # every song solved at the chart the start plays it at; the chart it does not is never asked
    assert all(0 not in c for c in asked) and (1, 2) in asked and (1,) in asked and (2,) in asked


def test_the_served_value_is_the_best_of_every_set_on_random_setups():
    """Random setups and records, one setup per set of songs: the value served is the highest
    `merged_value` among the setup of every song and of every set of up to three songs, and so
    never below any set's own term (the new ratings of the set on its setup plus the best
    records off it)."""
    import random

    rng = random.Random(7)
    for _trial in range(300):
        n = rng.randint(2, 7)
        music = tuple(f"m{i}" for i in range(n))
        table: dict[tuple[int, ...], tuple[float, ...]] = {}
        for k in range(1, n + 1):
            for c in itertools.combinations(range(n), k):
                table[c] = tuple(rng.uniform(5, 30) * U for _ in range(n))
        names = {c: "-".join(map(str, c)) for c in table}
        scores = {names[c]: v for c, v in table.items()}
        boards, rate = _setups(scores)
        current = {f"m{i}": rng.randint(0, 25) for i in range(n) if rng.random() < 0.5}
        current.update({"other": rng.randint(0, 25)})  # a record on a song not searched

        def solve(charts, boards=boards, names=names):
            return boards[names[charts]], ()

        got = rating_setup(music, current, False, solve, rate)
        candidates = [v for c, v in table.items() if len(c) <= 3 or len(c) == n]
        assert got.value == max(_value(v, music, current) for v in candidates), (n, current)
        served = rating.merged_rating(got.value)
        for c, v in table.items():
            if len(c) > 3:
                continue
            off = sorted((r for m, r in current.items() if m not in {music[i] for i in c}), reverse=True)
            assert served >= sum(rating.song_rating(v[i]) for i in c) + sum(off[: 3 - len(c)])
