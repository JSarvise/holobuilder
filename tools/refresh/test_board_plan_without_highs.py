"""HiGHS is needed only by a plan that builds a MILP.

A plan the fast planner answers (the plan for the Max, without a reset cap) is made where the
solver is not installed; a plan for the expectation, or one under a reset cap, is the MILP's and
fails there with Python's own message for the missing module.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for _p in (HERE, REPO / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_board_plan_fast import CYCLE, ROOT, VALUES, _plan  # noqa: E402
from test_board_plan_solver_resets import TEAM  # noqa: E402

MISSING = "No module named 'highspy'"


class _NoHighs:
    """An import finder for a machine without the solver."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name == "highspy" or name.startswith("highspy."):
            raise ModuleNotFoundError(MISSING, name="highspy")
        return None


@pytest.fixture
def no_highs(monkeypatch):
    for name in [n for n in sys.modules if n == "highspy" or n.startswith("highspy.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [_NoHighs, *sys.meta_path])
    with pytest.raises(ModuleNotFoundError, match=MISSING):
        import highspy  # noqa: F401, PLC0415


def test_a_solve_of_the_fast_planner_needs_no_highs_and_a_milp_names_it(no_highs):
    """One solve of a plan (`_solve_milp`): the fast planner's without the solver, the MILP's
    with the missing module's message."""
    import board_plan_solver as bps

    plan = bps._Plan.__new__(bps._Plan)
    vars(plan).update(
        vars(
            _plan(
                CYCLE,
                VALUES,
                {"chr-1": 3},
                {n: {"points": 1} for n in VALUES},
                {"chr-1": ["R-001"]},
            )
        ),
        _hs=None,
        should_stop=None,
        fast=True,
    )
    board = bps._solve_milp(plan)
    assert board is not None and ROOT in board["chr-1"]["nodes"] and len(board["chr-1"]["nodes"]) > 1
    assert "highspy" not in sys.modules
    plan.fast = False
    with pytest.raises(ModuleNotFoundError, match=MISSING):
        bps._solve_milp(plan)


def test_a_milp_plan_names_the_missing_solver_before_anything_else_fails(no_highs, monkeypatch):
    """Two things missing at once: HiGHS, and the account's data (its Oracle does not load). A
    plan that needs the MILP reports the solver; the caller would otherwise read "no plan" as a
    wallet that funds none."""
    import board_plan_solver as bps

    from hbuilder.errors import MissingInput

    def unreadable(*_args, **_kwargs):
        raise MissingInput("test: the account's chart is not there")

    monkeypatch.setattr(bps, "PLANNER", "fast")
    monkeypatch.setattr(bps, "PLANNER_EXPECTED", "milp")
    monkeypatch.setattr(bps.to, "Oracle", unreadable)
    asked = {"scenario": "account", "song": "m0334", "pool": 1, "for_team": TEAM, "develop_bench": False}
    for more in ({"objective": "expected"}, {"objective": "max", "max_resets": 5}):
        with pytest.raises(ModuleNotFoundError, match=MISSING):
            bps.solve_team_board(**asked, **more)


def test_a_plan_for_the_max_needs_no_highs_and_the_milp_s_plans_name_it(no_highs, monkeypatch):
    """A whole plan on the account's data: for the Max it is the fast planner's and is made
    without the solver; for the expectation, or under a reset cap, it is the MILP's."""
    if not (REPO / "tools" / "recon" / "proxy" / "dumps" / "board_state.json").exists():
        pytest.skip("dumps/ not on this checkout")
    import board_plan_solver as bps

    monkeypatch.setattr(bps, "PLANNER", "fast")
    monkeypatch.setattr(bps, "PLANNER_EXPECTED", "milp")
    asked = {"scenario": "account", "song": "m0334", "pool": 1, "for_team": TEAM, "develop_bench": False}
    statuses: list = []
    plan = bps.solve_team_board(**asked, objective="max", statuses=statuses)
    assert plan and statuses and set(statuses) == {"kFast"}
    assert "highspy" not in sys.modules
    for more in ({"objective": "expected"}, {"objective": "max", "max_resets": 5}):
        with pytest.raises(ModuleNotFoundError, match=MISSING):
            bps.solve_team_board(**asked, **more)
