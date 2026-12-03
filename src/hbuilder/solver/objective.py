"""The objective a run's boards are planned, judged, ordered and ranked for.

`Objective.EXPECTED` is the expected score (the expectation of the run's score at the slot order
that is best for it); `Objective.MAX` is the score of the run in which every ACTIVE fires, at the
slot order that is best for that run. One value travels from the request to the last judge of a
plan: the candidates and their screen, the purchase of nodes (the planner's node values, Act
tables and candidate scores), the Connect deal, the refinement, the slot order a figure is read
at and the final order of the rows. A step that plans, judges or orders for an objective reads it
from the plan's options (`of`) or receives it as an argument (`parse`); a missing or unknown
value raises, so no step falls back to the expectation unnoticed.

The value is a `StrEnum`: it compares equal to the strings "expected" and "max", serialises as
them (a plan's options are keyed by their JSON) and pickles to the worker processes.

`received(phase, objective)` checks the value at a phase's entry and, while a `trace()` is open
in this process, records `(phase, objective)`: a test can then see which objective each phase
of a route was given."""

from __future__ import annotations

import contextlib
import enum
from collections.abc import Iterator, Mapping
from typing import Any


class Objective(enum.StrEnum):
    EXPECTED = "expected"
    MAX = "max"

    @property
    def by_max(self) -> bool:
        """Whether every ACTIVE fires in the run this objective scores."""
        return self is Objective.MAX


# the phases `received` names
CANDIDATES = "candidates"  # the teams chosen to plan, and a screen among them
PURCHASE = "purchase"  # the nodes a plan buys (node values, Act tables, candidate plans)
CONNECT = "connect"  # the cards dealt to the Connect sockets
REFINE = "refine"  # the planner's other candidates or a plan's exact improvement, a setup's counts
ORDER = "order"  # the slot order a row's figures are read at
RANK = "rank"  # the value the rows are ranked by
PHASES = (CANDIDATES, PURCHASE, CONNECT, REFINE, ORDER, RANK)


def parse(value: Any) -> Objective:
    """`value` as an Objective; ValueError for anything else, None included."""
    if isinstance(value, Objective):
        return value
    try:
        return Objective(value)
    except ValueError:
        raise ValueError(f"unknown plan objective {value!r}: one of {[o.value for o in Objective]}") from None


def of(opts: Mapping[str, Any]) -> Objective:
    """The objective a plan's options state (`opts["objective"]`). Options without one raise:
    every plan states the objective it is made for."""
    if "objective" not in opts:
        raise KeyError("a plan's options state its objective ('objective': 'expected' or 'max')")
    return parse(opts["objective"])


def stated(opts: Mapping[str, Any], objective: Any) -> dict:
    """`opts` with `objective` stated."""
    return {**opts, "objective": parse(objective)}


_TRACE: list[tuple[str, Objective]] | None = None


def received(phase: str, objective: Any) -> Objective:
    """`objective` checked at the entry of `phase` (one of PHASES) and recorded while a `trace`
    is open in this process."""
    got = parse(objective)
    if _TRACE is not None:
        _TRACE.append((phase, got))
    return got


@contextlib.contextmanager
def trace() -> Iterator[list[tuple[str, Objective]]]:
    """Record every `received` of this process while open: `[(phase, objective)]`, in order."""
    global _TRACE
    held, _TRACE = _TRACE, []
    try:
        yield _TRACE
    finally:
        _TRACE = held
