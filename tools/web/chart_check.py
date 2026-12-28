"""A song's other chart: is HARD worth playing instead of EXPERT (`ChartLibrary.contender`)?

An EXPERT with many slide points pays each note less, so the song's HARD can be worth more to the
same player. Every goal that searches one song asks it the same way, after its own answer: its #1
team is valued on the other chart (the probe), only a probe near enough earns that chart a full
search, and the other chart's #1 is the better of that search's #1 and the probed team.
`try_other` is that walk; a goal brings the figure it ranks by (Expected, Max, the MULTI SCORE
contribution, the event's value, the rating's Max or Expected) and the searches.

Two kinds of answer use it differently. Where ONE song is searched (Score, Event), the page has two
whole answers to show: a higher figure is always told (`better`), the page changes to the other chart
by itself only from `CHART_MIN_GAIN`, a smaller gain is offered as an estimate, and either way the
picked chart is one click away. Where songs are ADDED UP into one objective (a Holomem Rating, In
general, a Highlight pool), each song counts at whichever chart is worth more, whatever the gain: a
minimum there would leave part of the objective out. `CHART_MIN_GAIN` never enters those.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# The page shows the other chart's teams by itself from a gain of 1/200 (+0.5 %): our HARD/EXPERT
# ratios agree with a user's simulated sheet to a correlation of 0.90, so a smaller gain is within
# the model's error and not worth an unfamiliar chart by default. Compared on the figures
# themselves (a quotient minus one can round a gain of exactly 0.5 % below).
CHART_MIN_GAIN_PARTS = 200
CHART_MIN_GAIN = 1.0 / CHART_MIN_GAIN_PARTS
# A full search on the other chart found its own #1 up to this much above the picked chart's #1
# scored there (0 on 21 of 30 songs, 1.85 % at most): a probe below CHART_PROBE_GATE cannot beat
# the picked chart, so its full search is skipped.
CHART_SEARCH_GAP = 0.0185
CHART_PROBE_GATE = 1.0 / (1.0 + CHART_SEARCH_GAP)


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


def reaches(first: float, probe: float) -> bool:
    """Whether a full search from this probe can still beat the picked chart's figure."""
    return probe >= CHART_PROBE_GATE * first


def worth_scoring(other_at: Mapping[int, int], values: Sequence[Mapping[int, float]]) -> dict[int, int]:
    """Of a pool's songs with another chart (`other_at`: chart index -> its other chart's), the ones it
    is worth scoring every team on: some team of `values` (one `{chart index: figure}` each, the search's
    best) comes within `reaches` there. A screen, with the probe's own gap: it never chooses a chart."""
    return {
        song: other
        for song, other in other_at.items()
        if any(reaches(value[song], value[other]) for value in values)
    }


def best_charts(count: int, other_at: Mapping[int, int], value: Mapping[int, float]) -> tuple[int, ...]:
    """The chart ONE team plays each of a pool's `count` songs at: its own (0 .. `count` - 1), or its other
    one when the team is worth more there (`value`: the team's exact figure on each chart). The mean over
    the pool adds the songs up, so each is settled on its own; a tie keeps the song's own chart."""
    return tuple(
        other_at[song] if song in other_at and value[other_at[song]] > value[song] else song
        for song in range(count)
    )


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
