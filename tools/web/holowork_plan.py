"""Holowork lineups: which free holomems go to which free slot, solved exactly with HiGHS.

Each free slot takes up to five distinct holomems and each holomem works in one slot at most.
A slot's rank follows its summed power against the offer's thresholds. What the slot pays is
counted as the page counts it: each item's quantity at that rank, raised by the lineup's summed
Holowork node bonus and rounded up (`holowork.expected_rewards`), times the item's units in the
objective. A holomem also brings the share of its next "finish N works" prize that one more
finished work earns (`holowork.milestone_value`).

The model is a small MILP:

* `x[h, s]` puts holomem `h` in slot `s`; `a[s]` says slot `s` works at all (it has a member);
  `y[s, r]` gives a working slot rank `r`;
* power of the lineup >= the chosen rank's threshold. The team's power is its cards' unrounded
  sum raised once for each Prime Member in it and rounded up (`hw.team_power`), so the cards'
  sum reaches the least sum whose team power reaches the threshold (`hw.least_sum_for`); where
  a slot has Prime candidates, `w[s, r, k]` gives it rank `r` with `k` Prime Members. HiGHS
  holds these rows within its feasibility tolerance, so every solve is checked against
  `hw.team_power`. A lineup given a rank it does not reach is forbidden at that rank (one row,
  no other lineup lost) and the model solved again; after `MAX_LINEUP_CUTS` such rows, that
  rank's least sum in that slot (with that many Prime Members) is raised instead, by a margin
  that doubles while HiGHS still overrates it, so the solves stay bounded and the lineup keeps
  the rank below. A sum within that margin above the least sum then counts one rank low, never
  one rank high: the page always pays at least what the plan promises;
* `q[s, i]`, an integer, is the quantity of item `i`: a rank's base quantity is a multiple of
  1/4 (`RANK_SHARE`), so with `b4` four times it and the summed bonus `B` in permil,
  `ceil(b4 * (1000 + B) / 4000)` is the largest integer `q` with
  `4000 q <= b4 * (1000 + B) + 3999`; the row holds for the chosen rank and a big M frees the
  others. An item no bonus raises pays `ceil(b4 / 4)` through its rank's `y`.

What a slot without cubes pays (Gaming, Casual Chat, Fishing) counts as a fifth place below the
colours: an item marked `fifth`, its quantity raised by the node bonus and rounded up as the
others, so it counts what the page pays (two lineups whose Training differs by a third of a
piece before rounding pay the same). It never costs a cube or Hexa of a colour ranked above the
last one switched on (items marked `guarded`) nor an achievement share paid in such a colour
(`guarded_milestone`). It is solved in two levels on one model:

1. the lineups without the fifth place, tie-break included: the plan the page would show
   without it;
2. every slot with the fifth place, starting from that plan. Each guarded item keeps at least
   its quantity in the first plan in each slot (one row per item and slot), and each guarded
   colour its sum of achievement shares (one row per colour). A slot that pays only guarded
   colours may lose members and take members of the other slots, never a holomem the first
   plan left out: a holomem it can spare goes where it pays, and two slots may swap members.

The second level is recounted exactly against the first (each guarded quantity and share); if a
check fails, or HiGHS fails, the first plan is the answer. Only the last colour's materials and
shares are traded for what the fifth place pays.

Ties are broken after the objective, never against it. Every gain is first divided by the
smallest one, so the objective counts in that unit whatever the scale of the weights. The best
objective is solved first and fixed as a row, a thousandth of that unit below its value; among
the lineups that reach it the next solve prefers higher ranks (a working slot at D above an
empty one, so a free slot is left empty only when no holomem can fill it at no cost), then a
larger sum of the cards' power (before the Prime bonus). The answer of
the second solve is kept only if its objective, recounted exactly from its integer values in
the caller's units, reaches the first one's: two lineups worth 700,000,002 and 700,000,000 are
not a tie, however small the difference is against the pin.

`highspy` is imported on first use; the domain package never imports it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from fractions import Fraction

from hbuilder.domain import holowork as hw

# The objective may fall this far below its best value in the tie-break solve, in units of the
# smallest gain: two lineups closer than a thousandth of it are a tie. A tighter pin gives the
# same lineups and doubles the tie-break solve on 54 holomems and four slots.
PIN_TOLERANCE = 1e-3
# A threshold row a solve overrated is raised by a margin that doubles each time it is overrated
# again, from twice the shortfall HiGHS let through. Its integrality tolerance (1e-6) on columns
# worth 10^4 to 10^5 lets a sum through up to about a tenth below the row: from a shortfall of
# 1e-7 that is about 20 raises. Past this many the rank, with that many Prime Members, is closed
# in the slot; the cap only bounds the loop.
MAX_HARDENING = 40
# Before raising a row, this many overrated lineups are forbidden one by one at their rank, which
# loses no lineup; past it the rows are raised, which bounds the solves by slots x ranks.
MAX_LINEUP_CUTS = 20


@dataclasses.dataclass(frozen=True)
class Item:
    units: float  # objective units per piece
    base4: Mapping[str, int]  # rank letter -> four times the base quantity
    bonusable: bool  # the node bonus raises it
    key: str = ""  # the item id: a guarded item is counted over every slot that pays it
    fifth: bool = False  # the fifth place: left out of the first solve
    guarded: bool = False  # never below the first plan's quantity


@dataclasses.dataclass(frozen=True)
class SlotProblem:
    slot: int
    power: Mapping[str, float]  # holomem -> its best card's power, without the Prime bonus
    thresholds: Mapping[str, int]  # rank letter -> power
    items: Sequence[Item]  # the items the objective values
    bonus: Mapping[str, int]  # holomem -> its node bonus for the items' category (permil)
    prime: frozenset[str] = frozenset()  # the offer's Prime Members
    prime_permil: int = 0  # what each Prime Member in the lineup adds to the team's power


def item(
    units: float, reward: hw.Reward, bonusable: bool, *, fifth: bool = False, guarded: bool = False
) -> Item:
    """An offer's reward as the model counts it."""
    base4 = {r: round(4 * hw.base_quantity(reward, r)) for r in hw.RANKS}
    return Item(units, base4, bonusable, reward.item, fifth, guarded)


