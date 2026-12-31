"""What the best teams of a search of one song go through until they are served, the same for the Score goal
(`ondemand.Engine`) and the event's (`event_mode`): which are refined, which are planned, their plans, their
best boards, their Max and the teams a climb adds.

A ranking is `(value, *team)` rows, best first, `team` whatever the goal names its teams by: Score a leader
index and a set, the event a row's position. `Goal` says what that is and what the goal ranks a score by."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable, Collection, Hashable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import joint_search
import materials_plan
import plan_cut

from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    from plan_cut import Cut

# The refined teams a search serves its ranking from, every one refined, in refined order (~0.04 s a team).
# Refining only a few near the best would serve the rest at plain values beside refined ones (refinement
# gains 0-3.3 %, mean ~0.5 %; plain teams ranked in the 50s-70s can refine into the top 10)
REFINE_HEAD = 100
# Boards planned within the account's own materials: the teams planned (`plan_cut.SEARCHED`; 20 rows shown,
# plus room for a team the wallet cannot plan) are chosen from this many of the search's best, re-ranked
# first with the activation refinement: the plain leaf orders them badly against the exact plan (Spearman
# ~0.37 on a song's best 96; 0.71 refined, 3 s), since the plan's cooldown staircase adds +2.1 % on
# average and up to +7.5 % depending on the team
REPLAN_SCREEN = 96
# By the Max every team served is on the board of the highest Max among its three (`best_boards`), and the rows
# are ranked by it. A team the plain Max ranks low can top the list on its best board (m0459 maxed: 4,818,851
# from a team ranked by its plain develop below the expected search's best, 4,807,812). The best 100 of the
# plain order get their best boards, not only the ones served: a team the plain Max puts 52nd-57th can top the
# list on its board (5 of 21 #1s lost across repeats and filters, maxed)
MAX_BOARDS_HEAD = 100
# The members of a team beside its leader
TEAM_MEMBERS = 5
# The most rows a page lists
SHOWN_ROWS = 20
# By Max the search also climbs (`joint_search.climb`, on the search's own value) from its best
# SERVED_CLIMB rows, and the teams it finds above the last row shown join the rows as extras: the
# #1 can sit one swap away, never proposed (20 of 25 #1s that fell below the best known team
# reached it, none lower)
SERVED_CLIMB = 3
# A search of one song, by Score or for the event, on boards not re-planned also serves EXTRA teams beside its
# own: those served before for the same request, for it under other pins (filters) that meet its own, and for it
# on the song's other chart (the best team on EXPERT is a strong one on HARD). The search settles in one region,
# and a pin the #1 meets, a repeat or the other chart can send it to another where the #1 is never proposed
# (m0459 by Max, maxed: 0.57 % below it). The extras never steer it, so every team it alone would serve is still
# served at the same value, and they are worked out beside its head (refined, or given their best boards), not
# in its place: no row can be lower than the search alone serves. The newest SERVED_HELD requests are kept
SERVED_HELD = 512
# The refinement levels of a team's board: the plain develop, the activation nodes for the song, and those
# with the frequency counts
LEVELS = (False, True, 2)


class ServedTeams:
    """The teams (leader id, member ids) the newest requests of one song served, for the next ones' extras.

    `request`: what a request's values depend on but its pins and the chart's difficulty, its basis first."""

    def __init__(self) -> None:
        self._held: dict[tuple, list[tuple[str, tuple[str, ...]]]] = {}
        self._written: Hashable = None
        # two searches may end at once
        self._lock = threading.Lock()

    def hold(
        self, request: tuple, difficulty: str, pins: Hashable, teams: Iterable[tuple[str, Sequence[str]]]
    ) -> None:
        """Keep the `teams` a request served, best first, each once."""
        key = request, difficulty, pins
        with self._lock:
            self._held.pop(key, None)
            self._held[key] = list(dict.fromkeys((leader, tuple(members)) for leader, members in teams))
            while len(self._held) > SERVED_HELD:
                del self._held[next(iter(self._held))]

    def beside(self, request: tuple, difficulty: str, pins: Hashable) -> list[tuple[str, tuple[str, ...]]]:
        """The teams the request may serve beside its own, its pins still to check (`allowed_pairs`): served
        before for it, for it on the other chart (the rows a page lists), and for it under other pins."""
        with self._lock:
            of = {(d, p): teams for (r, d, p), teams in self._held.items() if r == request}
        across = [teams[:SHOWN_ROWS] for (d, p), teams in of.items() if d != difficulty and p == pins]
        others = [teams for (d, p), teams in of.items() if d == difficulty and p != pins]
        return [t for teams in (of.get((difficulty, pins), []), *across, *others) for t in teams]

    def refreshed(self, written: Hashable) -> None:
        """The account's files as a search finds them (`materials_plan.account_written`): written again since
        the last one, the teams served on the account go, so the search after a refresh answers as the first
        one does, whether or not the refresh found anything new."""
        with self._lock:
            if self._written is not None and written != self._written:
                self._held = {k: v for k, v in self._held.items() if k[0][0] == "maxed"}
            self._written = written


# this process's, for every search of the account and of the maxed one
SERVED = ServedTeams()


class Goal:
    """The steps for one goal: `team_of(*team)` its `Team`, `worth(score, *team)` what it ranks a score by."""

    def __init__(
        self,
        pool: Any,
        team_of: Callable[..., Any],
        worth: Callable[..., float] = lambda score, *_team: score,
    ) -> None:
        self.pool, self.team_of, self.worth = pool, team_of, worth

    def _best_first(self, rows: Iterable[tuple]) -> list[tuple]:
        return sorted(rows, key=lambda r: (-self.worth(*r), *r[1:]))

    def funnel(self, ranking: Sequence[tuple], chart_indices: Sequence[int]) -> list[tuple]:
        """The REFINE_HEAD teams to refine of a search that ranked by the count lens: by the better of each
        one's plain value and a cheap estimate of its frequency node counts chosen
        (`parallel_refine.count_screen_value`, ~5 ms a team), both from one develop. The plain value buys
        every frequency node and so ranks some teams up to ~5 % low. Each at its plain value."""
        teams = [self.team_of(*team) for _v, *team in ranking]
        both = self.pool.batch_score(teams, chart_indices=chart_indices, refine_activation="screen_both")
        value = [self.worth(max(float(s), float(p)), *team) for (p, s), (_v, *team) in zip(both, ranking)]
        head = sorted(range(len(teams)), key=lambda k: (-value[k], k))[:REFINE_HEAD]
        return [(float(both[k][0]), *ranking[k][1:]) for k in head]

    def to_refine(
        self, ranking: Sequence[tuple], extra: Iterable[tuple], chart_indices: Sequence[int], most: int
    ) -> tuple[list[tuple], int]:
        """The teams to refine of a search by the count lens, each at its plain value, and how many are its
        own: the `funnel` of its best `most`, as it is without extras, then that of the `extra` teams that rank
        with them by the search's value."""
        chosen = self.funnel(ranking[:most], chart_indices)
        own = len(chosen)
        taken = {tuple(team) for _v, *team in chosen}
        fresh = [r for r in extra if tuple(r[1:]) not in taken]
        if chosen and fresh:
            value = {tuple(team): v for v, *team in ranking}
            beside = self.beside(min(self.worth(value[team], *team) for team in taken), fresh)[:most]
            chosen += self.funnel(beside, chart_indices) if beside else []
        return chosen, own

    def beside(self, low: float, extra: Iterable[tuple]) -> list[tuple]:
        """The `extra` rows worth at least `low`, what the weakest of the search's own is, best first."""
        return self._best_first(r for r in extra if self.worth(*r) >= low)

    def refined(
        self,
        ranking: Sequence[tuple],
        develop: Callable[[list, int], Sequence[tuple[float, float]]],
        rows: int,
        own: int | None = None,
    ) -> list[tuple[int, float, float | None]]:
        """Each team of `ranking` on the board it is served on, `(level, expectation, ceiling)`: the plain
        develop its value there was read on (its ceiling not known, None), its activation nodes chosen
        jointly for the song (level 1), or those with every combination of the members' frequency node
        counts (level 2), the best by the expectation; a tie keeps the lower level. `develop(teams, level)`
        gives the pairs of a refinement. Level 2 is for the teams near the best and those the best `rows`
        are drawn from (`plan_cut.counted_rows`), so every row served is on the best of its boards, ranked by
        it. `own`: the first `own` teams are the search's and the rest extras."""
        teams = [self.team_of(*team) for _v, *team in ranking]
        if not teams:
            return []
        best: list[tuple[int, float, float | None]] = [(0, float(plain), None) for plain, *_team in ranking]

        def raise_to(level: int, at: Sequence[int]) -> None:
            for k, (e, top) in zip(at, develop([teams[k] for k in at], level)):
                if float(e) > best[k][1]:
                    best[k] = level, float(e), float(top)

        raise_to(1, range(len(teams)))
        worth = [self.worth(value, *team) for (_l, value, _top), (_v, *team) in zip(best, ranking)]
        raise_to(2, plan_cut.counted_rows(worth, rows, own))
        return best

    def by_max(
        self,
        ranking: Sequence[tuple],
        boards: Callable[[list], Sequence[tuple]],
        score: Callable[[list], list],
        *,
        head: int,
        also: Sequence[tuple] = (),
        extra: Sequence[tuple] = (),
        find: Callable[[list, float], list[tuple]] | None = None,
    ) -> list[tuple[tuple, tuple, str]]:
        """The teams of a search by the Max on the boards they are served on, best first: `(team, (level,
        expectation, Max), where it comes from)`. `ranking`: the search's, each team at what the goal ranks it by
        on the plain develop. Its best `head` get their best boards (`boards(teams)`, `best_boards`) and are
        ranked by their Max there; the teams `also` get theirs whatever their place, and so do, at most as many
        as the head each, those of `extra` worth at least the weakest of the head (the ones served before: they
        never steer the search, so no row is lower than the search alone serves) and those `find(teams served,
        that worth)` names, a climb from the best of them all (`climbed`). `score(teams)`: that worth."""

        def served(teams: Sequence[tuple], sources: Iterable[str]) -> list[tuple]:
            on = boards([self.team_of(*team) for team in teams]) if teams else ()
            return list(zip(teams, on, sources))

        def best_first(rows: list[tuple]) -> list[tuple]:
            return sorted(rows, key=lambda r: -self.worth(r[1][2], *r[0]))

        teams = [tuple(team) for _v, *team in ranking[:head]]
        if not teams:
            return []
        low = float(ranking[len(teams) - 1][0])
        teams += [t for t in map(tuple, also) if t not in set(teams)]
        have = set(teams)
        fresh = [t for t in dict.fromkeys(map(tuple, extra)) if t not in have]
        near = sorted((-float(v), t) for v, t in zip(score(fresh), fresh) if v >= low) if fresh else []
        beside = [t for _v, t in near[:head]]
        rows = best_first(served(teams + beside, ["search"] * len(teams) + ["served"] * len(beside)))
        found = find([r[0] for r in rows], low)[:head] if find is not None else []
        return best_first(rows + served(found, ["climb"] * len(found)))

    def before_plans(self, *rankings: Sequence[tuple], chart_indices: Sequence[int]) -> list[list[tuple]]:
        """Each ranking with its best REPLAN_SCREEN teams re-ranked by their score with the activation nodes
        chosen jointly (each keeps the better of the two), so the ones the exact plan gets are the ones its
        staircase favours. Only the order is used: what is served is the plans' figures."""
        keys = list(dict.fromkeys(tuple(r[1:]) for ranking in rankings for r in ranking[:REPLAN_SCREEN]))
        teams = [self.team_of(*key) for key in keys]
        values = self.pool.batch_score(teams, chart_indices=chart_indices, refine_activation=True)
        refined = dict(zip(keys, map(float, values)))
        return [
            self._best_first(
                (max(float(v), refined[tuple(team)]), *team) for v, *team in ranking[:REPLAN_SCREEN]
            )
            + list(ranking[REPLAN_SCREEN:])
            for ranking in rankings
        ]

    def plans(
        self,
        ranking: Sequence[tuple],
        song: str | None,
        chart_indices: Sequence[int] | None,
        opts: dict,
        singers: Collection[str],
        *,
        progress: Callable[[int, int], None] | None = None,
        screen: Cut | None = None,
        screened: dict | None = None,
        second: Cut | None = None,
        beside: Beside | None = None,
        most: Callable[[tuple], float | None] | None = None,
    ) -> materials_plan.Funnel:
        """The plans of the teams of `ranking` on one song (`materials_plan.plan_and_score`) for the caller
        to run, by position. Each starts from the plan this process already holds for it (`carried_plan`: a
        filter or option toggle re-plans mostly the teams the search before it planned) and is held as it
        comes, so the row's detail opens on it. `beside`: more teams to plan, added to `ranking` (a list) as they
        are known. `most`: what a row of `ranking` says a plan from tables of its team is worth at most
        (`Funnel`)."""
        asked_of: dict[int, tuple[str, tuple[str, ...], str | None]] = {}

        def items(rows: Iterable[tuple]) -> list:
            made = []
            for k, (_v, *team) in enumerate(rows, len(asked_of)):
                t = self.team_of(*team)
                asked = asked_of[k] = t.leader.id, tuple(c.id for c in t.members), song
                made.append((k, *asked, chart_indices, opts, materials_plan.carried_plan(*asked, opts)))
            return materials_plan.longest_first(made, set(singers))

        def more() -> list:
            assert beside is not None
            rows = beside.pick(ranking)
            ranking.extend(rows)  # type: ignore[attr-defined]
            return items(rows)

        def told(out: tuple) -> None:
            materials_plan.remember(*asked_of[out[0]], funnel.item_of[out[0]][5], out[4])

        funnel = materials_plan.Funnel(
            items(ranking),
            rank=lambda k, value: (-self.worth(value, *ranking[k][1:]), *ranking[k][1:]),
            on_plan=told,
            progress=progress,
            screen=screen,
            screened=screened,
            second=second,
            beside=None if beside is None else more,
            named=None if beside is None else beside.named,
            to_come=None if beside is None else lambda: beside.cut.most,
            most=None if most is None else lambda k: most(ranking[k]),
        )
        return funnel


