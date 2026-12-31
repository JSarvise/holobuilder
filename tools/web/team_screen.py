"""The team screen: the best teams of an account by the Max of a run, each valued on the Holomem
Boards that would be bought for it.

The search it stands in front of ranks teams on boards made without looking at the wallet and plans
the best of them afterwards; a team that only shines on the boards it can pay for may never be
planned. Here what every board gives is known first, bought alone at the price of the material that
runs out (`board_curves.py`), so a team's power is a sum of table entries and its notes a walk over
the chart, and a compiled search (`kernel/teamscreen.c`) tries every swap on that value.

It is an approximation that PROPOSES teams, nothing more: the caller plans each one within the
materials and its own judge scores it.

- `AccountTables`: what no song changes -- the cards, the boards and their price.
- `ChartTables`: that account on one chart, for the holomems that may lead.
- `propose`: the best teams of several charts at once, for the cards of one leading holomem.
- `propose_led`: the best teams of one chart when any holomem may lead.

Cards, charts, leaders and filters come from the caller; nothing here knows which goal of the page
asks. What is maximised is the Max of one run on one chart: every ACTIVE fires.
"""

from __future__ import annotations

import copy
import ctypes
import threading
from bisect import bisect_left
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial
from typing import Any

import board_plan_solver as bps
import numpy as np
import teamscreen as kernel
from board_curves import GREEN, LEVELS, NOTHING, STATS, BoardCurves, Purchase, Unreadable

from hbuilder.domain import song as song_domain
from hbuilder.domain.board import _GENERATION_BY_GROUPING, GROUPING_ALL_CAP
from hbuilder.domain.schema import LEADER_CONDITION_KIND, TEAM_WIDE_TARGET_KIND

BONUS_CAP = bps.SONG_YELLOW_CAP / 1000  # the song bonus past this is worth nothing
# The Overall Power a unit of skill effect or of song bonus is weighed with while a board is bought:
# the size of a developed team's. It only sets how a board splits its points.
TYPICAL_POWER = 300000.0
# the generations of a typical team, for the price the wallet settles at: how many members four
# groups of a middling size have (the first ones past the `BIGGEST` biggest)
TYPICAL_GENERATIONS = (2, 1, 1, 1)
BIGGEST = 3
# the prices tried for the green material, in power a unit, and for a reset
GREEN_PRICES = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.95, 1.1, 1.3, 1.6, 2.0, 3.0, 5.0)
RESET_PRICES = (0.0, 5.0, 10.0, 20.0, 40.0, 60.0, 90.0, 140.0, 220.0, 350.0, 600.0, 1200.0, 3000.0)
# how many members a bench board is bought for, among those its generation has in the team
BENCH_COUNTS = (0.0, 0.3, 1.0, 3.0)
# a board off the team is offered only the Connect classes the account has this many cards of
COMMON_CLASS = 8
# the worths of the skill effect the leader's boards are bought at
SKILL_PARTS = (0.1, 0.2, 0.3, 0.4, 0.5)
MOST_IN_GENERATION = 6  # 0..5 members
_POWER_OF = {"performance": 0, "technique": 1, "sense": 2, "all_stats": 3, "score": 4}
_TIE_SHARE = 1e-3  # far less than two strengths differ by
_ABSENT = -1e9  # the power of a board that cannot be bought: no team keeps it

SEED = 88172645463325252
ROOM = 64  # the teams a search keeps
SLACK = 0.06  # how far below the best a card's best team may be for the later climbs to try it
VALUED = 64  # the teams one thread values at a time
GIVEN = 2  # the teams of every other chart a chart climbs from
# When any holomem may lead (`propose_led`): the teams of others each leader climbs from, how many members
# apart from each other, and how far below the best a leader's own best may be for her search to go on.
# On seven charts of four accounts the best 24 teams are then those of a search five times as long under
# every leader, but for one tenth or lower
SHARED, SHARED_APART = 3, 2
LED_WITHIN = 0.02
# With a bonus, how far below the best a leader may be after one climb for the searches of the cards that
# have it to climb from her again: on five charts another climb lifts nine leaders in ten by less than 6 %,
# and half of them are 8 to 16 % below the best
LED_FAR = 0.12


@dataclass(frozen=True)
class Effort:
    """How far a chart's search goes: climbs per leader, and climbs from changed teams."""

    starts: int = 4
    kicks: int = 60


NORMAL, WIDE = Effort(), Effort(kicks=120)
ONE, GIVEN_ONLY = Effort(1, 0), Effort(0, 0)


@dataclass(frozen=True)
class Proposal:
    """A team by its cards' positions in `AccountTables.cards`; `value` orders it among the
    proposals and is never shown."""

    value: float
    leader: int
    members: tuple[int, ...]


def plan_inputs(card_ids: Sequence[str], opts: Mapping, *, maxed: bool) -> Any:
    """The account as a plan of its boards under the options `opts` starts from it
    (`board_plan_solver.account_plan`): every graph, price, owned node, budget and wallet. `card_ids`: the
    pool; any legal team of it names the request, and nothing read here depends on it. None when the
    account cannot be read."""
    team: list[str] = []
    held: set[str] = set()
    for card in card_ids:
        holomem = card.split("-")[1]
        if holomem not in held:
            held.add(holomem)
            team.append(card)
    return bps.account_plan(
        scenario="full-collection-maxed" if maxed else "account",
        song=None,
        pool=1,
        for_team=[team[0], *team[:5]],
        **opts,
    )


