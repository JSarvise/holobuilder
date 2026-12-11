"""The worker count follows the machine's memory, and every process asks for one BLAS thread."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hbuilder.solver import parallel

REPO = Path(__file__).resolve().parents[1]


def test_workers_fit_the_memory(monkeypatch):
    monkeypatch.delenv("HBUILDER_WORKERS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    for ram, expect in ((16.0, 15), (8.0, 5), (4.0, 1), (2.0, 1), (32.0, 16), (64.0, 16)):
        monkeypatch.setattr(parallel, "physical_ram_gb", lambda ram=ram: ram)
        assert parallel.default_workers() == expect, ram
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    for ram, expect in ((8.0, 5), (16.0, 8), (32.0, 8), (64.0, 8)):
        monkeypatch.setattr(parallel, "physical_ram_gb", lambda ram=ram: ram)
        assert parallel.default_workers() == expect, ram
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    for ram in (8, 16, 32):
        used = parallel.ram_workers(ram) * parallel.WORKER_RAM_GB + parallel.SERVER_RAM_GB
        assert used <= ram / 2 < used + parallel.WORKER_RAM_GB
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: None)
    assert parallel.default_workers() == 16  # memory unknown: every core
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: 8.0)
    monkeypatch.setenv("HBUILDER_WORKERS", "12")
    assert parallel.default_workers() == 12  # the user's setting wins even over the RAM limit


def test_physical_memory_is_read():
    ram = parallel.physical_ram_gb()
    assert ram is None or ram > 0.5


def test_one_blas_thread_reaches_the_server_and_the_pool():
    """`server.py` and `parallel_refine` set it before numpy loads (a pool's workers inherit
    it); a value the user set is kept."""
    code = (
        "import os, sys; sys.path.insert(0, 'src'); import hbuilder.solver.parallel_refine; "
        "print(os.environ.get('OPENBLAS_NUM_THREADS'))"
    )
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "1", out.stderr
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env={**env, "OPENBLAS_NUM_THREADS": "4"},
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == "4", out.stderr
    server = (REPO / "tools" / "web" / "server.py").read_text(encoding="utf-8")
    assert server.index("one_blas_thread()") < server.index("from hbweb")


def _machine(monkeypatch, threads, physical, ram):
    monkeypatch.setattr(os, "cpu_count", lambda: threads)
    monkeypatch.setattr(parallel, "physical_cores", lambda: physical)
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: ram)


def test_quiet_mode_caps_at_the_physical_cores(monkeypatch):
    """Off, nothing changes; on, what master picks for the slider, capped at the physical cores
    (and nothing else: a number the user set is not capped by memory, as in master)."""
    monkeypatch.delenv("HBUILDER_WORKERS", raising=False)
    monkeypatch.delenv(parallel.QUIET_ENV, raising=False)
    _machine(monkeypatch, 16, 8, 64.0)
    assert parallel.default_workers() == 16
    monkeypatch.setenv(parallel.QUIET_ENV, "0")
    assert parallel.default_workers() == 16
    monkeypatch.setenv(parallel.QUIET_ENV, "1")
    assert parallel.default_workers() == 8
    # no SMT: one thread per core, quiet changes nothing
    _machine(monkeypatch, 8, 8, 64.0)
    assert parallel.default_workers() == 8
    # P and E cores (6 P with SMT + 8 E: 20 threads, 14 cores)
    _machine(monkeypatch, 20, 14, 64.0)
    assert parallel.default_workers() == 14
    # memory below the cores still wins
    _machine(monkeypatch, 16, 8, 8.0)
    assert parallel.default_workers() == 5
    # the slider: above the cores it is capped, below them it is kept
    _machine(monkeypatch, 16, 8, 64.0)
    monkeypatch.setenv("HBUILDER_WORKERS", "12")
    assert parallel.default_workers() == 8
    monkeypatch.setenv("HBUILDER_WORKERS", "6")
    assert parallel.default_workers() == 6
    monkeypatch.setenv(parallel.QUIET_ENV, "0")
    monkeypatch.setenv("HBUILDER_WORKERS", "12")
    assert parallel.default_workers() == 12
    # 8 GB holds 5: "All" keeps master's memory cap, a number the user set does not, quiet or not
    _machine(monkeypatch, 16, 8, 8.0)
    for quiet, setting, expect in (("0", "6", 6), ("1", "6", 6), ("0", "12", 12), ("1", "12", 8)):
        monkeypatch.setenv(parallel.QUIET_ENV, quiet)
        monkeypatch.setenv("HBUILDER_WORKERS", setting)
        assert parallel.default_workers() == expect, (quiet, setting)
    _machine(monkeypatch, 16, 8, 64.0)
    # cores unreadable: quiet changes nothing
    monkeypatch.setenv(parallel.QUIET_ENV, "1")
    monkeypatch.delenv("HBUILDER_WORKERS")
    _machine(monkeypatch, 16, None, 64.0)
    assert parallel.default_workers() == 16


def test_web_workers_follow_quiet_mode(monkeypatch):
    sys.path.insert(0, str(REPO / "tools" / "web"))
    from hbweb import basis

    _machine(monkeypatch, 16, 8, 64.0)
    monkeypatch.setenv("HBUILDER_WEB_WORKERS", "12")
    monkeypatch.setenv(parallel.QUIET_ENV, "0")
    assert basis.web_workers() == 12
    monkeypatch.setenv(parallel.QUIET_ENV, "1")
    assert basis.web_workers() == 8
    _machine(monkeypatch, 16, 8, 8.0)  # a number the user set: never the memory cap
    assert basis.web_workers() == 8
    monkeypatch.setenv("HBUILDER_WEB_WORKERS", "6")
    assert basis.web_workers() == 6
    monkeypatch.delenv("HBUILDER_WEB_WORKERS")
    assert basis.web_workers() is None  # the solver's default, capped there


def _sysfs(root: Path, pairs):
    for cpu, (package, core) in enumerate(pairs):
        topo = root / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True)
        (topo / "physical_package_id").write_text(f"{package}\n")
        (topo / "core_id").write_text(f"{core}\n")


def test_linux_cores_by_the_processors_that_share_them(tmp_path):
    """`core_cpus_list` (or `thread_siblings_list`) names a core even where core ids repeat
    within a package (two dies, both with cores 0 and 1)."""
    dies = tmp_path / "dies"
    lists = ["0,4", "1,5", "2,6", "3,7", "0,4", "1,5", "2,6", "3,7"]
    for cpu, (core, siblings) in enumerate(zip((0, 1, 0, 1, 0, 1, 0, 1), lists, strict=True)):
        topo = dies / f"cpu{cpu}" / "topology"
        topo.mkdir(parents=True)
        (topo / "physical_package_id").write_text("0\n")
        (topo / "core_id").write_text(f"{core}\n")
        (topo / ("core_cpus_list" if cpu % 2 else "thread_siblings_list")).write_text(f"{siblings}\n")
    assert parallel._linux_physical_cores(str(dies)) == 4  # (package, core id) alone: 2


def test_linux_physical_cores(tmp_path):
    smt = tmp_path / "smt"  # 4 cores, 2 threads each
    _sysfs(smt, [(0, c) for c in (0, 1, 2, 3, 0, 1, 2, 3)])
    assert parallel._linux_physical_cores(str(smt)) == 4
    plain = tmp_path / "plain"
    _sysfs(plain, [(0, c) for c in range(6)])
    assert parallel._linux_physical_cores(str(plain)) == 6
    hybrid = tmp_path / "hybrid"  # 2 P cores with SMT, 4 E cores without, ids not contiguous
    _sysfs(hybrid, [(0, 0), (0, 0), (0, 4), (0, 4), (0, 8), (0, 9), (0, 10), (0, 11)])
    assert parallel._linux_physical_cores(str(hybrid)) == 6
    two = tmp_path / "two"  # the same core id on two packages is two cores
    _sysfs(two, [(0, 0), (1, 0)])
    assert parallel._linux_physical_cores(str(two)) == 2
    assert parallel._linux_physical_cores(str(tmp_path / "none")) is None


def _core_record(relationship: int = 0, groups: int = 1) -> bytes:
    """One SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX record as Windows lays it out on x64:
    Relationship, Size, Flags, EfficiencyClass, 20 reserved bytes, GroupCount, then one
    16-byte GROUP_AFFINITY per group (the record's size varies with them)."""
    size = 8 + 24 + 16 * groups
    return relationship.to_bytes(4, "little") + size.to_bytes(4, "little") + bytes(size - 8)


def test_windows_core_records_are_counted_not_derived():
    """One record per core: SMT shows in a record's mask, never in the count; P and E cores
    alike; records spanning several processor groups are longer, and the walk follows Size."""
    assert parallel._core_records(_core_record() * 8) == 8  # 8 cores, SMT or not
    assert parallel._core_records(_core_record() * 14) == 14  # 6 P + 8 E, 20 threads
    assert parallel._core_records(_core_record() * 7) == 7  # no fixed ratio to any thread count
    mixed = (
        _core_record()
        + _core_record(2)
        + _core_record(0, groups=3)
        + _core_record(3, groups=2)
        + _core_record()
    )
    assert parallel._core_records(mixed) == 3  # other relationships are walked over, not counted
    many = b"".join(_core_record(0, groups=1 + i % 3) for i in range(96))  # past 64, several groups
    assert parallel._core_records(many) == 96
    # a short tail, a zero size or a size past the end ends the walk (no loop, no overread)
    assert parallel._core_records(_core_record() * 3 + b"\x00" * 5) == 3
    zero = (0).to_bytes(4, "little") + (0).to_bytes(4, "little") + bytes(40)
    assert parallel._core_records(_core_record() * 2 + zero + _core_record()) == 2
    assert parallel._core_records(_core_record() * 2 + _core_record()[:20]) == 2
    assert parallel._core_records(b"") == 0


def _cores_by_old_api() -> int:
    """Cores in this process's group by the older `GetLogicalProcessorInformation` (32-byte
    records, Relationship at offset 8): an independent reading, whole when there are <= 64
    logical processors."""
    import ctypes

    k32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]  # Windows only
    n = ctypes.c_ulong(0)
    k32.GetLogicalProcessorInformation(None, ctypes.byref(n))
    buf = ctypes.create_string_buffer(n.value)
    assert k32.GetLogicalProcessorInformation(buf, ctypes.byref(n))
    return sum(1 for i in range(0, n.value, 32) if int.from_bytes(buf.raw[i + 8 : i + 12], "little") == 0)


