"""A song's other charts: is HARD, or in Multi Live an easier one, worth playing instead of EXPERT
(`ChartLibrary.contenders`)?

An EXPERT with many slide points pays each note less, so the song's HARD can be worth more to the
same player; the fever section can hold a larger share of an EASY or a NORMAL. Every goal that
searches one song asks it the same way, after its own answer: with several other charts, its
first teams are scored on them all as their boards are developed (`quick_figures`) and the chart
worth most to one of them is tried; the #1 team is valued there as a search serves it (the probe),
only a probe near enough earns that chart a full search, and the chart's #1 is the better of that
search's #1 and the probed team.
`try_other` is that walk; a goal brings the figure it ranks by (Expected, Max, the MULTI SCORE
contribution, the event's value, the rating's Max or Expected) and the searches. `reaches` is the one
rule of what is near enough, with the gap of the goal that asks (`*_GAP`).

Two kinds of answer use it differently. Where ONE song is searched (Score, Event), the page has two
whole answers to show: a higher figure is always told (`better`), the page changes to the other chart
by itself only from `CHART_MIN_GAIN`, a smaller gain is offered as an estimate, and either way the
picked chart is one click away. Where songs are ADDED UP into one objective (a Holomem Rating, In
general, a Highlight pool), each song counts at whichever chart is worth more, whatever the gain: a
minimum there would leave part of the objective out. `CHART_MIN_GAIN` never enters those.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# The page shows the other chart's teams by itself from a gain of 1/200 (+0.5 %): our HARD/EXPERT
# ratios agree with a user's simulated sheet to a correlation of 0.90, so a smaller gain is within
# the model's error and not worth an unfamiliar chart by default. Compared on the figures
# themselves (a quotient minus one can round a gain of exactly 0.5 % below).
CHART_MIN_GAIN_PARTS = 200
CHART_MIN_GAIN = 1.0 / CHART_MIN_GAIN_PARTS
# How far the other chart's #1 can be above what stands for it before its search (`reaches`).
# A full search there found its own #1 up to this much above the picked chart's #1 scored there (0 on
# 21 of 30 songs, 1.85 % at most)
CHART_SEARCH_GAP = 0.0185
# A Holomem Rating by the Max. Over 72 (holomem, song) pairs (57 maxed, 15 of them drawn at random, and
# 15 on the account) the best HARD team seen beat the probe by at most 1.10 %, and leaving any one song
# out of the measure misses no HARD win; the full search runs on 7 of the 57 maxed and 3 of the 15
# account songs
RATING_MAX_GAP = 0.0125
# Both charts looked at by the team screen (`Engine.screen`), with no probe: the other one's best there,
# corrected by what the picked chart's #1 was served at over its own. The screen's order of two charts
# of one song is that good
SCREENED_GAP = 0.008


def wins(first: float, other: float) -> bool:
    """Whether the other chart's figure is at least `CHART_MIN_GAIN` above the picked chart's."""
    return CHART_MIN_GAIN_PARTS * (other - first) >= first


def gained(first: float, other: float) -> dict:
    """A check's verdict on two figures: `gain` (for the page; the rest is decided on the figures
    themselves), `better`, `wins` (a one-song page shows the other chart by itself) and `estimate` (a
    gain under `CHART_MIN_GAIN`: within the model's error, and said so)."""
    better = other > first
    return {
        "gain": other / first - 1.0 if first else 0.0,
        "better": better,
        "wins": better and wins(first, other),
        "estimate": better and not wins(first, other),
    }


def reaches(first: float, probe: float | None, gap: float = CHART_SEARCH_GAP) -> bool:
    """Whether the other chart, `probe` standing for it, can still beat `first`: the picked chart's
    figure, or the border of its rating. No probe earns nothing."""
    return probe is not None and probe * (1.0 + gap) >= first


# The teams of an answer that say which of a song's other charts to try. The #1 alone names the wrong one of
# two that come within 1 % of each other (1 song in 260); with 3 teams or more none was
QUICK_TEAMS = 8


def quick_figures(
    ctx: Any,
    teams: Sequence[Any],
    charts: Sequence[Any],
    by_max: bool,
    worth: Callable[[int, float], float] = lambda _team, score: score,
) -> list[float]:
    """The best figure of `teams` on each of `charts` (one song's), on the boards the leaf `ctx` develops,
    scored here and now: which chart the song is worth most at. `worth(k, score)`: what `teams[k]` ranks
    by at that score, where a list is not ranked by the score itself (an event's bonus is each team's own).
    Its error against what a search serves a team at is shared by the charts, up to about 1 % between two
    of them, and it costs about a tenth of a second, where a probe plans a team's boards on one chart."""
    from hbuilder.solver.parallel_refine import RefinePool  # noqa: PLC0415

    with RefinePool(dataclasses.replace(ctx, charts=tuple(charts)), workers=1) as pool:
        table = pool.batch_score_per_chart(teams, ceiling=by_max, max_order=by_max)
    return [max(worth(k, score) for k, score in enumerate(scores)) for scores in zip(*table)]


# the other charts of a pool's songs: chart index -> its other charts' indices
Others = Mapping[int, Sequence[int]]


def others_of(other_at: Others) -> list[int]:
    """Every other chart of `other_at`, in index order."""
    return sorted(other for others in other_at.values() for other in others)


def worth_scoring(other_at: Others, values: Sequence[Mapping[int, float]]) -> dict[int, tuple[int, ...]]:
    """Of the other charts of a pool's songs, the ones it is worth scoring every team on: some team of
    `values` (one `{chart index: figure}` each, the search's best) comes within `reaches` there. A screen,
    with the probe's own gap: it never chooses a chart."""
    near = {
        song: tuple(o for o in others if any(reaches(value[song], value[o]) for value in values))
        for song, others in other_at.items()
    }
    return {song: others for song, others in near.items() if others}


def best_charts(count: int, other_at: Others, value: Mapping[int, float]) -> tuple[int, ...]:
    """The chart ONE team plays each of a pool's `count` songs at: its own (0 .. `count` - 1), or the other
    one the team is worth most at, when that is more (`value`: the team's exact figure on each chart). The
    mean over the pool adds the songs up, so each is settled on its own; a tie keeps the song's own chart."""
    return tuple(max((song, *other_at.get(song, ())), key=value.__getitem__) for song in range(count))


def own_and_other(
    other_at: Others, value: Mapping[int, float], played: Sequence[int]
) -> dict[int, tuple[float, float]]:
    """`{song: (the team's figure on its own chart, its figure on another)}` of the songs of `other_at`: on
    the other chart the team plays the song at (`played`, one chart a song), or the best of them where it
    plays its own."""
    return {
        song: (float(value[song]), float(max(value[o] for o in others if played[song] in (song, o))))
        for song, others in sorted(other_at.items())
    }


@dataclass
class Tried:
    """What `try_other` found on the other chart."""

    probe: float | None = None  # the picked chart's #1 team there
    searched: bool = False
    payload: Any = None  # the full search's answer
    rows: list = field(default_factory=list)  # its teams, best first, the probed team among them
    promoted: Mapping | None = None  # the probed team's row, when it beats the search's #1


def try_other(
    *,
    probe: Callable[[], tuple[float | None, Any]],
    reaches: Callable[[float], bool],
    search: Callable[[], tuple[Any, Sequence]],
    pinned: Callable[[], Any],
    value: Callable[[Any], float | None],
    team: Callable[[Any], Any],
    order: Callable[[Any], Any] | None = None,
) -> Tried:
    """The picked chart's #1 team on the other chart, then that chart's own search.

    `probe()` -> `(the team's figure there, its row or None)`; `reaches(figure)`: whether it earns
    the full search; `search()` -> `(answer, rows best first)`; `pinned()` -> the probed team's row
    from a search pinned to it (asked only when the probe has none and beats the search's #1);
    `value(row)`: the figure rows are ranked by; `team(row)`: what identifies its team. A search is
    not a ceiling (it can settle below a team already scored), so the probed team goes first when
    it is worth more. `order(row)`: the sort key of what the player gets, where that is not `value` (an
    event's whole points): the probed team's row then joins the search's rows and all of them go in that
    order, highest first; `value` still decides what is worth a search."""
    figure, row = probe()
    out = Tried(probe=figure)
    if figure is None or not reaches(figure):
        return out
    out.payload, rows = search()
    out.searched, out.rows = True, list(rows)
    if order is not None:
        row = row or pinned()
        if row:
            # the search's own row of the team stays unless the probe's is worth more
            held = next((r for r in out.rows if team(r) == team(row)), None)
            if held is None or order(row) > order(held):
                out.promoted = row
                out.rows = [row, *(r for r in out.rows if r is not held)]
        out.rows.sort(key=order, reverse=True)
        return out
    best = value(out.rows[0]) if out.rows else None
    if best is None or figure > best:
        row = row or pinned()
        if row:
            out.promoted = row
            out.rows = [row, *(r for r in out.rows if team(r) != team(row))]
    return out