class AccountTables:
    """One account under one request: the cards, their boards' curves, and the price of the green
    material (and of a reset) at which a typical team's boards cost what the wallet holds."""

    levels = LEVELS  # the cooldown counts a board may be read at
    room = ROOM  # the teams each search of a chart keeps
    closed = 0  # `propose_led`'s best teams that have every change of one card tried

    def __init__(self, leaf: Any, plan: Any, cards: Sequence[Any]) -> None:
        self.cfg, self.cards = leaf.cfg, list(cards)
        self.curves = self._curves(leaf, plan)
        self.cooldown_step = self.curves.cooldown_step()
        # one caller at a time: the curves are bought on first use
        self.lock = threading.RLock()
        self.types = sorted({c.type for c in self.cards})
        if len(self.types) > kernel.NO_TYPE:
            raise Unreadable(f"{len(self.types)} card types")
        chr_of = {name: c for c, name in self.curves.names.items()}
        self.holomem = [chr_of[c.member] for c in self.cards]
        self.chrs = sorted(set(self.curves.boards) | set(self.holomem))
        names = {g for c in self.cards for g in c.generations} | set(_GENERATION_BY_GROUPING.values())
        self.gens = [*sorted(names), "-"]  # the last: a board that pays no generation
        if len(self.gens) > kernel.GENS:
            raise Unreadable(f"{len(self.gens)} generations")
        self.pays = {c: self._generation(c) for c in self.curves.boards}
        self.stats = np.array([[getattr(c.stats, s) for s in STATS] for c in self.cards], float)
        self.good_stats = np.sort(self.stats, axis=0)[-40:].mean(axis=0)
        classes = self.curves.classes
        self.classes = [k for k, _n in sorted(classes.items(), key=lambda x: (-x[0][1], x[0][0]))]
        self.common = [k for k, n in classes.items() if n >= COMMON_CLASS]
        self.price = 0.0
        self._casts: dict[tuple, _Cast] = {}
        self._settle_prices()

    def _curves(self, leaf: Any, plan: Any) -> BoardCurves:
        return BoardCurves(leaf, plan)

    def shortened(self, card: int, level: int) -> float:
        """What the card's interval is shortened by (`interval / (1 + it)`) with `level` cooldown nodes."""
        return self.cooldown_step * level

    def _generation(self, c: str) -> int:
        """The generation the board's greens pay most; a board that pays two, the same to both, is
        read as the first one's."""
        got: dict[int, float] = {}
        for effects in self.curves.boards[c].effects.values():
            for e in effects:
                if e.scope == "grouping":
                    name = _GENERATION_BY_GROUPING.get(e.grouping, e.grouping)  # type: ignore[arg-type]
                    g = self.gens.index(name) if name in self.gens else len(self.gens) - 1
                    got[g] = got.get(g, 0.0) + e.value
        return min(got, key=lambda g: (-got[g], g)) if got else len(self.gens) - 1

    def worth(
        self,
        bought: Purchase,
        own: Sequence[float] = NOTHING,
        team: Sequence[float] = NOTHING,
        price: float | None = None,
    ) -> float:
        """The power a board gives with those stats under its rates, less what it costs."""
        g = bought.gives
        return (
            g.get("team", 0.0)
            + g.get("own", 0.0)
            + sum(g.get(("own rate", s), 0.0) * own[s] for s in range(3))
            + sum(g.get(("team rate", s), 0.0) * team[s] for s in range(3))
            - (self.price if price is None else price) * bought.green
            - self.curves.reset_price * bought.drops
        )

    def bench(
        self, cast: tuple[frozenset[str], str], c: str, count: float = 1.0, price: float | None = None
    ) -> Purchase:
        """Holomem `c`'s board off the team, bought for `count` members of its generation."""
        singers, scope = cast
        sings = c in singers
        got = self.curves.buy(
            c,
            "bench",
            sings=sings,
            scope=scope if sings or scope == "all" else "",
            count=count,
            price=self.price if price is None else price,
            bonus_worth=TYPICAL_POWER / (1 + BONUS_CAP / 2),
            classes=self.classes if sings else self.common,
        )
        assert got is not None  # the root alone is always within the points
        return got

    def groups(
        self, cast: tuple[frozenset[str], str], price: float | None = None
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Per generation and number of its members: what its boards' greens give each of them per
        stat, the rest those boards give net of their cost, their green, and their song bonus."""
        shape = (len(self.gens), MOST_IN_GENERATION)
        group, flat, green, bonus = (np.zeros(shape) for _ in range(4))
        for g in range(len(self.gens)):
            mine = [c for c in sorted(self.pays) if self.pays[c] == g]
            if not mine:
                continue
            bought: dict[float, tuple] = {}
            for n in range(MOST_IN_GENERATION):
                best = None
                for count in BENCH_COUNTS:
                    if count > n:
                        break
                    if count not in bought:
                        some = [self.bench(cast, c, count, price) for c in mine]
                        bought[count] = (
                            sum(x.gives.get("group", 0.0) for x in some),
                            sum(self.worth(x, price=price) for x in some),
                            sum(x.green for x in some),
                            sum(x.gives.get("bonus", 0.0) for x in some),
                        )
                    each, rest, spent, sung = bought[count]
                    each = min(float(GROUPING_ALL_CAP), each)
                    value = 3 * n * each + rest
                    if best is None or value > best[0]:
                        best = (value, each, rest, spent, sung)
                assert best is not None
                _v, group[g, n], flat[g, n], green[g, n], bonus[g, n] = best
        return group, flat, green, bonus

    def _settle_prices(self) -> None:
        """The lowest price of the green material at which a typical team's boards cost no more than
        the wallet holds, then the lowest price of a reset at which they drop no more nodes than
        the cap allows. The prices are a fixed list, so the boards at each are bought once."""
        nobody: tuple[frozenset[str], str] = (frozenset(), "")
        if self.curves.wallet is not None:
            size = [sum(p == g for p in self.pays.values()) for g in range(len(self.gens) - 1)]
            groups = sorted(range(len(size)), key=lambda g: -size[g])[BIGGEST:]
            wallet = self.curves.wallet.get(GREEN, 0)
            low, high = 0, len(GREEN_PRICES) - 1
            while high - low > 1:
                mid = (low + high) // 2
                green = self.groups(nobody, GREEN_PRICES[mid])[2]
                spent = green[:, 0].sum()
                spent += sum(green[g, n] - green[g, 0] for g, n in zip(groups, TYPICAL_GENERATIONS))
                low, high = (mid, high) if spent > wallet else (low, mid)
            self.price = GREEN_PRICES[high]
        if self.curves.max_resets is not None:
            low, high = -1, len(RESET_PRICES) - 1
            while high - low > 1:
                mid = (low + high) // 2
                self.curves.reset_price = RESET_PRICES[mid]
                drops = sum(self.bench(nobody, c).drops for c in self.pays)
                low, high = (mid, high) if drops > self.curves.max_resets else (low, mid)
            self.curves.reset_price = RESET_PRICES[high]

    def cast(self, chart: Any) -> _Cast:
        """The boards' tables for a chart's singers (songs of one cast share them)."""
        singers = frozenset(chart.singers or ())
        key = (singers, chart.singer_type if singers else "all")
        if key not in self._casts:
            self._casts[key] = _Cast(self, key)
        return self._casts[key]


class _Cast:
    """What the boards add for one song's singers: the generations' tables, and per card and
    cooldown count what her board adds as a member over the one she has off the team."""

    def __init__(self, account: AccountTables, key: tuple[frozenset[str], str]) -> None:
        self.account, self.key = account, key
        singers, self.scope = key
        self.singers = singers
        self.group, self.flat, _green, bonus = account.groups(key)
        n = len(account.cards)
        self.power, self.bonus = np.full((n, LEVELS), _ABSENT), np.zeros((n, LEVELS))
        self.kept_power, self.kept_bonus = self.power.copy(), self.bonus.copy()
        # a song everyone sings counts every board's bonus, with one member of each generation
        self.total = float(bonus[:, 1].sum() if self.scope == "all" else bonus[:, 0].sum())
        self.leads: dict[str, list[kernel.Lead]] = {}
        self.off: dict[str, tuple[float, float]] = {}  # each board off the team: its worth and bonus
        for c in account.chrs:
            mine = [i for i, holomem in enumerate(account.holomem) if holomem == c]
            if c not in account.curves.boards:
                for power in (self.power, self.kept_power):
                    power[mine, 0] = 0.0  # no board: nothing to add, nothing to buy
                continue
            bench = account.bench(key, c)
            rest = account.worth(bench) + 3 * bench.gives.get("group", 0.0)
            self.off[c] = rest, bench.gives.get("bonus", 0.0)
            if mine:
                self._member(c, mine)

    def buy(self, c: str, role: str, **how: Any) -> Purchase | None:
        sings = c in self.singers
        return self.account.curves.buy(
            c,
            role,
            sings=sings,
            scope=self.scope if sings or self.scope == "all" else "",
            price=self.account.price,
            bonus_worth=TYPICAL_POWER / (1 + BONUS_CAP / 2),
            classes=self.account.classes,
            **how,
        )

    def _member(self, c: str, mine: list[int]) -> None:
        stats, worth = self.account.stats, self.account.worth
        rest, off = self.off[c]
        room = min(BONUS_CAP, max(0.0, BONUS_CAP - (self.total - off)))  # what the others leave
        # one board gives up the bonus the others already fill, another keeps the holomem's whole
        # bonus: the team decides which it needs
        for power, bonus, left in (
            (self.power, self.bonus, room),
            (self.kept_power, self.kept_bonus, BONUS_CAP),
        ):
            for k in range(self.account.levels):
                got = self.buy(
                    c, "member", rates=(tuple(stats[mine].max(axis=0)), NOTHING), level=k, room=left
                )
                if got is None:
                    continue
                bonus[mine, k] = got.gives.get("bonus", 0.0) - off
                for i in mine:
                    power[i, k] = worth(got, stats[i]) + 3 * got.gives.get("group", 0.0) - rest

    def lead(self, c: str) -> list[kernel.Lead]:
        """The boards holomem `c` may lead with: outside the team, and with each of her own cards
        in it at each cooldown count, for several worths of the skill effect."""
        if c not in self.leads:
            self.leads[c] = self._lead(c)
        return self.leads[c]

    def _lead(self, c: str) -> list[kernel.Lead]:
        account = self.account
        mine = [i for i, holomem in enumerate(account.holomem) if holomem == c]
        plain = (ctypes.c_double * 3)()
        if c not in account.curves.boards:
            return [kernel.Lead(0.0, plain, 0.0, 0.0, i, 0) for i in (-1, *mine)]
        out: list[kernel.Lead] = []
        seen: set[tuple] = set()
        sums = tuple(5 * account.good_stats)
        rest, off = self.off[c]
        room = BONUS_CAP - min(BONUS_CAP, self.total - off)
        for level in (None, *range(account.levels)):
            role = "lead" if level is None else "both"
            if role == "both" and not mine:
                continue
            own = NOTHING if level is None else tuple(account.stats[mine].max(axis=0))
            for part in SKILL_PARTS:
                got = self.buy(
                    c, role, rates=(own, sums), level=level, skill_worth=part * TYPICAL_POWER, room=room
                )
                if got is None:
                    continue
                same = (level, got.nodes, tuple(sorted(got.cards.items())))
                if same in seen:
                    continue
                seen.add(same)
                g = got.gives
                rate = (ctypes.c_double * 3)(*(g.get(("team rate", s), 0.0) for s in range(3)))
                for i in [-1] if level is None else mine:
                    power = account.worth(got, NOTHING if i < 0 else account.stats[i])
                    power += 3 * g.get("group", 0.0) - rest
                    bonus = g.get("bonus", 0.0) - off
                    out.append(kernel.Lead(power, rate, g.get("skill", 0.0), bonus, i, level or 0))
        return out


@dataclass(frozen=True)
class _Strength:
    """An ACTIVE's or a SPECIAL's strength, in percent: before and from a combo on, and for a team
    that meets a gate."""

    before: float
    after: float
    combo: int = 0
    gated: float = 0.0
    gate: Any = None


# second effects that change nothing when every ACTIVE fires and every note is a PERFECT
_IDLE = ("activation_rate", "judgment", "life")


def _everyone(target: Any) -> bool:
    return target is None or getattr(target, "kind", None) == TEAM_WIDE_TARGET_KIND


def _asks(gate: Any) -> bool:
    """Whether `ChartTables._gate` has a place for the gate."""
    kinds = ("type", "generation", LEADER_CONDITION_KIND)
    return gate is None or (gate.operator == "gte" and gate.kind in kinds)


def _grows(skill: Any) -> bool:
    """Whether `ChartTables._strength` can read the skill's override."""
    gate = None if skill.override is None else skill.override.condition
    if gate is None or gate.kind != "run_state":
        return skill.override is None or (gate is not None and _asks(gate))
    return gate.target == "life" or (gate.target == "combo" and gate.operator == "gte")


def _raises(target: Any) -> bool:
    """Whether `ChartTables._targets` has a place for the target."""
    return target is not None and target.kind in ("type", "generation")


def reads(cards: Iterable[Any]) -> bool:
    """Whether every card's skills have a place in the tables. A pool with one that has none is
    searched without the team screen."""
    try:
        for card in cards:
            _readable(card)
    except Unreadable:
        return False
    return True


def _readable(card: Any) -> None:
    """`Unreadable` when a skill of the card has a shape the tables have no place for: read as
    another it would put the card in teams it does not belong to."""
    active, special, passive = (card.skill(kind) for kind in ("ACTIVE", "SPECIAL", "PASSIVE"))
    outfit = card.costume_skill
    lift, rider = getattr(active, "rider", None), getattr(outfit, "rider", None)
    fits = (
        active is not None
        and special is not None
        and active.effect_type == special.effect_type == "score"
        and _everyone(active.target)
        and _everyone(special.target)
        and special.condition is None
        and _asks(active.condition)
        and _grows(active)
        and _grows(special)
        and len(card.generations) <= kernel.CARD_GENS
        and (
            lift is None
            or lift.effect_type in _IDLE
            or (lift.effect_type == "score" and _everyone(lift.target) and _asks(lift.condition))
        )
        and (special.rider is None or special.rider.effect_type in _IDLE)
        and (
            passive is None
            or (
                passive.override is None
                and passive.effect_type in _POWER_OF
                and passive.target is not None
                and (passive.target.kind == "self" or _raises(passive.target))
                and _asks(passive.condition)
                and (passive.rider is None or passive.rider.effect_type in _IDLE)
            )
        )
        and (
            outfit is None
            or (
                outfit.override is None
                and outfit.effect_type in _POWER_OF
                and (_everyone(outfit.target) or _raises(outfit.target))
                and _asks(outfit.condition)
                and (
                    rider is None
                    or (rider.effect_type == "score" and _everyone(rider.target) and _asks(rider.condition))
                )
            )
        )
    )
    if not fits:
        raise Unreadable(f"{card.id}: a skill of a shape it does not know")


class ChartTables:
    """The account on one chart, with the boards of the holomems that may lead."""

    def __init__(
        self,
        account: AccountTables,
        chart: Any,
        leaders: Sequence[int],
        must: Sequence[int] = (),
        apart: bool = False,
    ) -> None:
        self.account, self.leaders = account, list(leaders)
        cfg = account.cfg
        cast = self.cast = account.cast(chart)
        times = song_domain._chart_times(chart)
        weights, perfect = song_domain._chart_weights(chart, cfg.platform, bool(cfg.song_auto))
        self.lanes = (len(times) + 7) // 8 * 8
        weight = self.weight = np.zeros(self.lanes, np.float32)
        weight[: len(times)] = weights
        self._keep: list[Any] = []  # what the kernel's structures point into
        w = self.world = kernel.World()
        self._cards(chart, times, set(must))
        starts, options = [0], []
        leading = {account.holomem[i] for i in leaders}
        for c in account.chrs:
            options += cast.lead(c) if c in leading else []
            starts.append(len(options))
        w.lead = self._held((kernel.Lead * max(1, len(options)))(*options))
        w.lead_from = self._array(starts, ctypes.c_int)
        w.weight = self._array(weight, ctypes.c_float)
        w.group, w.flat = self._array(cast.group), self._array(cast.flat)
        w.notes, w.lanes, w.gens, w.apart = len(times), self.lanes, len(account.gens), int(apart)
        w.levels, w.cards = account.levels, len(account.cards)
        power_up = (cfg.account.power_up_permyriad or 0) if cfg.account else 0
        w.up = 1.0 + power_up / 1e4
        # every board's cost is off its worth, so the wallet is power until it is spent
        wallet = account.curves.wallet
        w.base = account.price * wallet.get(GREEN, 0) if wallet is not None else 0.0
        w.unit = song_domain.SCORE_COEFFICIENT * chart.music_coefficient() / perfect
        w.bonus, w.cap = cast.total, BONUS_CAP
        w.weight_sum = float(weight.sum())

    def beside(self, others: Sequence[ChartTables], shares: Sequence[float] = ()) -> ChartTables:
        """These tables with those of other charts: a team is worth its mean over all of them, or the sum
        of those `shares` of its value on each."""
        link = None
        for k, tables in reversed([*enumerate([self, *others])]):
            tables.world.share = shares[k] if shares else 1 / (1 + len(others))
            if link is not None:
                tables.world.next = ctypes.pointer(link._held(link.world))
                tables._held(link)
            link = tables
        return self

    def asking(self, must: Iterable[int]) -> ChartTables:
        """These tables for a search whose teams all have the cards `must`."""
        other = copy.copy(self)
        other._keep = [self]  # the arrays are its own
        cards = other._held((kernel.Card * len(self.account.cards))())
        ctypes.memmove(cards, self.world.card, ctypes.sizeof(cards))
        for i, card in enumerate(cards):
            card.must = int(i in must)
        other.world = kernel.World()
        ctypes.memmove(ctypes.byref(other.world), ctypes.byref(self.world), ctypes.sizeof(kernel.World))
        other.world.card = cards
        return other

    def _held(self, thing: Any) -> Any:
        self._keep.append(thing)
        return thing

    def _array(self, values: Any, kind: Any = ctypes.c_double) -> Any:
        arr = self._held(np.ascontiguousarray(values, dtype=np.dtype(kind)))
        return arr.ctypes.data_as(ctypes.POINTER(kind))

    def _strength(self, skill: Any) -> _Strength:
        """The skill's strength as this run reads its override: a combo is reached on a note (never
        on AUTO, whose combo stays at 0), the LIFE stays as assumed, a type or a generation asks the
        team."""
        cfg = self.account.cfg
        low, over = float(skill.magnitude), skill.override
        if over is None:
            return _Strength(low, low)
        high, gate = max(low, float(over.magnitude)), over.condition
        if gate.kind == "run_state" and gate.target == "combo" and gate.operator == "gte":
            return _Strength(low, low if cfg.song_auto else high, gate.count)
        if gate.kind == "run_state" and gate.target == "life":
            life = cfg.run_state.life
            now = high if (life >= gate.count if gate.operator == "gte" else life <= gate.count) else low
            return _Strength(now, now)
        self._gate(gate)
        return _Strength(low, low, 0, high, gate)

    def _gate(self, condition: Any) -> tuple[int, int, int]:
        account = self.account
        if condition is None:
            return kernel.ALWAYS, 0, 0
        if condition.operator == "gte" and condition.kind == "type":
            known = condition.target in account.types
            at = account.types.index(condition.target) if known else kernel.NO_TYPE
            return kernel.OF_TYPE, at, condition.count
        if condition.operator == "gte" and condition.kind == "generation":
            # a generation no card of the pool has: the counter no card feeds
            at = account.gens.index(condition.target if condition.target in account.gens else "-")
            return kernel.OF_GENERATION, at, condition.count
        if condition.operator == "gte" and condition.kind == LEADER_CONDITION_KIND:
            at = account.gens.index(condition.target if condition.target in account.gens else "-")
            return kernel.OF_LEADER, at, 1
        raise Unreadable(f"a gate on {condition.kind} {condition.target}")

    def _targets(self, target: Any) -> tuple[int, int, int]:
        """Whom a passive or an outfit raises: the best `count` of a type or a generation."""
        account = self.account
        if target is not None and target.kind == "type":
            known = target.value in account.types
            at = account.types.index(target.value) if known else kernel.NO_TYPE
            return kernel.OF_TYPE, at, target.count
        if target is not None and target.kind == "generation":
            at = account.gens.index(target.value if target.value in account.gens else "-")
            return kernel.OF_GENERATION, at, target.count
        raise Unreadable(f"a skill on {getattr(target, 'kind', None)}")

    def _cards(self, chart: Any, times: Sequence[float], must: set[int]) -> None:
        """The cards' rows: who they are, their skills on these notes and what their boards add."""
        account, cast, w = self.account, self.cast, self.world
        cards = account.cards
        actives = [c.skill("ACTIVE") for c in cards]
        specials = [c.skill("SPECIAL") for c in cards]
        for c in cards:
            _readable(c)
        active = [self._strength(s) for s in actives]
        special = [self._strength(s) for s in specials]
        # a skill that grows with the team has a second row, after every card's own
        more = [i for i, s in enumerate(active) if s.gate is not None]
        more_cue = [i for i, s in enumerate(special) if s.gate is not None]
        rows = np.zeros((len(cards) + len(more), LEVELS, self.lanes), np.float32)
        cue = np.zeros((len(cards) + len(more_cue), 5), np.float32)
        cue_from = np.array([bisect_left(times, q) for q in chart.special_cues], np.int32)
        cue_to = np.zeros((len(cards), 5), np.int32)
        if len(cue_from) != 5:
            raise Unreadable(f"{len(cue_from)} SPECIAL cues")
        permil = (account.cfg.account.memory_permil or 0) if account.cfg.account else 0
        out = self._held((kernel.Card * len(cards))())
        typ, gen = {t: i for i, t in enumerate(account.types)}, {g: i for i, g in enumerate(account.gens)}
        chrs = {c: i for i, c in enumerate(account.chrs)}
        for i, c in enumerate(cards):
            r = out[i]
            r.chr, r.type, r.must = chrs[account.holomem[i]], typ[c.type], int(i in must)
            gens = [gen[g] for g in sorted(c.generations)]
            if len(gens) > kernel.CARD_GENS:
                raise Unreadable(f"{c.id}: {len(gens)} generations")
            r.gen[:] = [*gens, *[-1] * (kernel.CARD_GENS - len(gens))]
            r.stat[:] = account.stats[i]
            r.memory = sum(-(-int(s) * permil // 1000) for s in account.stats[i])
            r.power[:], r.bonus[:] = cast.power[i], cast.bonus[i]
            r.kept_power[:], r.kept_bonus[:] = cast.kept_power[i], cast.kept_bonus[i]
            r.active = kernel.Gate(*self._gate(actives[i].condition))
            rank = more_rank = max(active[i].before, active[i].after)
            spans = [(i, active[i].before, active[i].after)]
            if active[i].gate is not None:
                r.active_more = kernel.Gate(*self._gate(active[i].gate))
                r.active_more_row, more_rank = len(cards) + more.index(i), active[i].gated
                spans.append((r.active_more_row, active[i].gated, active[i].gated))
            self._windows(rows, spans, i, actives[i], active[i].combo, times)
            lift = actives[i].rider
            if lift is not None and lift.effect_type == "score":
                r.lift, r.lift_gate = lift.magnitude / 100, kernel.Gate(*self._gate(lift.condition))
            # a passive that raises the strongest ACTIVE takes, between equal ones, the earlier slot,
            # and the slot order is free: read as the one whose windows are worth more on this chart
            share = _TIE_SHARE * float(rows[i, account.levels // 2] @ self.weight) / float(self.weight.sum())
            r.rank, r.more_rank = rank + share, more_rank + share
            s = special[i]
            if s.gate is not None:
                r.special_more = kernel.Gate(*self._gate(s.gate))
                r.special_more_row = len(cards) + more_cue.index(i)
                cue[r.special_more_row] = s.gated / 100
            for q, at in enumerate(chart.special_cues):
                cue_to[i, q] = bisect_left(times, at + specials[i].duration)
                cue[i, q] = (s.after if cue_from[q] >= s.combo else s.before) / 100
            self._passive(r, c.skill("PASSIVE"))
            self._outfit(r, c.costume_skill)
        w.card = out
        w.active, w.cue = self._array(rows, ctypes.c_float), self._array(cue, ctypes.c_float)
        w.cue_from, w.cue_to = self._array(cue_from, ctypes.c_int), self._array(cue_to, ctypes.c_int)

    def _windows(
        self,
        rows: np.ndarray,
        spans: list[tuple],
        card: int,
        skill: Any,
        combo: int,
        times: Sequence[float],
    ) -> None:
        """The ACTIVE's strength on each note, for every cooldown count: a window opens at each
        multiple of the interval, and its strength is the one of the combo it opens at."""
        for k in range(self.account.levels):
            every = skill.interval / (1.0 + self.account.shortened(card, k))
            at = every
            turn = 1
            while at <= times[-1] + 1:
                first, last = bisect_left(times, at), bisect_left(times, at + skill.duration)
                for row, before, after in spans:
                    rows[row, k, first:last] = (after if first >= combo else before) / 100
                turn += 1
                at = turn * every

    def _passive(self, r: kernel.Card, skill: Any) -> None:
        r.passive_what = -1
        if skill is None:
            return
        r.passive_what, r.passive = _POWER_OF[skill.effect_type], skill.magnitude / 100
        r.passive_gate = kernel.Gate(*self._gate(skill.condition))
        if skill.target.kind != "self":
            r.to_kind, r.to_value, r.to_count = self._targets(skill.target)

    def _outfit(self, r: kernel.Card, skill: Any) -> None:
        r.outfit_what = -1
        if skill is None:
            return
        r.outfit_what, r.outfit = _POWER_OF[skill.effect_type], skill.magnitude / 100
        r.outfit_gate = kernel.Gate(*self._gate(skill.condition))
        if not _everyone(skill.target):
            r.outfit_kind, r.outfit_value, r.outfit_count = self._targets(skill.target)
        if skill.rider is not None:
            r.rider = skill.rider.magnitude / 100
            r.rider_gate = kernel.Gate(*self._gate(skill.rider.condition))

    def search(
        self,
        pool: Sequence[int],
        effort: Effort,
        given: Sequence[kernel.Row] = (),
        stop: Any = None,
        leaders: Sequence[int] | None = None,
    ) -> list[tuple[float, int, tuple[int, ...], tuple[int, ...]]]:
        """The best teams of the chart, with their cooldown nodes. `leaders`: some of the chart's."""
        return kernel.search(
            self.world,
            self.leaders if leaders is None else leaders,
            pool,
            starts=effort.starts,
            kicks=effort.kicks,
            slack=SLACK,
            seed=SEED,
            room=self.account.room,
            given=given,
            stop=stop,
        )[0]


Found = tuple[float, int, tuple[int, ...], tuple[int, ...]]  # (value, leader, members, their nodes)


class _Threads:
    """Searches run at the same time; `check`, called while they work, ends them all by raising."""

    def __init__(self, threads: int, check: Callable[[], None] | None) -> None:
        self.check, self.stop = check, ctypes.c_int(0)
        self.pool = ThreadPoolExecutor(max_workers=max(1, threads), thread_name_prefix="team-screen")

    def __enter__(self) -> _Threads:
        return self

    def __exit__(self, kind: Any, *_: Any) -> None:
        if kind is not None:
            self.stop.value = 1  # the climbs under way end at their next step
        self.pool.shutdown()

    def values(self, world: kernel.World, rows: Sequence[kernel.Row]) -> list[float]:
        """What each team is worth, `VALUED` of them to a call."""
        parts: dict[Hashable, Any] = {
            k: partial(self._value, world, rows[k : k + VALUED]) for k in range(0, len(rows), VALUED)
        }
        return [value for part in self.run(parts).values() for value in part]

    @staticmethod
    def _value(world: kernel.World, rows: Sequence[kernel.Row]) -> list[float]:
        return kernel.evaluate(world, rows)[0]

    def run(self, jobs: Mapping[Hashable, Callable[[], Any]]) -> dict[Hashable, Any]:
        futures = {key: self.pool.submit(job) for key, job in jobs.items()}
        waiting: Any = set(futures.values())
        while waiting:
            waiting = wait(waiting, timeout=0.2).not_done
            if self.check is not None:
                self.check()
        return {key: future.result() for key, future in futures.items()}


def settled(
    tables: ChartTables, teams: Sequence[tuple[int, Sequence[int]]], threads: int = 1
) -> list[tuple[float, tuple[int, ...]]]:
    """Each team `(leader, members)` at its best cooldown nodes: its value by the screen, and those nodes."""
    size = -(-len(teams) // max(1, 4 * threads)) or 1
    parts: dict[Hashable, Any] = {
        k: partial(_settled, tables.world, teams[k : k + size]) for k in range(0, len(teams), size)
    }
    with _Threads(threads, None) as at_once:
        return [found for part in at_once.run(parts).values() for found in part]


def ordered(
    account: AccountTables, chart: Any, teams: Sequence[Proposal], threads: int = 1
) -> list[Proposal]:
    """`teams` by the screen's value on the chart, best first, each at that value."""
    with account.lock:
        tables = ChartTables(account, chart, sorted({t.leader for t in teams}))
        values = settled(tables, [(t.leader, t.members) for t in teams], threads)
    made = [Proposal(value, t.leader, t.members) for t, (value, _nodes) in zip(teams, values)]
    return sorted(made, key=lambda p: (-p.value, p.leader, p.members))


def _settled(world: kernel.World, teams: Sequence[tuple[int, Sequence[int]]]) -> list:
    return [kernel.settled(world, *team) for team in teams]


def _best(rows: Iterable[Found], keep: int, led: int = 0) -> list[Proposal]:
    """The best `keep` teams of `rows`, each once, and the best one of each of the first `led` leaders
    whose best is not among them."""
    best: dict[tuple[int, tuple[int, ...]], float] = {}
    for value, leader, members, _level in rows:
        team = (leader, tuple(sorted(members)))
        best[team] = max(value, best.get(team, kernel.NONE))
    order = sorted(best.items(), key=lambda x: (-x[1], x[0]))
    heads: dict[int, int] = {}  # leader -> the place of her best team
    for place, ((leader, _members), _value) in enumerate(order):
        heads.setdefault(leader, place)
    more = [place for place in list(heads.values())[:led] if place >= keep]
    return [
        Proposal(order[k][1], *order[k][0]) for k in (*range(min(keep, len(order))), *more) if order[k][1] > 0
    ]


def _hers(rows: Iterable[Found], leader: int) -> list[kernel.Row]:
    """The best teams of one leader among `rows`, for a search under her alone to go on from."""
    return [row[1:] for row in sorted((r for r in rows if r[1] == leader), reverse=True)[: SHARED + 1]]


def propose(
    account: AccountTables,
    charts: Mapping[Hashable, Any],
    *,
    leaders: Sequence[int],
    pool: Sequence[int],
    must: Sequence[int] = (),
    apart: bool = False,
    keep: int,
    effort: Effort = NORMAL,
    threads: int = 1,
    check: Callable[[], None] | None = None,
    told: Callable[[Hashable], None] | None = None,
    led: int = 0,
) -> dict[Hashable, list[Proposal]]:
    """The best `keep` teams of each chart, best first, each led by one of `leaders`. The charts
    are searched apart, then each climbs from the best teams of the others: a holomem's songs want
    much the same team. The answer does not depend on `threads`.

    `leaders`, `pool`, `must`: positions in `account.cards`; `must` are members of every team;
    `apart`: no member is the leader's holomem. `check` is called while it works and ends it by
    raising. `told(chart)`: that chart's tables are about to be made. `led`: the best team of each of
    the first `led` leaders is among the teams, past `keep` if need be; each is searched alone too."""
    tables: dict[Hashable, ChartTables] = {}
    with account.lock:
        for key, chart in charts.items():
            if check is not None:
                check()
            if told is not None:
                told(key)
            tables[key] = ChartTables(account, chart, leaders, must, apart)
    with _Threads(threads, check) as at_once:
        # each leader alone beside the search of all of them, not after it: with one holomem's outfits
        # these are all there is to do at once
        each = [(key, i) for key in tables for i in leaders] if led and len(leaders) > 1 else []
        jobs: dict[Hashable, Any] = {
            (key, None): partial(table.search, pool, effort, (), at_once.stop)
            for key, table in tables.items()
        }
        jobs |= {
            (key, i): partial(tables[key].search, pool, effort, (), at_once.stop, [i]) for key, i in each
        }
        first = at_once.run(jobs)
        found = {key: first[key, None] for key in tables}
        if len(tables) > 1:
            given = {
                key: list(
                    dict.fromkeys(row[1:] for k, rows in found.items() if k != key for row in rows[:GIVEN])
                )
                for key in tables
            }
            more = at_once.run(
                {
                    key: partial(table.search, pool, GIVEN_ONLY, given[key], at_once.stop)
                    for key, table in tables.items()
                }
            )
            found = {key: [*rows, *more[key]] for key, rows in found.items()}
        for key, i in each:
            found[key] = [*found[key], *first[key, i]]
    return {key: _best(rows, keep, led) for key, rows in found.items()}


def _opens(card: Any, gate: Any) -> bool:
    """Whether the card counts for a gate on the members' type or generation."""
    if gate is None or gate.kind not in ("type", "generation"):
        return True
    return card.type == gate.target if gate.kind == "type" else gate.target in card.generations


def _opening(
    account: AccountTables, leader: int, pool: Sequence[int], must: Sequence[int], apart: bool
) -> kernel.Row | None:
    """The team a leader's search starts from: the cards asked for, then the strongest that count for
    her outfit's gate. A gate that asks for two such cards is out of reach of a climb that changes
    one member at a time from a team without any."""
    skill = account.cards[leader].costume_skill
    gate = None if skill is None else skill.condition
    raised = None if skill is None else _POWER_OF.get(skill.effect_type)
    total = account.stats.sum(axis=1)
    worth = total if raised not in (0, 1, 2) else account.stats[:, raised] + total / 3
    order = sorted(pool, key=lambda i: (not _opens(account.cards[i], gate), -worth[i], i))
    members: list[int] = []
    taken = {account.holomem[leader]} if apart else set()
    for i in (*must, *order):
        if len(members) < 5 and account.holomem[i] not in taken:
            taken.add(account.holomem[i])
            members.append(i)
    if len(members) < 5 or not set(must) <= set(members):
        return None
    return leader, tuple(sorted(members)), (account.levels // 2,) * 5


def propose_led(
    account: AccountTables,
    chart: Any,
    *,
    leaders: Sequence[int],
    pool: Sequence[int],
    must: Sequence[int] = (),
    apart: bool = False,
    keep: int,
    effort: Effort = NORMAL,
    threads: int = 1,
    check: Callable[[], None] | None = None,
    led: int = 0,
    bonus: Sequence[float] = (),
    beside: Sequence[Any] = (),
    shares: Sequence[float] = (),
    points: tuple[float, Sequence[float]] | None = None,
    chances: Callable[[ChartTables, Any], None] | None = None,
) -> list[Proposal]:
    """The best `keep` teams of one chart, best first, when cards of several holomems may lead
    (`propose`'s arguments otherwise). A search as long as `propose`'s under every leader would go
    over much the same teams each time, so: a short one under each, from a team that opens her outfit;
    then every leader climbs from the best teams of all; and only the leaders whose best is within
    `LED_WITHIN` of the best of all get the whole search. With `led`, so does each of the first `led`
    leaders, alone: a search under several goes on from the best teams of all of them, which are
    seldom hers. The answer does not depend on `threads`.

    `bonus`, by position in `account.cards`: the share a card adds to the score of a team with it, of
    which the largest among the members counts (an event's song bonus); a proposal's value has it in.
    Such a card is worth the same in every team, so the teams with each one are searched apart, the
    card a member of all of them, beside those with none.

    `beside`: more charts, a team then worth its mean over all of them, or the sum of the `shares` of
    its value on each. `points`: what a Live's points add to a score, and by position in `account.cards`
    the share of them each member adds, a team then worth those points. `chances`: gives a chart's tables
    what makes each ACTIVE fire (`team_expected.chances`), a team then worth its expected score: the
    climbs under every leader are by the Max, which costs a fifth of it, and the teams they leave are
    valued by it for the rest."""
    groups: dict[str, list[int]] = {}
    for i in leaders:
        groups.setdefault(account.holomem[i], []).append(i)
    most = max((bonus[i] for i in must), default=0.0) if bonus else 0.0
    held = {account.holomem[i] for i in must}
    carriers = [
        i for i in pool if bonus and bonus[i] > most and len(must) < 5 and account.holomem[i] not in held
    ]
    # a search's own cards: None, those asked for; a carrier, she too
    asked: dict[int | None, tuple[int, ...]] = {None: tuple(must)}
    asked |= {i: (*must, i) for i in carriers}

    far = 0.0

    def worth(members: Iterable[int]) -> float:
        return 1.0 + max(bonus[i] for i in members) if bonus else 1.0

    def sides(members: Iterable[int]) -> list[int | None]:
        """The searches a team is one of."""
        return [i for i in members if i in asked] or [None]

    def led_by(side: int | None, found: Iterable[tuple[float, int]] | None = None) -> list[list[int]]:
        """The leaders of that search, by holomem: with `found` (the value and leader of teams), those
        with one less than `LED_FAR` below the best team there is."""
        no = account.holomem[side] if apart and side is not None else None
        near = groups.keys() if found is None else {account.holomem[i] for value, i in found if value > far}
        return [g for c, g in groups.items() if c != no and c in near]

    with _Threads(threads, check) as at_once:
        with account.lock:
            charts = [chart, *beside]
            for cast in {id(x): x for x in map(account.cast, charts)}.values():
                at_once.run({c: partial(cast.lead, c) for c in groups})
            each = [ChartTables(account, c, leaders, must, apart) for c in charts]
            whole = each[0].beside(each[1:], shares)
            if points is not None:
                whole.world.plus, whole.world.live = points[0], whole._array(points[1])
            tables = {side: whole if side is None else whole.asking(own) for side, own in asked.items()}
        best: dict[tuple[int, tuple[int, ...]], Found] = {}

        def searched(
            jobs: Iterable[tuple[int | None, Sequence[int], Effort, Sequence[kernel.Row]]],
        ) -> list[Found]:
            """Each `(side, leaders, how, given)` searched; every team found so far, best first."""
            work: dict[Hashable, Any] = {
                k: partial(tables[side].search, pool, how, given, at_once.stop, some)
                for k, (side, some, how, given) in enumerate(jobs)
            }
            for rows in at_once.run(work).values():
                for value, *team in rows:
                    row = (value * worth(team[1]), *team)
                    known = best.get(row[1:3])
                    if known is None or row[0] > known[0]:
                        best[row[1:3]] = row
            return sorted(best.values(), key=lambda row: (-row[0], row[1:3]))

        def openings(side: int | None, group: Iterable[int]) -> list[kernel.Row]:
            teams = (_opening(account, i, pool, asked[side], apart) for i in group)
            return [t for t in teams if t is not None]

        order = searched((None, g, ONE, openings(None, g)) for g in led_by(None))
        if not order:
            return []  # no team at all, so none with a carrier either
        reached: dict[int | None, list[tuple[float, int]] | None] = dict.fromkeys(asked)
        if carriers:
            # each leader by her team's value without the bonus: it may have no card with one
            plain = [(value / worth(members), leader) for value, leader, members, _level in order]
            far = max(plain)[0] * (1 - LED_FAR)
            order = searched((i, g, ONE, openings(i, g)) for i in carriers for g in led_by(i, plain))
            far = order[0][0] * (1 - LED_FAR)
            for side in asked:
                reached[side] = [row[:2] for row in order if side in sides(row[2])]
        shared: dict[int | None, list[tuple[int, ...]]] = {side: [] for side in asked}
        for _value, _leader, members, _level in order:
            for side in sides(members):
                teams = shared[side]
                if len(teams) < SHARED and all(len(set(members) - set(m)) >= SHARED_APART for m in teams):
                    teams.append(members)
        given = [
            (
                side,
                g,
                [(i, m, (account.levels // 2,) * 5) for i in g for m in shared[side] if (i, m) not in best],
            )
            for side in asked
            for g in led_by(side, reached[side])
        ]
        order = searched((side, g, GIVEN_ONLY, teams) for side, g, teams in given if teams)
        if chances is not None:
            for c, one in zip(charts, each):
                chances(one, c)
            for table in tables.values():
                table.world.chance, table.world.checks = whole.world.chance, whole.world.checks
            rows = [row[1:] for row in order]
            values = at_once.values(whole.world, rows)
            best = {row[:2]: (value * worth(row[1]), *row) for value, row in zip(values, rows)}
            order = searched(())
        near: dict[tuple[int | None, str], list[int]] = {}
        for value, leader, members, _level in order:
            for side in sides(members):
                group = near.setdefault((side, account.holomem[leader]), [])
                if value > order[0][0] * (1 - LED_WITHIN) and leader not in group:
                    group.append(leader)
        jobs = [
            (
                side,
                sorted(g),
                effort,
                [row[1:] for row in order if row[1] in g and side in sides(row[2])][: SHARED + 1],
            )
            for (side, _holomem), g in near.items()
            if g
        ]
        heads: dict[int, tuple[int, ...]] = {}
        for _value, leader, members, _level in order:
            heads.setdefault(leader, members)
        for leader, members in list(heads.items())[:led]:
            side = sides(members)[0]
            if not any((s, g) == (side, [leader]) for s, g, *_ in jobs):
                jobs.append(
                    (side, [leader], effort, _hers((r for r in order if side in sides(r[2])), leader))
                )
        order = searched(jobs)
        tried: set[tuple[int, tuple[int, ...]]] = set()
        while fresh := [row[1:] for row in order[: account.closed] if row[1:3] not in tried]:
            tried |= {row[:2] for row in fresh}
            rows = [
                (i, members, level)
                for members, level in {row[1]: row[2] for row in fresh}.items()
                for i in leaders
                if (i, members) not in best
                and not (apart and account.holomem[i] in {account.holomem[k] for k in members})
            ]
            for value, row in zip(at_once.values(whole.world, rows), rows):
                best[row[:2]] = (value * worth(row[1]), *row)
            order = searched((sides(row[1])[0], [row[0]], GIVEN_ONLY, [row]) for row in fresh)
    return _best(order, keep, led)
