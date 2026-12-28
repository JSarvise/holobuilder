"""Results kept between searches: files in one folder that every process of the app reads and
writes.

A result is a pure function of its key, and the key states everything that decides it; the code
that made it is part of where it is kept (`Kept.code`). It is written whole to a private file and
moved into place, so a reader finds a whole result or none, whatever else is writing. Whatever goes
wrong on the way -- no folder, a full disk, a file cut short or changed, another program's lock --
is a miss: the caller works the result out, which is the same result.

A value is kept as JSON with the types JSON loses stated (`encode`), and only once it has been
read back equal, type by type: what would not come back as it went in is not kept. Nothing kept is
ever run as code.

`active()` is the store of this process, named by the environment (`ENV_FOLDER`, `ENV_CODE`) so
that the server and the worker processes it starts share it. `ENV_CHECK` makes every answer a miss
and compares what the caller then works out with what was kept (`mismatches`).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from typing import Any

ENV_FOLDER = "HB_KEPT"
ENV_CODE = "HB_KEPT_CODE"
ENV_CHECK = "HB_KEPT_CHECK"
# `ENV_FOLDER` with this value: nothing is kept
OFF = "off"

MAGIC = b"HBK1"
SUFFIX = ".kept"
# a file being written, before it takes its name
PRIVATE = ".tmp"
# a code's folder in a store's (`Kept.folder`)
_CODE_FOLDER = re.compile(r"^[0-9a-f]{16}$")
# a result read again is marked as used at most this often (`trim` removes the least recently used)
TOUCH_EVERY_S = 3600.0
# a private file a writer left behind is removed once this old
STRAY_AGE_S = 3600.0
# a folder for one run (`for_this_run`), in the system's temporary one: its process's id is in its name
_RUN_FOLDER = re.compile(r"^hbkept-(\d+)-")


class Unkeepable(TypeError):
    """A value with a part `encode` has no exact form for."""


def encode(value: Any) -> Any:
    """`value` as JSON data that `decode` reads back equal and of the same types: text, whole
    numbers, floats, booleans, None, lists, tuples, sets and mappings of them. Anything else
    raises `Unkeepable`."""
    kind = type(value)
    if value is None or kind in (bool, int, str):
        return value
    if kind is float:
        return value if math.isfinite(value) else {"__f": repr(value)}
    if kind is list:
        return [encode(v) for v in value]
    if kind is tuple:
        return {"__t": [encode(v) for v in value]}
    if kind is dict:
        if all(type(k) is str and not k.startswith("__") for k in value):
            return {k: encode(v) for k, v in value.items()}
        return {"__d": [[encode(k), encode(v)] for k, v in value.items()]}
    if kind in (set, frozenset):
        items = sorted((encode(v) for v in value), key=_text)
        return {"__s" if kind is set else "__z": items}
    raise Unkeepable(f"{kind.__module__}.{kind.__qualname__}")


def decode(data: Any) -> Any:
    kind = type(data)
    if kind is list:
        return [decode(v) for v in data]
    if kind is not dict:
        return data
    if len(data) == 1:
        ((tag, inner),) = data.items()
        if tag == "__t":
            return tuple(decode(v) for v in inner)
        if tag == "__d":
            return {decode(k): decode(v) for k, v in inner}
        if tag == "__s":
            return {decode(v) for v in inner}
        if tag == "__z":
            return frozenset(decode(v) for v in inner)
        if tag == "__f":
            return float(inner)
    return {k: decode(v) for k, v in data.items()}


def same(a: Any, b: Any) -> bool:
    """Whether two values are equal part by part AND of the same types (1 is not 1.0 nor True, a
    tuple is not a list), with every mapping's keys in the same order."""
    kind = type(a)
    if kind is not type(b):
        return False
    if kind in (list, tuple):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if kind is dict:
        return len(a) == len(b) and all(
            same(k, j) and same(v, w) for (k, v), (j, w) in zip(a.items(), b.items())
        )
    if kind in (set, frozenset):
        return len(a) == len(b) and same(sorted(map(encode, a), key=_text), sorted(map(encode, b), key=_text))
    if kind is float:
        return a == b or (a != a and b != b)
    return bool(a == b)


def _text(data: Any) -> str:
    """JSON data as a key's text: one text for a mapping, whatever the order of its keys."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _body(data: Any) -> str:
    """JSON data as it is kept: every mapping's keys in their own order."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


