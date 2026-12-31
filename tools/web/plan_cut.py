"""How many of a search's teams get their boards planned: one rule (`Cut`), and its figures for each mode."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from typing import Any


@dataclasses.dataclass(frozen=True)
class Cut:
    """The best `first` teams; the ones below them that are within a share `within` of the last one's value,
    at most `spare` (None: any number); and the best `singers` more that are led by a singer of the song."""

    first: int
    within: float = 0.0
    spare: int | None = 0
    singers: int = 0

    def rows(self, rows: int) -> Cut:
        """This cut for a caller that asks for `rows` rows: that many first ones at least."""
        return dataclasses.replace(self, first=max(self.first, rows))

    @property
    def most(self) -> int:
        """The most teams it takes, the singer-led ones aside, where `spare` is a number."""
        return self.first + (self.spare or 0)

    def pick(
        self,
        ranked: Sequence,
        value: Callable[[Any], float] = float,
        sings: Callable[[Any], bool] | None = None,
        bar: float | None = None,
    ) -> list[int]:
        """The positions in `ranked` (best first by `value`) of the teams it takes. `bar`: the value
        `within` is a share of, where it is not the last of the `first`."""
        got = list(range(min(self.first, len(ranked))))
        below = range(len(got), len(ranked))
        if self.spare != 0 and (got or bar is not None):
            bar = value(ranked[got[-1]]) if bar is None else bar
            floor = bar - self.within * abs(bar)
            got += [k for k in below if value(ranked[k]) >= floor][: self.spare]
        if sings is not None:
            got += [k for k in below if k not in got and sings(ranked[k])][: self.singers]
        return got


# Teams a search ranked, planned within the materials: Score, Event, a Highlight pool by Max and a Rating on
# one board. The singer-led ones are planned wherever the quick plan put them: the exact plan buys the
# singer's own song-score nodes, which the quick plan values badly (a singer-led team can sit at the leaf's
# #190 and re-plan +8 % to the served #4)
SEARCHED = Cut(24, singers=4)
# ... and the teams beside those, in the order of their cheap value (`search_steps.Beside`): the ones above are
# the best by an order that is not the plans', and one in six of the best 20 plans is of a team below them.
# Where the team screen proposed the teams, the cheap value is their own order and close to the plans': no
# search of ten missed any of its best 20 within this share of the 24th
BESIDE_SCREENED = Cut(24, 0.003, 20)
# ... and where a search found them (by the expected score, or under a reset cap), so many of those it passed
# over, whatever they are worth: what a plan adds to the cheap value moves by several percent there
BESIDE_SEARCHED = Cut(6)
# The rows an event search hands on for refinement and ranking (`Cut.rows`): at least the most rows the page
# shows (20), whatever number of rows it asks for. The refinement and a ranking by Max reorder them, so a
# head cut to the rows shown would make a shorter list another answer, not the first rows of a longer one; a
# longer list (the API's `top` up to 50) refines the rows it asks for. And singer-led rows below them, twice
# those a plan is made for
SEARCH_HEAD = Cut(20, singers=8)
# In general, one purchase for every song: more than `SEARCHED`. The order of the full re-score is not the served one: of the
# ten best rows by the expectation one entered 35th, of the seven best by the Max one 35th; 24 teams lose up
# to 1.4 % at the seventh row by the Max, and 96 change no row above those
GENERAL = Cut(36)
# Teams of the team screen, beside the rows asked for (`Cut.rows`). Within the materials: the screen buys each
# board at one price, so its order of teams a few tenths of a percent apart is not the order of their plans.
# The share decides, and the number only bounds the work: over 352 charts of 30 holomems, five in its place
# plans one team in twenty less and has two third rows worse
SCREENED = Cut(0, 0.005, 12)
# ... this many at least where its order and the served one part more: on boards that are not re-planned
# (the maxed account), played on their best boards
# (`ondemand.Engine._max_boards`), and by the expected score (a Rating)
SCREENED_MORE = Cut(12)
# A caller that reads only its best rows of one song (`Cut.rows`), when the teams come from a search: before
# any plan, a SCREENING plan for every candidate (the first purchase of its own plan:
# `materials_plan.opening_opts`), and a plan for those this near the last row by it
PROVISIONAL = Cut(0, 0.02, None)
# The rows that get the second plan of a setup for several charts (`materials_plan.second_plan`): as many as
# a page shows unless asked for more, and those close to the last of them by their first plan. A request
# does not say how many of its rows are drawn: it asks for the most a page can. A second plan lifts every
# team of a search alike: the distance between two of them moves by less than this, but where a first plan
# was left short of the others (one team of 205). Where many teams are that close, the best twelve alone:
# each one more is a whole purchase the search waits for. A fixed number, never the workers', so that a
# request has one answer on any machine
SECOND = Cut(5, 0.005, 7)
# Refined teams of one song, refined again over every combination of the members' activation-frequency node
# counts (level 2, `board_refine.refine_cooldown_counts`, ~0.5 s a team): two members each dropping a
# frequency node can gain where either drop alone loses, which move-by-move refinement never reaches. The
# ones near the best: its gain on 16 top teams of four songs is 0-1.26 %, hence the share
COUNTED = Cut(0, 0.015, 32)
# ... and every row served (`Cut.rows`) with every team below the last one that can pass it: level 2 gains up
# to ~1.4 % on rows far below the best, so a row served at level 1 shows less than its board is worth and in
# another place, beside rows served at their best. On 14 searches (EXPERT and HARD, account and maxed) 2 % is
# the smallest share that serves the same 50, 20 and 5 rows as level 2 for every refined team; 3 % keeps
# room, and for 50 rows reaches nearly every refined team anyway
COUNTED_ROWS = Cut(0, 0.03, None)


def counted_rows(values: Sequence[float], rows: int, own: int | None = None) -> list[int]:
    """The positions of the refined `values` that get level 2: those near the best (`COUNTED`), then the
    others the best `rows` are served from (`COUNTED_ROWS`), best first. One pass is enough: level 2 only
    raises a value, so the last row served after it is no lower and a team below the floor stays below every
    row served. `own`: the first `own` are a search's own teams and the rest extras: its own are chosen among
    themselves, so that each of them gets level 2 whenever it would without the extras, and the extras
    among all."""
    order = sorted(range(len(values)), key=lambda k: (-float(values[k]), k))
    head = [k for k in order if own is None or k < own]
    beside = [k for k in order if k not in head]

    def value(k: int) -> float:
        return float(values[k])

    near = [
        ks[i]
        for ks, best in ((head, head), (beside, order))
        if ks
        for i in COUNTED.pick(ks, value, bar=value(best[0]))
    ]
    served = {ks[i] for ks in (head, order) for i in COUNTED_ROWS.rows(rows).pick(ks, value)}
    return near + [k for k in order if k in served.difference(near)]
