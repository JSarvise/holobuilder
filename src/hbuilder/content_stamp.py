"""What a file says, as a digest held per process until the file is written again.

A key made of these moves when what a computation reads moves, and only then. A file rewritten
with the same bytes keeps its digest (a refresh that read the same account), and `of_part`
digests the part of a JSON document a reader takes, so the rest of the document may change under
it (the capture's time, the items no plan spends).

Each digest is computed once per write of its file: the file's size and time of writing say
whether it has to be read again, so asking costs one `stat`. A file written a moment ago is read
every time it is asked about (`SETTLED_NS`): a second write within the clock's step would leave
the same size and time. "A moment ago" is by the system's clock, which stamps the files, and not
by `time.time`, which a process may have set to another day; a file dated after the system's
clock settles once it has stood unwritten for that long.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterable
from typing import Any

MISSING = "missing"
# how long after its writing a file's size and time are taken to say it has not been written since
SETTLED_NS = 2_000_000_000

# (path, part) -> ((time of writing, size), digest, settled, when it was first read as written so)
_HELD: dict[tuple[str, str], tuple[tuple[int, int], str, bool, float]] = {}
_elapsed = time.monotonic


def _system_ns() -> int:
    """The time the system would stamp a file written now with (ns since 1970)."""
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415

        stamp = ctypes.c_uint64()  # a FILETIME: 100 ns steps since 1601
        ctypes.windll.kernel32.GetSystemTimeAsFileTime(ctypes.byref(stamp))
        return (stamp.value - 116_444_736_000_000_000) * 100
    return time.clock_gettime_ns(time.CLOCK_REALTIME)


def _written(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _digest(path: str | os.PathLike, part: str, of: Callable[[bytes], str]) -> str:
    name = os.fspath(path)
    written = _written(name)
    if written is None:
        return MISSING
    held = _HELD.get((name, part))
    if held is not None and held[0] != written:
        held = None
    if held is not None and held[2]:
        return held[1]
    try:
        with open(name, "rb") as fh:
            data = fh.read()
    except OSError:
        return MISSING
    digest = of(data)
    if _written(name) != written:
        # written while it was read: read again the next time
        _HELD.pop((name, part), None)
        return digest
    first = _elapsed() if held is None else held[3]
    # written long enough ago, or seen unwritten for as long: its size and time now tell
    settled = _system_ns() - written[0] > SETTLED_NS or (_elapsed() - first) * 1e9 > SETTLED_NS
    _HELD[name, part] = (written, digest, settled, first)
    return digest


def written(paths: Iterable[str | os.PathLike]) -> tuple:
    """When each file was last written and its size (None for one that is not there): it moves
    whenever one of them is written again, whether or not it says the same."""
    return tuple(_written(os.fspath(p)) for p in paths)


def of_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def of_value(value: Any) -> str:
    """The digest of a JSON value, whatever the order of its mappings' keys."""
    return of_bytes(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def of_file(path: str | os.PathLike) -> str:
    """The digest of the file's bytes; `MISSING` for a file that is not there."""
    return _digest(path, "", of_bytes)


def of_part(path: str | os.PathLike, part: str, read: Callable[[Any], Any]) -> str:
    """The digest of `read(document)`, the part of the JSON file at `path` its reader takes
    (`part` names it). A file that is not JSON, or that `read` cannot take, is digested whole:
    whatever its reader then makes of it, the digest moves when the file does."""

    def of(data: bytes) -> str:
        try:
            return "part:" + of_value(read(json.loads(data.decode("utf-8"))))
        except (ValueError, TypeError, AttributeError, KeyError):
            return "whole:" + of_bytes(data)

    return _digest(path, part, of)