class Kept:
    """The results kept in `folder` by the code `code` (a digest of it: another code keeps its
    own, apart). `check`: every `get` misses, and `put` compares (`ENV_CHECK`)."""

    def __init__(self, folder: str | os.PathLike, code: str, *, check: bool = False) -> None:
        self.root = os.fspath(folder)
        self.code = code
        self.folder = os.path.join(self.root, hashlib.sha256(code.encode()).hexdigest()[:16])
        self.check = check
        self.hits = self.misses = self.puts = 0
        self.mismatches: list[str] = []
        self._made: set[str] = set()

    # ------------------------------------------------------------------ where
    def _key(self, kind: str, key: Any) -> tuple[str, str]:
        """`(the key as text, its file)`. The text is exact: tuples, lists and key types told apart."""
        text = _text(encode(key))
        name = hashlib.sha256(f"{self.code}\0{kind}\0{text}".encode()).hexdigest()
        return text, os.path.join(self.folder, kind, name[:2], name[2:40] + SUFFIX)

    # ------------------------------------------------------------------ read
    def _read(self, kind: str, text: str, path: str) -> tuple[bool, Any]:
        if not os.path.isfile(path):
            return False, None  # nothing kept: no file is tried
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return False, None
        try:
            if data[:4] != MAGIC or hashlib.sha256(data[36:]).digest() != data[4:36]:
                raise ValueError("cut short or changed")
            code, held_kind, held_text, value = json.loads(zlib.decompress(data[36:]).decode("utf-8"))
            if (code, held_kind, held_text) != (self.code, kind, text):
                return False, None  # another key under the same name: not this result
            return True, decode(value)
        except (ValueError, TypeError, zlib.error, RecursionError):
            _remove(path)  # worked out again and written whole by whoever asks next
            return False, None

    def get(self, kind: str, key: Any) -> tuple[bool, Any]:
        """`(True, the result kept for the key)`, or `(False, None)`."""
        if self.check:
            return False, None
        try:
            text, path = self._key(kind, key)
        except (Unkeepable, RecursionError, ValueError):
            # no exact form, or text no file can hold (a lone surrogate)
            return False, None
        found, value = self._read(kind, text, path)
        if found:
            self.hits += 1
            _mark_used(path)
        else:
            self.misses += 1
        return found, value

    # ------------------------------------------------------------------ write
    def put(self, kind: str, key: Any, value: Any) -> bool:
        """Keep `value` for the key; False when it is not kept (it has no exact form, or the
        folder cannot be written)."""
        try:
            text, path = self._key(kind, key)
            data = encode(value)
            body = _body([self.code, kind, text, data])
            if not same(decode(json.loads(body)[3]), value):
                return False
            packed = zlib.compress(body.encode("utf-8"), 3)
        except (Unkeepable, RecursionError, ValueError):
            return False
        if self.check:
            found, held = self._read(kind, text, path)
            if found and not same(held, value):
                self._mismatch(kind, text, held, value)
            if found:
                return True
        folder = os.path.dirname(path)
        tmp = None
        try:
            if folder not in self._made:
                os.makedirs(folder, exist_ok=True)
                self._made.add(folder)
            with tempfile.NamedTemporaryFile("wb", dir=folder, suffix=PRIVATE, delete=False) as fh:
                tmp = fh.name
                fh.write(MAGIC + hashlib.sha256(packed).digest() + packed)
            os.replace(tmp, path)
        except OSError:
            self._made.discard(folder)
            if tmp is not None:
                _remove(tmp)
            return False
        self.puts += 1
        return True

    def _mismatch(self, kind: str, text: str, held: Any, value: Any) -> None:
        line = f"kept result differs: {kind} {text[:300]}"
        self.mismatches.append(line)
        print(line, file=sys.stderr, flush=True)
        tmp = None
        try:
            os.makedirs(self.root, exist_ok=True)
            name = f"mismatch-{os.getpid()}-{len(self.mismatches)}.json"
            both = {"kind": kind, "key": text, "kept": encode(held), "now": encode(value)}
            # as `put` writes: whole in a private file, then moved to its name
            with tempfile.NamedTemporaryFile("wb", dir=self.root, suffix=PRIVATE, delete=False) as fh:
                tmp = fh.name
                fh.write(json.dumps(both).encode("utf-8"))
            os.replace(tmp, os.path.join(self.root, name))
        except (OSError, Unkeepable):
            if tmp is not None:
                _remove(tmp)


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _mark_used(path: str) -> None:
    try:
        if time.time() - os.stat(path).st_mtime > TOUCH_EVERY_S:
            os.utime(path)
    except OSError:
        pass


