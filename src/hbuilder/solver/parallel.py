"""The worker count every process pool of the search starts with."""

from __future__ import annotations

import os

# numpy's OpenBLAS starts one thread per core in every process that imports numpy and reserves
# a buffer for each: ~490 MB of private memory a process on 16 cores, against 17 MB with one
# thread. Nothing here calls BLAS (numpy only hands arrays to HiGHS), so one thread costs
# nothing; with it the server and each worker hold ~480 MB less.
BLAS_THREAD_ENV = ("OPENBLAS_NUM_THREADS",)


def one_blas_thread() -> None:
    """Ask for one BLAS thread in this process and the ones it starts (they inherit the
    environment), unless the user set it. Effective only before numpy is first imported."""
    for name in BLAS_THREAD_ENV:
        os.environ.setdefault(name, "1")


# A shared pool serves every search mode. Size it for the largest, In general on maxed cards: its
# tree peaks at 3.1 / 4.3 / 6.8 GiB with 4 / 8 / 16 workers after two searches, and at 7.6 GB with a
# setup per song on 16. That is a fixed part and a part a worker, both rounded up; one figure a
# worker would count the fixed part again for each. All sizes here are in GiB.
WORKER_RAM_GB = 0.4
# Leave half of physical RAM for the game, OS and other applications.
RAM_SHARE = 0.5
SERVER_RAM_GB = 2.0  # the fixed part: the server and what the workers share


def physical_ram_gb() -> float | None:
    """The machine's physical memory in GB, or None when it cannot be read."""
    try:
        if os.name == "nt":
            import ctypes  # noqa: PLC0415

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong),
                    ("load", ctypes.c_ulong),
                    ("total_phys", ctypes.c_ulonglong),
                    ("avail_phys", ctypes.c_ulonglong),
                    ("total_page", ctypes.c_ulonglong),
                    ("avail_page", ctypes.c_ulonglong),
                    ("total_virtual", ctypes.c_ulonglong),
                    ("avail_virtual", ctypes.c_ulonglong),
                    ("avail_extended", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]  # Windows only
                return None
            return status.total_phys / 2**30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError):
        return None


def process_memory_gb(pid: int) -> float | None:
    """The memory process `pid` holds, in GB: its private bytes on Windows, its resident set
    where `/proc` tells it; None when it cannot be read (another system, a process gone)."""
    try:
        if os.name == "nt":
            import ctypes  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            class Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("page_fault_count", wintypes.DWORD),
                    ("peak_working_set", ctypes.c_size_t),
                    ("working_set", ctypes.c_size_t),
                    ("quota_peak_paged_pool", ctypes.c_size_t),
                    ("quota_paged_pool", ctypes.c_size_t),
                    ("quota_peak_non_paged_pool", ctypes.c_size_t),
                    ("quota_non_paged_pool", ctypes.c_size_t),
                    ("pagefile", ctypes.c_size_t),
                    ("peak_pagefile", ctypes.c_size_t),
                    ("private", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel32.K32GetProcessMemoryInfo.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(Counters),
                wintypes.DWORD,
            )
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                counters = Counters()
                counters.cb = ctypes.sizeof(counters)
                if not kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                    return None
                return counters.private / 2**30
            finally:
                kernel32.CloseHandle(handle)
        with open(f"/proc/{pid}/statm", encoding="ascii") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**30  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError, IndexError):
        return None


def search_budget_gb(ram_gb: float | None) -> float | None:
    """Combined memory budget for the server and its workers."""
    return ram_gb * RAM_SHARE if ram_gb else None


def ram_workers(ram_gb: float | None) -> int | None:
    """Workers that fit, with one for serial execution; None if physical memory is unknown."""
    budget = search_budget_gb(ram_gb)
    return max(1, int((budget - SERVER_RAM_GB) / WORKER_RAM_GB)) if budget is not None else None


# The two options of the app's Settings, as environment variables so every process the server
# starts reads them. Quiet: one worker per physical core instead of one per logical core (the
# search takes ~20-45 % longer and spends ~15-28 % less CPU; answers are the same). Low priority:
# the search workers run BELOW_NORMAL, so whatever else the PC does is served first (~0-3 % longer
# on an idle machine).
QUIET_ENV = "HBUILDER_QUIET"
LOW_PRIORITY_ENV = "HBUILDER_LOW_PRIORITY"
BELOW_NORMAL_PRIORITY_CLASS = 0x4000
IDLE_PRIORITY_CLASS = 0x40
POSIX_LOW_NICE = 10  # what BELOW_NORMAL maps to on Linux


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip() == "1"


