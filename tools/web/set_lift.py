"""Which teams of a Highlight search get their setup planned, and in which order.

A team's quick value (its boards without the plan) does not order the teams as their planned values do:
planning lifts one team several percent more than another. That lift is mostly a sum over the team's
cards -- it is each member's board that improves, whatever team she is in -- so `_Lift` learns it from the
teams planned so far: a part of each member, one of the leader, one of the set of members, each expected
near zero until the plans say otherwise. It gives every team an expected lift and how far off it may be,
one of a set nothing is planned of included, through the members it shares with others.

The best row of each of the best sets is planned first. As their answers come, the team with the highest
value within reach is planned next; once they are all in, the sets that could still reach the rows shown
are open to every leader the request allows (`SetLift.open_sets`, `SetLift.within_reach`), and those
teams may be picked too. It ends when none can reach the last row shown -- the teams picked and not
planned yet counted at their expected values.

The picks depend on the values alone, not on which answer comes first: pick `n` is made with the answers
of the picks up to `n - WINDOW`, all of them, and no other."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Mapping

import numpy as np

Members = tuple[int, ...]
Pair = tuple[int, Members]

# the first round: the best row of each of the best sets, SINGER_LED of them led by a holomem who
# sings the pool
FIRST = 16
SINGER_LED = 2
# the rows a search answers with: a team is planned while it could reach the SHOWN-th planned value
SHOWN = 20
# the most teams planned
MOST = 56
# ... where every plan is a slow one (a reset cap, which only the exact solver plans under): the teams the
# quick values alone choose, and the few more that end by when the last of those does
MOST_SLOW = 32
# how many picks may wait for their answer. A constant, so the picks are the same on any number of
# worker processes; as many as a desktop computer has of them, so few are idle
WINDOW = 16
# how far each part of the logarithm of a lift may be from zero (one standard deviation): what the
# lifts of a search have in common, a leader's, a member's, a set's, and what is left of a team's
COMMON, LEADER, MEMBER, SET, REST = 0.05, 0.008, 0.012, 0.006, 0.003
# a team could reach a value when its expected one, this many deviations above it, does. Few: with a
# whole one the picks go to the teams the model knows least about, and more plans serve fewer of the best
DEVIATIONS = 0.25


class _Lift:
    """The expected logarithm of `planned / quick` of each team of `pairs` and its variance, given the
    teams told so far: a Gaussian model whose covariance of two teams is the sum of the variances of the
    parts they share. `tell` brings one more team in without solving the system again."""

    def __init__(self) -> None:
        self.pairs: list[Pair] = []
        self.at: dict[Pair, int] = {}
        self._cards: dict[int, int] = {}
        self._holds = np.zeros((0, 0))  # which cards each team's members are
        self._leader = np.zeros(0, dtype=np.int64)
        self._set = np.zeros(0, dtype=np.int64)
        self._leaders: dict[int, int] = {}
        self._sets: dict[Members, int] = {}
        self.mean = np.zeros(0)
        self.variance = np.zeros(0)
        # the teams told, in order, with what each told: `(position, deviation, surprise)`, and its
        # covariance with every team once those before it are known
        self._told: list[tuple[int, float, float]] = []
        self._shared: list[np.ndarray] = []

    def _covariance(self, j: int, of: slice) -> np.ndarray:
        return (
            COMMON**2
            + LEADER**2 * (self._leader[of] == self._leader[j])
            + MEMBER**2 * (self._holds[of] @ self._holds[j])
            + SET**2 * (self._set[of] == self._set[j])
        )

    def add(self, pairs: Iterable[Pair]) -> None:
        new = [p for p in dict.fromkeys(pairs) if p not in self.at]
        old = len(self.pairs)
        for pair in new:
            self.at[pair] = len(self.pairs)
            self.pairs.append(pair)
            self._leaders.setdefault(pair[0], len(self._leaders))
            self._sets.setdefault(pair[1], len(self._sets))
            for card in pair[1]:
                self._cards.setdefault(card, len(self._cards))
        self._holds = np.zeros((len(self.pairs), len(self._cards)))
        for k, (_leader, members) in enumerate(self.pairs):
            self._holds[k, [self._cards[card] for card in members]] = 1.0
        self._leader = np.array([self._leaders[leader] for leader, _members in self.pairs], dtype=np.int64)
        self._set = np.array([self._sets[members] for _leader, members in self.pairs], dtype=np.int64)
        of = slice(old, None)
        mean = np.zeros(len(new))
        variance = COMMON**2 + LEADER**2 + MEMBER**2 * self._holds[of].sum(axis=1) + SET**2
        fresh: list[np.ndarray] = []
        for t, (j, deviation, surprise) in enumerate(self._told):
            shared = self._covariance(j, of)
            for before, theirs in zip(self._shared[:t], fresh):
                shared = shared - before[j] * theirs
            shared = shared / deviation
            fresh.append(shared)
            mean = mean + shared * surprise
            variance = variance - shared * shared
        self._shared = [np.concatenate(both) for both in zip(self._shared, fresh)]
        self.mean = np.concatenate([self.mean, mean])
        self.variance = np.concatenate([self.variance, variance])

    def tell(self, pair: Pair, lift: float) -> None:
        """`pair`'s plan is worth `lift` times its quick value."""
        j = self.at[pair]
        shared = self._covariance(j, slice(None))
        for before in self._shared:
            shared = shared - before[j] * before
        deviation = math.sqrt(max(float(self.variance[j]), 0.0) + REST**2)
        surprise = (math.log(lift) - float(self.mean[j])) / deviation
        shared = shared / deviation
        self._told.append((j, deviation, surprise))
        self._shared.append(shared)
        self.mean = self.mean + shared * surprise
        self.variance = self.variance - shared * shared

    def expected(self) -> np.ndarray:
        """Each team's expected lift."""
        return np.exp(self.mean)

    def highest(self) -> np.ndarray:
        """Each team's highest lift within reach: DEVIATIONS above the expected one."""
        return np.exp(self.mean + DEVIATIONS * np.sqrt(np.maximum(self.variance, 0.0) + REST**2))