@dataclasses.dataclass
class FromTables:
    """What a search says of the plans it bought from tables (`materials_plan.table_opts`): the teams served on
    one, and why others were planned without them."""

    served: set[tuple] = dataclasses.field(default_factory=set)
    declined: list[str] = dataclasses.field(default_factory=list)

    def row(self, *team) -> dict:
        """What the row of a team says of its plan, for its detail to ask for the same one."""
        return {"planner": materials_plan.TABLES} if team in self.served else {}


def to_plan(*rankings: Sequence[tuple], sings: Callable[[tuple], bool]) -> list[tuple]:
    """The teams of a search that get their boards planned: each ranking's pick (`plan_cut.SEARCHED`) in turn,
    a team once. A search by the lens gives its own order and the plain one: neither is the plans', and a team
    only one of them would have planned is not lost to the other."""
    picked: dict[tuple, tuple] = {}
    for ranking in rankings:
        for k in plan_cut.SEARCHED.pick(ranking, sings=sings):
            picked.setdefault(tuple(ranking[k][1:]), ranking[k])
    return list(picked.values())


class Beside:
    """The teams that get their boards planned beside those a search picked (`to_plan`).

    `teams`: teams by a cheap value of what the request ranks by, `(value, *team)` best first, the picked ones
    among them (`screened`: the team screen's own, in its order); or what names them, which runs in a thread of
    its own while the workers make the first plans. `named` is done once they are known, and they are the same
    whenever they come. `added`: the teams picked, for a caller that needs the search's own answer apart."""

    def __init__(self, teams: Sequence[tuple] | Callable[[], Sequence[tuple]], *, screened: bool) -> None:
        self.screened = screened
        self.cut = plan_cut.BESIDE_SCREENED if screened else plan_cut.BESIDE_SEARCHED
        self.added: set[tuple] = set()
        self.named: Future = Future()
        if callable(teams):
            thread = ThreadPoolExecutor(1, thread_name_prefix="teams-beside")
            self.named = thread.submit(teams)
            thread.shutdown(wait=False)
        else:
            self.named.set_result(teams)

    def pick(self, picked: Sequence[tuple]) -> list[tuple]:
        """The teams to plan beside the `picked` ones: those of the screen's cut that are not among them, or the
        first ones a search did not pick, as many as its cut says."""
        ranked = self.named.result()
        have = {tuple(team) for _v, *team in picked}
        if self.screened:
            ranked = [ranked[k] for k in self.cut.pick(ranked, lambda r: float(r[0]))]
        fresh = [r for r in ranked if tuple(r[1:]) not in have]
        fresh = fresh if self.screened else fresh[: self.cut.first]
        self.added = {tuple(r[1:]) for r in fresh}
        return fresh


