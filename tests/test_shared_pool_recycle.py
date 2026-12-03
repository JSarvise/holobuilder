"""`SharedPool` replaces its worker processes when they hold too much memory, only while nothing
runs on them, and loses neither a task nor a process doing it: not after a batch failed with
chunks of it still running, not after a worker ended, not when the processes it replaces do
not end, and not when the new ones fail to start."""

from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from hbuilder.solver import parallel
from hbuilder.solver import parallel_refine as pr


@pytest.fixture
def shared(monkeypatch):
    """A pool of two workers whose memory the test states (`held[0]`, GB a worker)."""
    held = [0.3]
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: held[0])
    pool = pr.SharedPool(2)
    seen: set[int] = set()
    try:
        yield pool, held, seen
    finally:
        pool.close()
    # no process of any generation of workers outlives the pool
    deadline = time.monotonic() + 10
    while any(pr.pid_alive(p) for p in seen) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [p for p in seen if pr.pid_alive(p)]


def _batch(handle, count: int = 8) -> list:
    """One batch through `_gather`, as a context sends its teams: `tuple((k, k))` is `(k, k)`."""
    out: list = [None] * count
    pr._gather(handle, tuple, [(k, k) for k in range(count)], 2, out)
    return out


def _workers(pool) -> frozenset[int]:
    """The worker processes' pids, started when there are none (reading a handle's starts none)."""
    return pr.worker_pids(pool.pool())


def _until(condition, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.02)


def _hold(folder: str) -> int:
    """In a worker: say it started (its pid in `started`), wait for `release`, say it finished."""
    here = Path(folder)
    (here / "starting").write_text(str(os.getpid()))
    (here / "starting").replace(here / "started")
    _until((here / "release").exists)
    (here / "finished").touch()
    return os.getpid()


def _fail_beside_a_running_chunk(item: tuple[int, str]) -> tuple[int, int]:
    """In a worker, one chunk of a batch of two: chunk 0 raises once the other one runs, and
    the other one holds until it is released (`_hold`)."""
    number, folder = item
    if number:
        return number, _hold(folder)
    _until((Path(folder) / "started").exists)
    raise ValueError("a chunk failed")


def _discard_a_context(pool) -> None:
    pool.release(pool.acquire())


def _search(pool) -> None:
    """One search from start to end, nothing else out."""
    pool.lease()
    pool.unlease()


@pytest.mark.parametrize(("ram", "mean_worker_mib"), [(8, 690), (16, 435), (32, 425)])
def test_auto_pool_recycles_collective_growth_between_searches(monkeypatch, ram, mean_worker_mib):
    monkeypatch.delenv("HBUILDER_WORKERS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: ram)
    pool = pr.SharedPool()
    # Exercise generation changes without starting up to 16 interpreters per test.
    ctx = Mock()
    pids = range(os.getpid() + 1, os.getpid() + 1 + pool.workers)
    ctx.Pool.return_value = Mock(_pool=[Mock(pid=i, is_alive=lambda: False) for i in pids])
    monkeypatch.setattr(pr.multiprocessing, "get_context", lambda _: ctx)
    monkeypatch.setenv("HB_BOARD_IMAGE", "0")
    # What a worker holds on average in In general on maxed cards with this machine's count: the
    # measured tree (4, 8 and 16 processes) less the server, over the workers.
    used = mean_worker_mib / 1024
    server = 0.5
    assert server + used * pool.workers < ram / 2
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: server if pid == os.getpid() else used)
    try:
        assert len(_workers(pool)) == pool.workers
        _search(pool)
        _search(pool)
        pool.lease()
        # The sum crosses the machine budget while each worker still fits H4.
        used = (ram / 2 - server + 0.01) / pool.workers
        assert used < pr.WORKER_RECYCLE_GB
        pool._checkpoint()
        assert pool.recycles == 0
        pool.unlease()
        assert pool.recycles == 1 and pool._real is None
        used = mean_worker_mib / 1024
        assert len(_workers(pool)) == pool.workers
        _search(pool)
        _search(pool)
        assert pool.recycles == 1
    finally:
        pool.close()