def _windows_physical_cores() -> int | None:
    """Processor cores as Windows reports them (`GetLogicalProcessorInformationEx`,
    RelationProcessorCore): one record per core whether or not it has SMT, P and E cores alike,
    across every processor group."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    fn = kernel32.GetLogicalProcessorInformationEx
    fn.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
    fn.restype = wintypes.BOOL
    size = wintypes.DWORD(0)
    fn(0, None, ctypes.byref(size))  # RelationProcessorCore = 0; asks for the buffer size
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not fn(0, buf, ctypes.byref(size)):
        return None
    return _core_records(buf.raw[: size.value]) or None


def _core_records(raw: bytes) -> int:
    """The RelationProcessorCore records in a `GetLogicalProcessorInformationEx` buffer. Each
    record starts with Relationship (4 bytes) and Size (4 bytes); Size varies with the record (a
    core's group masks), so the walk follows it. A record that does not fit ends the walk."""
    at, cores = 0, 0
    while at + 8 <= len(raw):
        record = int.from_bytes(raw[at + 4 : at + 8], "little")
        if record < 8 or at + record > len(raw):
            break
        if int.from_bytes(raw[at : at + 4], "little") == 0:
            cores += 1
        at += record
    return cores


def _linux_physical_cores(root: str = "/sys/devices/system/cpu") -> int | None:
    """Distinct cores of the online logical processors in sysfs: each processor's
    `core_cpus_list` (`thread_siblings_list` on older kernels), the processors sharing its core;
    (package, core id) only where neither exists, since a core id can repeat within a package
    (several dies, ARM clusters)."""
    import glob  # noqa: PLC0415

    def read(topo: str, name: str) -> str | None:
        try:
            with open(os.path.join(topo, name), encoding="ascii") as fh:
                return fh.read().strip()
        except OSError:
            return None

    seen: set = set()
    for topo in glob.glob(os.path.join(root, "cpu[0-9]*", "topology")):
        siblings = read(topo, "core_cpus_list") or read(topo, "thread_siblings_list")
        if siblings:
            seen.add(("cpus", siblings))
            continue
        core, package = read(topo, "core_id"), read(topo, "physical_package_id")
        if core is not None and package is not None:
            seen.add((package, core))
    return len(seen) or None


def physical_cores() -> int | None:
    """The machine's physical cores, read from the operating system (never logical / 2: a CPU
    without SMT or with P and E cores has no fixed ratio); None when it cannot be read."""
    try:
        return _windows_physical_cores() if os.name == "nt" else _linux_physical_cores()
    except (AttributeError, OSError, ValueError):
        return None


def quiet_threads(threads: int) -> int:
    """`threads`, capped in quiet mode (`HBUILDER_QUIET=1`) at the physical cores; unchanged
    otherwise (or when the cores cannot be read)."""
    cores = physical_cores() if _flag(QUIET_ENV) else None
    return max(1, min(threads, cores)) if cores is not None else threads


def choose_workers(setting: int, quiet: bool) -> int:
    """The search workers for the app's Settings: `setting` (the slider; 0 = every logical core,
    as many as the memory holds, `ram_workers`; N = N, the user's own number, never capped by
    memory) and, with `quiet`, at most one per physical core. Quiet adds only that cap."""
    if setting > 0:
        workers = setting
    else:
        cores = os.cpu_count() or 1
        fit = ram_workers(physical_ram_gb())
        workers = min(cores, fit) if fit is not None else cores
    physical = physical_cores() if quiet else None
    return max(1, min(workers, physical)) if physical is not None else workers


def lower_priority() -> None:
    """With `HBUILDER_LOW_PRIORITY=1`, this process runs below normal priority: BELOW_NORMAL on
    Windows, nice 10 elsewhere. The server calls it as it starts (what it runs itself and every
    process it starts inherit the class) and each search worker again. A process already lower
    (IDLE, a higher nice) keeps its priority; never raises an exception."""
    if not _flag(LOW_PRIORITY_ENV):
        return
    try:
        if os.name == "nt":
            import ctypes  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
            # the pseudo-handle is -1: a HANDLE restype keeps it from being cut to 32 bits
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.GetPriorityClass.argtypes = (wintypes.HANDLE,)
            kernel32.GetPriorityClass.restype = wintypes.DWORD
            kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            me = kernel32.GetCurrentProcess()
            # already lower (IDLE, or BELOW_NORMAL inherited): kept, never raised
            if kernel32.GetPriorityClass(me) not in (BELOW_NORMAL_PRIORITY_CLASS, IDLE_PRIORITY_CLASS):
                kernel32.SetPriorityClass(me, BELOW_NORMAL_PRIORITY_CLASS)
        else:
            now = os.getpriority(os.PRIO_PROCESS, 0)  # type: ignore[attr-defined]  # POSIX only
            if now < POSIX_LOW_NICE:
                os.setpriority(os.PRIO_PROCESS, 0, POSIX_LOW_NICE)  # type: ignore[attr-defined]  # POSIX only
    except (AttributeError, OSError):
        pass


def default_workers() -> int:
    """Every logical core (SMT pays on this branch-heavy work: 16 logical cores
    beat 8 physical ones by about a third), as many as the machine's memory holds
    (`ram_workers`). `os.cpu_count()` can return `None`.

    `HBUILDER_WORKERS` overrides it: the desktop app's Settings, for a PC that must stay
    usable while it searches. Quiet mode caps either at the physical cores (`choose_workers`)."""
    raw = os.environ.get("HBUILDER_WORKERS", "").strip()
    setting = int(raw) if raw.isdigit() else 0
    return choose_workers(setting, _flag(QUIET_ENV))
