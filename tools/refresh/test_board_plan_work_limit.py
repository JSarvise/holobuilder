"""A plan's solves stop on their work, never on the clock: the two-stage MILP on `MILP_NODES`
nodes, the joint planner on its nodes and callbacks. The clock (`MILP_HANG`) only catches a solve
that hangs, and never serves what the machine's speed let it reach: the plan fails, and the joint
planner first solves the purchase again (`joint_plan.SEEDS`).

    python -m pytest tools/refresh/test_board_plan_work_limit.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent / "web", HERE.parent / "web" / "kernel", HERE.parents[1] / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import board_plan_solver as bps  # noqa: E402


class _Highs:
    """A solved model as `_run_milp` reads it."""

    def __init__(self, status: str, solved: bool = True) -> None:
        self.status, self.solved = status, solved

    def run(self) -> None:
        pass

    def setOptionValue(self, name, value) -> None:  # noqa: N802 - highspy's name
        pass

    def getRunTime(self) -> float:  # noqa: N802 - highspy's name
        return 0.0

    def getModelStatus(self):  # noqa: N802 - highspy's name
        return NS(name=self.status)

    def getInfo(self):  # noqa: N802 - highspy's name
        return NS(mip_node_count=7, primal_solution_status=2 if self.solved else 0)

    def getSolution(self):  # noqa: N802 - highspy's name
        return NS(value_valid=self.solved, col_value=[1.0, 0.0])


def _plan():
    return NS(clock={}, statuses=[])


X = {("chr-1", "ROOT"): NS(index=0), ("chr-1", "G-001"): NS(index=1)}
NODES = {"chr-1": ["ROOT", "G-001"]}


def test_a_milp_stopped_on_its_nodes_serves_its_best_plan_and_says_so():
    plan = _plan()
    board = bps._run_milp(plan, _Highs("kSolutionLimit"), X, NODES, 0.0)
    assert board == {"chr-1": {"nodes": ["ROOT"], "slots": {}}}
    assert plan.statuses == ["kSolutionLimit"] and plan.clock["nodes"] == [7]
    # stopped before an integer plan: no plan, never the relaxation's columns
    assert bps._run_milp(_plan(), _Highs("kSolutionLimit", solved=False), X, NODES, 0.0) is None


def test_a_milp_that_hangs_fails_the_plan():
    with pytest.raises(bps.SolverHung):
        bps._run_milp(_plan(), _Highs("kTimeLimit"), X, NODES, 0.0)


def test_every_milp_has_the_node_limit_and_the_clock_only_as_a_watchdog():
    set_to: dict = {}

    class Highs:
        def setOptionValue(self, name, value):  # noqa: N802 - highspy's name
            set_to[name] = value

    bps._new_highs(NS(Highs=Highs))
    assert set_to["mip_max_nodes"] == bps.MILP_NODES
    assert set_to["time_limit"] == bps.MILP_HANG


def test_a_joint_solve_without_an_end_fails_the_plan():
    """A solve past its clock is no answer (`joint_plan._run`)."""
    import joint_plan

    joint_plan._run(_Highs("kInterrupt"))  # its own work limit: an answer
    with pytest.raises(bps.SolverHung):
        joint_plan._run(_Highs("kTimeLimit"))