def test_workers_are_replaced_between_searches_when_they_hold_too_much(shared):
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    assert len(first) == 2
    pool.lease()
    assert _batch(handle) == list(range(8))
    pool.unlease()  # their first search: what a worker holds now is what a search takes

    # a search runs (a lease): a large worker and discarded contexts replace nothing meanwhile
    pool.lease()
    _discard_a_context(pool)
    held[0] = 2.0
    _discard_a_context(pool)
    assert pool.recycles == 0 and _workers(pool) == first

    # the search ended, but a single task is still out: it is waited for, and it answers
    answers: queue.Queue = queue.Queue()
    handle.apply_async(time.sleep, (0.6,), callback=answers.put, error_callback=answers.put)
    pool.unlease()
    assert pool.recycles == 0 and _workers(pool) == first
    assert answers.get(timeout=20) is None  # `time.sleep`'s own answer: the task was not lost

    # the next search starts: nothing runs, so the workers are replaced before it does
    told: list = []
    pool.on_recycle = lambda gb, discarded, seconds: told.append((gb, discarded, seconds >= 0))
    pool.lease()
    assert pool.recycles == 1 and told == [(2.0, 2, True)]
    assert not [p for p in first if pr.pid_alive(p)]  # ended and joined, none left behind
    second = _workers(pool)
    seen |= second
    assert len(second) == 2 and not (second & first)
    # the same handle reaches the new workers, and they answer as the first did
    assert _batch(handle) == list(range(8))
    assert set(handle.map(abs, [-1, 2, -3], chunksize=1)) == {1, 2, 3}
    pids: queue.Queue = queue.Queue()
    handle.apply_async(os.getpid, (), callback=pids.put, error_callback=pids.put)
    assert pids.get(timeout=20) in second
    pool.unlease()

    # the new workers are not replaced after their first search, whatever they hold, nor after
    # the next ones while they hold under twice that
    _search(pool)
    _search(pool)
    assert pool.recycles == 1 and _workers(pool) == second


def test_a_batch_out_keeps_its_workers(shared):
    """A batch without a lease (`_gather` alone) holds the workers while it is out; and no
    context has to be discarded for workers that grew to be replaced."""
    pool, held, seen = shared
    handle = pool.pool()
    seen |= _workers(pool)
    _search(pool)
    held[0] = 2.0
    with handle.working():
        _search(pool)
        assert pool.recycles == 0
    _search(pool)
    assert pool.recycles == 1
    seen |= _workers(pool)


def test_the_limit_follows_what_a_worker_held_after_its_first_search(shared):
    """A kind of search whose contexts are larger than WORKER_RECYCLE_GB does not replace its
    workers after every search: the limit is WORKER_RECYCLE_FLOOR times what a worker held
    after the first one."""
    pool, held, seen = shared
    seen |= _workers(pool)
    held[0] = 1.0
    pool._ram_budget = 1.5  # its manual count already needs more after its first search
    _search(pool)
    held[0] = 1.9  # grown, under 2 x 1.0
    _search(pool)
    assert pool.recycles == 0
    held[0] = 2.1
    _search(pool)
    assert pool.recycles == 1
    seen |= _workers(pool)


def test_unread_memory_replaces_after_a_count_of_contexts_or_searches(shared, monkeypatch):
    pool, _held, seen = shared
    monkeypatch.setattr(pr, "process_memory_gb", lambda pid: None)
    seen |= _workers(pool)
    for _ in range(pr.RECYCLE_CONTEXTS - 1):
        _discard_a_context(pool)
    assert pool.recycles == 0
    _discard_a_context(pool)
    assert pool.recycles == 1
    seen |= _workers(pool)
    for _ in range(pr.RECYCLE_SEARCHES - 1):
        _search(pool)
    assert pool.recycles == 1
    _search(pool)
    assert pool.recycles == 2
    seen |= _workers(pool)


def test_a_process_s_memory_is_read():
    own = parallel.process_memory_gb(os.getpid())
    assert own is None or 0.001 < own < 64
    assert parallel.process_memory_gb(2**22 + 12345) is None  # no such process


