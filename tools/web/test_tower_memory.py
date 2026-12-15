"""The shared admission of full laws by the host's available memory."""

import threading
from concurrent.futures import ThreadPoolExecutor

import ondemand
import pytest
import tower_memory
import tower_mode

import hbuilder.solver.parallel_refine as parallel_refine


def _laws(width, free, **kw):
    return tower_memory.FineLaws(lambda: width, lambda: free, **kw)


@pytest.mark.parametrize(
    ("free", "granted"),
    [(0.5, 1), (7.9, 1), (8.0, 1), (14.9, 1), (15.0, 2), (22.0, 3), (49.6, 6), (60.0, 7), (200.0, 7)],
)
def test_the_first_law_always_runs_and_each_further_one_needs_a_whole_reserve(free, granted):
    laws = _laws(7, free)
    with laws.reserve(16) as got:
        assert got == granted
        assert laws.running == granted
    assert laws.running == 0


def test_low_memory_holds_a_second_law_until_the_first_returns():
    laws = _laws(7, 10.0, wait_s=0.01)
    order = []

    def second():
        with laws.reserve(3) as got:
            order.append(("second", got))

    other = ThreadPoolExecutor(max_workers=1)
    try:
        with laws.reserve(3) as first:
            assert first == 1
            waiting = other.submit(second)
            threading.Event().wait(0.05)
            assert not waiting.done() and laws.running == 1
            order.append(("first", first))
        waiting.result(timeout=2)
    finally:
        other.shutdown(wait=False, cancel_futures=True)
    assert order == [("first", 1), ("second", 1)]
    assert laws.running == 0


def test_two_reservations_at_once_share_the_room_without_exceeding_it():
    laws = _laws(4, 200.0, wait_s=0.01)
    peak = 0
    counter = threading.Lock()
    start = threading.Barrier(2)

    def search(_):
        nonlocal peak
        start.wait(timeout=2)
        for _round in range(20):
            with laws.reserve(3) as got:
                with counter:
                    peak = max(peak, laws.running)
                assert 1 <= got <= 3

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(search, range(2)))
    assert 1 <= peak <= 4
    assert laws.running == 0


def test_without_a_memory_reading_the_installed_width_alone_decides():
    laws = _laws(3, None)
    with laws.reserve(2) as first, laws.reserve(16) as second:
        assert (first, second) == (2, 1)
    assert laws.running == 0
    # A width below one still lets one law run.
    lone = tower_memory.FineLaws(lambda: 0, lambda: None)
    with lone.reserve(5) as got:
        assert got == 1


def test_a_cancelled_search_stops_waiting_and_returns_nothing_it_did_not_hold():
    laws = _laws(1, 200.0, wait_s=0.01)
    cancel = threading.Event()

    def wait():
        with laws.reserve(1, cancel):
            pytest.fail("a cancelled search was granted a law")

    other = ThreadPoolExecutor(max_workers=1)
    try:
        with laws.reserve(1):
            waiting = other.submit(wait)
            threading.Event().wait(0.05)
            assert not waiting.done()
            cancel.set()
            with pytest.raises(ondemand.Cancelled):
                waiting.result(timeout=2)
            assert laws.running == 1
    finally:
        other.shutdown(wait=False, cancel_futures=True)
    assert laws.running == 0
    with pytest.raises(ondemand.Cancelled):
        laws.judge([1, 2], lambda part: part, cancel)
    assert laws.running == 0


def test_an_error_inside_a_reservation_returns_its_laws():
    laws = _laws(4, 200.0)
    with pytest.raises(ValueError, match="worker failed"):
        laws.judge([1, 2, 3], lambda part: (_ for _ in ()).throw(ValueError("worker failed")))
    assert laws.running == 0


def test_judge_keeps_every_result_and_runs_no_more_at_once_than_granted():
    laws = _laws(7, 15.0)
    seen = []

    def work(part):
        seen.append((len(part), laws.running))
        return [x * 10 for x in part]

    assert laws.judge(list(range(5)), work) == [0, 10, 20, 30, 40]
    assert seen == [(2, 2), (2, 2), (1, 1)]
    assert laws.running == 0


