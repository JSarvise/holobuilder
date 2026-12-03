"""The common deal's MILP reference (`common_deal_milp.solve_milp`) is the enumerated optimum on
small synthetic problems, and `common_deal.solve` sits between its own bound and it."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from test_common_deal import _all_matchings, _problem  # noqa: E402

from hbuilder.domain.common_deal import DealContext, solve, worth  # noqa: E402


def test_the_milp_is_the_enumerated_optimum_and_bounds_the_bisection():
    pytest.importorskip("highspy")
    from common_deal_milp import solve_milp

    rng = random.Random(5)
    for _ in range(25):
        n, caps = 4, [1, 1, 2]
        plain = [[rng.uniform(0, 4) for _ in caps] for _ in range(n)]
        lift = [[{"solo": rng.choice([0.0, rng.uniform(5, 60)])} for _ in caps] for _ in range(n)]
        contexts = [
            DealContext(singers=frozenset({"chr-00001"}), scope="solo", share=rng.uniform(0.1, 1)),
            DealContext(singers=frozenset({"chr-00002"}), scope="solo", share=rng.uniform(0.1, 1)),
        ]
        base = {("chr-00001", "solo"): rng.uniform(40, 95), ("chr-00002", "solo"): rng.uniform(40, 95)}
        problem = _problem(n, caps, plain, lift, contexts, base=base, unit=rng.uniform(0.05, 0.3))
        matched, value, optimal = solve_milp(problem)
        assert optimal
        best = max(worth(problem, m) for m in _all_matchings(n, caps))
        assert value == pytest.approx(best)
        got = solve(problem)
        assert got.worth <= value + 1e-9 <= got.bound + 2e-9
