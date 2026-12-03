"""Grouping sums visible only while planning from an immutable worker snapshot."""

from contextvars import ContextVar

active: ContextVar[tuple | None] = ContextVar("grouping_inputs", default=None)