def _ceil_div(n: int, d: int) -> int:
    return -(-n // d)


class _Model:
    """The MILP of a set of slots, solved for one objective at a time."""

    def __init__(self, slots: Sequence[SlotProblem], milestone: Mapping[str, float]) -> None:
        import highspy  # noqa: PLC0415 -- recon-side solver, imported on use

        self.hs = highspy
        self.slots = slots
        h = self.h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        # HiGHS sizes one thread pool per process at its first solve, and the board planners in
        # the same server ask for one thread: a larger pool here would make every one of theirs fail
        h.setOptionValue("threads", 1)
        h.setOptionValue("mip_rel_gap", 0.0)
        inf = self.inf = highspy.kHighsInf
        self.primary: list[float] = []
        self.plain: list[float] = []  # the same gains without the fifth place
        integer: list[int] = []
        self.x: dict[tuple[str, int], int] = {}
        # (item, slot) -> its quantity in the slot, for the guarded items
        self.guard_terms: dict[tuple[str, int], list[tuple[int, float]]] = {}
        self.y: dict[tuple[int, str], int] = {}
        # (slot, rank, Prime Members) -> the column that chooses it and the least sum it needs
        self.need: dict[tuple[int, str, int], tuple[int, float]] = {}
        self.power_row: dict[int, int] = {}  # slot -> its threshold row
        # (slot, rank, Prime Members) -> how far its row is raised above the least sum, and how often
        self.margin: dict[tuple[int, str, int], tuple[float, int]] = {}
        self.lineup_cuts = 0
        y = self.y
        rank_terms: list[tuple[int, float]] = []
        power_terms: list[tuple[int, float]] = []
        active_terms: list[int] = []
        x, guard_terms = self.x, self.guard_terms

        def var(lo: float, hi: float, gain: float, own: float | None = None) -> int:
            h.addVar(lo, hi)
            idx = len(self.primary)
            self.primary.append(gain)
            self.plain.append(gain if own is None else own)
            integer.append(idx)
            return idx

        row = self.row
        for sp in slots:
            members = []
            for chr_id, p in sp.power.items():
                x[chr_id, sp.slot] = var(0, 1, milestone.get(chr_id, 0.0))
                members.append(x[chr_id, sp.slot])
                power_terms.append((x[chr_id, sp.slot], float(p)))
            active = var(0, 1, 0.0)
            active_terms.append(active)
            row(-inf, 0, [(i, 1.0) for i in members] + [(active, -float(hw.MAX_MEMBERS))])
            row(-inf, 0, [(active, 1.0)] + [(i, -1.0) for i in members])
            ranks = [r for r in hw.RANKS if r in sp.thresholds]
            fixed_items = [it for it in sp.items if not it.bonusable]
            for r in ranks:
                fixed = sum(it.units * _ceil_div(it.base4[r], 4) for it in fixed_items)
                own = sum(it.units * _ceil_div(it.base4[r], 4) for it in fixed_items if not it.fifth)
                y[sp.slot, r] = var(0, 1, fixed, own)
                rank_terms.append((y[sp.slot, r], float(hw.RANKS.index(r))))
                for it in fixed_items:
                    if it.guarded and it.base4[r]:
                        guard_terms.setdefault((it.key, sp.slot), []).append(
                            (y[sp.slot, r], float(_ceil_div(it.base4[r], 4)))
                        )
            row(0, 0, [(y[sp.slot, r], 1.0) for r in ranks] + [(active, -1.0)])
            primes = [c for c in sp.power if c in sp.prime] if sp.prime_permil else []
            if not primes:
                # sum(power * x) - sum(least sum * y) >= 0: the cards' power is unrounded and
                # the team's is rounded up, so a sum a fraction below a threshold reaches it
                for r in ranks:
                    self.need[sp.slot, r, 0] = (y[sp.slot, r], hw.least_sum_for(sp.thresholds[r], 0, 0))
                self.power_row[sp.slot] = row(
                    0,
                    inf,
                    [(x[c, sp.slot], float(p)) for c, p in sp.power.items()]
                    + [(self.need[sp.slot, r, 0][0], -self.need[sp.slot, r, 0][1]) for r in ranks],
                )
            else:
                # The team's power is the cards' sum times a factor set by the Prime Members in
                # it. `w[r, k]` gives the slot rank `r` with `k` Prime Members; the cards' sum
                # then reaches the least sum whose team power with `k` reaches `r`'s threshold.
                most_primes = min(len(primes), hw.MAX_MEMBERS)
                need_terms: list[tuple[int, float]] = []
                count_terms: list[tuple[int, float]] = []
                for r in ranks:
                    ws = []
                    for k in range(most_primes + 1):
                        w = var(0, 1, 0.0)
                        ws.append(w)
                        need = hw.least_sum_for(sp.thresholds[r], k, sp.prime_permil)
                        self.need[sp.slot, r, k] = (w, need)
                        need_terms.append((w, -float(need)))
                        count_terms.append((w, -float(k)))
                    row(0, 0, [(w, 1.0) for w in ws] + [(y[sp.slot, r], -1.0)])
                # sum(power * x) - sum(least sum * w) >= 0
                self.power_row[sp.slot] = row(
                    0, inf, [(x[c, sp.slot], float(p)) for c, p in sp.power.items()] + need_terms
                )
                # the Prime Members in the lineup are the `k` of its rank
                row(0, 0, [(x[c, sp.slot], 1.0) for c in primes] + count_terms)
            most = sum(sorted((max(b, 0) for b in sp.bonus.values()), reverse=True)[: hw.MAX_MEMBERS])
            for it in sp.items:
                if not it.bonusable or it.units <= 0:
                    continue
                top = max(_ceil_div(it.base4[r] * (1000 + most), 4000) for r in ranks)
                q = var(0, top, it.units, 0.0 if it.fifth else None)
                if it.guarded:
                    guard_terms.setdefault((it.key, sp.slot), []).append((q, 1.0))
                row(-inf, 0, [(q, 1.0), (active, -float(top))])
                big = 4000.0 * top
                for r in ranks:
                    b4 = it.base4[r]
                    terms = [(q, 4000.0), (y[sp.slot, r], big)]
                    terms += [
                        (x[c, sp.slot], -float(b4 * sp.bonus.get(c, 0)))
                        for c in sp.power
                        if sp.bonus.get(c, 0)
                    ]
                    row(-inf, 1000.0 * b4 + 3999.0 + big, terms)
        by_holomem: dict[str, list[int]] = {}
        for (chr_id, _slot), idx in x.items():
            by_holomem.setdefault(chr_id, []).append(idx)
        for idxs in by_holomem.values():
            if len(idxs) > 1:
                row(-inf, 1, [(i, 1.0) for i in idxs])

        kinds = [highspy.HighsVarType.kInteger] * len(integer)
        h.changeColsIntegrality(len(integer), integer, kinds)  # type: ignore[arg-type]
        # higher ranks first, then a larger sum of the cards' power: every such sum is below `scale`
        scale = 1.0 + sum(c for _, c in power_terms)
        self.tie = [0.0] * len(self.primary)
        # a working slot at D ranks above an empty one
        for i in active_terms:
            self.tie[i] += scale
        for i, c in rank_terms:
            self.tie[i] += c * scale
        for i, c in power_terms:
            self.tie[i] += c

    def row(self, lo: float, hi: float, terms: Sequence[tuple[int, float]]) -> int:
        self.h.addRow(lo, hi, len(terms), [i for i, _ in terms], [c for _, c in terms])
        return int(self.h.getNumRow()) - 1

    def solve(self, gain: list[float], gap: float, start: list[float] | None = None) -> list[float] | None:
        """The best solution for `gain` whose every rank its lineup's team power reaches, or
        None when HiGHS fails."""
        h = self.h
        h.changeColsCost(len(gain), list(range(len(gain))), [-g for g in gain])  # HiGHS minimises
        h.setOptionValue("mip_abs_gap", gap)
        if start is not None:
            known = self.hs.HighsSolution()
            known.col_value = [float(round(v)) for v in start]  # every column is an integer
            known.value_valid = True
            h.setSolution(known)
        while True:
            h.run()
            if h.getModelStatus() != self.hs.HighsModelStatus.kOptimal:
                return None
            sol = list(h.getSolution().col_value)
            if not self.harden_unreached(sol):
                return sol

    def harden_unreached(self, sol: list[float]) -> bool:
        """Correct every rank `sol` gives a lineup its team power does not reach; whether there
        was one. HiGHS holds a row within its tolerances, and with an integer a hair below 1 a
        cards' sum up to about a tenth below the least sum passes it. The first
        `MAX_LINEUP_CUTS` such lineups are forbidden at that rank and above, one row each, which
        costs no other lineup. After them the threshold row of that rank with that many Prime
        Members in that slot is raised by twice the shortfall, doubled each time it is overrated
        again, so every lineup of the slot meets it whole; a lower rank stays open, and the
        next solve finds the lineup there. A sum within the margin above the least sum then
        counts one rank low. Past `MAX_HARDENING` raises the rank is closed for that many Prime
        Members."""
        raised = False
        for sp in self.slots:
            team = [c for c in sp.power if sol[self.x[c, sp.slot]] > 0.5]
            ranks = [r for r in hw.RANKS if r in sp.thresholds]
            claimed = [r for r in ranks if sol[self.y[sp.slot, r]] > 0.5]
            if not team or not claimed:
                continue
            primes = sum(1 for c in team if c in sp.prime) if sp.prime_permil else 0
            total = sum(sp.power[c] for c in team)
            power = hw.team_power((sp.power[c] for c in team), primes, sp.prime_permil)
            if power >= sp.thresholds[claimed[0]]:
                continue
            raised = True
            if self.lineup_cuts < MAX_LINEUP_CUTS:
                # this lineup, at this rank and above: every other lineup and rank stays open
                self.lineup_cuts += 1
                above = [r for r in ranks if hw.RANKS.index(r) >= hw.RANKS.index(claimed[0])]
                terms = [(self.x[c, sp.slot], 1.0 if c in team else -1.0) for c in sp.power]
                self.row(-self.inf, float(len(team)), terms + [(self.y[sp.slot, r], 1.0) for r in above])
                continue
            key = (sp.slot, claimed[0], primes)
            col, need = self.need[key]
            margin, times = self.margin.get(key, (0.0, 0))
            margin = max(2 * margin, 2 * (need - total))
            self.margin[key] = (margin, times + 1)
            if times + 1 > MAX_HARDENING:
                self.h.changeColBounds(col, 0.0, 0.0)
            else:
                self.h.changeCoeff(self.power_row[sp.slot], col, -(need + margin))
        return raised

    def value(self, i: int, v: float) -> Fraction:
        return Fraction(round(v))

    def exact(self, gain: list[float], solution: list[float]) -> Fraction:
        # the objective in the caller's units, without rounding: the pin lets the tie-break
        # drift by less than its tolerance, and this catches any loss
        return sum((Fraction(g) * self.value(i, solution[i]) for i, g in enumerate(gain) if g), Fraction(0))

    def count(self, terms: Sequence[tuple[int, float]], solution: list[float]) -> Fraction:
        return sum((Fraction(c) * self.value(i, solution[i]) for i, c in terms), Fraction(0))

    def plan(
        self, gain: list[float], warm_tie: bool = False, start: list[float] | None = None
    ) -> list[float] | None:
        """The best plan for `gain`, ties broken by `tie`; the pin row is released afterwards.
        `warm_tie` starts the tie-break from the best plan found; `start` is a plan the first
        solve starts from."""
        unit = min((abs(g) for g in gain if g), default=1.0)
        gains = [g / unit for g in gain]
        sol = self.solve(gains, PIN_TOLERANCE / 10, start)
        if sol is None:
            return None
        best = float(self.exact(gains, sol))
        pin = self.row(best - PIN_TOLERANCE, self.inf, [(i, g) for i, g in enumerate(gains) if g])
        tied = self.solve(self.tie, 0.5, sol if warm_tie else None)
        if tied is not None and self.exact(gain, tied) >= self.exact(gain, sol):
            sol = tied
        self.h.changeRowBounds(pin, -self.inf, self.inf)
        return sol

    def lineups(self, sol: list[float]) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {sp.slot: [] for sp in self.slots}
        for (chr_id, slot), idx in self.x.items():
            if sol[idx] > 0.5:
                out[slot].append(chr_id)
        for sp in self.slots:
            out[sp.slot].sort(key=lambda c: -sp.power[c])
        return out


def _higher_only(sp: SlotProblem) -> bool:
    """The slot pays only guarded colours: in the second level it takes no holomem the first
    plan left out."""
    paid = [it for it in sp.items if it.units > 0]
    return bool(paid) and all(it.guarded for it in paid)


def assign(
    slots: Sequence[SlotProblem],
    milestone: Mapping[str, float] | None = None,
    guarded_milestone: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[int, list[str]] | None:
    """`{slot: [holomem, ...]}` maximising the objective, or None when HiGHS fails.
    `guarded_milestone` is `{colour: {holomem: units}}`: the part of each holomem's achievement
    share paid in a colour the fifth place never takes from."""
    milestone = milestone or {}
    model = _Model(slots, milestone)
    if not any(it.fifth for sp in slots for it in sp.items):
        sol = model.plan(model.primary)
        return None if sol is None else model.lineups(sol)

    # level 1: the plan without the fifth place
    first = model.plan(model.plain)
    if first is None:
        return None
    plan = model.lineups(first)

    # level 2: every slot with the fifth place, never below the first plan's guarded part; the
    # slots of guarded colours only trade members with the others, which keeps it small
    kept = {sp.slot for sp in slots if _higher_only(sp)}
    movable = {c for n, team in plan.items() if n not in kept for c in team}
    for (c, n), i in model.x.items():
        if n in kept and c not in plan[n] and c not in movable:
            model.h.changeColBounds(i, 0.0, 0.0)
    floors = {key: model.count(t, first) for key, t in model.guard_terms.items()}
    for key, t in model.guard_terms.items():
        if floors[key] > 0:
            model.row(float(floors[key]) - 0.5, model.inf, t)  # integer quantities
    share_terms = {
        colour: [(i, units[c]) for (c, _n), i in model.x.items() if units.get(c, 0.0) > 0]
        for colour, units in (guarded_milestone or {}).items()
    }
    floor_share = {colour: model.count(t, first) for colour, t in share_terms.items()}
    for colour, t in share_terms.items():
        if floor_share[colour] > 0:
            model.row(float(floor_share[colour]) * (1 - 1e-9), model.inf, t)
    sol = model.plan(model.primary, warm_tie=True, start=first)
    if (
        sol is None
        or any(model.count(t, sol) < floors[key] for key, t in model.guard_terms.items())
        or any(model.count(t, sol) < floor_share[colour] for colour, t in share_terms.items())
    ):
        return plan
    return model.lineups(sol)
