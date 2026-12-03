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


def default_workers() -> int:
    """Every logical core (SMT pays on this branch-heavy work: 16 logical cores
    beat 8 physical ones by about a third), as many as the machine's memory holds
    (`ram_workers`). `os.cpu_count()` can return `None`.

    `HBUILDER_WORKERS` overrides it: the desktop app's Settings, for a PC that must stay
    usable while it searches."""
    raw = os.environ.get("HBUILDER_WORKERS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    cores = os.cpu_count() or 1
    fit = ram_workers(physical_ram_gb())
    return min(cores, fit) if fit is not None else cores
