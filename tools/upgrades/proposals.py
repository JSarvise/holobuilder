"""Shared squad search for individual card upgrades.

The account remains the only source of bench donors. A branch has one action:
the leader, a member or both may use that card. All other slots come from the
original collection. A bloom is re-scored on its own collection before planning.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from typing import Any

import numpy as np
import ondemand as od

from upgrades import engine as en

Pair = tuple[str, tuple[str, ...]]
Rows = list[list]

# The teams of an action that are kept to choose the ones to buy boards for.
LIMIT = 15
# The first teams of an action by their score on full boards, kept beside those: a team can be far behind
# before buying and pass the others with its boards, as one whose leader is also a member does.
ON_FULL = 4
# The teams of an action, best first before buying, that are scored on full boards: scoring them all takes as
# long as the search, and boards do not lift a team over so many others.
FULL_FROM = 100
# How far below the best a team is still bought for (`Purchases.close`), as a share, when all of its cards
# are well known: empirical, about twice the spread of what the estimate leaves unexplained. It widens for
# a team whose cards were seen in few purchases.
MARGIN = 0.0175
RIDGE = 1.0
# The teams of each chart of a Rating whose single changes are tried on that chart.
CHART_PARENTS = 3
# In a Rating the activation nodes of every team of an action are refined on one chart, and on the others
# those of the first teams there and of the chart's own plain develop. The plain order alone can leave
# the best team 12 % behind; these hold it in 99 % of 644 cases, and one within 0.3 % in the rest.
REFINE_LED, REFINE_HERE = 10, 3
# The owned cards tried beside a new one to meet the condition of an owned leader.
MATES = 3
# How far below the action's best team one of those can start and still have its neighbours scored.
VALLEY = 0.03


def pair(row: Sequence[Any]) -> Pair:
    return row[0], tuple(sorted(row[1]))


def _inverse(a: np.ndarray) -> np.ndarray:
    """The inverse of a small symmetric positive definite matrix, swept one row at a time. The library's
    own shares even a small one among threads, which wait for each other while the workers hold the cores:
    seconds instead of milliseconds."""
    a = a.copy()
    for i in range(len(a)):
        column, pivot = a[:, i].copy(), a[i, i]
        row = a[i] / pivot
        a -= np.outer(column, row)
        a[i], a[:, i], a[i, i] = row, -column / pivot, 1 / pivot
    return a


class Purchases:
    """Chooses the teams of the actions to make a first purchase for, and learns from each one.

    What buying boards multiplies a team's score by (its lift) is estimated on the logarithm as the sum of
    the chart's level, what full boards would add to the team (its room), and its traits: each member, the
    leader, and whether she is one of the chart's singers, whose boards have nodes that count only then.
    It is a ridge fit over the base's own teams, whose plans are paid for, and the purchases made so far.

    A trait that no purchase has shown is not estimated: `examples` are bought first, and hold all of
    those that could matter. Then `close` gives the teams whose estimate is near the best of their action
    and what the action has to reach, by a margin that is wider the less is known of the team; asked
    again after each round of purchases, until there are none."""

    def __init__(self, sings: Callable[[str, Pair], bool], margin: float = MARGIN) -> None:
        self.sings, self.margin = sings, margin
        self.at: dict[str, int] = {}
        self.teams: list[tuple[str, str, Pair]] = []  # chart, action (none for the base's), team
        self.where: dict[tuple[str, str, Pair], int] = {}
        self.before: list[float] = []
        self.room: list[float] = []
        self.price: list[float] = []  # nan until it is bought
        self.bars: dict[tuple[str, str], float] = {}
        self.asked: set[int] = set()

    def traits(self, chart: str, team: Pair) -> list[str]:
        lead = "sings" if self.sings(chart, team) else "does not sing"
        return [f"chart:{chart}", f"leader {lead}", f"leader:{team[0]}", *team[1]]

    def offer(self, chart: str, name: str, rows: Rows, full: dict[Pair, float], bar: float) -> None:
        """The teams of an action on a chart, with their scores before buying and on full boards."""
        self.bars[chart, name] = float(np.log(bar))
        for r in rows:
            self._add(chart, name, pair(r), r[2], full[pair(r)])

    def base(self, chart: str, team: Pair, before: float, full: float, planned: float) -> None:
        """A team of the base's own, planned on the account as it is."""
        self._add(chart, "", team, before, full)
        self.bought(chart, "", team, planned)

    def _add(self, chart: str, name: str, team: Pair, before: float, full: float) -> None:
        self.where[chart, name, team] = len(self.teams)
        self.teams.append((chart, name, team))
        for t in self.traits(chart, team):
            self.at.setdefault(t, len(self.at))
        self.before.append(float(np.log(before)))
        self.room.append(float(np.log(full / before)))
        self.price.append(np.nan)

    def bought(self, chart: str, name: str, team: Pair, price: float) -> None:
        i = self.where[chart, name, team]
        self.asked.add(i)
        self.price[i] = float(np.log(price))

    def _matrix(self) -> np.ndarray:
        x = np.zeros((len(self.teams), len(self.at) + 1))
        for i, (chart, _, team) in enumerate(self.teams):
            x[i, [self.at[t] for t in self.traits(chart, team)]] = 1
        # ten times the room: its coefficient is then of the size of the others
        x[:, -1] = 10 * np.array(self.room)
        return x

    def _near(self) -> tuple[np.ndarray, np.ndarray]:
        """By team: how far its worth is over the best of its action and the bar, on the logarithm, and
        whether that is within the margin of a team not asked for yet."""
        x, before, price = self._matrix(), np.array(self.before), np.array(self.price)
        paid = ~np.isnan(price)
        # the level of a chart and of a kind of leader are not shrunk: they are what the rest adds to
        light = [
            1e-6 if t.startswith("chart:") else 1e-2 if t.startswith("leader ") else RIDGE for t in self.at
        ]
        known = _inverse(x[paid].T @ x[paid] + np.diag([*light, 1e-2]))
        lift = x @ (known @ (x[paid].T @ (price - before)[paid]))
        margin = self.margin * np.sqrt(1 + ((x @ known) * x).sum(axis=1))
        for i, (chart, name, team) in enumerate(self.teams):
            own = self.where.get((chart, "", team))
            if name and own is not None:  # measured on the account
                lift[i] = price[own] - before[own]
        worth = np.where(paid, price, before + lift)
        best = dict(self.bars)
        for (chart, name, _), v in zip(self.teams, worth, strict=True):
            if name:
                best[chart, name] = max(best[chart, name], float(v))
        over = np.array(
            [v - best[c, n] if n else -np.inf for (c, n, _), v in zip(self.teams, worth, strict=True)]
        )
        near = over >= -margin
        near[list(self.asked)] = False
        return over, near

    def _ask(self, picks: Iterable[int]) -> list[tuple[str, str, Pair]]:
        picks = list(picks)
        self.asked.update(picks)
        return [self.teams[i] for i in picks]

    def examples(self) -> list[tuple[str, str, Pair]]:
        """The fewest teams, taken one by one, that hold every trait not seen in a purchase and present
        in a team that could be worth buying for."""
        over, near = self._near()
        seen = {t for i in self.asked for t in self.traits(self.teams[i][0], self.teams[i][2])}
        new = {
            int(i): set(self.traits(self.teams[i][0], self.teams[i][2])) - seen for i in np.flatnonzero(near)
        }
        left = set().union(*new.values())
        picks = []
        while left:
            i = max(new, key=lambda i: (len(new[i] & left), over[i], -i))
            picks.append(i)
            left -= new[i]
        return self._ask(picks)

    def close(self) -> list[tuple[str, str, Pair]]:
        """The teams still to buy for, by what is known now, best first in each action."""
        over, near = self._near()
        return self._ask(sorted(map(int, np.flatnonzero(near)), key=lambda i: -over[i]))


