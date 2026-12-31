"""`PlanCache.stated_board`: a team's boards on stated nodes, the last `_STATED_BOARDS_MAX` held."""

from __future__ import annotations

import contextlib
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from hbuilder.domain import board_plan
from hbuilder.domain.board_plan import PlanCache


@pytest.fixture
def cache(monkeypatch):
    """A cache of four boards whose board is what it was asked for."""
    monkeypatch.setattr(board_plan, "_STATED_BOARDS_MAX", 4)
    monkeypatch.setattr(board_plan, "_board_rows", lambda selected, *_a: (selected, _a[-1]))
    monkeypatch.setattr(PlanCache, "_parsed_board", lambda self, name, rows: rows)
    return PlanCache((), 0.0, 0.0)


def test_the_last_boards_asked_for_are_held(cache):
    tables: tuple = ({}, {})
    for n in "123415":
        cache.stated_board("a", "chr-1", frozenset(n), {}, *tables)
    assert ["".join(nodes) for _name, _chr, nodes, _mult in cache._stated] == ["3", "4", "1", "5"]


class _Meeting(dict):
    """A dict where a thread that drops an entry waits a little for another about to drop one too."""

    def __init__(self, held):
        super().__init__(held)
        self.both = threading.Barrier(2, timeout=0.3)

    def __delitem__(self, key):
        with contextlib.suppress(threading.BrokenBarrierError):
            self.both.wait()
        super().__delitem__(key)


def test_two_threads_can_drop_the_oldest_board_at_once(cache):
    tables: tuple = ({}, {})
    for n in "1234":
        cache.stated_board("a", "chr-1", frozenset(n), {}, *tables)
    cache._stated = _Meeting(cache._stated)
    with ThreadPoolExecutor(2) as threads:
        got = list(
            threads.map(lambda n: cache.stated_board("a", "chr-1", frozenset(n), {}, *tables)[0], "56")
        )
    assert got == [{"5"}, {"6"}]
    assert ["".join(key[2]) for key in cache._stated][:2] == ["3", "4"] and len(cache._stated) == 4


def test_a_board_is_never_held_under_the_tables_of_another_thread(cache, monkeypatch):
    """One thread changes the tables while another works out a board of the ones before."""
    working, changed = threading.Event(), threading.Event()
    before, after = {"tree": 0}, {"tree": 1}
    effects: dict = {}

    def parsed(self, name, rows):
        if rows[1] is before:
            working.set()
            changed.wait(0.3)
        return rows

    monkeypatch.setattr(PlanCache, "_parsed_board", parsed)

    def ask(tree, nodes="1"):
        return cache.stated_board("a", "chr-1", frozenset(nodes), {}, effects, tree)

    with ThreadPoolExecutor(1) as other:
        old = other.submit(ask, before)
        assert working.wait(10)
        ask(after, "2")
        changed.set()
        assert old.result()[1] is before
    assert ask(after)[1] is after
