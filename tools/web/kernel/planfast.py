"""The constructive board planner's compiled core (`planfast.c`): the constructions of
`board_plan_fast.solve`, move for move.

`images(static, ...)` packs the planner's inputs into the two images the core reads -- the
catalog (each board's graph, points and material costs, names) and the request (each board's
view: node coefficients and flags, caps, wallet, Act level tables, depth) -- and `found(...)`
returns what the reference's constructions return: `[(objective, kind, {chr: {nodes, slots}})]`,
best first. With `trace`, the sequence of nodes put on and taken off the boards comes back too,
for comparing with the reference's own.
"""

from __future__ import annotations

import copy
import ctypes
import hashlib
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "planfast.c"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import cbuild  # noqa: E402

LIBRARY = cbuild.library(HERE, "planfast")
KINDS = ("owned", "priced", "bare", "warm", "moved", "rebuilt", "settled", "searched", "near")
DEPTHS = ("screen", "quick", "one", "plan")
MAX_FOUND = 24
OWNED, FIX0, FIX1, WORTHY, CD, PROB = 1, 2, 4, 8, 16, 32
FIRST, ACT_PATH = 128, 256
# the most nodes one board's view may hold, and the most currencies (the core's own limits)
MAX_NODES = 1024
MAX_CURRENCIES = 32

# a node's row in the request image (`HbNodeView`)
_NODE_VIEW = [
    ("node", "<u4"),
    ("flags", "<u4"),
    ("first", "<u4"),
    ("members", "<u4"),
    ("coefficient", "<f8"),
    ("rate", "<f8"),
]

_lib: ctypes.CDLL | None = None
# why the library cannot be had in this process, once building or loading it has failed
_failed: str | None = None


def build(force: bool = False) -> Path:
    """Compile the kernel if the library is missing or older than its source. RuntimeError when
    this tree has neither a library nor a way to make one: no source, no compiler, or a compile
    that fails."""
    if not SOURCE.is_file():
        if LIBRARY.is_file():
            return LIBRARY
        raise RuntimeError(f"{SOURCE.name} is not in this tree")
    try:
        return cbuild.build(SOURCE, LIBRARY, "board planner", force)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{SOURCE.name} does not compile (gcc exit {exc.returncode})") from exc


def load() -> ctypes.CDLL:
    """The loaded library, built on first use. RuntimeError when it cannot be built or loaded;
    it is tried once a process (no compiler is run again for every plan)."""
    global _lib, _failed
    if _failed is not None:
        raise RuntimeError(_failed)
    if _lib is None:
        try:
            lib = ctypes.CDLL(str(build()))
        except (OSError, RuntimeError) as exc:
            _failed = str(exc)
            raise RuntimeError(_failed) from exc
        lib.hb_plan_fast.restype = ctypes.c_int32
        lib.hb_plan_fast.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int32),
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_int32),
        ]
        _lib = lib
    return _lib