def one_team(leaders: Sequence, require: Collection) -> bool:
    """Whether a request names its whole team: no other one can be planned beside it."""
    return len(leaders) == 1 and len(set(require)) >= TEAM_MEMBERS


def best_boards(
    per_team: Iterable[Sequence[tuple]], *, by_max: bool, levels: Sequence = LEVELS
) -> list[tuple]:
    """Of each team's `(expectation, Max)` at every one of `levels`, `(level, expectation, Max)` on the board
    that is worth the most by the Max, or by the expectation. A tie keeps the lower level."""
    at = 2 if by_max else 1
    return [max(((lv, *pair) for lv, pair in zip(levels, pairs)), key=lambda t: t[at]) for pairs in per_team]


def dealt(board: tuple, figures: tuple | None, *, by_max: bool) -> tuple | None:
    """A row's `board` (`(level, expectation, Max)`) on the Connect cards its own score chooses
    (`connect_exact.deal_rows`' figures there), None where they give it nothing."""
    level, *now = board
    if figures is None or not float(figures[by_max]) > float(now[by_max]):
        return None
    return f"deal-{int(level)}", float(figures[0]), float(figures[1])


def give_max(
    pool: Any,
    rows: Sequence[dict],
    teams: Sequence,
    charts: tuple,
    refine: list,
    boards: list,
    by_max: bool,
    name: str,
) -> None:
    """Each row's `song_max`: its run score if every ACTIVE fires, on the board it is served on (`refine`, its
    level; `boards`, its plan within the materials) at the slot order its expectation plays. `by_max` (rows
    ranked by it): at the order best for it, the expectation (`row[name]`) read off the same board there."""
    obj.received(obj.ORDER, obj.Objective.MAX if by_max else obj.Objective.EXPECTED)
    if by_max:
        pairs = pool.batch_both(teams, [charts] * len(teams), refine, boards, max_order=True)
        for row, (expected, value) in zip(rows, pairs):
            row[name], row["song_max"] = float(expected), float(value)
        return
    for row, value in zip(rows, pool.batch_ceiling(teams, charts, refine, boards)):
        row["song_max"] = float(value)


