"""Holowork: offers, team power, rank, rewards, the offer clock and the wait-or-start choice.

The master tables come in as the holodori JSON rows (`main_Work.json`,
`main_WorkEvaluationRank.json`, `main_MissionProgress.json`); the account as plain values. No
file is read here and no solver is imported: the lineup assignment lives beside the web route
(`tools/web/holowork_plan.py`).

What the game fixes and what this module assumes:

* **Offer clock.** Free slots get a new offer after each boundary: the game day starts at
  `Setting.resetTimingHour` (5) in Japan time and is cut every `workSlotResetIntervalHours` (6),
  so 05, 11, 17 and 23 JST. A slot whose work is running keeps its offer.
* **Power.** A card's power (`card_work_power`) is its stats with the boards' flat and rate
  and the Memory Bonus, raised by the Member Power-Up, unrounded. The team's power is the sum
  of its cards' power, raised by the offer's bonus permil once for each Prime Member in it,
  rounded up once: `ceil(float32(sum) * float32(1 + n * permil / 1000))`.
* **Rank.** D, then C, B, A, S from the offer's thresholds (`WorkEvaluationRank`).
* **Reward.** The master lists each item with a low and a high quantity (a quantity of 0 is
  left out). S is taken to pay the high one and D the low one, with C, B and A in even steps
  between (`RANK_SHARE`, an assumption). That holds for Cubes, Coins and the other items; a
  Hexa is drawn on its own within its range, so at S its quantity is the most it pays, not a
  fixed amount. The Holowork nodes of the lineup's holomems raise the
  items of their category by their summed permil, rounded up per item. A card in a board
  socket whose Connect range covers a Holowork node raises that node like any other
  (`holomem_bonus`); how the raised value is made whole is `CONNECT_ROUNDING`.
* **Colours.** A new offer of a two-colour slot is taken to come in either colour with the same
  chance (`P_GOOD`, 50 %): green or yellow in Recording, red or blue in Singing Stream. The game's
  draw is not known; this is provisional until offers logged by the refresh measure it.
"""

from __future__ import annotations

import dataclasses
import math
import re
import struct
from collections.abc import Iterable, Mapping, Sequence
from fractions import Fraction
from typing import Any

from hbuilder import game_day

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
JST_OFFSET_MS = int(game_day.JST.utcoffset(None).total_seconds()) * 1000
DEFAULT_RESET_HOUR = game_day.DEFAULT_RESET_HOUR
DEFAULT_INTERVAL_HOURS = 6
# The chance that a new offer of a two-colour slot comes in a given colour: an even draw,
# provisional until the logged offers (`holowork_state.<account>.json`) measure it.
P_GOOD = 0.5
# The wait-or-start window and the player's visit spacing are bounded so the expectation stays
# a few hundred states deep.
MAX_WINDOW_MS = 96 * HOUR_MS
MIN_VISIT_MS = HOUR_MS // 2
MAX_MEMBERS = 5

RANKS = ("D", "C", "B", "A", "S")
# The share of the way from the low to the high quantity each rank is taken to pay.
RANK_SHARE = {"D": 0.0, "C": 0.25, "B": 0.5, "A": 0.75, "S": 1.0}

# Board materials by colour; `-1` is the Cube, `-2` the Hexa.
COLOUR_ITEMS = {
    "green": "item-skill_tree_allmember",
    "yellow": "item-skill_tree_content",
    "red": "item-skill_tree_leader",
    "blue": "item-skill_tree_card",
}
ITEM_COLOUR = {v: k for k, v in COLOUR_ITEMS.items()}
# The two colours a slot can offer: a slot's offers differ only in this item.
COLOUR_PAIRS = (("green", "yellow"), ("red", "blue"))
# A Hexa against a Cube in the objective: a tie-break, so the cube count decides.
HEXA_WEIGHT = 1e-3
# The lowest base a Hexa paid at Rank S (its range starts at 0). Inferred from four S payouts:
# bases 1 and 2 were seen, never 0. The shown minimum is this base raised by the bonus.
HEXA_MIN_BASE = 1

_WORK_ID = re.compile(r"^work-slot-(\d+)-grp-(.+?)-facility-lv(\d+)-rank_(\d+)")
_ACHIEVEMENT = re.compile(r"^mission-achievement-(chr-[0-9A-Za-z_]+)-increment_work_finish_count$")


# ------------------------------------------------------------------------------ clock


