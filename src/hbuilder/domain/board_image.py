"""Content-addressed, read-only views over a pool's temporary board records."""

from __future__ import annotations

import hashlib
import mmap
import os
import pickle
import sqlite3
import struct
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

VERSION = b"HB-board-image-v1"
SEGMENT = 1024 * 1024
active: Image | None = None


def create(folder: str) -> None:
    db = sqlite3.connect(Path(folder) / "index.sqlite")
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "CREATE TABLE records(key BLOB PRIMARY KEY, file TEXT, pos INTEGER, size INTEGER) WITHOUT ROWID"
        )
        db.commit()
    finally:
        db.close()


class Image:
    """Each publisher appends to its own files. A committed index entry exposes complete bytes."""

    def __init__(self, folder: str) -> None:
        self.folder = Path(folder)
        self.db = sqlite3.connect(self.folder / "index.sqlite", isolation_level=None, timeout=5)
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA cache_size=-128")
        self.maps: dict[str, mmap.mmap] = {}
        self.output: Any = None
        self.end = self.capacity = 0
        self.scope = b""
        self.difficulty = ""
        self.check = os.environ.get("HB_BOARD_IMAGE") == "check"
        self.counts: Counter = Counter()
        self.vocab: dict[str, Vocabulary] = {}

    def view(self, location: tuple[str, int, int]) -> memoryview:
        name, pos, size = location
        mapping = self.maps.get(name)
        if mapping is None:
            with (self.folder / name).open("rb") as file:
                mapping = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
            self.maps[name] = mapping
        return memoryview(mapping)[pos : pos + size]

    def publish(self, key: bytes, data: bytes) -> tuple[str, int, int]:
        length = len(data)
        if self.output is None or self.end + length > self.capacity:
            if self.output is not None:
                self.output.close()
            self.output = tempfile.NamedTemporaryFile(mode="w+b", buffering=0, dir=self.folder, delete=False)
            self.capacity = max(SEGMENT, length)
            self.output.truncate(self.capacity)
            self.end = 0
        pos = self.end
        self.output.seek(pos)
        if self.output.write(data) != length:
            raise OSError("incomplete board image record")
        self.end = (pos + length + 7) & ~7
        location = (Path(self.output.name).name, pos, length)
        inserted = self.db.execute("INSERT OR IGNORE INTO records VALUES (?,?,?,?)", (key, *location))
        if inserted.rowcount:
            return location
        return self.location(key)

    def location(self, key: bytes):
        return self.db.execute("SELECT file,pos,size FROM records WHERE key=?", (key,)).fetchone()

    def key(self, kind: str, data: bytes) -> bytes:
        return hashlib.sha256(
            VERSION + self.scope + kind.encode("ascii") + hashlib.sha256(data).digest()
        ).digest()

    def record(self, kind: str, data: bytes, identity: bytes = b"") -> memoryview:
        key = self.key(kind, identity + hashlib.sha256(data).digest())
        hit = self.location(key)
        if self.check:
            self.counts[self.difficulty, kind, "shared" if hit else "published"] += 1
        view = self.view(hit or self.publish(key, data))
        if self.check and view != data:
            raise AssertionError("board image bytes differ")
        return view

    def rows(self, kind: str, rows):
        if sys.byteorder != "little":
            return tuple(rows)
        vocab = self.vocab.get(kind)
        if vocab is None:
            vocab = self.vocab[kind] = Vocabulary()
        ids = bytearray()
        signature = hashlib.sha256()
        for row in rows:
            info = vocab.index.get(row)
            if info is None:
                digest = hashlib.sha256(pickle.dumps(row, protocol=5)).digest()
                code = int.from_bytes(digest[:4], "little")
                previous = vocab.values.get(code)
                if previous is not None and previous != row:
                    return tuple(rows)
                info = vocab.index[row] = (digest, digest[:4])
                vocab.values[code] = row
            signature.update(info[0])
            ids.extend(info[1])
        view = self.record(kind, bytes(ids), signature.digest())
        result = RowView(view.cast("I"), vocab.values)
        if self.check and tuple(result) != tuple(rows):
            raise AssertionError("board image rows differ")
        return result

    def close(self) -> None:
        self.db.close()
        if self.output is not None:
            self.output.close()
        self.maps.clear()


class Vocabulary:
    def __init__(self) -> None:
        self.index: dict = {}
        self.values: dict = {}


class RowView:
    """Ordered offsets into the worker's interned immutable domain values."""

    def __init__(self, codes: memoryview, values: dict) -> None:
        self.codes, self.values = codes, values

    def __len__(self):
        return len(self.codes)

    def __iter__(self):
        return map(self.values.__getitem__, self.codes)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self.values[k] for k in self.codes[index])
        return self.values[self.codes[index]]

    def __reduce__(self):
        return tuple, (tuple(self),)

    def __eq__(self, other):
        if isinstance(other, (tuple, RowView)):
            return tuple(self) == tuple(other)
        return NotImplemented

    def __hash__(self):
        return hash(tuple(self))


def pack_rows(rows: dict[str, bytes]) -> bytes:
    index = []
    data = bytearray()
    for key, value in rows.items():
        index.append((key, len(data), len(value)))
        data.extend(value)
    header = pickle.dumps(index, protocol=5)
    return struct.pack("<I", len(header)) + header + data


def unpack_rows(data: memoryview) -> dict[str, memoryview]:
    offset = 4 + struct.unpack_from("<I", data)[0]
    return {key: data[offset + pos : offset + pos + size] for key, pos, size in pickle.loads(data[4:offset])}
