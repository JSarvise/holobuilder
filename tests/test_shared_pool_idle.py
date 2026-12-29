"""`SharedPool` ends its worker processes once nothing has run on them for a while, as it replaces
them: only with nothing out, losing no task, and the next task starts others."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from test_shared_pool_recycle import _batch, _fail_beside_a_running_chunk, _hold, _until, _workers

from hbuilder.solver import parallel_refine as pr

IDLE_S = 0.4


@pytest.fixture
def idle(monkeypatch):
    """A pool of two workers ended after `IDLE_S` with nothing to do, each process holding 0.3 GB."""
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: 0.3)
    told: list = []
    pool = pr.SharedPool(2, idle_close_s=IDLE_S, on_idle=lambda held, seconds: told.append(held))
    seen: set[int] = set()
    try:
        yield pool, told, seen
    finally:
        pool.close()
    deadline = time.monotonic() + 10
    while any(pr.pid_alive(p) for p in seen) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [p for p in seen if pr.pid_alive(p)]


def _gone(pool, pids) -> bool:
    return pool._real is None and not any(pr.pid_alive(p) for p in pids)


def test_workers_with_nothing_to_do_are_ended_and_the_next_task_starts_others(idle):
    pool, told, seen = idle
    first = _workers(pool)
    seen |= first
    assert _batch(pool.pool()) == list(range(8))
    _until(lambda: _gone(pool, first))
    _until(lambda: told == [pytest.approx(0.9)])  # the server and its two workers
    assert (pool.idle_closes, pool.recycles) == (1, 0)
    # reading the handle starts none; a batch does, and is answered by the new ones
    handle = pool._pool
    assert not pr.worker_pids(handle)
    assert _batch(handle) == list(range(8))
    second = pr.worker_pids(handle)
    seen |= second
    assert len(second) == 2 and not second & first
    # and those are ended in their turn
    _until(lambda: _gone(pool, second))
    _until(lambda: pool.idle_closes == 2)  # counted once they are seen to have exited


def test_a_search_keeps_its_workers_however_long_it_runs(idle):
    pool, told, seen = idle
    first = _workers(pool)
    seen |= first
    pool.lease()
    time.sleep(3 * IDLE_S)
    assert pr.worker_pids(pool._pool) == first and not told
    pool.unlease()
    _until(lambda: _gone(pool, first))


def test_a_task_out_keeps_the_workers(idle, tmp_path):
    pool, told, seen = idle
    first = _workers(pool)
    seen |= first
    reply = pool.pool().apply_async(_hold, (str(tmp_path),))
    _until((tmp_path / "started").exists)
    time.sleep(3 * IDLE_S)
    assert pr.worker_pids(pool._pool) == first and not told
    (Path(tmp_path) / "release").touch()
    assert reply.get(30) in first
    _until(lambda: _gone(pool, first))


def test_a_search_waiting_for_another_keeps_the_workers(idle):
    """Two searches hold the workers, one of them waiting for the other: when the first ends,
    the one that waited still has them."""
    pool, told, seen = idle
    first = _workers(pool)
    seen |= first
    pool.lease()
    pool.lease()
    time.sleep(2 * IDLE_S)
    pool.unlease()
    time.sleep(3 * IDLE_S)
    assert pr.worker_pids(pool._pool) == first and not told
    assert _batch(pool._pool) == list(range(8))
    pool.unlease()
    _until(lambda: _gone(pool, first))


def test_a_batch_out_keeps_the_workers(idle):
    pool, told, seen = idle
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    with handle.working():
        time.sleep(3 * IDLE_S)
        assert pr.worker_pids(handle) == first and not told
    _until(lambda: _gone(pool, first))


def test_a_failed_batch_keeps_the_workers_while_a_chunk_of_it_runs(idle, tmp_path):
    """The batch's caller has left on a failure and a chunk of it still runs: the workers stay
    until it has answered, and are ended then (a batch given up does not hold them for good)."""
    pool, told, seen = idle
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    with pytest.raises(ValueError, match="a chunk failed"):
        pr._gather(
            handle, _fail_beside_a_running_chunk, [(k, str(tmp_path)) for k in range(2)], 1, [None] * 2
        )
    time.sleep(3 * IDLE_S)
    assert pr.worker_pids(handle) == first and not told and not (tmp_path / "finished").exists()
    (tmp_path / "release").touch()
    _until((tmp_path / "finished").exists)
    assert int((tmp_path / "started").read_text()) in first
    _until(lambda: _gone(pool, first))
    assert pool._batches == 0


def test_each_use_starts_the_wait_again(idle):
    pool, told, seen = idle
    first = _workers(pool)
    seen |= first
    until = time.monotonic() + 3 * IDLE_S
    while time.monotonic() < until:
        pool.lease()
        pool.unlease()
        time.sleep(IDLE_S / 4)
    assert pr.worker_pids(pool._pool) == first and not told
    _until(lambda: _gone(pool, first))


def test_workers_asked_for_are_not_ended_before_the_first_task():
    """Without a search that holds them (`lease`), whoever watches the processes over a task reads which
    they are between starting them and sending it."""
    pool = pr.SharedPool(2, idle_close_s=600)
    try:
        first = _workers(pool)
        pool._used -= 600  # nothing has run on them for that long
        pool._pool.start_workers()
        pool._idle_check()  # the look that was due
        assert pr.worker_pids(pool._pool) == first
        pool._used -= 600
        pool._idle_check()
        assert _gone(pool, first)
    finally:
        pool.close()


def test_no_wait_keeps_the_workers(monkeypatch):
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: 0.3)
    pool = pr.SharedPool(2, idle_close_s=0)
    try:
        first = _workers(pool)
        assert pool._idle_timer is None
        pool.lease()
        pool.unlease()
        time.sleep(3 * IDLE_S)
        assert pr.worker_pids(pool._pool) == first and pool.idle_closes == 0
    finally:
        pool.close()


def test_a_closed_pool_is_watched_no_more(idle):
    pool, told, seen = idle
    seen |= _workers(pool)
    timer = pool._idle_timer
    assert timer is not None
    pool.close()
    assert pool._idle_timer is None and timer.finished.is_set()
    time.sleep(2 * IDLE_S)
    assert not told and pool.idle_closes == 0


@pytest.mark.parametrize("first", ["the idle close", "the pool's close"])
def test_a_pool_closed_as_its_idle_workers_are_ended_leaves_no_process(idle, first):
    """The server closes at the moment its workers are being ended for having nothing to do,
    whichever of the two gets there first: every process ends, and none starts again."""
    pool, told, seen = idle
    pids = _workers(pool)
    seen |= pids
    reached, go = threading.Event(), threading.Event()
    checkpoint, retire = pool._checkpoint, pool._retire
    if first == "the pool's close":

        def held_checkpoint(*, idle: bool = False) -> None:
            if idle:  # the watch stops here until the pool has been closed
                reached.set()
                go.wait(30)
            checkpoint(idle=idle)

        pool._checkpoint = held_checkpoint
        assert reached.wait(30)
        pool.close()
        go.set()
    else:

        def slow_retire() -> bool:
            if threading.current_thread() is not threading.main_thread():
                reached.set()  # the watch is ending them: the close below waits for it
                time.sleep(0.3)
            return retire()

        pool._retire = slow_retire
        assert reached.wait(30)
        pool.close()
    _until(lambda: not any(pr.pid_alive(p) for p in pids))
    time.sleep(2 * IDLE_S)
    assert pool._real is None and pool._idle_timer is None and pool._retiring is None
    with pytest.raises(pr.WorkersUnavailable):
        pool._pool.start_workers()