class Packed:
    """What every solve of one plan shares, packed once: the catalog image and the parts of the
    request that do not change (nodes, wallet, caps, memberships)."""

    def __init__(self, static: Any, wallet: dict | None, max_resets: int | None, team: set) -> None:
        self.cids = list(static.boards)
        self.currencies = list(static.currencies)
        if len(self.currencies) > MAX_CURRENCIES:
            raise ValueError("more currencies than the core holds")
        pool = bytearray()
        offsets: dict[str, int] = {}

        def name(text: str) -> int:
            at = offsets.get(text)
            if at is None:
                at = offsets[text] = len(pool)
                pool.extend(text.encode("utf-8") + b"\0")
            return at

        ncur = len(self.currencies)
        boards = bytearray()
        nodes = bytearray()
        neighbours: list[int] = []
        costs: list[int] = []
        views = []
        node_views = bytearray()
        memberships = bytearray()
        self.names: list[list[str]] = []
        self.first: list[int] = []
        total = 0
        n_members = 0
        members: list[tuple[str, str]] = []
        for cid in self.cids:
            s = static.boards[cid]
            names = list(s["nodes"])
            if len(names) > MAX_NODES:
                raise ValueError("a board with more nodes than the core holds")
            local = {n: k for k, n in enumerate(names)}
            first = total
            boards += struct.pack("<4I", name(cid), first, len(names), first + local[static.root])
            cds, probs = set(s["cds"]), s["probs"]
            owned, fix0, fix1, worthy = s["owned"], s["fix0"], s["fix1"], s["worthy"]
            initial, paths = s.get("first", ()), s.get("paths", ())
            coef, pts, mats, adj, capn = s["coef"], s["pts"], s["mats"], s["adj"], s["capn"]
            for n in names:
                linked = adj[n]
                nodes += struct.pack(
                    "<4IiI", name(n), len(neighbours), len(linked), len(costs), int(pts[n]), 0
                )
                neighbours.extend(first + local[m] for m in linked)
                paid = mats[n]
                costs.extend(int(paid.get(cur, 0)) for cur in self.currencies)
                flags = (
                    (OWNED if n in owned else 0)
                    | (FIX0 if n in fix0 else 0)
                    | (FIX1 if n in fix1 else 0)
                    | (WORTHY if n in worthy else 0)
                    | (CD if n in cds else 0)
                    | (PROB if n in probs else 0)
                    | (FIRST if n in initial else 0)
                    | (ACT_PATH if n in paths else 0)
                )
                terms = capn.get(n) or ()
                node_views += struct.pack(
                    "<4I2d",
                    first + local[n],
                    flags,
                    n_members,
                    len(terms),
                    float(coef.get(n, 0.0)),
                    float(probs.get(n, 0.0)),
                )
                for index, amount in terms:
                    memberships += struct.pack("<2Id", int(index), 0, float(amount))
                n_members += len(terms)
                if terms:
                    members.append((cid, n))
            views.append((len(self.names), first, len(names), 1 if cid in team else 0, int(s["budget"])))
            self.names.append(names)
            self.first.append(first)
            total += len(names)
        self.total = total
        self.views = views
        currencies = b"".join(struct.pack("<I", name(cur)) for cur in self.currencies)
        while len(pool) % 8:
            pool.append(0)
        parts = [
            bytes(boards),
            bytes(nodes),
            struct.pack(f"<{len(neighbours)}I", *neighbours),
            struct.pack(f"<{len(costs)}i", *costs),
            currencies,
            bytes(pool),
        ]
        counts = [len(self.cids), total, len(neighbours), len(costs), ncur, len(pool)]
        body, spans = _layout(96, parts, counts)
        generation = hashlib.sha256(body).digest()
        self.generation = generation
        self.catalog = struct.pack("<4I32s", 0x31434248, 1, 96 + len(body), 0, generation) + spans + body
        self.infinite = wallet is None
        self.wallet = struct.pack(f"<{ncur}q", *(int((wallet or {}).get(cur, 0)) for cur in self.currencies))
        self.caps = b"".join(struct.pack("<2d", float(slope), float(cap)) for slope, cap in static.caps)
        self.n_caps = len(static.caps)
        self.node_views = bytes(node_views)
        self.memberships = bytes(memberships)
        self.n_members = n_members
        self.member_nodes = members
        self.max_resets = -1 if max_resets is None else int(max_resets)
        self.local = [{n: k for k, n in enumerate(names)} for names in self.names]

    def revalued(self, static: Any, without: tuple[str, str] | None = None) -> Packed:
        """These inputs with the values of `static`: the same boards, nodes, prices and capped
        terms' nodes, other coefficients, slopes and amounts. `without` (`(chr, node)`): a node that
        board may not hold."""
        import numpy as np  # noqa: PLC0415

        new = copy.copy(self)
        view = np.frombuffer(self.node_views, dtype=_NODE_VIEW).copy()
        coef: list[float] = []
        for cid, names in zip(self.cids, self.names):
            mine = static.boards[cid]["coef"]
            coef.extend(mine.get(n, 0.0) for n in names)
        view["coefficient"] = coef
        always = (view["members"] > 0) | ((view["flags"] & (CD | PROB)) != 0)
        view["flags"] &= ~np.uint32(WORTHY)
        view["flags"] |= np.where(always | (view["coefficient"] > 1e-9), np.uint32(WORTHY), np.uint32(0))
        if without is not None:
            b = self.cids.index(without[0])
            view["flags"][self.first[b] + self.local[b][without[1]]] |= FIX0
        new.node_views = view.tobytes()
        memberships = bytearray()
        for cid, n in self.member_nodes:
            for index, amount in static.boards[cid]["capn"][n]:
                memberships += struct.pack("<2Id", int(index), 0, float(amount))
        if len(memberships) != len(self.memberships):
            raise ValueError("other nodes in the capped terms")
        new.memberships = bytes(memberships)
        new.caps = b"".join(struct.pack("<2d", float(slope), float(cap)) for slope, cap in static.caps)
        if len(new.caps) != len(self.caps):
            raise ValueError("other capped terms")
        return new

    def request(self, act_tables: dict | None, depth: str) -> bytes:
        """The request image of one solve: the depth and each member board's Act level table."""
        levels = bytearray()
        views = bytearray()
        n_levels = 0
        for cid, (board, first, count, team, budget) in zip(self.cids, self.views):
            table = (act_tables or {}).get(cid) or {}
            views += struct.pack("<4Ii3I", board, first, count, team, budget, n_levels, len(table), 0)
            for (k, rate), value in table.items():
                levels += struct.pack("<iI2d", int(k), 0, float(rate), float(value))
            n_levels += len(table)
        parts = [bytes(views), self.node_views, self.wallet, self.caps, self.memberships, bytes(levels)]
        counts = [len(self.cids), self.total, len(self.currencies), self.n_caps, self.n_members, n_levels]
        body, spans = _layout(104, parts, counts)
        head = struct.pack(
            "<4I32siI",
            0x31504248,
            1,
            104 + len(body),
            DEPTHS.index(depth),
            self.generation,
            self.max_resets,
            0,
        )
        return head + spans + body


