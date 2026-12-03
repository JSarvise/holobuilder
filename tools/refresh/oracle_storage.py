"""Worker-local chart index and storage for exact character board assemblies."""

from __future__ import annotations

import sys
from array import array
from collections import OrderedDict
from threading import Lock

from hbuilder.domain.board import BoardDigest, BoardNode, CharacterBoard, parse_effect_id


class BoardMemo:
    """LRU of ordered node indices. The immutable node catalogue belongs to this account.

    Values contain no board models, digests or recipient caches. Strings referenced by a
    key are charged in full even when several keys refer to the same string.
    """

    def __init__(self, budget=None):
        self.budget = int(35.2 * 2**20) if budget is None else budget
        self.used = 0
        self.entries: OrderedDict = OrderedDict()
        self.nodes: list[BoardNode] = []
        self.codes: dict = {}
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            hit = self.entries.get(key)
            if hit is not None:
                self.entries.move_to_end(key)
                return hit[0]
        return None

    def encode(self, key, rows):
        indices = array("I")
        with self.lock:
            for row in rows:
                name = row["node"]
                effects = tuple(row["effects"])
                mult = row["connect_multiplier"]
                node_key = (name, effects, mult)
                code = self.codes.get(node_key)
                if code is None:
                    node = BoardNode(name, tuple(parse_effect_id(e, branch=name[:1]) for e in effects), mult)
                    code = self.codes[node_key] = len(self.nodes)
                    self.nodes.append(node)
                indices.append(code)
            packed = indices.tobytes()
            if key not in self.entries:
                chr_id, bought, slots = key
                size = (
                    256
                    + sys.getsizeof(key)
                    + sys.getsizeof(chr_id)
                    + sys.getsizeof(bought)
                    + sum(map(sys.getsizeof, bought))
                    + sys.getsizeof(slots)
                    + sum(sys.getsizeof(p) + sum(map(sys.getsizeof, p)) for p in slots)
                    + sys.getsizeof(packed)
                )
                if size <= self.budget:
                    while self.used + size > self.budget:
                        self.used -= self.entries.popitem(last=False)[1][1]
                    self.entries[key] = (packed, size)
                    self.used += size
            return packed

    def assemble(self, name, packed):
        indices = memoryview(packed).cast("I")
        board = CharacterBoard(name, tuple(map(self.nodes.__getitem__, indices)))
        return board, BoardDigest(board)