def test_a_failed_batch_keeps_its_workers_while_another_chunk_of_it_runs(shared, tmp_path):
    """A chunk raises while its sibling runs: the batch's caller leaves, and the sibling is
    still out. The workers are not replaced until it has answered."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    _search(pool)
    pool.lease()
    held[0] = 2.0
    with pytest.raises(ValueError, match="a chunk failed"):
        pr._gather(
            handle, _fail_beside_a_running_chunk, [(k, str(tmp_path)) for k in range(2)], 1, [None] * 2
        )
    assert pool._batches == 1 and not (tmp_path / "finished").exists()
    pool.unlease()  # the search ends on its failure
    _search(pool)
    assert pool.recycles == 0 and _workers(pool) == first and pool._batches == 1
    (tmp_path / "release").touch()
    _until((tmp_path / "finished").exists)  # the sibling ran to its end, on a worker it started on
    assert int((tmp_path / "started").read_text()) in first

    def replaced() -> bool:
        _search(pool)
        return pool.recycles == 1

    _until(replaced)  # its answer in: nothing is out, and the workers are replaced
    assert pool._batches == 0 and not [p for p in first if pr.pid_alive(p)]


def test_a_batch_that_lost_a_worker_is_given_up(shared, tmp_path):
    """The worker that holds a chunk ends: that chunk never answers. The batch's caller is
    told (`WorkerDied`), and the batch does not keep the workers from being replaced."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    _search(pool)
    pool.lease()
    held[0] = 2.0
    real = pool._real

    def end_the_worker_that_holds_it() -> bool:
        if not (tmp_path / "started").exists():
            return False
        victim = int((tmp_path / "started").read_text())
        next(p for p in real._pool if p.pid == victim).kill()
        return True

    watcher = _Watcher(end_the_worker_that_holds_it)
    try:
        with pytest.raises(pr.WorkerDied):
            pr._gather(handle, _fail_beside_a_running_chunk, [(1, str(tmp_path))], 1, [None])
    finally:
        watcher.stop()
    seen |= _workers(pool)
    assert pool._batches == 1
    pool.unlease()
    assert pool.recycles == 1 and pool._batches == 0


class _Watcher:
    """Calls `step` in a thread until it answers True."""

    def __init__(self, step) -> None:
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(step,), daemon=True)
        self._thread.start()

    def _run(self, step) -> None:
        while not self._stopped.is_set() and not step():
            time.sleep(0.02)

    def stop(self) -> None:
        self._stopped.set()
        self._thread.join(10)