def writable(folder: str | os.PathLike) -> bool:
    """Make `folder` if it is not there, and say whether a result can be written in it."""
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.NamedTemporaryFile("wb", dir=os.fspath(folder), suffix=PRIVATE):
            pass
    except OSError:
        return False
    return True


def for_this_run(alive: Callable[[int], bool]) -> str:
    """A fresh folder, in the system's temporary one, for the results this process and the ones it
    starts keep while it runs. It goes when the process ends; one whose process ended before
    removing it (`alive(its id)` is false) goes now."""
    base = tempfile.gettempdir()
    try:
        names = os.listdir(base)
    except OSError:
        names = []
    for name in names:
        match = _RUN_FOLDER.match(name)
        if match and not alive(int(match.group(1))):
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)
    folder = tempfile.mkdtemp(prefix=f"hbkept-{os.getpid()}-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


# ---------------------------------------------------------------------------- the folder's size
def trim(root: str | os.PathLike, limit_bytes: int, *, keep: str | None = None) -> dict:
    """Bring the folder `root` under `limit_bytes`: the results of any other code go first (every
    folder of `root` but `keep`, a `Kept.folder`), then the least recently used, until four
    fifths of the limit are left; private files a writer left behind go once old. Nothing else
    in `root` is touched, whatever folder it is. Answers `{"files", "bytes", "removed"}` as it
    leaves the store. Never raises."""
    root = os.fspath(root)
    removed = 0
    files: list[tuple[float, int, str]] = []
    now = time.time()
    try:
        tops = list(os.scandir(root))
    except OSError:
        return {"files": 0, "bytes": 0, "removed": 0}
    for top in tops:
        # only what a store made is ever removed: its codes' folders, and in them its own files
        if not top.is_dir(follow_symlinks=False) or not _CODE_FOLDER.match(top.name):
            continue
        other = keep is not None and os.path.normcase(top.path) != os.path.normcase(keep)
        for folder, _dirs, names in os.walk(top.path):
            for name in names:
                if not name.endswith((SUFFIX, PRIVATE)):
                    continue
                path = os.path.join(folder, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                stray = not name.endswith(SUFFIX) and now - st.st_mtime > STRAY_AGE_S
                if other or stray:
                    _remove(path)
                    removed += 1
                else:
                    files.append((st.st_mtime, st.st_size, path))
        if other:
            _remove_empty(top.path)
    total = sum(size for _t, size, _p in files)
    if total > limit_bytes:
        files.sort()
        kept_from = 0
        for kept_from, (_t, size, path) in enumerate(files, 1):
            _remove(path)
            removed += 1
            total -= size
            if total <= limit_bytes * 4 // 5:
                break
        files = files[kept_from:]
    return {"files": len(files), "bytes": total, "removed": removed}


def _remove_empty(top: str) -> None:
    for folder, _dirs, _names in os.walk(top, topdown=False):
        try:
            os.rmdir(folder)
        except OSError:
            pass


# ---------------------------------------------------------------------------- this process's
_ACTIVE: tuple[tuple[str | None, str | None, str | None], Kept | None] | None = None
_LOCK = threading.Lock()


def active() -> Kept | None:
    """The store the environment names (`ENV_FOLDER`, `ENV_CODE`), or None when it names none
    (`OFF`, or either missing)."""
    global _ACTIVE
    named = (os.environ.get(ENV_FOLDER), os.environ.get(ENV_CODE), os.environ.get(ENV_CHECK))
    held = _ACTIVE
    if held is not None and held[0] == named:
        return held[1]
    with _LOCK:
        folder, code, check = named
        store = Kept(folder, code, check=bool(check)) if folder and folder != OFF and code else None
        _ACTIVE = (named, store)
    return store


def start(folder: str | os.PathLike | None, code: str) -> Kept | None:
    """Name the store for this process and the ones it starts; `folder` None names none."""
    if folder is None:
        os.environ.pop(ENV_FOLDER, None)
        os.environ.pop(ENV_CODE, None)
    else:
        os.environ[ENV_FOLDER] = os.fspath(folder)
        os.environ[ENV_CODE] = code
    return active()