def legal(
    pair: tuple, require: Sequence[int], allowed: Callable[[int, tuple[int, ...]], bool] | None
) -> bool:
    """Whether a request's filters allow a team (leader index, member positions)."""
    return all(i in pair[1] for i in require) and (allowed is None or allowed(*pair))


def allowed_pairs(
    teams: Iterable[tuple[str, Sequence[str]]],
    leaders: Sequence,
    pool: Sequence,
    require: Sequence[int] = (),
    allowed: Callable[[int, tuple[int, ...]], bool] | None = None,
) -> list[tuple[int, tuple[int, ...]]]:
    """Of the `teams` served before (leader id, member ids), the ones this request's leaders, pool and filters
    allow, as (leader index, sorted member positions), each once."""
    at_leader = {c.id: k for k, c in enumerate(leaders)}
    at = {c.id: k for k, c in enumerate(pool)}
    out: dict[tuple[int, tuple[int, ...]], None] = {}
    for leader, members in teams:
        if leader in at_leader and all(m in at for m in members):
            pair = (at_leader[leader], tuple(sorted(at[m] for m in members)))
            if legal(pair, require, allowed):
                out[pair] = None
    return list(out)


def climbed(
    pool: Sequence,
    leaders: Sequence,
    score: Callable[[list], list],
    served: list[tuple[int, tuple[int, ...]]],
    require: Sequence[int],
    allowed: Callable[[int, tuple[int, ...]], bool] | None,
    low: float,
) -> list[tuple[int, tuple[int, ...]]]:
    """The teams a climb (`joint_search.climb`, on the search's own value `score`) from the best SERVED_CLIMB of
    `served` finds, best first: once one is worth more by that value than the weakest row shown, all of those
    worth `low` or more. Only teams the filters allow."""
    if not served:
        return []
    floor = min(score(served[:SHOWN_ROWS]))
    got = joint_search.climb(pool, leaders, score, served[:SERVED_CLIMB], require=require, allowed=allowed)
    have = set(served)
    found = [
        (v, (li, s))
        for v, li, s in got["ranking"]
        if (li, s) not in have and legal((li, s), require, allowed) and v >= low
    ]
    return [pair for _v, pair in found] if any(v > floor for v, _pair in found) else []
