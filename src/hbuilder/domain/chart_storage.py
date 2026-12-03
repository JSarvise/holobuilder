"""Storage for chart libraries and the sparse chart selections sent to workers."""

from __future__ import annotations

import hashlib
import json
import pickle
import zlib
from collections.abc import Sequence
from typing import overload

from hbuilder.domain import board_image
from hbuilder.domain.song_chart import ChartLibrary, SongChart, charts_from_mapping


class ChartRows:
    """Index the original JSON and materialize just the charts requested by a song view."""

    def __init__(self, path, text=None, visit=None):
        self.path = path
        text = path.read_text(encoding="utf-8") if text is None else text
        self.rows: dict[str, bytes | memoryview] = {}
        image = board_image.active if visit is None else None
        key = image.key("chart-library", text.encode("utf8")) if image else b""
        if image is not None and (location := image.location(key)) and not image.check:
            self.rows.update(board_image.unpack_rows(image.view(location)))
            return
        decoder = json.JSONDecoder()

        def skip(pos):
            while pos < len(text) and text[pos].isspace():
                pos += 1
            return pos

        def take(pos, char):
            pos = skip(pos)
            if text[pos : pos + 1] != char:
                raise ValueError(f"{path}: expected {char!r} at {pos}")
            return skip(pos + 1)

        def mapping(pos, visit):
            pos = take(pos, "{")
            if text[pos : pos + 1] != "}":
                while True:
                    name, end = decoder.raw_decode(text, pos)
                    if not isinstance(name, str):
                        raise ValueError(f"{path}: expected object key at {pos}")
                    pos = skip(visit(name, take(end, ":")))
                    if text[pos : pos + 1] == "}":
                        break
                    pos = take(pos, ",")
            return take(pos, "}")

        def chart(key, start):
            row, end = decoder.raw_decode(text, start)
            if visit is None:
                self.rows[key] = zlib.compress(text[start:end].encode("utf-8"), 1)
            else:
                visit(key, row)
            return end

        found = False

        def root(key, start):
            nonlocal found
            if key == "charts":
                found_before = found
                found = True
                if found_before and visit is not None:
                    raise ValueError(f"{path}: duplicate charts object")
                self.rows.clear()
                return mapping(start, chart)
            return decoder.raw_decode(text, start)[1]

        if mapping(0, root) != len(text) or not found:
            raise ValueError(f"{path}: expected a chart library")

        if image is not None:
            packed = board_image.pack_rows(self.rows)
            location = image.location(key) or image.publish(key, packed)
            view = image.view(location)
            if image.check and view != packed:
                raise AssertionError("chart library bytes differ")
            self.rows = dict(board_image.unpack_rows(view))

    def get(self, music_id, difficulty):
        key = ChartLibrary.key(music_id, difficulty)
        packed = self.rows.get(key)
        if packed is None:
            return None
        row = json.loads(zlib.decompress(packed))
        return charts_from_mapping({"charts": {key: row}}, source=str(self.path)).charts[key]


class WorkerCharts(Sequence[SongChart]):
    """A worker expands the charts its context actually scores, in their original order."""

    def __init__(self, charts: Sequence[SongChart], folder: str | None = None):
        self._items: list[bytes | SongChart | tuple[int, int]] = [
            zlib.compress(pickle.dumps(chart, protocol=pickle.HIGHEST_PROTOCOL), 1) for chart in charts
        ]
        self.namespace = b""
        self.difficulty = ""
        self.location = None
        if folder is not None:
            image = board_image.Image(folder)
            try:
                blob = bytearray()
                for i, item in enumerate(self._items):
                    assert isinstance(item, bytes)
                    self._items[i] = (len(blob), len(item))
                    blob.extend(item)
                self.namespace = hashlib.sha256(blob).digest()
                difficulties = sorted({chart.difficulty for chart in charts})
                self.difficulty = ",".join(difficulties)
                key = image.key("context-charts", self.namespace)
                self.location = image.location(key) or image.publish(key, bytes(blob))
            finally:
                image.close()

    def __len__(self) -> int:
        return len(self._items)

    @overload
    def __getitem__(self, index: int) -> SongChart: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[SongChart, ...]: ...

    def __getitem__(self, index):
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        item = self._items[index]
        if isinstance(item, tuple):
            image = board_image.active
            if image is None or self.location is None:
                raise RuntimeError("missing worker chart image")
            pos, length = item
            view = image.view(self.location)[pos : pos + length]
            item = self._items[index] = pickle.loads(zlib.decompress(view))
        elif isinstance(item, bytes):
            item = self._items[index] = pickle.loads(zlib.decompress(item))
        return item
