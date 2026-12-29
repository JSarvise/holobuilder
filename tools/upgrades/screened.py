"""The upgrades valued by the Optimizer's team screen (`team_screen.py`).

One table per chart holds the account's cards, the new ones and each card one bloom up, so every action
is the same search over another pool: its card has to be in the team, or leads it. The screen values a
team on the boards that would be bought for it, in microseconds; it proposes, and every figure a player
sees is the planner's.
"""

from __future__ import annotations

import copy
import ctypes
import itertools
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from typing import Any

import numpy as np
import ondemand as od
import team_screen
import teamscreen as kernel

from upgrades import engine as en

Team = tuple[str, tuple[str, ...]]  # leader, members in the order of their ids
Found = list[tuple[float, Team]]  # best first
Ask = tuple[Hashable, str]  # a chart and an action

# The teams of a search on the account that an action's card is put into, and how many of the best of
# those changes its own search climbs from: the first ones, and each leader's best within a share of them.
PARENTS, GIVEN = 12, 3
VALLEY = 0.03
# How far below the best a leader's own best team is still tried with a card that does not count for what
# her outfit asks: from further away the card would have to add more than this to that team alone.
REACH = 0.1
# How far an action's own search goes: first the climbs from those alone, then, where it can count, the
# Optimizer's own search, which costs many times as much.
QUICK, DEEP = team_screen.Effort(0, 0), team_screen.NORMAL
ALONE = team_screen.Effort(1, 8)  # the search of one leader's best team
KEEP = 30  # the teams of each action on a chart
# Where more cards than this may lead, an action is searched under those whose teams with its card start
# best: on one song every outfit may, and few of them come near.
LEADERS = 8


def covers(eng: Any, objective: str) -> bool:
    """Whether the Optimizer's team screen answers for this account and objective."""
    return od.screen_covers(eng.basis, eng.assumptions, objective, eng.play) and team_screen.reads(eng.reps)


