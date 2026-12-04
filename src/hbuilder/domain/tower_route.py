"""Plan Challenge Live attempts on externally supplied team setups and account states."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from math import fsum, isclose, isfinite
from typing import Protocol

from hbuilder.domain.live_tower import SkipRule, Stage, Tower, no_skips, skips_by_target

type ScoreMass = tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class ScoreTails:
    """Inclusive P(score >= threshold) at every relevant target of the named tower rule."""

    points: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class Option:
    """One playable chart and setup. Scores include the formation bonus on every note."""

    song: str
    difficulty: str
    setup: Hashable
    scores: ScoreMass | ScoreTails
    eligible: bool = True


@dataclass(frozen=True)
class Cost:
    """One setup change; materials are (resource ID, amount), excluding Hologold."""

    materials: tuple[tuple[str, int], ...] = ()
    hologold: int = 0
    resets: int = 0
    connect_changes: int = 0
    team_changes: int = 0
    card_changes: int = 0

    def __post_init__(self) -> None:
        amounts = (self.hologold, self.resets, self.connect_changes, self.team_changes, self.card_changes)
        if any(type(n) is not int or n < 0 for n in amounts):
            raise ValueError("setup costs must be nonnegative integers")
        if any(type(v) is not int for _, v in self.materials):
            raise ValueError("net materials must be integers")
        if len(dict(self.materials)) != len(self.materials):
            raise ValueError("duplicate material in setup cost")


# The account state must identify the installed setup and all persistent resources.
# apply charges for installing the option once. Failed attempts retain that setup.
type Options[State: Hashable] = Callable[[Stage, State], Iterable[Option]]
type Apply[State: Hashable] = Callable[[State, Option], tuple[State, Cost] | None]
type Collect[State: Hashable] = Callable[[State, tuple[Stage, ...]], State]


@dataclass(frozen=True)
class ExpectedCost:
    """Probability-weighted spend over successful branches, with actual currencies kept separate."""

    materials: tuple[tuple[str, float], ...] = ()
    hologold: float = 0
    resets: float = 0
    connect_changes: float = 0
    team_changes: float = 0
    card_changes: float = 0

    def plus(self, other: Cost | ExpectedCost, weight: float = 1) -> ExpectedCost:
        materials = dict(self.materials)
        for key, amount in other.materials:
            materials[key] = materials.get(key, 0) + weight * amount
        return ExpectedCost(
            tuple(sorted(materials.items())),
            self.hologold + weight * other.hologold,
            self.resets + weight * other.resets,
            self.connect_changes + weight * other.connect_changes,
            self.team_changes + weight * other.team_changes,
            self.card_changes + weight * other.card_changes,
        )


@dataclass(frozen=True)
class Metrics:
    expected_plays: float
    min_first_try: float
    finish_by: tuple[float, ...]  # index n: P(reach the goal in at most n plays)
    cost: ExpectedCost


@dataclass(frozen=True, eq=False)
class Outcome[State: Hashable]:
    """A successful landing, its probability conditional on clearing and its collected state."""

    cleared: int
    skipped: tuple[int, ...]
    on_clear: float
    state: State
    following: Policy[State] | None


@dataclass(frozen=True, eq=False)
class Policy[State: Hashable]:
    """Install once, repeat this attempt on failure, then follow the observed landing."""

    stage: Stage
    option: Option
    installed: State
    cost: Cost
    first_try: float
    outcomes: tuple[Outcome[State], ...]
    metrics: Metrics
    modal_probability: float  # stage sequence, marginalising the number of failed attempts

    def likely_steps(self) -> Iterator[tuple[Policy[State], Outcome[State]]]:
        node: Policy[State] | None = self
        while node is not None:
            landing = max(node.outcomes, key=_path_probability)
            yield node, landing
            node = landing.following


def _path_probability[State: Hashable](outcome: Outcome[State]) -> float:
    return outcome.on_clear * (outcome.following.modal_probability if outcome.following else 1)


@dataclass(frozen=True)
class Route[State: Hashable]:
    names: tuple[str, ...]
    policy: Policy[State] | None
    metrics: Metrics

    def likely_cost(self) -> Cost:
        """Integer expenditure on the displayed sequence of stages."""
        materials: dict[str, int] = defaultdict(int)
        spends = [step.cost for step, _ in self.policy.likely_steps()] if self.policy else []
        for cost in spends:
            for key, value in cost.materials:
                materials[key] += value
        return Cost(
            tuple(sorted(materials.items())),
            sum(c.hologold for c in spends),
            sum(c.resets for c in spends),
            sum(c.connect_changes for c in spends),
            sum(c.team_changes for c in spends),
            sum(c.card_changes for c in spends),
        )


@dataclass(frozen=True)
class RouteResult[State: Hashable]:
    routes: tuple[Route[State], ...]
    cleared: int
    target: int
    plays: int
    min_chance: float
    beam: int | None
    rule: str
    collects_rewards: bool
    complete: bool  # search over the supplied options, subject to the stated retry policy
    cancelled: bool
    assumptions: tuple[str, ...]


class _Scored(Protocol):
    @property
    def metrics(self) -> Metrics: ...


def _at_least_as_good(a: Metrics, b: Metrics, *, all_deadlines: bool) -> bool:
    if a.expected_plays > b.expected_plays or a.min_first_try < b.min_first_try:
        return False
    if a.finish_by[-1] < b.finish_by[-1]:
        return False
    if all_deadlines and any(x < y for x, y in zip(a.finish_by, b.finish_by, strict=True)):
        return False
    x, y = a.cost, b.cost
    if (
        x.hologold > y.hologold
        or x.resets > y.resets
        or x.connect_changes > y.connect_changes
        or x.team_changes > y.team_changes
        or x.card_changes > y.card_changes
    ):
        return False
    own, other = dict(x.materials), dict(y.materials)
    return all(own.get(k, 0) <= other.get(k, 0) for k in own.keys() | other.keys())


def _insert[Label: _Scored](front: list[Label], item: Label, *, all_deadlines: bool = True) -> None:
    m = item.metrics
    if any(_at_least_as_good(x.metrics, m, all_deadlines=all_deadlines) for x in front):
        return
    front[:] = [x for x in front if not _at_least_as_good(m, x.metrics, all_deadlines=all_deadlines)]
    front.append(item)


def displayed_plays(plays: float) -> Decimal:
    return Decimal(str(plays)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def displayed_chance(p: float) -> int:
    """Tenths of a percent, with distinct buckets for exactly zero and exactly one."""
    if p == 0:
        return -1
    if p == 1:
        return 1001
    return int(Decimal.from_float(100 * p).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) * 10)


def _preferences[Label: _Scored](front: list[Label], *, display: bool = False) -> dict[str, Label]:
    """Cost prioritises resets, Hologold, total materials spent, individual materials and changes.

    Safest prioritises the deadline, then the worst first attempt. Balanced minimises the
    sum of distances from the best observed value in each dimension, in units of its range.
    """
    resources = sorted({key for x in front for key, _ in x.metrics.cost.materials})
    rows = []
    for x in front:
        m = x.metrics
        c = m.cost
        materials = dict(c.materials)
        rows.append(
            (
                c.resets,
                c.hologold,
                sum(max(v, 0) for v in materials.values()),
                *(materials.get(k, 0) for k in resources),
                c.connect_changes,
                c.team_changes,
                c.card_changes,
                m.expected_plays,
                -m.finish_by[-1],
                -m.min_first_try,
            )
        )
    low = tuple(map(min, zip(*rows, strict=True)))
    high = tuple(map(max, zip(*rows, strict=True)))

    def compromise(i: int) -> float:
        return fsum((v - lo) / (hi - lo) for v, lo, hi in zip(rows[i], low, high, strict=True) if hi > lo)

    ids = range(len(front))
    if display:
        # Keep the beam's raw objectives. Only the names given to completed policies use displayed ties.
        safest = min(
            ids,
            key=lambda i: (
                -displayed_chance(front[i].metrics.finish_by[-1]),
                -displayed_chance(front[i].metrics.min_first_try),
                rows[i],
            ),
        )
        fastest = min(ids, key=lambda i: (displayed_plays(front[i].metrics.expected_plays), rows[i]))
    else:
        safest = min(ids, key=lambda i: (rows[i][-2:], rows[i]))
        fastest = min(ids, key=lambda i: (rows[i][-3:], rows[i]))
    return {
        "Lowest cost": front[min(ids, key=rows.__getitem__)],
        "Safest": front[safest],
        "Fewest plays": front[fastest],
        "Balanced": front[min(ids, key=lambda i: (compromise(i), rows[i]))],
        "Fewest card changes": front[min(ids, key=lambda i: (front[i].metrics.cost.card_changes, rows[i]))],
    }


def named_policies[State: Hashable](policies: Iterable[Policy[State]]) -> tuple[Route[State], ...]:
    """Rank policies for the same account, goal and deadline across search passes."""
    front: list[Policy[State]] = []
    for policy in policies:
        _insert(front, policy, all_deadlines=False)
    return _named_front(front)


def _named_front[State: Hashable](front: list[Policy[State]]) -> tuple[Route[State], ...]:
    if not front:
        return ()
    names: dict[Policy[State], list[str]] = {}
    for name, node in _preferences(front, display=True).items():
        names.setdefault(node, []).append(name)
    return tuple(Route(tuple(labels), node, node.metrics) for node, labels in names.items())


def _trim[Label: _Scored](front: list[Label], limit: int | None) -> bool:
    if limit is None or len(front) <= limit:
        return False
    # Keep named extremes before filling remaining slots in provider order.
    selected = list(_preferences(front).values())
    unique: list[Label] = []
    seen: set[int] = set()
    for item in (*selected, *front):
        if id(item) not in seen:
            seen.add(id(item))
            unique.append(item)
            if len(unique) == limit:
                break
    front[:] = unique
    return True


def _score_mass(scores: ScoreMass | ScoreTails, stage: Stage, tower: Tower, rule: SkipRule) -> ScoreMass:
    if isinstance(scores, ScoreTails):
        if rule is not no_skips and rule is not skips_by_target:
            raise ValueError("a custom skip rule requires score masses")
        targets = {stage.clear_score}
        if rule is skips_by_target:
            highest = stage.clear_score
            for later in tower.stages:
                if later.number <= stage.number:
                    continue
                if later.must_play:
                    break
                highest = max(highest, later.clear_score)
                targets.add(highest)
        tails = dict(scores.points)
        if len(tails) != len(scores.points) or not targets <= tails.keys():
            raise ValueError("score tails must give each relevant target exactly once")
        points = sorted(tails.items())
        previous = 1.0
        for score, chance in points:
            if not isinstance(score, int) or not 0 <= chance <= previous:
                raise ValueError("invalid inclusive score tails")
            previous = chance
        needed = sorted(targets)
        bins = [(needed[0] - 1, 1 - tails[needed[0]])]
        bins.extend((a, tails[a] - tails[b]) for a, b in zip(needed, needed[1:]))
        bins.append((needed[-1], tails[needed[-1]]))
        return tuple(bins)
    if any(not isinstance(s, int) or not isfinite(p) or p < 0 for s, p in scores):
        raise ValueError("score masses require integer scores and nonnegative finite probabilities")
    if not isclose(fsum(p for _, p in scores), 1, abs_tol=1e-12, rel_tol=0):
        raise ValueError("score masses must sum to one")
    return scores


@dataclass
class _Source:
    iterator: Iterator[Option]
    seen: list[Option] = field(default_factory=list)
    exhausted: bool = False

    def prefix(self, width: int, check: Callable[[], None]) -> Iterator[Option]:
        for i in range(width):
            check()
            if i == len(self.seen):
                if self.exhausted:
                    return
                try:
                    self.seen.append(next(self.iterator))
                except StopIteration:
                    self.exhausted = True
                    return
            yield self.seen[i]


@dataclass
class _Front[State: Hashable]:
    nodes: list[Policy[State]] = field(default_factory=list)
    more: bool = False
    clipped: bool = False


@dataclass(eq=False)
class _Partial[State: Hashable]:
    metrics: Metrics
    outcomes: tuple[Outcome[State], ...] = ()


class _Cancelled(Exception):
    pass


class RoutePlanner[State: Hashable]:
    """Demand-driven Pareto DP over the remaining stages and the full immutable account state.

    A policy may condition its continuation on the observed landing. It must finish from every
    positive-probability landing. Repeated failures keep the setup and have the same independent
    score law. Providers and transitions must remain deterministic for this planner's lifetime.
    With beam=None, exhausting improve selects the named routes from the full Pareto frontier
    of this policy class over the supplied options. A finite beam bounds the suffix frontiers
    and the partial combinations of successor policies. Neither mode certifies the provider.
    """

    def __init__(
        self,
        tower: Tower,
        target: int,
        options: Options[State],
        apply: Apply[State],
        *,
        plays: int,
        min_chance: float = 0,
        skip_rule: SkipRule = no_skips,
        rule_name: str | None = None,
        collect: Collect[State] | None = None,
        beam: int | None = 12,
    ) -> None:
        self.tower = tower
        self.target = target
        self.plays = plays
        self.numbers = tuple(s.number for s in tower.stages)
        if self.numbers != tuple(sorted(set(self.numbers))) or target not in self.numbers:
            raise ValueError("tower stages must be ordered and include the goal")
        if plays < 0 or not 0 <= min_chance <= 1 or (beam is not None and beam < 1):
            raise ValueError("invalid deadline, minimum probability or beam width")
        self.options = options
        self.apply = apply
        self.collect = collect
        self.min_chance = min_chance
        self.rule = skip_rule
        self.rule_name: str = rule_name or str(getattr(skip_rule, "__name__", type(skip_rule).__name__))
        self.beam = beam
        self._sources: dict[tuple[int, State], _Source] = {}
        self._memo: dict[tuple[int, State], _Front[State]] = {}
        self._laws: dict[tuple[int, ScoreMass | ScoreTails], tuple[float, dict[int, float]]] = {}
        self._terminal = Metrics(0, 1, (1.0,) * (plays + 1), ExpectedCost())

    def _landings(
        self, stage: Stage, option: Option, check: Callable[[], None]
    ) -> tuple[float, dict[int, float]]:
        key = (stage.number, option.scores)
        if key in self._laws:
            return self._laws[key]
        buckets: dict[int, list[float]] = defaultdict(list)
        mass = _score_mass(option.scores, stage, self.tower, self.rule)
        for score, p in mass:
            check()
            if p == 0:
                continue
            last = self.rule(self.tower, stage, score)
            if last is None:
                continue
            buckets[last].append(p)
        for last in buckets:
            if last < stage.number or last not in self.numbers:
                raise ValueError("skip rule returned an invalid cleared stage")
            if any(s.must_play and stage.number < s.number <= last for s in self.tower.stages):
                raise ValueError("skip rule bypasses a mandatory stage")
        success = fsum(fsum(v) for v in buckets.values())
        q = min(1.0, success / fsum(p for _, p in mass))
        result = q, {k: fsum(v) / success for k, v in sorted(buckets.items())}
        self._laws[key] = result
        return result

    def _choices(self, stage: Stage, state: State) -> _Source:
        key = (stage.number, state)
        if key not in self._sources:
            self._sources[key] = _Source(iter(self.options(stage, state)))
        return self._sources[key]

    def _action(
        self,
        index: int,
        state: State,
        option: Option,
        visit: Callable[[int, State], _Front[State]],
        check: Callable[[], None],
    ) -> _Front[State]:
        result: _Front[State] = _Front()
        stage = self.tower.stages[index]
        if not option.eligible:
            return result
        transition = self.apply(state, option)
        if transition is None:
            return result
        q, landings = self._landings(stage, option, check)
        if not q or q < self.min_chance:
            return result
        installed, cost = transition
        # Each successful branch contributes its conditional probability to the suffix metrics.
        initial = Metrics(1 / q, q, (0.0,) * (self.plays + 1), ExpectedCost().plus(cost))
        partials: list[_Partial[State]] = [_Partial(initial)]
        for last, weight in landings.items():
            end = bisect_right(self.numbers, last)
            cleared = self.tower.stages[index:end]
            collected = self.collect(installed, cleared) if self.collect is not None else installed
            choices: Iterable[Policy[State] | None]
            if last >= self.target:
                choices = (None,)
            else:
                child = visit(end, collected)
                result.more |= child.more
                result.clipped |= child.clipped
                if not child.nodes:
                    return result
                choices = child.nodes
            combined: list[_Partial[State]] = []
            skipped = tuple(s.number for s in cleared[1:])
            for continuation in choices:
                check()
                suffix = continuation.metrics if continuation is not None else self._terminal
                landing = Outcome(last, skipped, weight, collected, continuation)
                for part in partials:
                    base = part.metrics
                    stats = Metrics(
                        base.expected_plays + weight * suffix.expected_plays,
                        min(base.min_first_try, suffix.min_first_try),
                        tuple(x + weight * y for x, y in zip(base.finish_by, suffix.finish_by, strict=True)),
                        base.cost.plus(suffix.cost, weight),
                    )
                    _insert(combined, _Partial(stats, (*part.outcomes, landing)))
            result.clipped |= _trim(combined, self.beam)
            partials = combined
        for part in partials:
            m = part.metrics
            cdf = [0.0]
            for suffix_chance in m.finish_by[:-1]:
                cdf.append(min(1.0, (1 - q) * cdf[-1] + q * suffix_chance))
            metrics = Metrics(m.expected_plays, m.min_first_try, tuple(cdf), m.cost)
            modal = max(map(_path_probability, part.outcomes))
            result.nodes.append(Policy(stage, option, installed, cost, q, part.outcomes, metrics, modal))
        return result

    def _result(
        self,
        cleared: int,
        front: list[Policy[State]],
        *,
        complete: bool,
        cancelled: bool = False,
    ) -> RouteResult[State]:
        routes = _named_front(front)
        if cleared >= self.target:
            routes = (Route(("Already cleared",), None, self._terminal),)
        assumptions: tuple[str, ...] = (
            "Attempts are independent draws from the supplied score law.",
            "A failed attempt keeps its setup and repeats without another installation cost.",
            "Every successful landing must admit a continuation to the goal.",
            "Stage rewards are credited by the supplied transition."
            if self.collect is not None
            else "Stage rewards excluded.",
        )
        if self.rule is skips_by_target:
            assumptions += ("Skipping by later score targets is a hypothesis.",)
        return RouteResult(
            routes,
            cleared,
            self.target,
            self.plays,
            self.min_chance,
            self.beam,
            self.rule_name,
            self.collect is not None,
            complete,
            cancelled,
            assumptions,
        )

    def _visitor(self, width: int, check: Callable[[], None]) -> Callable[[int, State], _Front[State]]:
        pass_cache: dict[tuple[int, State], _Front[State]] = {}

        def visit(index: int, current: State) -> _Front[State]:
            check()
            key = (index, current)
            cached = self._memo.get(key) or pass_cache.get(key)
            if cached is not None:
                return cached
            front: _Front[State] = _Front()
            source = self._choices(self.tower.stages[index], current)
            for option in source.prefix(width, check):
                action = self._action(index, current, option, visit, check)
                front.more |= action.more
                front.clipped |= action.clipped
                for node in action.nodes:
                    _insert(front.nodes, node)
            front.more |= not source.exhausted or len(source.seen) > width
            front.clipped |= _trim(front.nodes, self.beam)
            (pass_cache if front.more else self._memo)[key] = front
            return front

        return visit

    def improve(
        self,
        cleared: int,
        state: State,
        *,
        cancelled: Callable[[], bool] | None = None,
        known_policies: Iterable[Policy[State]] = (),
    ) -> Iterator[RouteResult[State]]:
        """Yield feasible portfolios, then coverage. A growing option set can retain feasible
        policies from exactly the same starting state, goal, deadline, rules and score laws."""
        if cleared >= self.target:
            yield self._result(cleared, [], complete=True)
            return
        start = bisect_right(self.numbers, cleared)
        incumbents: list[Policy[State]] = []
        for policy in known_policies:
            _insert(incumbents, policy, all_deadlines=False)

        def check() -> None:
            if cancelled is not None and cancelled():
                raise _Cancelled

        width = 1
        try:
            while True:
                check()
                visit = self._visitor(width, check)
                root = self._choices(self.tower.stages[start], state)
                more = clipped = False
                for option in root.prefix(width, check):
                    action = self._action(start, state, option, visit, check)
                    more |= action.more
                    clipped |= action.clipped
                    previous = tuple(incumbents)
                    for node in action.nodes:
                        _insert(incumbents, node, all_deadlines=False)
                    if tuple(incumbents) != previous:
                        yield self._result(cleared, incumbents, complete=False)
                if not more and root.exhausted and len(root.seen) <= width:
                    yield self._result(cleared, incumbents, complete=not clipped)
                    return
                width *= 2
        except _Cancelled:
            yield self._result(cleared, incumbents, complete=False, cancelled=True)

    def plan(
        self,
        cleared: int,
        state: State,
        *,
        cancelled: Callable[[], bool] | None = None,
        known_policies: Iterable[Policy[State]] = (),
    ) -> RouteResult[State]:
        """Return the last portfolio, including completed alternatives if cancelled."""
        for result in self.improve(cleared, state, cancelled=cancelled, known_policies=known_policies):
            pass
        return result