def last_refresh_ms(
    now_ms: int, reset_hour: int = DEFAULT_RESET_HOUR, interval_hours: int = DEFAULT_INTERVAL_HOURS
) -> int:
    """Unix ms of the last offer boundary at or before `now_ms` (the client's
    `WorkUtility.GetLastRefreshedUnixTime`: Japan time shifted back by the reset hour, its hour
    floored to the interval within that day, then shifted forward again)."""
    shifted = now_ms + JST_OFFSET_MS - reset_hour * HOUR_MS
    day = shifted - shifted % DAY_MS
    hour = (shifted - day) // HOUR_MS
    start = day + (hour - hour % interval_hours) * HOUR_MS
    return start + reset_hour * HOUR_MS - JST_OFFSET_MS


def next_refresh_ms(
    now_ms: int, reset_hour: int = DEFAULT_RESET_HOUR, interval_hours: int = DEFAULT_INTERVAL_HOURS
) -> int:
    return last_refresh_ms(now_ms, reset_hour, interval_hours) + interval_hours * HOUR_MS


def boundary_between(
    after_ms: int,
    until_ms: int,
    reset_hour: int = DEFAULT_RESET_HOUR,
    interval_hours: int = DEFAULT_INTERVAL_HOURS,
) -> bool:
    """Whether an offer boundary falls in (after_ms, until_ms]."""
    return last_refresh_ms(until_ms, reset_hour, interval_hours) > after_ms


# ------------------------------------------------------------------------------ master


@dataclasses.dataclass(frozen=True)
class Reward:
    item: str
    low: int
    high: int


@dataclasses.dataclass(frozen=True)
class Offer:
    id: str
    slot: int
    group: str
    station_level: int
    stars: int
    minutes: int
    bonus_characters: tuple[str, ...]
    bonus_permil: int
    rank_group: str
    rewards: tuple[Reward, ...]
    # the work's pictures (`work-003`: its cover and icon in dumps/work_art/)
    asset: str = ""

    @property
    def colour(self) -> str | None:
        """The board colour the offer pays, if any."""
        for r in self.rewards:
            c = item_colour(r.item)
            if c:
                return c[0]
        return None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _rows(rows: Iterable[Mapping[str, Any]]) -> Iterable[Mapping[str, Any]]:
    for row in rows:
        data = row.get("data") if isinstance(row, Mapping) else None
        if isinstance(data, Mapping):
            yield data


def work_id_parts(work_id: str) -> tuple[int, str, int, int] | None:
    """(slot, group, station level, stars) of a `work-slot-N-grp-G-facility-lvL-rank_R` id, or
    None. The id carries them even for an offer the master data does not list."""
    m = _WORK_ID.match(work_id)
    return (int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))) if m else None


def parse_offers(rows: Iterable[Mapping[str, Any]]) -> dict[str, Offer]:
    """`main_Work.json` rows as `{work id: Offer}`; a row whose id does not follow the
    `work-slot-N-grp-G-facility-lvL-rank_R` pattern is skipped."""
    out: dict[str, Offer] = {}
    for d in _rows(rows):
        wid = str(d.get("id") or "")
        parts = work_id_parts(wid)
        if parts is None:
            continue
        quantities: dict[str, list[int]] = {}
        for r in d.get("obtainableRewards") or []:
            item = str(r.get("resourceId") or "")
            if item:
                quantities.setdefault(item, []).append(_int(r.get("quantity")))
        rewards = tuple(Reward(item, min(q) if len(q) > 1 else 0, max(q)) for item, q in quantities.items())
        out[wid] = Offer(
            id=wid,
            slot=parts[0],
            group=parts[1],
            station_level=parts[2],
            stars=_int(d.get("difficulty")) or parts[3],
            minutes=_int(d.get("requiredMinutes")),
            bonus_characters=tuple(str(c) for c in d.get("bonusCharacterIds") or []),
            bonus_permil=_int(d.get("characterBonusCoefficientPermilUp")),
            rank_group=str(d.get("workEvaluationRankGroupId") or ""),
            rewards=rewards,
            asset=str(d.get("assetId") or ""),
        )
    return out