class Screen:
    """The actions `extra` ({name: its card as the action leaves it}) on `charts` ({key: chart}).

    `leads`: whether a card may lead. `points`: the board points an action leaves its card's holomem
    with, where they are not the account's. `check` is called while it works and ends it by raising."""

    def __init__(
        self,
        eng: Any,
        extra: Mapping[str, Any],
        charts: Mapping[Hashable, Any],
        objective: str,
        *,
        leads: Callable[[Any], bool],
        points: Mapping[str, int] | None = None,
        threads: int = 1,
        check: Callable[[], None] = lambda: None,
    ) -> None:
        self.check, self.threads = check, max(1, threads)
        owned = list(eng.reps)
        view = en.fresh_view(eng)
        view.reps, view._screened = [*owned, *extra.values()], None
        account = view._screen_tables(eng.assumptions, objective)
        self.ids = [c.id for c in view.reps]
        self.own = {c.id: i for i, c in enumerate(owned)}
        self.at = {n: len(owned) + i for i, n in enumerate(extra)}  # the card of each action
        self.leaders = [i for i, c in enumerate(view.reps) if c.costume_skill is not None and leads(c)]
        self.tables: dict[Hashable, team_screen.ChartTables] = {}
        self.points = {self.at[n]: p for n, p in (points or {}).items()}
        self.richer: dict[tuple, tuple] = {}  # `_boards`, by the singers of a chart and the card
        with account.lock:
            top = max(self.points.values(), default=0)
            if top > account.curves.most:
                # a curve is bought for every number of points up to the richest board's
                account.curves.most = top
                account.curves._curves.clear()
            for key, chart in charts.items():
                check()
                self.tables[key] = team_screen.ChartTables(account, chart, self.leaders)
        self.stop = ctypes.c_int(0)
        self.rows: dict[Hashable, list] = {}  # the base's teams on each chart, as the kernel takes them
        self.leading: dict[Hashable, list[tuple[float, kernel.Row]]] = {}  # each leader's best, best first
        self.found: dict[tuple, list[kernel.Row]] = {}  # `_starts` of the searches made
        self._about_the_cards()

    def _about_the_cards(self) -> None:
        """What choosing the teams to climb from reads of the cards: the holomem, and for a leader the
        cards that count for what her outfit asks of the team, by how many it asks for."""
        cards = next(iter(self.tables.values())).world.card
        self.chr = np.array([cards[i].chr for i in range(len(self.ids))], np.int32)
        self.asks: dict[int, dict[int, set[int]]] = {}
        for i in self.leaders:
            for gate in (cards[i].outfit_gate, cards[i].rider_gate):
                if gate.kind not in (kernel.OF_TYPE, kernel.OF_GENERATION):
                    continue
                counted = self.asks.setdefault(i, {}).setdefault(gate.count, set())
                for j in range(len(self.ids)):
                    has = [cards[j].type] if gate.kind == kernel.OF_TYPE else list(cards[j].gen)
                    if gate.value in has:
                        counted.add(j)

    def _pool(self, name: str) -> list[int]:
        """The cards of the account with the action."""
        card = self.at[name]
        return [*(i for c, i in self.own.items() if c != self.ids[card]), card]

    def _boards(self, table: team_screen.ChartTables, card: int) -> tuple:
        """The boards of the card's holomem with the points its action leaves her: what each adds as a
        member's, and those she may lead with.

        A curve holds the best board for every number of points, so these are the entries the tables
        would have, had they been made with those points for her; the prices stay the account's. They
        hold for a team with the card in it or leading it, which is every team of its action."""
        key = table.cast.key, card
        if key not in self.richer:
            account, holomem = table.account, table.account.holomem[card]
            with account.lock:
                curves = copy.copy(account.curves)
                board = replace(curves.boards[holomem], budget=self.points[card])
                curves.boards = {**curves.boards, holomem: board}
                cast = copy.copy(table.cast)
                cast.account = copy.copy(account)
                cast.account.curves = curves
                rows = "power", "bonus", "kept_power", "kept_bonus"
                for row in rows:
                    setattr(cast, row, getattr(cast, row).copy())
                cast._member(holomem, [i for i, c in enumerate(account.holomem) if c == holomem])
                leads = (
                    cast._lead(holomem) if any(account.holomem[i] == holomem for i in self.leaders) else []
                )
            self.richer[key] = {row: getattr(cast, row)[card] for row in rows}, leads
        return self.richer[key]

    def _with(self, table: team_screen.ChartTables, card: int, must: bool = True) -> kernel.World:
        """The chart's world after the action of `card`, which has to be a member if `must`."""
        n = len(self.ids)
        cards = (kernel.Card * n).from_buffer_copy(
            (kernel.Card * n).from_address(ctypes.addressof(table.world.card.contents))
        )
        cards[card].must = int(must)
        world = kernel.World.from_buffer_copy(table.world)
        world._kept = [cards]  # alive with it
        world.card = ctypes.cast(cards, ctypes.POINTER(kernel.Card))
        if card in self.points and table.account.holomem[card] in table.account.curves.boards:
            account = table.account
            rows, leads = self._boards(table, card)
            for row, values in rows.items():
                getattr(cards[card], row)[:] = values
            chrs = len(account.chrs)
            at = account.chrs.index(account.holomem[card])
            start, end = world.lead_from[at], world.lead_from[at + 1]
            options = [*world.lead[:start], *leads, *world.lead[end : world.lead_from[chrs]]]
            more = len(leads) - (end - start)
            starts = [world.lead_from[i] + (more if i > at else 0) for i in range(chrs + 1)]
            lead = (kernel.Lead * max(1, len(options)))(*options)
            begins = (ctypes.c_int * len(starts))(*starts)
            world._kept += [lead, begins]
            world.lead = ctypes.cast(lead, ctypes.POINTER(kernel.Lead))
            world.lead_from = ctypes.cast(begins, ctypes.POINTER(ctypes.c_int))
        return world

    def _run(self, jobs: Mapping[Any, Callable[[], Any]]) -> dict[Any, Any]:
        with ThreadPoolExecutor(self.threads, thread_name_prefix="upgrades-screen") as pool:
            try:
                futures = {k: pool.submit(job) for k, job in jobs.items()}
                waiting: Any = set(futures.values())
                while waiting:
                    waiting = wait(waiting, timeout=0.2).not_done
                    self.check()
                return {k: f.result() for k, f in futures.items()}
            except BaseException:
                self.stop.value = 1
                raise

    def base(self) -> dict[Hashable, Found]:
        """The account's own best teams on each chart; every action's search starts from them."""
        pool = list(self.own.values())
        leaders = [i for i in self.leaders if i < len(pool)]

        def alone(table: team_screen.ChartTables, leader: int) -> Callable[[], list]:
            return lambda: self._search(table.world, [leader], pool, ALONE)[:1]

        jobs = {(k, i): alone(table, i) for k, table in self.tables.items() for i in leaders}
        each: dict[Hashable, list] = {k: [] for k in self.tables}
        for (key, _), rows in self._run(jobs).items():
            each[key].extend(rows)
        for key, rows in each.items():
            self.leading[key] = [(row[0], row[1:]) for row in sorted(rows, key=lambda r: -r[0])]

        def job(key: Hashable) -> Callable[[], list]:
            given = [row for _, row in self.leading[key][:LEADERS]]
            first = [row[0] for row in given] or leaders
            return lambda: self._search(self.tables[key].world, first, pool, team_screen.NORMAL, given)

        self.rows = self._run({key: job(key) for key in self.tables})
        return {key: self._teams(rows) for key, rows in self.rows.items()}

    def _search(
        self,
        world: kernel.World,
        leaders: Sequence[int],
        pool: Sequence[int],
        effort: team_screen.Effort,
        given: Sequence[kernel.Row] = (),
    ) -> list:
        return kernel.search(
            world,
            leaders,
            pool,
            starts=effort.starts,
            kicks=effort.kicks,
            slack=team_screen.SLACK,
            seed=team_screen.SEED,
            room=team_screen.ROOM,
            given=given,
            stop=self.stop,
        )[0]

    def _teams(self, rows: Iterable[tuple]) -> Found:
        best: dict[Team, float] = {}
        for value, leader, members, _level in rows:
            team = self.ids[leader], tuple(sorted(self.ids[m] for m in members))
            best[team] = max(value, best.get(team, kernel.NONE))
        return [(v, t) for t, v in sorted(best.items(), key=lambda x: (-x[1], x[0])) if v > 0]

    def _put(
        self, rows: Sequence[kernel.Row], leader: int | None, slots: np.ndarray, cards: np.ndarray
    ) -> np.ndarray:
        """Every row with each of the changes: `cards[k]` in the places `slots[k]`. `leader`: who leads
        them all, or None to keep each row's own."""
        flat = np.array([(row[0], *row[1], *row[2]) for row in rows], np.int32)
        out = np.repeat(flat, len(slots), axis=0)
        at, line = np.tile(slots, (len(flat), 1)), np.arange(len(out))[:, None]
        out[line, 1 + at] = np.tile(cards, (len(flat), 1))
        out[line, 6 + at] = 2
        if leader is not None:
            out[:, 0] = leader
        held = np.sort(self.chr[out[:, 1:6]], axis=1)
        return out[(held[:, 1:] != held[:, :-1]).all(axis=1)]

    def _starts(
        self, key: Hashable, world: kernel.World, card: int, pool: Sequence[int], lead: bool
    ) -> list[kernel.Row]:
        """`_tried`, once for the two searches of an action."""
        ask = key, card, lead
        if ask not in self.found:
            self.found[ask] = self._tried(key, world, card, pool, lead)
        return self.found[ask]

    def _tried(
        self, key: Hashable, world: kernel.World, card: int, pool: Sequence[int], lead: bool
    ) -> list[kernel.Row]:
        """The teams with `card` that its search climbs from, best first. Each leader's best team is tried
        with the card and any other one beside it, and with the cards that complete what an outfit asks
        for: a single change from the base's teams does not show what two cards open together."""
        heads = [row[1:] for row in self.rows[key][:PARENTS]]
        inside, every = set(pool), np.array(pool, np.int32)
        tried = []

        def sets(leader: int, spare: int) -> np.ndarray | None:
            """The groups of `spare` cards beside `card` that count for what `leader` asks."""
            counted = set().union(*(c for n, c in self.asks.get(leader, {}).items() if n > spare - lead))
            mates = sorted((counted & inside) - {card})
            if len(mates) < spare or (not lead and card not in counted):
                return None
            return np.array(list(itertools.combinations(mates, spare)), np.int32)

        def beside(count: int, chosen: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            """`card` in each place with the groups `chosen` in `count` others, or for a leader the
            groups alone."""
            if lead:
                places = np.array(list(itertools.combinations(range(5), count)), np.int32)
            else:
                places = np.array(
                    [
                        (a, *others)
                        for a in range(5)
                        for others in itertools.combinations([b for b in range(5) if b != a], count)
                    ],
                    np.int32,
                )
                chosen = np.column_stack([np.full(len(chosen), card, np.int32), chosen])
            return np.repeat(places, len(chosen), axis=0), np.tile(chosen, (len(places), 1))

        any_one = beside(1, every[:, None])
        if lead:
            tried.append(self._put(heads, card, *any_one))
            for spare in (2, 3):
                if (chosen := sets(card, spare)) is not None:
                    tried.append(self._put(heads[:GIVEN], card, *beside(spare, chosen)))
        else:
            tried.append(self._put(heads, None, *beside(0, np.empty((1, 0), np.int32))))
            for value, own in self.leading[key]:
                leader = card if self.ids[own[0]] == self.ids[card] else own[0]
                counts = any(card in c for c in self.asks.get(leader, {}).values())
                if value < self.leading[key][0][0] * (1 - REACH) and leader != card and not counts:
                    continue
                parents = [own, heads[0]]
                tried.append(self._put(parents, leader, *any_one))
                if (chosen := sets(leader, 2)) is not None:
                    tried.append(self._put(parents, leader, *beside(2, chosen)))
        rows = np.ascontiguousarray(np.concatenate(tried))
        # a bloomed card takes the place of its other state, as a member and as the leader
        old = self.own.get(self.ids[card])
        if old is not None:
            rows[:, 0][rows[:, 0] == old] = card
            rows = np.ascontiguousarray(rows[(rows[:, 1:6] != old).all(axis=1)])
        if not len(rows):
            return []
        values = np.empty(len(rows))
        if kernel.load().hd_screen_eval(
            ctypes.byref(world), len(rows), rows.ctypes.data, values.ctypes.data, None
        ):
            raise MemoryError("the team screen")
        order = np.argsort(-values, kind="stable")
        order = order[values[order] > 0]
        if not len(order):
            return []
        _, best = np.unique(rows[order, 0], return_index=True)  # the first of each leader
        near = [i for i in np.sort(best) if values[order[i]] >= values[order[0]] * (1 - VALLEY)]
        out: dict[tuple, kernel.Row] = {}
        for i in [*range(min(len(order), 10 * GIVEN)), *near]:
            leader, *rest = map(int, rows[order[i]])
            team = leader, frozenset(rest[:5])
            if team not in out and (len(out) < GIVEN or i in near):
                out[team] = (leader, tuple(rest[:5]), tuple(rest[5:]))
        return list(out.values())

    def actions(self, asks: Iterable[Ask], effort: team_screen.Effort) -> dict[Ask, Found]:
        """The best teams of each action on a chart that use its card."""

        def job(key: Hashable, name: str) -> Callable[[], Found]:
            def work() -> Found:
                table, card, pool = self.tables[key], self.at[name], self._pool(name)
                rows = []
                world = self._with(table, card)
                if given := self._starts(key, world, card, pool, False):
                    leaders = [i for i in self.leaders if i in set(pool)]
                    if len(leaders) > LEADERS:
                        leaders = list(dict.fromkeys(row[0] for row in given))[:LEADERS]
                    rows += self._search(world, leaders, pool, effort, given)
                if card in self.leaders:
                    world = self._with(table, card, False)
                    if given := self._starts(key, world, card, pool, True):
                        rows += self._search(world, [card], pool, effort, given)
                return self._teams(rows)[:KEEP]

            return work

        return self._run({ask: job(*ask) for ask in asks})

    def value(self, key: Hashable, team: Team, name: str = "") -> float:
        """A team's value on a chart, on the account or with an action."""
        at, world = self.own, self.tables[key].world
        if name:
            card = self.at[name]
            at, world = {**at, self.ids[card]: card}, self._with(self.tables[key], card, False)
        leader, members = team
        return kernel.settled(world, at[leader], [at[m] for m in members])[0]