def test_physical_cores_are_read_from_the_system(monkeypatch):
    real = os.cpu_count() or 1
    cores = parallel.physical_cores()
    assert cores is None or 1 <= cores <= real
    if os.name == "nt":
        assert cores is not None
        if real <= 64:
            assert cores == _cores_by_old_api()
        # never derived from the logical count
        monkeypatch.setattr(os, "cpu_count", lambda: 3 * real + 2)
        assert parallel.physical_cores() == cores


def test_unreadable_cores_change_nothing(monkeypatch):
    def fail(*_a):
        raise OSError("no topology")

    monkeypatch.setattr(parallel, "_windows_physical_cores", fail)
    monkeypatch.setattr(parallel, "_linux_physical_cores", fail)
    assert parallel.physical_cores() is None
    monkeypatch.delenv("HBUILDER_WORKERS", raising=False)
    monkeypatch.setenv(parallel.QUIET_ENV, "1")
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    monkeypatch.setattr(parallel, "physical_ram_gb", lambda: 64.0)
    assert parallel.default_workers() == 16 and parallel.quiet_threads(16) == 16


def _priority_of_child(low: str, flags: int = 0) -> str:
    code = (
        "import os, sys; sys.path.insert(0, 'src'); from hbuilder.solver import parallel; "
        "parallel.lower_priority(); "
        "import ctypes; k = ctypes.WinDLL('kernel32'); "
        "k.GetCurrentProcess.restype = ctypes.c_void_p; k.GetPriorityClass.argtypes = (ctypes.c_void_p,); "
        "print(hex(k.GetPriorityClass(k.GetCurrentProcess())))"
        if os.name == "nt"
        else "import os, sys; sys.path.insert(0, 'src'); from hbuilder.solver import parallel; "
        "parallel.lower_priority(); print(os.getpriority(os.PRIO_PROCESS, 0))"
    )
    env = {**os.environ, parallel.LOW_PRIORITY_ENV: low}
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, creationflags=flags
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def _runner_is_low() -> bool:
    """A test run already at or below BELOW_NORMAL cannot show the change: its children start
    there. Read from this process itself, never through the code under test."""
    if os.name != "nt":
        return False
    import ctypes

    k = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]  # Windows only
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = (ctypes.c_void_p,)
    return k.GetPriorityClass(k.GetCurrentProcess()) in (0x4000, 0x40)


