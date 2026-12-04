"""Stochastic tower policies over synthetic scores, stage rewards and persistent wallets."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import product

import pytest

from hbuilder.domain.live_tower import Stage, Tower, skips_by_target
from hbuilder.domain.tower_route import (
    Cost,
    ExpectedCost,
    Metrics,
    Option,
    RoutePlanner,
    ScoreTails,
    named_policies,
)


def tower(*mandatory: bool) -> Tower:
    stages = tuple(Stage("t", n, ("song",), n * 10, must_play=m) for n, m in enumerate(mandatory, 1))
    return Tower("t", "test", stages=stages)


def attempt(name: str, score: int, p: float = 1, eligible: bool = True) -> Option:
    return Option("song", "HARD", name, ((score, p), (0, 1 - p)), eligible)


def free(state, option):
    return state, Cost()


def test_installation_pays_once_and_a_locally_worse_early_purchase_wins():
    # "trial" clears the first stage more often and costs less there. The shared board
    # makes the second stage more reliable even when the lineup changes.
    @dataclass(frozen=True)
    class Wallet:
        board: bool = False
        lineup: str = "old"
        cubes: int = 2

    def options(stage, state):
        if stage.number == 1:
            return (attempt("trial", 10), attempt("invest", 10, 0.75))
        return (attempt("switch", 20, 1 if state.board else 0.25),)

    def apply(state, option):
        board = bool(state.board or option.setup == "invest")
        n = 2 if board and not state.board else 0
        if n > state.cubes:
            return None
        return Wallet(board, str(option.setup), state.cubes - n), Cost(
            (("cube", n),), team_changes=int(state.lineup != option.setup)
        )

    planner = RoutePlanner(tower(False, False), 2, options, apply, plays=2, beam=None)
    result = planner.plan(0, Wallet())
    assert result.complete and len(result.routes) == 2
    fast = next(r for r in result.routes if "Fewest plays" in r.names)
    cheap = next(r for r in result.routes if "Lowest cost" in r.names)
    assert fast.policy is not None
    assert [s.option.setup for s, _ in fast.policy.likely_steps()] == ["invest", "switch"]
    assert cheap.metrics.expected_plays == 5
    assert fast.metrics.expected_plays == pytest.approx(1 / 0.75 + 1)
    assert fast.metrics.cost.materials == (("cube", 2),)
    assert fast.metrics.cost.team_changes == 2
    assert fast.likely_cost() == Cost((("cube", 2),), team_changes=2)
    assert fast.metrics.finish_by == (0, 0, 0.75)
    assert fast.metrics.min_first_try == 0.75


def test_persistent_setup_is_cheaper_for_the_whole_route():
    def options(stage, _state):
        return (attempt(f"one-{stage.number}", 40), attempt("shared", 40))

    def apply(current, opt):
        price = 3 if opt.setup == "shared" else 2
        return opt.setup, Cost(hologold=price if current != opt.setup else 0)

    r = RoutePlanner(tower(False, False, False), 3, options, apply, plays=3).plan(0, "bare")
    assert r.complete and len(r.routes) == 1
    policy = r.routes[0].policy
    assert policy is not None
    assert [s.cost.hologold for s, _ in policy.likely_steps()] == [3, 0, 0]
    assert r.routes[0].metrics.cost.hologold == 3


@pytest.mark.parametrize("use_tails", [False, True])
def test_retries_and_skips_on_both_sides_of_a_mandatory_stage(use_tails):
    t = tower(False, False, True, False)
    visits = Counter()

    def options(stage, state):
        visits[stage.number, state] += 1
        if stage.number == 1:
            scores = ScoreTails(((10, 0.75), (20, 0.5))) if use_tails else ((0, 0.25), (10, 0.25), (80, 0.5))
            return [Option("song", "EXPERT", "A", scores)]
        if use_tails:
            return [Option("song", "HARD", "B", ScoreTails(tuple((n * 10, 1) for n in range(1, 5))))]
        return [attempt("B", 80)]

    planner = RoutePlanner(t, 4, options, free, plays=3)
    hypothesis = RoutePlanner(t, 4, options, free, plays=3, skip_rule=skips_by_target)
    skip = hypothesis.plan(0, "")
    assert skip.complete and skip.rule == "skips_by_target"
    assert not skip.collects_rewards
    assert not any(n == 4 for n, _ in visits)
    policy = skip.routes[0].policy
    assert policy is not None
    assert [(s.stage.number, b.skipped) for s, b in policy.likely_steps()] == [(1, (2,)), (3, (4,))]
    assert [b.on_clear for b in policy.outcomes] == pytest.approx([1 / 3, 2 / 3])
    assert policy.metrics.expected_plays == pytest.approx(1 / 0.75 + 1 / 3 + 1)
    assert policy.metrics.finish_by == pytest.approx((0, 0, 0.5, 0.875))
    assert all(n == 1 for n in visits.values())
    visits.clear()
    conservative = planner.plan(0, "")
    assert conservative.rule == "no_skips" and conservative.routes[0].metrics.finish_by[-1] == 0
    assert all(n == 1 for n in visits.values())


def test_rewards_fund_a_later_purchase_only_on_branches_that_earned_them():
    t = tower(False, False, True)

    def options(stage, _wallet):
        if stage.number == 1:
            return [Option("song", "EASY", "first", ((10, 0.5), (20, 0.5)))]
        return [attempt("spend" if stage.number == 3 else "keep", 30)]

    def apply(wallet, opt):
        spend = 2 if opt.setup == "spend" else 0
        return (wallet - spend, Cost((("hex", spend),))) if wallet >= spend else None

    def collect(wallet, cleared):
        return wallet + sum(s.number <= 2 for s in cleared)

    dry = RoutePlanner(t, 3, options, apply, plays=3, skip_rule=skips_by_target)
    assert dry.plan(0, 0).routes == ()
    result = RoutePlanner(t, 3, options, apply, plays=3, skip_rule=skips_by_target, collect=collect).plan(
        0, 0
    )
    assert result.collects_rewards and result.complete
    first = result.routes[0].policy
    assert first is not None
    assert [(o.cleared, o.state) for o in first.outcomes] == [(1, 1), (2, 2)]
    assert first.metrics.cost.materials == (("hex", 2),)
    assert first.metrics.finish_by == (0, 0, 0.5, 1)
    # Funding that depends on a lucky skip does not constitute a guaranteed payable route.
    biased = RoutePlanner(
        t,
        3,
        options,
        apply,
        plays=3,
        skip_rule=skips_by_target,
        collect=lambda wallet, cleared: wallet + 2 * (len(cleared) > 1),
    )
    assert not biased.plan(0, 0).routes


@pytest.mark.parametrize("wallet", [0, 1, 2])
def test_deadline_and_cost_frontier_against_exhaustive_contingent_policies(wallet):
    # The first stage lands on cleared=1 or 2. At 2 or 3 the same team has different
    # rewards, so each history can choose its own continuation. Enumerate all eight policies.
    t = tower(False, False, False)
    first = Option("song", "NORMAL", "first", ((0, 0.25), (10, 0.5), (20, 0.25)))

    def options(stage, _wallet):
        if stage.number == 1:
            return [first]
        return [attempt("slow", stage.clear_score, 0.5), attempt("fast", stage.clear_score)]

    def apply(wallet, opt):
        price = int(opt.setup == "fast")
        return (wallet - price, Cost(hologold=price)) if wallet >= price else None

    def exhaustive(bits):
        # Forward propagation per attempt, including misses; different paths keep their history.
        a, b, c = bits  # stage 2, stage 3 via 2, stage 3 via the skip
        active = {"start": Fraction(1)}
        landed = Fraction(0)
        cdf = [landed]
        for _ in range(4):
            later = Counter()
            for path, weight in active.items():
                if path == "start":
                    later[path] += weight / 4
                    later["two"] += weight / 2
                    later["skip"] += weight / 4
                else:
                    sure = {"two": a, "three": b, "skip": c}[path]
                    q = Fraction(1) if sure else Fraction(1, 2)
                    later[path] += weight * (1 - q)
                    if path == "two":
                        later["three"] += weight * q
                    else:
                        landed += weight * q
            active = later
            cdf.append(landed)
        n = Fraction(4, 3) + Fraction(2, 3) * (4 - a - b) + Fraction(1, 3) * (2 - c)
        cost = Fraction(2, 3) * (a + b) + Fraction(1, 3) * c
        return float(cost), float(n), tuple(map(float, cdf)), 0.75 if all(bits) else 0.5

    oracle = [
        exhaustive((a, b, c)) for a, b, c in product(range(2), repeat=3) if a + b <= wallet and c <= wallet
    ]
    result = RoutePlanner(t, 3, options, apply, plays=4, skip_rule=skips_by_target, beam=None).plan(0, wallet)
    assert result.complete
    for route in result.routes:
        m = route.metrics
        assert any(
            cost == pytest.approx(m.cost.hologold)
            and n == pytest.approx(m.expected_plays)
            and cdf == pytest.approx(m.finish_by)
            and safe == m.min_first_try
            for cost, n, cdf, safe in oracle
        )
        actual = (m.cost.hologold, m.expected_plays, -m.finish_by[-1], -m.min_first_try)
        for cost, n, cdf, safe in oracle:
            alternative = (cost, n, -cdf[-1], -safe)
            delta = [a - b for a, b in zip(alternative, actual, strict=True)]
            assert not (max(delta) <= 1e-10 and min(delta) < -1e-10)
        if "Fewest plays" in route.names:
            assert m.expected_plays == pytest.approx(min(x[1] for x in oracle))
        if "Safest" in route.names:
            assert m.finish_by[-1] == pytest.approx(max(x[2][-1] for x in oracle))
        if "Lowest cost" in route.names:
            assert m.cost.hologold == min(x[0] for x in oracle)


def test_cancel_after_first_feasible_and_resume_from_changed_state():
    calls = Counter()

    def options(stage, wallet):
        calls[stage.number, wallet] += 1
        yield attempt("slow", 100, 0.5)
        yield attempt("fast", 100)

    planner = RoutePlanner(tower(False, False), 2, options, free, plays=2)
    stop = False
    stream = planner.improve(0, "original", cancelled=lambda: stop)
    first = next(stream)
    stop = True
    last = list(stream)[-1]
    assert last.cancelled and not last.complete and last.routes == first.routes
    assert last.routes[0].metrics.finish_by[-1] == 0.25
    assert planner.plan(0, "original").routes[0].metrics.finish_by[-1] == 1
    assert planner.plan(1, "original").routes[0].metrics.expected_plays == 1
    assert planner.plan(1, "changed").complete
    assert calls == {(1, "original"): 1, (2, "original"): 1, (2, "changed"): 1}
    done = planner.plan(2, "changed")
    assert done.complete and done.routes[0].policy is None and done.routes[0].metrics.finish_by == (1, 1, 1)


def test_names_break_displayed_ties_by_lowest_cost_independently_of_order():
    template = (
        RoutePlanner(tower(False), 1, lambda *_: [attempt("team", 10)], free, plays=1)
        .plan(0, "")
        .routes[0]
        .policy
    )
    assert template is not None

    def route(plays, resets, deadline):
        return replace(
            template, metrics=Metrics(plays, 0.96300686, (0.0, deadline), ExpectedCost(resets=resets))
        )

    cheap = route(11.09663635572125, 163, 0.9769)
    costly = route(11.095016418410165, 267, 0.9771)
    faster = route(11.0949, 300, 0.9772)
    for group in ((cheap, costly), (costly, cheap)):
        named = {name: r.policy for r in named_policies(group) for name in r.names}
        assert named["Lowest cost"] is named["Fewest plays"] is named["Safest"] is cheap
        named = {name: r.policy for r in named_policies([faster, *group]) for name in r.names}
        assert named["Fewest plays"] is faster and named["Safest"] is cheap

    almost = route(11.095, 0, 0.99999999)
    sure = route(11.095, 1, 1.0)
    assert next(r.policy for r in named_policies((almost, sure)) if "Safest" in r.names) is sure


def test_eligibility_minimum_chance_and_incomplete_beam():
    t = tower(False, False)
    options = lambda s, _: [
        attempt("blocked", 100, eligible=False),
        attempt("slow", 100, 0.5),
        attempt("fast", 100),
    ]

    def apply(state, option):
        assert option.eligible
        return state, Cost(resets=int(option.setup == "fast"))

    exact = RoutePlanner(t, 2, options, apply, plays=2, min_chance=0.75).plan(0, "")
    assert exact.complete and exact.routes[0].metrics.cost.resets == 2
    capped = RoutePlanner(t, 2, options, apply, plays=2, beam=1).plan(0, "")
    assert capped.routes and not capped.complete
    impossible = RoutePlanner(t, 2, lambda *_: [attempt("bad", 1)], apply, plays=0).plan(0, "")
    assert impossible.complete and not impossible.routes


def test_modal_stage_sequence_uses_the_whole_continuation():
    t = tower(False, False, False, True)

    def options(stage, _state):
        if stage.number == 1:
            return [Option("song", "", "a", ((10, 0.6), (30, 0.4)))]
        if stage.number == 2:
            return [Option("song", "", "b", ((20, 0.5), (30, 0.5)))]
        return [attempt("rest", stage.clear_score)]

    root = RoutePlanner(t, 4, options, free, plays=4, skip_rule=skips_by_target).plan(0, "").routes[0].policy
    assert root is not None and root.modal_probability == 0.4
    assert [s.stage.number for s, _ in root.likely_steps()] == [1, 4]


def test_last_affordable_setup_and_actual_overshoot():
    t = tower(False, False, False)

    def options(stage, _state):
        return [attempt("new-team", 100)]

    def apply(tokens, option):
        return (tokens - 1, Cost(connect_changes=1)) if tokens else None

    safe = RoutePlanner(t, 2, options, apply, plays=2)
    assert safe.plan(0, 1).routes == ()
    assert safe.plan(0, 2).routes[0].likely_cost().connect_changes == 2
    # Keep the actual landing (including rewards beyond the requested goal).
    optimistic = RoutePlanner(
        t,
        2,
        options,
        apply,
        plays=1,
        skip_rule=skips_by_target,
        collect=lambda tokens, cleared: tokens + len(cleared),
    )
    result = optimistic.plan(0, 1)
    first = result.routes[0].policy
    assert first is not None
    assert [(o.cleared, o.state, o.skipped) for o in first.outcomes] == [(3, 3, (2, 3))]


def test_invalid_laws_and_rule_are_rejected():
    t = tower(False, True)
    for law in [((1, 0.4),), ScoreTails(((9, 0.4),)), ScoreTails(((10, 0.6), (20, 0.7)))]:
        with pytest.raises(ValueError):
            RoutePlanner(t, 2, lambda *_, scores=law: [Option("s", "d", "x", scores)], free, plays=3).plan(
                0, ""
            )
    with pytest.raises(ValueError, match="mandatory"):
        RoutePlanner(t, 2, lambda *_: [attempt("bad", 30)], free, plays=1, skip_rule=lambda *_: 2).plan(0, "")
    with pytest.raises(ValueError, match="nonnegative integers"):
        Cost(resets=-1)