def additions(account: en.Account, names: list[str]) -> dict[str, Any]:
    ids = [n.split(":")[1] for n in names if n.startswith("new:")]
    entries = dict(account.doc.get("cards") or {})
    entries.update({i: dict(en.NEW_ENTRY) for i in ids})
    cards, _ = en.apply_collection(
        account.catalog,
        str(en.li.COLLECTION_PATH),
        document=dict(account.doc, trial=ids, cards=entries),
        owned_ids=account.ids + ids,
        **account.levers,
    )
    return {c.id: c for c in cards if c.id in ids}


class Search:
    def __init__(
        self,
        eng: Any,
        account: en.Account,
        names: list[str],
        check: Callable[[], None],
        leader: str | None = None,
        points: dict[str, int] | None = None,
    ) -> None:
        """`points`: the board points the new cards leave their holomems with, where they raise them."""
        self.eng = eng
        self.account = account
        self.check = check
        self.leader = leader
        self.groups: dict[str, dict[Pair, None]] = {n: {} for n in names}
        self.scores: dict[Pair, float] = {}
        extra = additions(account, names)
        ctx = eng.pool.ctx
        cards = tuple(extra.get(c.id, c) for c in ctx.cards)
        self.by_id = {c.id: c for c in cards}
        granted = {**ctx.granted, **(points or {})}
        # an account in no file
        self.ctx = replace(ctx, cards=cards, granted=granted, plan_store=None, made_from=None)
        owned = [c.id for c in eng.reps]
        self.high = [c for c in owned if od.is_five_star(c)]
        self.pos = {
            c: i for i, c in enumerate(dict.fromkeys([*owned, *extra, *(n.split(":")[1] for n in names)]))
        }
        self.pending: set[Pair] = set()
        # the first of those teams with every board as full as the game allows, whatever the account has
        # granted
        self.full: dict[Pair, float] = {}
        # by action: the teams made for a condition of an owned leader, by the leader and the cards
        # that meet it with the new one
        self.fills: dict[str, dict[tuple, list[Pair]]] = {}

    def _key(self, l: str, ms: Sequence[str]) -> Pair:
        return l, tuple(sorted(ms, key=self.pos.__getitem__))

    def _legal(self, l: str, ms: Sequence[str]) -> Pair | None:
        if self.leader and self.by_id[l].member != self.leader:
            return None
        if len({self.by_id[c].member for c in ms}) < 5:
            return None
        return self._key(l, ms)

    def _accept(self, n: str, l: str, ms: Sequence[str]) -> Pair | None:
        key = self._legal(l, ms)
        if key is None:
            return None
        self.groups[n][key] = None
        if key not in self.scores:
            self.pending.add(key)
        return key

    def _activate(self, n: str, lead: str, parents: list[Pair], brings: str = "") -> None:
        """Fill the leader's missing type or generation in one move, even across a score valley.
        `brings`: a new card that counts for it and joins every one of these teams."""
        gate = self.eng.mf.gate_of(self.by_id[lead])
        if not gate or gate[0] not in ("type", "generation"):
            return
        kind, target, need = gate

        def matches(c: str) -> bool:
            return self.by_id[c].type == target if kind == "type" else target in self.by_id[c].generations

        if brings and not matches(brings):
            return
        ranked = sorted(
            {c for c in [*self.high, lead] if matches(c) and c != brings},
            key=lambda c: (-self.by_id[c].stat_sum(), c),
        )
        choices = ranked[: MATES if brings else 10]
        for _, ms in parents[: 1 if brings else 3]:
            spare = [c for c in ms if not matches(c)]
            # a team that meets it already makes room for the card alone
            short = max(need - len(ms) + len(spare), 1 if brings else 0)
            if short <= 0 or short > len(spare):
                continue
            for remove in itertools.combinations(spare, short):
                keep = [c for c in ms if c not in remove]
                for added in itertools.combinations(choices, short - bool(brings)):
                    key = self._accept(n, lead, [*keep, *added, *([brings] if brings else [])])
                    if brings and key:
                        self.fills.setdefault(n, {}).setdefault((lead, added), []).append(key)

    def _seed(self, rows: Rows) -> None:
        parents = list(dict.fromkeys(self._key(l, ms) for l, ms, _ in rows))
        for n in self.groups:
            self.check()
            card = n.split(":")[1]
            leads = not self.leader or self.by_id[card].member == self.leader
            if leads:
                self._activate(n, card, parents)
            if n.startswith("new:"):
                for lead in self.high:
                    self._activate(n, lead, parents, card)
            for i, (l, ms) in enumerate(parents):
                if i < 60 and leads:
                    self._accept(n, card, ms)
                if i < 10:
                    for j in range(5):
                        sub = ms[:j] + (card,) + ms[j + 1 :]
                        self._accept(n, l, sub)
                        if i < 4 and leads:
                            self._accept(n, card, sub)
                if card in ms or card == l:
                    self._accept(n, l, ms)

    def _order(self, n: str) -> list[Pair]:
        return sorted(self.groups[n], key=lambda k: (-self.scores[k], k))

    def _first_full(self, n: str, count: int) -> list[Pair]:
        return sorted((k for k in self.groups[n] if k in self.full), key=lambda k: (-self.full[k], k))[:count]

    def _neighbours(self) -> None:
        for n in self.groups:
            self.check()
            card = n.split(":")[1]
            ranked = self._order(n)
            starts = [*ranked[:2], *(k for k in self._first_full(n, 1) if k not in ranked[:2])]
            for lead in (False, True):
                first = next((k for k in ranked if (k[0] == card) == lead), None)
                if first and first not in starts:
                    starts.append(first)
            # a leader the new card completes starts below the usual one: its other members are
            # those of another leader's team, and each way to meet its condition has its own best
            fills = [max(ks, key=self.scores.__getitem__) for ks in self.fills.get(n, {}).values()]
            fills.sort(key=lambda k: (-self.scores[k], k))
            floor = self.scores[ranked[0]] * (1 - VALLEY)
            starts.extend([k for k in fills if self.scores[k] >= floor][:MATES])
            starts.extend([k for k in ranked if k[0] == card and card not in k[1]][:2])
            for l, ms in dict.fromkeys(starts):
                for j in range(5):
                    if l != card and ms[j] == card:
                        continue
                    for c in self.high + ([card] if l == card else []):
                        self._accept(n, l, ms[:j] + (c,) + ms[j + 1 :])

    def _team(self, key: Pair) -> en.Team:
        l, ms = key
        return en.Team(leader=self.by_id[l], members=tuple(self.by_id[c] for c in ms))

    def _batch(self, pool: Any, keys: list[Pair], index: int, refine: bool = False) -> list[float]:
        scores = []
        for i in range(0, len(keys), 4096):
            self.check()
            scores.extend(
                pool.batch_score(
                    [self._team(k) for k in keys[i : i + 4096]],
                    chart_indices=(index,),
                    refine_activation=True if refine else "lens",
                )
            )
        return scores

    def _filled(self, pool: Any) -> Any:
        """`pool` with every board as full as the game allows."""
        top = en.li.maxed_budget()
        granted = dict.fromkeys(pool.ctx.granted, top)
        ctx = replace(pool.ctx, granted=granted, plan_store=None, made_from=None)
        return en.pool_for(self.eng.pool, ctx, None, None)

    def search(self, song: str, seeds: Rows) -> tuple[dict[str, Rows], dict[str, dict[Pair, float]]]:
        """Each action's teams on a song, best first, and their scores on full boards."""
        self._seed(seeds)
        idx = self.eng.index[song]
        pool = en.pool_for(self.eng.pool, self.ctx, None, None)
        filled = self._filled(pool)
        try:
            # A new card's leading teams have their activation nodes refined, and those that lead then
            # have their own changes tried, until nothing is left to try or to refine.
            raised: set[Pair] = set()
            while True:
                while self.pending:
                    keys = sorted(self.pending)
                    self.pending.clear()
                    self.scores.update(zip(keys, self._batch(pool, keys, idx), strict=True))
                    first = {k for n in self.groups for k in self._order(n)[:FULL_FROM]}
                    keys = sorted(first - self.full.keys())
                    self.full.update(zip(keys, self._batch(filled, keys, idx), strict=True))
                    self._neighbours()
                keep = {n: self._first_full(n, ON_FULL) for n in self.groups}
                leading = {
                    k for n, ks in keep.items() if n.startswith("new:") for k in [*self._order(n)[:20], *ks]
                }
                keys = sorted(leading - raised)
                if not keys:
                    break
                raised.update(keys)
                for k, v in zip(keys, self._batch(pool, keys, idx, True), strict=True):
                    self.scores[k] = max(self.scores[k], v)
                self._neighbours()
        finally:
            pool.close()
            filled.close()
        result, full = {}, {}
        for n in self.groups:
            keys = list(dict.fromkeys([*self._order(n)[:25], *keep[n]]))
            if n.startswith("bloom:"):
                view = self.account.view(self.eng, ("bloom", n.split(":")[1]), None)
                try:
                    lens = self._batch(view.pool, keys, idx)
                    refined = self._batch(view.pool, keys, idx, True)
                    values = [max(x, y) for x, y in zip(lens, refined, strict=True)]
                    whole = self._filled(view.pool)
                    tops = self._batch(whole, keys, idx)
                    whole.close()
                finally:
                    view.pool.close()
            else:
                values = [self.scores[k] for k in keys]
                tops = [self.full[k] for k in keys]
            full[n] = {pair(k): v for k, v in zip(keys, tops, strict=True)}
            candidates: Rows = [[l, sorted(ms), v] for (l, ms), v in zip(keys, values, strict=True)]
            ranked = sorted(candidates, key=lambda r: -r[2])
            also = set(map(pair, keep[n]))
            result[n] = [r for i, r in enumerate(ranked) if i < LIMIT or pair(r) in also]
        return result, full

    def owned(self, chart: dict, rows: Rows) -> dict[Pair, tuple[float, float]]:
        """The scores of a chart's base teams on the account as it is, before any purchase and on full
        boards, taken as `search` takes those of the actions, or `per_chart` for a chart of a Rating."""
        keys = [self._key(l, ms) for l, ms in dict.fromkeys(map(pair, rows))]
        idx = self.eng.index[chart["song"]]
        filled = self._filled(self.eng.pool)
        if "holomem" in chart:
            by_max = chart["objective"] == "max"
            full = self._plain(filled, keys, idx, by_max)
            scores = [self._plain(self.eng.pool, keys, idx, by_max)]
            on = [[idx]] * len(keys)
            teams = [self._team(k) for k in keys]
            pairs = self.eng.pool.batch_both_per_chart(teams, on, on, [1] * len(keys), max_order=by_max)
            scores.append([v[0][by_max] for v in pairs])
        else:
            full = self._batch(filled, keys, idx)
            scores = [self._batch(self.eng.pool, keys, idx, refine) for refine in (False, True)]
        filled.close()
        return {pair(k): (max(x, y), z) for k, x, y, z in zip(keys, *scores, full, strict=True)}

    def _plain(self, pool: Any, keys: list[Pair], index: int, by_max: bool) -> list[float]:
        # one chart at a time: together, those with the same cast would share a board
        scores = pool.batch_score_per_chart(
            [self._team(k) for k in keys], chart_indices=[index], ceiling=by_max, max_order=by_max
        )
        return [v[0] for v in scores]

    def _own(self, card: str, rows: Rows) -> list[Pair]:
        """The single changes that put `card` in a chart's own leading teams."""
        out: dict[Pair, None] = {}
        for l, ms, *_ in rows[:CHART_PARENTS]:
            tried = [(l, [*ms[:j], card, *ms[j + 1 :]]) for j in range(5) if card not in ms]
            tried.append((card, ms))
            if card == l or card in ms:
                tried.append((l, ms))
            out.update(dict.fromkeys(k for k in (self._legal(*t) for t in tried) if k))
        return list(out)

    def _refine(
        self,
        pool: Any,
        teams: dict[tuple[int, str], list[Pair]],
        values: dict[tuple[int, Pair], float],
        counts: dict[str, list[int]],
        controls: dict[int, Pair],
        by_max: bool,
    ) -> None:
        """Raise `values` (chart, team) to the score with the activation nodes spent move by move, as
        `_batch` does on the first song: for all the teams of an action on the first chart it counts
        on, and on the others for those that lead there, the chart's own first ones and its base."""

        def refined(asks: dict[tuple[int, Pair], None]) -> dict[tuple[int, Pair], float]:
            self.check()
            on = [[i] for i, _ in asks]
            pairs = pool.batch_both_per_chart(
                [self._team(k) for _, k in asks], on, on, [1] * len(asks), max_order=by_max
            )
            return {ask: v[0][by_max] for ask, v in zip(asks, pairs, strict=True)}

        some = {n: on for n, on in counts.items() if on}
        lead = refined(dict.fromkeys((on[0], k) for n, on in some.items() for i in on for k in teams[i, n]))
        rest: dict[tuple[int, Pair], None] = {}
        for n, on in some.items():
            for i in on[1:]:
                led = sorted(teams[i, n], key=lambda k: -lead[on[0], k])[:REFINE_LED]
                here = sorted(teams[i, n], key=lambda k: -values[i, k])[:REFINE_HERE]
                rest.update(dict.fromkeys((i, k) for k in (controls[i], *led, *here) if (i, k) not in lead))
        for ask, v in (lead | refined(rest)).items():
            values[ask] = max(values.get(ask, v), v)

    def per_chart(
        self,
        charts: list[dict],
        groups: dict[str, Rows],
        bases: dict,
        worth: Callable[[dict, str, float], bool],
    ) -> tuple[dict[str, dict[str, Rows]], dict[str, dict[str, dict[Pair, float]]]]:
        """Each action's teams scored on every chart of one difficulty, sharing roster construction,
        and, where the action can count, their scores on full boards.
        `worth(chart, action, gain)`: whether the action can still count on that chart, `gain` being
        its best team over the base's; only there are its first teams refined."""
        engine = self.eng
        indices = [engine.index[c["song"]] for c in charts]
        keys = [c["key"] for c in charts]
        own = {i: self._key(*bases[k]["rows"][0][:2]) for i, k in zip(indices, keys, strict=True)}
        # the first song's order can leave out a team that the base bought boards for on another one: a
        # bloom is tried in all of those that hold its card
        planned = dict.fromkeys(self._key(l, ms) for b in bases.values() for l, ms, _ in b["rows"])
        results: dict[str, dict[str, Rows]] = {k: {} for k in keys}
        full: dict[str, dict[str, dict[Pair, float]]] = {k: {} for k in keys}
        subsets = [
            [n for n in groups if n.startswith("new:")],
            *[[n] for n in groups if n.startswith("bloom:")],
        ]
        for subset in subsets:
            self.check()
            if not subset:
                continue
            if subset[0].startswith("bloom:"):
                pool = self.account.view(engine, ("bloom", subset[0].split(":")[1]), None).pool
            else:
                pool = en.pool_for(engine.pool, self.ctx, None, None)
            filled = self._filled(pool)
            try:
                each = {}
                for n in subset:
                    card = n.split(":")[1]
                    held = [k for k in planned if card == k[0] or card in k[1]]
                    found = [self._key(l, ms) for l, ms, _ in groups[n]]
                    each[n] = list(dict.fromkeys([*own.values(), *found, *held]))
                by_max = charts[0]["objective"] == "max"
                values: dict[tuple[int, Pair], float] = {}
                teams: dict[tuple[int, str], list[Pair]] = {}
                counts: dict[str, list[int]] = {n: [] for n in subset}
                for i, chart in zip(indices, charts, strict=True):
                    self.check()
                    rows = bases[chart["key"]]["rows"]
                    for n in subset:
                        # the search ran on the first song: another chart's best team can be one
                        # change away from its own base and from none of those
                        teams[i, n] = list(dict.fromkeys([*each[n], *self._own(n.split(":")[1], rows)]))
                    known = sorted({k for n in subset for k in teams[i, n]})
                    plain = self._plain(pool, known, i, by_max)
                    values.update({(i, k): v for k, v in zip(known, plain, strict=True)})
                    base = values[i, own[i]]
                    some = [
                        n for n in subset if worth(chart, n, max(values[i, k] for k in teams[i, n]) / base)
                    ]
                    known = sorted({k for n in some for k in teams[i, n]})
                    tops = dict(zip(known, self._plain(filled, known, i, by_max), strict=True))
                    for n in some:
                        counts[n].append(i)
                        full[chart["key"]][n] = {pair(k): tops[k] for k in teams[i, n]}
                self._refine(pool, teams, values, counts, own, by_max)
                for i, key in zip(indices, keys, strict=True):
                    for n in subset:
                        results[key][n] = sorted(
                            [[l, sorted(ms), values[i, (l, ms)]] for l, ms in teams[i, n]],
                            key=lambda t: -t[2],
                        )
            finally:
                filled.close()
                pool.close()
        return results, full