class SetLift:
    """The picks of one search. `quick`: the quick value of every team handed on, best first
    (`(leader, members) -> value`, above zero); `singers`: the leaders who sing the pool. `held`: teams
    planned whatever the others are worth; they are then the first round, and MOST_SLOW the most planned.

    `first()` gives the first round. Each pick's planned value (None when it cannot be planned) goes to
    `answer(n, value)`, `n` its position in `picks`, which gives the next ones. `more()`: further teams with
    their quick values, asked for once, when the first round's answers are all read."""

    def __init__(
        self,
        quick: Mapping[Pair, float],
        singers: Collection[int] = (),
        held: Iterable[Pair] = (),
        more: Callable[[], Mapping[Pair, float]] | None = None,
    ) -> None:
        self.quick = {pair: value for pair, value in quick.items() if value > 0}
        self.singers = singers
        self.held = [pair for pair in held if pair in self.quick]
        self.most = MOST_SLOW if self.held else MOST
        self._more = more
        self._first = 0  # how many the first round is
        self.picks: list[Pair] = []
        self._picked: set[Pair] = set()
        self._answers: dict[int, float | None] = {}
        self._read = 0  # the answers the next pick is made with: those of picks[:_read]
        self._planned: dict[Pair, float] = {}
        self._lift = _Lift()
        self._lift.add(self.quick)
        self._quick = np.array(list(self.quick.values()))

    def _pick(self, pair: Pair) -> Pair:
        self.picks.append(pair)
        self._picked.add(pair)
        return pair

    def first(self) -> list[Pair]:
        """The teams held; without them, the best row of each of the best sets, best first, then the best
        singer-led rows left."""
        self._first = len(self.held)
        if self.held:
            return [self._pick(p) for p in self.held]
        best = list(self._heads().values())
        ahead = set(best[: FIRST - SINGER_LED])
        led = [p for p in self.quick if p[0] in self.singers and p not in ahead][:SINGER_LED]
        rest = [p for p in best if p not in led]
        chosen = [*rest[: FIRST - len(led)], *led]
        self._first = len(chosen)
        return [self._pick(p) for p in chosen]

    def _heads(self) -> dict[Members, Pair]:
        """The best row of each set, by the quick values."""
        heads: dict[Members, Pair] = {}
        for pair in self.quick:
            heads.setdefault(pair[1], pair)
        return heads

    def _reaches(self) -> float:
        """The value of the last row shown, were every team planned worth its expected value."""
        values = self._quick * self._lift.expected()
        for pair, value in self._planned.items():
            values[self._lift.at[pair]] = value
        return float(np.sort(values)[-SHOWN]) if len(values) >= SHOWN else 0.0

    def open_sets(self) -> dict[Members, Pair]:
        """The sets with a team that could reach the rows shown, the best first, each with its best row by
        the quick values."""
        values = self._quick * self._lift.highest()
        for pair, value in self._planned.items():
            values[self._lift.at[pair]] = value
        best: dict[Members, float] = {}
        for (_leader, members), value in zip(self._lift.pairs, values):
            best[members] = max(float(value), best.get(members, 0.0))
        floor, heads = self._reaches(), self._heads()
        return {s: heads[s] for s in sorted(best, key=lambda s: -best[s]) if best[s] >= floor}

    def within_reach(self, at_most: Mapping[Pair, float]) -> list[Pair]:
        """The teams of `at_most` (their quick value is no more than this) that could reach the rows
        shown: the ones whose quick value is worth knowing."""
        teams = _Lift()
        teams.add([*self._planned, *at_most])
        for pair, value in self._planned.items():
            teams.tell(pair, value / self.quick[pair])
        highest, floor = teams.highest(), self._reaches()
        return [pair for pair, value in at_most.items() if value * highest[teams.at[pair]] >= floor]

    def _add(self, quick: Mapping[Pair, float]) -> None:
        """More teams that may be planned, with their quick values."""
        for pair, value in quick.items():
            if value > 0:
                self.quick.setdefault(pair, value)
        self._lift.add(self.quick)
        self._quick = np.array([self.quick[pair] for pair in self._lift.pairs])

    def follow(self) -> list[Pair]:
        """The picks the answers read so far allow: at most WINDOW without theirs, `most` in all."""
        out: list[Pair] = []
        room = min(self.most - len(self.picks), WINDOW - (len(self.picks) - self._read))
        if room <= 0 or not len(self._quick):
            return out
        values = self._quick * self._lift.highest()
        values[[self._lift.at[pair] for pair in self._picked]] = -1.0
        # the last row shown, the teams picked and not answered yet worth what they are expected to be
        expected = self._quick * self._lift.expected()
        due = [float(expected[self._lift.at[pair]]) for pair in self.picks[self._read :]]
        planned = sorted([*self._planned.values(), *due], reverse=True)
        floor = planned[SHOWN - 1] if len(planned) >= SHOWN else 0.0
        for k in np.argsort(-values, kind="stable")[:room]:
            if values[k] < floor or values[k] < 0:
                break
            out.append(self._pick(self._lift.pairs[k]))
        return out

    def answer(self, n: int, value: float | None) -> list[Pair]:
        """The value pick `n` was planned at, None when it could not be; the picks it allows, one answer
        read at a time in the order of the picks."""
        self._answers[n] = value
        out: list[Pair] = []
        while self._read in self._answers:
            pair, value = self.picks[self._read], self._answers[self._read]
            self._read += 1
            if value is not None and value > 0:
                self._planned[pair] = value
                self._lift.tell(pair, value / self.quick[pair])
            if self._read == self._first and self._more is not None:
                self._add(self._more())
            out += self.follow()
        return out