@pytest.mark.parametrize("ram", [8, 16])
def test_small_hosts_never_run_more_than_one_law_at_once(monkeypatch, ram):
    monkeypatch.setattr(tower_mode.parallel, "physical_ram_gb", lambda: ram)
    laws = tower_memory.FineLaws(tower_mode.fine_workers, lambda: ram * 0.9)
    with laws.reserve(16) as got:
        assert got == 1


def test_the_host_reading_is_a_plausible_amount():
    free = tower_memory.available_ram_gb()
    assert free is None or 0 < free < 4096


class _HeldPool:
    """A `RefinePool` whose answers wait for the test (`held`): the search is cancelled once a
    task is sent, or, of two workers, the first task fails while the second runs."""

    def __init__(self, cancel=None, fail=False):
        self._pool = self
        self._processes = 2 if fail else 1
        self.cancel, self.fail = cancel, fail
        self.held: list = []
        self.stopped: list = []
        self.sent = 0

    def new_generation(self):
        return 3

    def stop_through(self, generation):
        self.stopped.append(generation)

    def apply_async(self, fn, args, callback, error_callback):
        index = args[0][0]
        self.sent += 1
        if self.fail and self.sent == 1:
            error_callback(RuntimeError("the law failed"))
            return
        self.held.append(lambda: callback((index, {"expected": {}}, None)))
        if self.cancel is not None:
            self.cancel.set()


def _wait(condition):
    for _ in range(500):
        if condition():
            return
        threading.Event().wait(0.01)
    pytest.fail("the condition was never met")


@pytest.mark.parametrize("ends", ["cancelled", "failed"])
def test_a_full_law_holds_its_reserve_until_its_worker_has_answered(monkeypatch, ends):
    cancel = threading.Event()
    pool = _HeldPool(cancel if ends == "cancelled" else None, fail=ends == "failed")
    laws = _laws(2, None, wait_s=0.01)
    monkeypatch.setattr(tower_mode, "FINE_LAWS", laws)
    monkeypatch.setattr(tower_mode, "fine_workers", lambda: 2)
    ended: list = []

    def search():
        try:
            ended.append(list(tower_mode.dispatch_laws(pool, [(0,), (1,)], cancel, task=len, fine=True)))
        except Exception as exc:  # noqa: BLE001 -- the test reads how it ended
            ended.append(exc)

    worker = threading.Thread(target=search)
    worker.start()
    _wait(lambda: pool.held)
    # the search has stopped, and its law still runs in the worker: its reserve is held
    worker.join(0.2)
    assert worker.is_alive() and laws.running >= 1 and not ended
    for answer in pool.held:
        answer()
    worker.join(5)
    assert not worker.is_alive() and laws.running == 0
    if ends == "failed":
        assert isinstance(ended[0], RuntimeError) and pool.stopped == [3]
    else:
        assert ended == [[]] and pool.stopped == [3]


class _Process:
    def __init__(self, pid):
        self.pid = pid


class _RetiringPool:
    """Two worker processes whose answers the test gives (`answer`, `fail`). Retiring them
    (`terminate`, `join`) ends once the test says they have exited (`exited`)."""

    def __init__(self):
        self._pool = self
        self._processes = 2
        self.processes = [_Process(1), _Process(2)]
        self.sent: list = []
        self.stopped: list = []
        self.terminated = False
        self.exited = threading.Event()

    def new_generation(self):
        return 3

    def stop_through(self, generation):
        self.stopped.append(generation)

    def apply_async(self, fn, args, callback, error_callback):
        self.sent.append((args[0][0], callback, error_callback))

    def answer(self, k):
        index, callback, _ = self.sent[k]
        callback((index, {"expected": {}}, None))

    def fail(self, k, exc):
        self.sent[k][2](exc)

    def terminate(self):
        self.terminated = True

    def join(self):
        self.exited.wait(5)