def test_after_a_worker_ended_its_task_is_answered_and_a_later_one_is_waited_for(shared, tmp_path):
    """A worker ends holding a single task: that task is answered `WorkerDied`, once. A task
    sent after it, running on a worker when its search leaves, keeps the workers and answers."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    _search(pool)
    pool.lease()
    lost_at, kept_at = tmp_path / "lost", tmp_path / "kept"
    lost_at.mkdir()
    kept_at.mkdir()
    errors: list = []
    lost = handle.apply_async(_hold, (str(lost_at),), error_callback=errors.append)
    _until((lost_at / "started").exists)
    victim = int((lost_at / "started").read_text())
    next(p for p in pool._real._pool if p.pid == victim).kill()
    _until(lambda: len(_workers(pool)) == 2 and victim not in _workers(pool))
    now = _workers(pool)
    seen |= now
    kept = handle.apply_async(_hold, (str(kept_at),))
    _until((kept_at / "started").exists)
    held[0] = 2.0
    assert pool._tasks == 2
    pool.unlease()  # as a cancelled search leaves: its tasks' answers still out
    assert len(errors) == 1 and isinstance(errors[0], pr.WorkerDied)
    with pytest.raises(pr.WorkerDied):
        lost.get(0)
    assert pool.recycles == 0 and pool._tasks == 1 and not kept.ready() and _workers(pool) == now
    _search(pool)
    assert pool.recycles == 0 and not (kept_at / "finished").exists()
    (kept_at / "release").touch()
    assert kept.get(30) in now and (kept_at / "finished").exists()
    assert len(errors) == 1 and pool._tasks == 0
    _search(pool)
    assert pool.recycles == 1 and not [p for p in now if pr.pid_alive(p)]


def test_a_task_the_processes_did_not_accept_is_not_waited_for(shared, monkeypatch):
    pool, held, seen = shared
    handle = pool.pool()
    seen |= _workers(pool)
    _search(pool)

    def refuse(*_args, **_kwargs):
        raise OSError("not accepted")

    with monkeypatch.context() as patch:
        patch.setattr(pool._real, "apply_async", refuse)
        with pytest.raises(OSError, match="not accepted"):
            handle.apply_async(abs, (-1,))
    assert pool._tasks == 0
    held[0] = 2.0
    _search(pool)
    assert pool.recycles == 1


def test_processes_that_did_not_end_are_not_counted_and_no_others_start(shared, monkeypatch):
    """Ending the processes fails: they are still the only ones (nothing starts beside them,
    a task is refused, no replacement is told) until they are seen to have exited."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    told: list = []
    pool.on_recycle = lambda *what: told.append(what)
    _search(pool)
    held[0] = 2.0

    def fail() -> None:
        raise OSError("the processes could not be ended")

    with monkeypatch.context() as patch:
        patch.setattr(pool._real, "terminate", fail)
        _search(pool)
        assert pool.recycles == 0 and told == []
        assert all(pr.pid_alive(p) for p in first) and pr.worker_pids(handle) == frozenset()
        with pytest.raises(pr.WorkersUnavailable, match="have not ended"):
            handle.map(abs, [-5])
        with pytest.raises(pr.WorkersUnavailable, match="have not ended"):
            handle.apply_async(abs, (-5,))
        assert pool.pool() is None and pool._tasks == 0 and pool._batches == 0
        assert all(pr.pid_alive(p) for p in first) and pr.worker_pids(handle) == frozenset()
    # the next search ends them, and only then do others start
    pool.lease()
    assert handle.map(abs, [-5]) == [5]
    assert pool.recycles == 1 and len(told) == 1 and told[0][0] == 2.0
    assert not [p for p in first if pr.pid_alive(p)]
    second = _workers(pool)
    seen |= second
    assert len(second) == 2 and not (second & first)
    pool.unlease()


