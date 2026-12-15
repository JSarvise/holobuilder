"""How many full score laws a Challenge Live search may work out at once.

A full law (`tower_mode.FINE`) can briefly hold several GiB in its worker. Every stage search
in the process draws its full laws from one shared admission (`FINE_LAWS` in `tower_mode`):
the first law in flight is always admitted, and each further one only while the memory the
host has available covers a full reserve for every law in flight, itself included, plus a
margin. The width set by the installed memory (`tower_mode.fine_workers`) bounds it as well,
so a host never runs more laws at once than that rule allows.

Callers keep their own batches at that fixed width, so which rows a search works out never
depends on the memory free at the moment; the admission only decides how many of a batch run
at the same time.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any, TypeVar

T = TypeVar("T")

# The largest transient measured for one full law, rounded up, and the space left beside them.
LAW_RESERVE_GB = 7.0
MARGIN_GB = 1.0
# How often a waiting search looks again at the memory and at its cancel.
WAIT_S = 0.5


def available_ram_gb() -> float | None:
    """The physical memory the host can still hand out, in GiB, or None when it cannot be read."""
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
            return status.avail_phys / 2**30
        with open("/proc/meminfo", encoding="ascii") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 2**20
        return None
    except (AttributeError, OSError, ValueError):
        return None


class FineLaws:
    """One admission for the full laws of every search in the process."""

    def __init__(
        self,
        width: Callable[[], int],
        available: Callable[[], float | None] = available_ram_gb,
        *,
        wait_s: float = WAIT_S,
    ) -> None:
        self.width = width
        self.available = available
        self.wait_s = wait_s
        self.running = 0
        self._changed = threading.Condition()

    def _grant(self, want: int) -> int:
        room = min(want, max(1, self.width()) - self.running)
        if room <= 0:
            return 0
        free = self.available()
        if free is not None:
            # Count a whole reserve for the laws already in flight too: they may not have grown yet.
            fits = int((free - MARGIN_GB) // LAW_RESERVE_GB) - self.running
            room = min(room, fits)
        if self.running == 0:
            # One law always runs: without it the search could not go on at all.
            room = max(room, 1)
        return max(room, 0)

    def _acquire(self, want: int, cancel: threading.Event | None) -> int:
        with self._changed:
            while True:
                if cancel is not None and cancel.is_set():
                    from ondemand import Cancelled  # noqa: PLC0415

                    raise Cancelled()
                granted = self._grant(want)
                if granted:
                    self.running += granted
                    return granted
                # A finished law notifies; memory freed elsewhere is seen at the next look.
                self._changed.wait(self.wait_s)

    def _release(self, granted: int) -> None:
        with self._changed:
            self.running -= granted
            self._changed.notify_all()

    @contextmanager
    def reserve(self, want: int, cancel: threading.Event | None = None) -> Iterator[int]:
        """Hold up to `want` (at least one) laws while the block runs; the number granted.
        Waits for room, raising `ondemand.Cancelled` once `cancel` is set. The laws are
        returned however the block ends."""
        granted = self._acquire(max(1, want), cancel)
        try:
            yield granted
        finally:
            self._release(granted)

    def judge(
        self,
        batch: Sequence[T],
        work: Callable[[Sequence[T]], Iterable[Any]],
        cancel: threading.Event | None = None,
    ) -> list[Any]:
        """`work` over `batch`, as many items at once as the admission grants. Every result is
        collected before its laws are returned, so a caller publishes with none held."""
        done: list[Any] = []
        rest = list(batch)
        while rest:
            with self.reserve(len(rest), cancel) as granted:
                done.extend(work(rest[:granted]))
            rest = rest[granted:]
        return done