def _layout(header: int, parts: list[bytes], counts: list[int]) -> tuple[bytes, bytes]:
    """`(the parts one after another, each on an 8-byte boundary; their spans (offset, count))`
    for an image whose header is `header` bytes (the spans included)."""
    body = bytearray()
    spans = bytearray()
    for part, count in zip(parts, counts):
        while (header + len(body)) % 8:
            body.append(0)
        spans += struct.pack("<2I", header + len(body), count)
        body += part
    while (header + len(body)) % 8:
        body.append(0)
    return bytes(body), bytes(spans)


def found(
    packed: Packed,
    act_tables: dict | None,
    depth: str,
    warm: dict | None,
    *,
    reprice: bool = True,
    relocate: bool = True,
    rebuild: bool = True,
    settle: bool = True,
    tries: int = 0,
    seed: int = 1,
    trace: list | None = None,
) -> list[tuple[float, str, dict]] | None:
    """The reference's constructions for one solve, best first; None when the core declines
    the inputs (the caller then uses the reference). `tries`, `seed`: the best plan bought again in
    part (`board_plan_fast._Model.search`). `trace` (a list) receives
    `(chr, sign, nodes)` for every put, in order."""
    lib = load()
    request = packed.request(act_tables, depth)
    warm_nodes = warm_boards = None
    if warm is not None:
        marks = bytearray(packed.total)
        named = bytearray(len(packed.cids))
        for b, cid in enumerate(packed.cids):
            if cid not in warm:
                continue
            named[b] = 1
            local, first = packed.local[b], packed.first[b]
            for n in warm[cid]["nodes"]:
                k = local.get(n)
                if k is not None:
                    marks[first + k] = 1
        warm_nodes, warm_boards = bytes(marks), bytes(named)
    out_sel = ctypes.create_string_buffer(MAX_FOUND * max(packed.total, 1))
    out_value = (ctypes.c_double * MAX_FOUND)()
    out_kind = (ctypes.c_int32 * MAX_FOUND)()
    cap = 4_000_000 if trace is not None else 0
    buffer = (ctypes.c_int32 * cap)() if cap else None
    used = ctypes.c_int32(0)
    flags = (1 if reprice else 0) | (2 if relocate else 0) | (4 if rebuild else 0) | (8 if settle else 0)
    n = lib.hb_plan_fast(
        packed.catalog,
        request,
        warm_nodes,
        warm_boards,
        1 if packed.infinite else 0,
        flags,
        tries,
        seed,
        out_sel,
        out_value,
        out_kind,
        MAX_FOUND,
        buffer,
        cap,
        ctypes.byref(used),
    )
    if n < 0:
        return None
    if trace is not None and buffer is not None:
        if used.value < 0:
            raise RuntimeError("the planner's trace does not fit its buffer")
        at = 0
        while at < used.value:
            b, sign, count = buffer[at], buffer[at + 1], buffer[at + 2]
            names = packed.names[b]
            trace.append((packed.cids[b], sign, tuple(names[k] for k in buffer[at + 3 : at + 3 + count])))
            at += 3 + count
    raw = out_sel.raw
    answer = []
    for i in range(n):
        base = i * packed.total
        board = {}
        for b, cid in enumerate(packed.cids):
            names, first = packed.names[b], packed.first[b]
            chunk = raw[base + first : base + first + len(names)]
            board[cid] = {"nodes": sorted(names[k] for k, held in enumerate(chunk) if held), "slots": {}}
        answer.append((float(out_value[i]), KINDS[out_kind[i]], board))
    return answer