def parse_thresholds(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """`main_WorkEvaluationRank.json` rows as `{group: {rank letter: power}}` (D is 0)."""
    out: dict[str, dict[str, int]] = {}
    for d in _rows(rows):
        group = str(d.get("groupId") or "")
        letter = str(d.get("type") or "").rsplit("_", 1)[-1]
        if group and letter in RANKS:
            out.setdefault(group, {"D": 0})[letter] = _int(d.get("threshold"))
    return out


def colour_twin(offer: Offer, offers: Mapping[str, Offer]) -> Offer | None:
    """The same offer in the slot's other colour (Recording green <-> yellow, Singing red <->
    blue), or None when the slot has no colour choice or the master lacks the twin."""
    colour = offer.colour
    for a, b in COLOUR_PAIRS:
        if colour in (a, b):
            other = b if colour == a else a
            twin_id = offer.id.replace(COLOUR_ITEMS[colour], COLOUR_ITEMS[other])
            return offers.get(twin_id)
    return None


def station_stars(offers: Iterable[Offer], slot: int, station_level: int) -> list[int]:
    """The difficulties the master lists for a slot at a station level."""
    return sorted({o.stars for o in offers if o.slot == slot and o.station_level == station_level})


# ------------------------------------------------------------------------------ power and rank


def _f32(x: float) -> float:
    return float(struct.unpack("<f", struct.pack("<f", x))[0])


STATS = ("performance", "technique", "sense")


def card_work_power(
    stats: Sequence[int],
    flat: Mapping[str, float],
    rate: Mapping[str, float],
    memory_permil: int,
    power_up_permyriad: int,
) -> float:
    """One card's Holowork power, before any Prime bonus, unrounded:

        (sum over the stats s of ceil(stat_s * (1 + R/1000 + rate_s)) + flat_s) * (1 + P/10000)

    `stats` are the card's Performance, Technique and Sense at its level and bloom, without the
    boards; `flat` and `rate` are what the Holomem Boards add to each (`BoardModel._terms` with
    no leader). `R` is the account's Memory Bonus (permil) and `P` its Member Power-Up
    (permyriad). The Memory Bonus and the boards' rate share one ceiling per stat, and the
    Member Power-Up raises the whole, Memory Bonus included, with no ceiling: not the deck's
    Overall Power, which rounds the Memory Bonus on its own."""
    total = 0.0
    for stat, value in zip(STATS, stats, strict=True):
        total += math.ceil(value * (1 + memory_permil / 1000 + rate.get(stat, 0.0))) + flat.get(stat, 0.0)
    return total * (1 + power_up_permyriad / 10000)


def approximate_card_work_power(
    parameters: Sequence[int], stats: Sequence[int], memory_permil: int, power_up_permyriad: int
) -> float:
    """`card_work_power` without the boards' terms: from the card's parameters as the server
    reports them (`Card/GetParameters`, each stat with its boards: `stat + flat +
    ceil(rate * stat)`), the Memory Bonus added unrounded. Each stat is off by at most 1
    before the Member Power-Up."""
    total = sum(g + s * memory_permil / 1000 for g, s in zip(parameters, stats, strict=True))
    return total * (1 + power_up_permyriad / 10000)


def prime_factor(prime_members: int, permil: int) -> float:
    """`float32(1 + n * permil / 1000)`, each operation in single precision."""
    return _f32(1.0 + _f32(_f32(float(prime_members * permil)) / _f32(1000.0)))


def team_power(card_powers: Iterable[float], prime_members: int = 0, permil: int = 0) -> int:
    """The team's power: its cards' unrounded power summed, raised by `permil` for each Prime
    Member, and rounded up once: `ceil(float32(sum) * float32(1 + n * permil / 1000))`, the
    product in double precision. The product is rounded to six decimals before the ceiling, so
    the binary error of a sum of decimal fractions does not raise it by one."""
    total = _f32(float(sum(card_powers)))
    return math.ceil(round(total * prime_factor(prime_members, permil), 6))


def least_sum_for(power: int, prime_members: int, permil: int) -> float:
    """The smallest card power sum (to double precision) whose team power, with
    `prime_members` Prime Members, reaches `power`."""
    if power <= 0:
        return 0.0
    lo, hi = 0.0, float(power)  # the factor is at least 1, so the threshold itself is enough
    while True:
        mid = (lo + hi) / 2
        if mid in (lo, hi):
            return hi
        if team_power((mid,), prime_members, permil) >= power:
            hi = mid
        else:
            lo = mid


def rank_of(power: int, thresholds: Mapping[str, int]) -> str:
    """The highest rank whose threshold the power reaches."""
    best = "D"
    for letter in RANKS:
        if power >= thresholds.get(letter, math.inf):
            best = letter
    return best


# ------------------------------------------------------------------------------ rewards


def item_colour(item: str) -> tuple[str, str] | None:
    """`(colour, "cube" | "hexa")` for a board material, else None."""
    base, _, grade = item.rpartition("-")
    colour = ITEM_COLOUR.get(base)
    if not colour or grade not in ("1", "2"):
        return None
    return colour, "cube" if grade == "1" else "hexa"


def item_category(item: str) -> str | None:
    """The Holowork node category that raises an item: board materials, Lesson Pt or
    training materials."""
    if item.startswith("item-skill_tree_"):
        return "cube"
    if item.startswith("item-card_level_up"):
        return "lesson"
    if item.startswith("item-card_limit_break"):
        return "training"
    return None


def node_categories(nodes: Mapping[str, Mapping[str, Any]]) -> dict[str, tuple[str, int]]:
    """`{node id: (category, permil)}` for the Holowork reward nodes of `skilltree.json`'s
    `nodes`. A node's target names one item of its category (every cube node names the blue
    Cube), so the category, not the item, decides what it raises."""
    out: dict[str, tuple[str, int]] = {}
    for node_id, node in nodes.items():
        effect = node.get("e") or {}
        target = str(effect.get("tgt") or "")
        if "-work-item-" not in target:
            continue
        category = item_category(target.split("-work-item-", 1)[1])
        if category:
            out[node_id] = (category, _int(effect.get("v")))
    return out


# How a Connect-raised node bonus becomes whole permil. The client's own value of a node under
# a Connect is `Ceiling((1 + connect/1000) * value)`, per node, the permil of every socket
# covering it summed first. Whether the reward server rounds the same way is not known, so
# the rule lives here alone: `CONNECT_ROUNDING` is "ceil" or "floor", `CONNECT_SCOPE` is
# "node" (each node rounded, then summed) or "sum" (the category's exact sum rounded once).
# Every Connect permil is a multiple of 50, so the 40 and 80 permil nodes (cubes, training)
# always come out whole; only the 30, 50 and 60 permil Lesson Pt nodes can fall between.
CONNECT_ROUNDING = "ceil"
CONNECT_SCOPE = "node"


def _whole(value: Fraction, rounding: str) -> int:
    if rounding == "ceil":
        return math.ceil(value)
    if rounding == "floor":
        return math.floor(value)
    raise ValueError(f"unknown Connect rounding {rounding!r}")


def connected_permil(permil: int, connect_permil: int, rounding: str = CONNECT_ROUNDING) -> int:
    """A node's bonus raised by the Connect permil covering it: `(1 + c/1000) * permil` in
    exact arithmetic, made whole by `rounding`; unchanged with no Connect."""
    if not connect_permil:
        return permil
    return _whole(Fraction(permil * (1000 + connect_permil), 1000), rounding)


def holomem_bonus(
    unlocked: Iterable[str],
    categories: Mapping[str, tuple[str, int]],
    connect: Mapping[str, int] | None = None,
    *,
    rounding: str = CONNECT_ROUNDING,
    scope: str = CONNECT_SCOPE,
) -> dict[str, int]:
    """A holomem's Holowork bonus per category (permil) from its unlocked nodes, each raised by
    the Connect permil `connect` gives it (`{node id: permil}`, the permil of every socket
    whose card covers the node, summed). A Connect multiplies every effect within its range
    ("Grants Holomem Board Effect UP x% to All within range"; no Connect row filters by effect
    type), so a Holowork node under one counts raised, like a stat node."""
    exact: dict[str, Fraction] = {}
    out: dict[str, int] = {}
    for node_id in dict.fromkeys(unlocked):
        if node_id not in categories:
            continue
        cat, permil = categories[node_id]
        c = int((connect or {}).get(node_id, 0))
        if scope == "node":
            out[cat] = out.get(cat, 0) + connected_permil(permil, c, rounding)
        elif scope == "sum":
            exact[cat] = exact.get(cat, Fraction(0)) + Fraction(permil * (1000 + c), 1000)
        else:
            raise ValueError(f"unknown Connect scope {scope!r}")
    for cat, value in exact.items():
        out[cat] = _whole(value, rounding)
    return out


def base_quantity(reward: Reward, rank: str) -> float:
    return reward.low + (reward.high - reward.low) * RANK_SHARE[rank]


def raised(quantity: float, permil: int) -> int:
    """A quantity raised by a node bonus, rounded up."""
    return math.ceil(round(quantity * (1000 + permil) / 1000, 9))


def expected_rewards(offer: Offer, rank: str, bonus: Mapping[str, int]) -> dict[str, int]:
    """`{item: quantity}` an offer pays at a rank with the lineup's summed bonus per category."""
    out: dict[str, int] = {}
    for r in offer.rewards:
        q = base_quantity(r, rank)
        cat = item_category(r.item)
        out[r.item] = raised(q, bonus.get(cat, 0) if cat else 0)
    return out


def expected_hexa_low(offer: Offer, rank: str, bonus: Mapping[str, int]) -> dict[str, int]:
    """`{item: quantity}` of the lowest a Hexa is seen to pay, for the offer's Hexas only.

    It is `HEXA_MIN_BASE` raised by the bonus, never above what `expected_rewards` gives."""
    high = expected_rewards(offer, rank, bonus)
    out: dict[str, int] = {}
    for r in offer.rewards:
        colour = item_colour(r.item)
        if colour and colour[1] == "hexa":
            cat = item_category(r.item)
            out[r.item] = min(raised(HEXA_MIN_BASE, bonus.get(cat, 0) if cat else 0), high[r.item])
    return out


def objective_value(quantities: Mapping[str, float], weights: Mapping[str, float]) -> float:
    """The objective's units in a set of items: each colour's Cubes times its weight, Hexas as
    a tie-break."""
    total = 0.0
    for item, q in quantities.items():
        c = item_colour(item)
        if c:
            w = float(weights.get(c[0], 0.0))
            total += w * q * (1.0 if c[1] == "cube" else HEXA_WEIGHT)
    return total


def parse_weights(spec: str | None) -> dict[str, float]:
    """An objective from its text: one colour (`green`), or a mix (`green:2,yellow:1`).
    Unknown colours and negative weights are ignored; an empty result means green."""
    weights: dict[str, float] = {}
    for part in (spec or "").split(","):
        name, _, value = part.strip().partition(":")
        name = name.strip().lower()
        if name not in COLOUR_ITEMS:
            continue
        try:
            w = float(value) if value.strip() else 1.0
        except ValueError:
            continue
        if w > 0 and math.isfinite(w):
            weights[name] = w
    return weights or {"green": 1.0}


# ------------------------------------------------------------------------------ achievements


@dataclasses.dataclass(frozen=True)
class Milestone:
    character: str
    progress: int
    threshold: int
    rewards: tuple[tuple[str, int], ...]

    @property
    def remaining(self) -> int:
        return self.threshold - self.progress


def parse_achievement_thresholds(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, list[tuple[int, tuple[tuple[str, int], ...]]]]:
    """`main_MissionProgress.json` rows of the per-holomem "finish N works" achievements as
    `{character: [(threshold, ((item, quantity), ...)), ...]}`, thresholds ascending."""
    out: dict[str, list[tuple[int, tuple[tuple[str, int], ...]]]] = {}
    for d in _rows(rows):
        m = _ACHIEVEMENT.match(str(d.get("missionId") or ""))
        if not m:
            continue
        rewards = tuple(
            (str(r.get("resourceId") or ""), _int(r.get("quantity"))) for r in d.get("rewards") or []
        )
        out.setdefault(m.group(1), []).append((_int(d.get("threshold")), rewards))
    for steps in out.values():
        steps.sort()
    return out


def next_milestones(
    progress: Mapping[str, int],
    thresholds: Mapping[str, Sequence[tuple[int, tuple[tuple[str, int], ...]]]],
) -> dict[str, Milestone]:
    """Each holomem's next unreached "finish N works" step; a holomem with no achievement
    progress starts at 0."""
    out: dict[str, Milestone] = {}
    for character, steps in thresholds.items():
        done = int(progress.get(character, 0))
        for threshold, rewards in steps:
            if threshold > done:
                out[character] = Milestone(character, done, threshold, rewards)
                break
    return out


def achievement_progress(missions: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """`{character: works finished}` from the snapshot's `missions`."""
    out: dict[str, int] = {}
    for m in missions:
        hit = _ACHIEVEMENT.match(str(m.get("mission_id") or ""))
        if hit:
            out[hit.group(1)] = _int(m.get("progress"))
    return out


def milestone_value(milestone: Milestone, weights: Mapping[str, float]) -> float:
    """What one more finished work is worth towards the next step: the step's prize in the
    objective's units, shared over the works still missing."""
    prize = objective_value(dict(milestone.rewards), weights)
    return prize / max(1, milestone.remaining)


# ------------------------------------------------------------------------------ wait or start


@dataclasses.dataclass(frozen=True)
class WaitChoice:
    start: float  # expected objective units in the window, starting the current offer now
    wait: float  # the same, leaving the slot free until a later visit
    next_change_ms: int  # the next offer boundary

    @property
    def advice(self) -> str:
        return "wait" if self.wait > self.start + 1e-9 else "start"


def wait_or_start(
    now_ms: int,
    *,
    duration_ms: int,
    value_good: float,
    value_bad: float,
    current_good: bool,
    rolled_ms: int,
    p_good: float = P_GOOD,
    visit_every_ms: int = 4 * HOUR_MS,
    window_ms: int = 48 * HOUR_MS,
    reset_hour: int = DEFAULT_RESET_HOUR,
    interval_hours: int = DEFAULT_INTERVAL_HOURS,
    visits: Sequence[int] | None = None,
) -> WaitChoice:
    """Expected objective units one slot collects in `[now, now + window]` if its offer is
    started now or left for a later visit.

    The player looks at the game now and then every `visit_every_ms`, or, given `visits`, at
    those times and at the end of every work this slot runs (they come back to collect it); a
    given visit that brings no new offer changes nothing. At a visit with the slot free they
    start the offer (a work running past the window counts in proportion), or leave it; a left
    offer is replaced by a new draw once a boundary has passed since it was rolled, and a
    collected work is followed by a new draw at once. A draw is the
    good colour with probability `p_good`, at the same difficulty. After the first choice the
    player follows the better of two rules, "start any offer" and "start only the good colour".
    """
    window_ms = min(max(int(window_ms), HOUR_MS), MAX_WINDOW_MS)
    end = now_ms + window_ms
    step = max(int(visit_every_ms), MIN_VISIT_MS)
    duration = max(int(duration_ms), 1)
    value = {True: value_good, False: value_bad}
    p = min(max(p_good, 0.0), 1.0)
    times = sorted({int(v) for v in visits or () if now_ms < v < end})

    def next_visit_at_or_after(t: int) -> int:
        if visits is not None:
            return t  # the player collects the work when it ends
        k = -(-(t - now_ms) // step)
        return now_ms + k * step

    def next_visit_after(t: int) -> int:
        if visits is None:
            return t + step
        return next((v for v in times if v > t), end)

    memo: dict[tuple[int, bool, int, bool], float] = {}

    def free(t: int, good: bool, rolled: int, picky: bool) -> float:
        """Expected units from a visit at `t` with the slot free and its offer known."""
        if t >= end:
            return 0.0
        key = (t, good, rolled, picky)
        if key in memo:
            return memo[key]
        if good or not picky:
            got = start(t, value[good], picky)
        else:
            got = leave(t, good, rolled, picky)
        memo[key] = got
        return got

    def start(t: int, units: float, picky: bool) -> float:
        done = t + duration
        share = min(1.0, (end - t) / duration)
        after = next_visit_at_or_after(done)
        return units * share + draw(after, after, picky)

    def leave(t: int, good: bool, rolled: int, picky: bool) -> float:
        t2 = next_visit_after(t)
        if visits is not None:
            # a visit that brings no new offer leaves the choice made as it was
            while t2 < end and not boundary_between(rolled, t2, reset_hour, interval_hours):
                t2 = next_visit_after(t2)
        if t2 >= end:
            return 0.0
        if boundary_between(rolled, t2, reset_hour, interval_hours):
            return draw(t2, t2, picky)
        # no boundary yet: the same offer is there at the next visit
        return free(t2, good, rolled, picky)

    def draw(t: int, rolled: int, picky: bool) -> float:
        if t >= end:
            return 0.0
        return p * free(t, True, rolled, picky) + (1 - p) * free(t, False, rolled, picky)

    start_now = max(start(now_ms, value[current_good], picky) for picky in (False, True))
    wait_now = max(leave(now_ms, current_good, rolled_ms, picky) for picky in (False, True))
    return WaitChoice(
        start=start_now,
        wait=wait_now,
        next_change_ms=next_refresh_ms(now_ms, reset_hour, interval_hours),
    )