_RUNNER_LOW = _runner_is_low()


@pytest.mark.skipif(_RUNNER_LOW, reason="the test runner itself runs below normal priority")
def test_low_priority_only_when_asked():
    on, off = _priority_of_child("1"), _priority_of_child("0")
    if os.name == "nt":
        assert on == hex(0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
        assert off == hex(0x20)  # NORMAL_PRIORITY_CLASS
    else:
        assert int(on) >= parallel.POSIX_LOW_NICE and int(off) < int(on)


@pytest.mark.skipif(os.name != "nt", reason="Windows priority classes")
def test_low_priority_never_raises_an_idle_process():
    """Started at IDLE (`start /low`), the option keeps it there instead of raising it."""
    assert _priority_of_child("1", flags=0x40) == hex(0x40)  # IDLE_PRIORITY_CLASS


_PROBE = """
import os, sys, multiprocessing
sys.path.insert(0, sys.argv[2])


def klass(_=None):
    if os.name != "nt":
        return os.getpriority(os.PRIO_PROCESS, 0)
    import ctypes
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = (ctypes.c_void_p,)
    return k.GetPriorityClass(k.GetCurrentProcess())


if __name__ == "__main__":
    from hbuilder.solver import parallel, parallel_refine

    server = sys.argv[1] == "server"
    if server:
        parallel.lower_priority()  # what server.py does as it starts
    init = None if server else parallel_refine._init_shared
    with multiprocessing.get_context("spawn").Pool(2, initializer=init, initargs=() if server else (None,)) as pool:
        print(klass(), *sorted(set(pool.map(klass, range(6), chunksize=1))))
"""


@pytest.mark.skipif(_RUNNER_LOW, reason="the test runner itself runs below normal priority")
def test_search_workers_run_at_low_priority(tmp_path):
    """Real spawn workers: the pool initializer lowers a worker whose parent is at normal
    priority, a worker started by a lowered server inherits its class, and nothing changes
    with the option off."""
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")

    def run(low: str, mode: str) -> list[int]:
        env = {**os.environ, parallel.LOW_PRIORITY_ENV: low}
        args = [sys.executable, str(probe), mode, str(REPO / "src")]
        out = subprocess.run(args, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
        assert out.returncode == 0, out.stderr
        return [int(x) for x in out.stdout.split()]

    if os.name == "nt":
        low, normal = 0x4000, 0x20
    else:
        normal = os.getpriority(os.PRIO_PROCESS, 0)  # type: ignore[attr-defined]  # POSIX only
        low = max(parallel.POSIX_LOW_NICE, normal)
    assert run("1", "worker") == [normal, low]  # the parent untouched, each worker lowered
    assert run("1", "server") == [low, low]  # inherited from the server, no initializer
    assert run("0", "worker") == [normal, normal]


def test_every_pool_initializer_lowers_its_worker():
    """`_init_worker` (a pool of its own) and `_init_shared` (the server's shared pool, which the
    image initializer calls) each call it in their body; the spawn test above runs the shared one."""
    import ast
    import inspect

    from hbuilder.solver import parallel_refine

    for init in (parallel_refine._init_worker, parallel_refine._init_shared):
        body = ast.parse(inspect.getsource(init)).body[0]
        calls = [
            n.func.id for n in ast.walk(body) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        assert "lower_priority" in calls, init.__name__


def test_quiet_mode_caps_the_scan_threads():
    """The server's surrogate scan threads follow quiet mode too (their split never changes the
    scan: `test_the_scan_split_over_threads_is_the_whole_scan`); the core count is pinned so the
    test does not compare the code with itself."""
    code = (
        "import sys; sys.path[:0] = ['src', 'tools/web/kernel']; import os; "
        "from hbuilder.solver import parallel; parallel.physical_cores = lambda: 3; import surrogate; "
        "print(surrogate.SCAN_THREADS)"
    )
    for quiet in ("0", "1"):
        env = {**os.environ, parallel.QUIET_ENV: quiet}
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert int(out.stdout) == (
            min(3, os.cpu_count() or 1) if quiet == "1" else min(16, os.cpu_count() or 1)
        )


def test_the_server_lowers_its_own_priority_first():
    """`server.py` calls it before the router loads: the scan threads, in-process planning and
    every process the server starts inherit the class."""
    server = (REPO / "tools" / "web" / "server.py").read_text(encoding="utf-8")
    assert server.index("lower_priority()") < server.index("from hbweb")