def test_processes_that_did_not_end_are_ended_when_they_can_be_however_often_it_failed(shared, monkeypatch):
    """Ending the processes fails search after search, more often than a start is tried: it
    takes none of the starts' tries, and the first search after it can be done ends them, with
    no task asking for the workers; then others start."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    _search(pool)
    held[0] = 2.0

    def fail() -> None:
        raise OSError("the processes could not be ended")

    with monkeypatch.context() as patch:
        patch.setattr(pool._real, "terminate", fail)
        for _ in range(pr.START_ATTEMPTS + 2):
            _search(pool)
            with pytest.raises(pr.WorkersUnavailable, match="have not ended"):
                handle.apply_async(abs, (-5,))
            assert pool.recycles == 0 and all(pr.pid_alive(p) for p in first)
            assert pr.worker_pids(handle) == frozenset()
    _search(pool)  # nothing sent: the search's own start and end finish what was left
    assert pool.recycles == 1 and pool._retiring is None
    assert not [p for p in first if pr.pid_alive(p)] and pr.worker_pids(handle) == frozenset()
    assert handle.map(abs, [-5]) == [5]
    second = _workers(pool)
    seen |= second
    assert len(second) == 2 and not (second & first) and pool.failed is None


def test_a_worker_lost_as_a_cold_batch_goes_out_is_noticed(shared, monkeypatch, tmp_path):
    """The workers start with a batch (they were replaced before it). One of them takes a
    chunk and ends, and the pool has put another in its place, before the batch's wait
    begins: the wait knows the processes there were when the chunk went out, and says
    `WorkerDied` instead of waiting for that chunk for ever."""
    pool, held, seen = shared
    handle = pool.pool()
    seen |= _workers(pool)
    _search(pool)
    held[0] = 2.0
    _search(pool)
    assert pool.recycles == 1 and pool._real is None
    held[0] = 0.3
    send = handle.imap_unordered

    def send_and_lose_its_worker(fn, iterable, chunksize=1):
        answers = send(fn, iterable, chunksize=chunksize)
        _until((tmp_path / "started").exists)
        victim = int((tmp_path / "started").read_text())
        seen.update(pr.worker_pids(handle))
        next(p for p in pool._real._pool if p.pid == victim).kill()
        _until(lambda: len(pr.worker_pids(handle)) == 2 and victim not in pr.worker_pids(handle))
        seen.update(pr.worker_pids(handle))
        return answers

    monkeypatch.setattr(handle, "imap_unordered", send_and_lose_its_worker)
    outcome: list = []

    def batch() -> None:
        try:
            pr._gather(handle, _fail_beside_a_running_chunk, [(1, str(tmp_path))], 1, [None])
        except BaseException as exc:  # noqa: BLE001 — what the batch said
            outcome.append(exc)
        else:
            outcome.append(None)

    pool.lease()
    waiting = threading.Thread(target=batch, daemon=True)
    waiting.start()
    waiting.join(30)
    assert not waiting.is_alive(), "the batch waits for a chunk its worker took with it"
    assert isinstance(outcome[0], pr.WorkerDied)
    pool.unlease()
    assert pool._batches == 0


def test_a_closed_pool_starts_no_process_again(shared, tmp_path):
    """`close` is for good: reading the workers through a handle a context kept starts none,
    a task sent through it is refused, and one that was out is answered."""
    pool, _held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    out = handle.apply_async(_hold, (str(tmp_path),))
    _until((tmp_path / "started").exists)
    pool.close()
    with pytest.raises(pr.WorkerDied, match="closed"):
        out.get(10)
    assert not [p for p in first if pr.pid_alive(p)]
    assert pr.worker_pids(handle) == frozenset() and pool.pool() is None
    for send in (
        lambda: handle.map(abs, [-2]),
        lambda: handle.apply_async(abs, (-2,)),
        lambda: _batch(handle),
    ):
        with pytest.raises(pr.WorkersUnavailable, match="closed"):
            send()
    _search(pool)
    _discard_a_context(pool)
    assert pool._real is None and pr.worker_pids(handle) == frozenset()
    assert pool._tasks == 0 and pool._batches == 0


def _no_start(starts: list):
    def get_context(method=None):
        starts.append(method)
        raise OSError("no room for a process")

    return get_context


def test_processes_that_failed_to_start_are_tried_again_at_the_next_search(shared, monkeypatch):
    """The processes fail to start after a replacement: the search in hand is refused its
    tasks (and tries no start again), nothing stays counted, and the next search starts them
    for the handle the contexts already hold."""
    pool, held, seen = shared
    handle = pool.pool()
    first = _workers(pool)
    seen |= first
    _search(pool)
    held[0] = 2.0
    _search(pool)
    assert pool.recycles == 1 and pool._real is None
    held[0] = 0.3
    starts: list = []
    with monkeypatch.context() as patch:
        patch.setattr(pr.multiprocessing, "get_context", _no_start(starts))
        pool.lease()
        with pytest.raises(pr.WorkersUnavailable, match="OSError: no room for a process"):
            _batch(handle)
        with pytest.raises(pr.WorkersUnavailable, match="OSError: no room for a process"):
            handle.apply_async(abs, (-1,))
        assert len(starts) == 1 and pool._tasks == 0 and pool._batches == 0
        pool.unlease()
    pool.lease()
    assert _batch(handle) == list(range(8))
    assert handle.apply_async(abs, (-1,)).get(30) == 1
    pool.unlease()
    second = _workers(pool)
    seen |= second
    assert pool.failed is None and len(second) == 2 and not (second & first)


def test_after_failed_starts_in_a_row_the_pool_stays_without_processes(monkeypatch):
    pool = pr.SharedPool(2)
    starts: list = []
    try:
        with monkeypatch.context() as patch:
            patch.setattr(pr.multiprocessing, "get_context", _no_start(starts))
            for _ in range(pr.START_ATTEMPTS + 2):
                pool.lease()
                assert pool.pool() is None and pool.pool() is None  # one try a search
                pool.unlease()
            assert len(starts) == pr.START_ATTEMPTS
        pool.lease()
        assert pool.pool() is None and "OSError: no room for a process" in pool.why()
        pool.unlease()
        assert pool._tasks == 0 and pool._batches == 0
    finally:
        pool.close()