def _retiring_search(monkeypatch, pool, cancel):
    """A batch of two full laws on `pool`, in a thread; `(thread, how it ended, the admission)`."""
    laws = _laws(2, None, wait_s=0.01)
    monkeypatch.setattr(tower_mode, "FINE_LAWS", laws)
    monkeypatch.setattr(tower_mode, "fine_workers", lambda: 2)
    # the pool's worker processes, as `worker_pids` reads those of a multiprocessing pool
    monkeypatch.setattr(parallel_refine, "worker_pids", lambda w: frozenset(p.pid for p in w.processes))
    ended: list = []

    def search():
        try:
            ended.append(list(tower_mode.dispatch_laws(pool, [(0,), (1,)], cancel, task=len, fine=True)))
        except Exception as exc:  # noqa: BLE001 -- the test reads how it ended
            ended.append(exc)

    worker = threading.Thread(target=search)
    worker.start()
    _wait(lambda: len(pool.sent) == 2)
    return worker, ended, laws


def _held_until_retired(pool, worker, ended, laws):
    """The batch's reserves stay until every worker process has exited, and then return."""
    _wait(lambda: pool.terminated)
    worker.join(0.3)
    assert worker.is_alive() and laws.running == 2 and not ended
    pool.exited.set()
    worker.join(5)
    assert not worker.is_alive() and laws.running == 0


@pytest.mark.parametrize("cancelled", [True, False])
def test_a_worker_that_ends_retires_them_all_before_the_full_laws_are_returned(monkeypatch, cancelled):
    # One worker ends with its law, whether or not it had started it; the other still runs its
    # own. Nothing says which: every worker is ended before the reserves return.
    cancel = threading.Event()
    pool = _RetiringPool()
    worker, ended, laws = _retiring_search(monkeypatch, pool, cancel)
    pool.processes.pop()
    if cancelled:
        cancel.set()
    _held_until_retired(pool, worker, ended, laws)
    assert ended == [[]] or isinstance(ended[0], parallel_refine.WorkerDied)
    if not cancelled:
        assert isinstance(ended[0], parallel_refine.WorkerDied)


def test_an_answer_for_a_worker_that_ended_retires_them_all_even_for_the_last_law(monkeypatch):
    # The pool answers WorkerDied for the batch's last law when another worker has ended, while
    # that law may still run: its reserve stays until every worker has exited.
    pool = _RetiringPool()
    worker, ended, laws = _retiring_search(monkeypatch, pool, threading.Event())
    pool.answer(0)
    pool.fail(1, parallel_refine.WorkerDied("a worker process ended while this task was out"))
    _held_until_retired(pool, worker, ended, laws)
    assert isinstance(ended[0], parallel_refine.WorkerDied) and pool.stopped == [3]


def test_a_failure_with_every_worker_there_waits_for_the_others_only(monkeypatch):
    pool = _RetiringPool()
    worker, ended, laws = _retiring_search(monkeypatch, pool, threading.Event())
    pool.fail(0, RuntimeError("the law failed"))
    worker.join(0.3)
    assert worker.is_alive() and laws.running == 2
    pool.answer(1)
    worker.join(5)
    assert not worker.is_alive() and laws.running == 0 and not pool.terminated
    assert isinstance(ended[0], RuntimeError)


def test_every_full_law_goes_through_the_admission_and_no_other_does(monkeypatch):
    import materials_plan

    asked = []

    class Laws:
        def judge(self, batch, work, cancel=None):
            asked.append(len(batch))
            return list(work(batch))

    def dispatch(pool, tasks, cancel, task, settle=False):
        assert settle == bool(asked)
        for t in tasks:
            yield t[0], {"expected": {}}, None

    monkeypatch.setattr(tower_mode, "FINE_LAWS", Laws())
    monkeypatch.setattr(tower_mode, "fine_workers", lambda: 2)
    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    eng = type("Engine", (), {"pool": None})()

    def tasks(cap):
        ask = type("Ask", (), {"cap": cap})()
        return [(i, "L", ("m",), 0, False, None, ("expected",), ask) for i in range(5)]

    assert sorted(tower_mode.figures_of(eng, tasks(tower_mode.COARSE), None)) == [0, 1, 2, 3, 4]
    assert asked == []
    assert sorted(tower_mode.figures_of(eng, tasks(tower_mode.FINE), None)) == [0, 1, 2, 3, 4]
    # by batches of the installed width, each within the admission
    assert asked == [2, 2, 1]
