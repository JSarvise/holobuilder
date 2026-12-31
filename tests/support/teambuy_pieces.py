"""The pieces of a team purchase one by one (`teambuy_pieces.c`), for a test to hold each against a reference.

The arms and teams are those of the kernel's own binding (`tools/web/kernel/teambuy.py`)."""

from __future__ import annotations

import ctypes as C
import functools
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

import numpy as np

HERE = Path(__file__).resolve().parent
KERNEL = HERE.parents[1] / "tools" / "web" / "kernel"
if str(KERNEL) not in sys.path:
    sys.path.insert(0, str(KERNEL))

import cbuild  # noqa: E402
import teambuy as tb  # noqa: E402

SOURCE = HERE / "teambuy_pieces.c"
LIBRARY = cbuild.library(KERNEL, "teambuy_pieces")
I, F, D, P = C.c_int, C.c_float, C.c_double, C.c_void_p


class Greens(NamedTuple):
    """A green arm's purchases in the order an entry counts them: each one's points, units, generation nodes (a
    bit each, as marked), worth and nodes (a bit each, by the arm's order)."""

    points: np.ndarray
    units: np.ndarray
    held: np.ndarray
    value: np.ndarray
    nodes: np.ndarray


class Prices(NamedTuple):
    """`unit`: of a green unit; `part`: how much of the song bonus counts, 0 to 1; `power`, `bonus`: where their
    logarithms are taken."""

    unit: float
    part: float
    power: float
    bonus: float


class Points(NamedTuple):
    """A purchase under given cards and cooldown nodes: the plan, the prices it was found at, and per board the
    sets of generation nodes it was let hold last, a bit each."""

    plan: tb.Plan
    prices: Prices
    sets: np.ndarray


@functools.cache
def load() -> C.CDLL:
    lib = C.CDLL(str(cbuild.build(SOURCE, LIBRARY, "pieces of the team purchase")))
    for name, answer, asked in (
        ("rate", None, [P, F]),
        ("arm", I, [P, I, I, I, P, P]),
        ("green", I, [P, I, I, *[P] * 5]),
        ("assign", None, [I, I, *[P] * 4]),
        ("board", F, [P, I, P, P, P, I]),
        ("points", D, [P, P, P, P, I, P, P]),
    ):
        call = getattr(lib, f"hd_piece_{name}")
        call.restype, call.argtypes = answer, asked
    return lib


def arm_table(
    arm: tb.Arm, root: int, own: int, count: int = 0, rate: float | None = None
) -> tuple[np.ndarray, np.ndarray | None]:
    """The arm's worth at no more than 0, 1, … `arm.top` points with `count` counted nodes (`-1e30`: no purchase),
    and the second amount of each of those purchases (None: the arm has none, or has counted nodes). `rate`: what a
    unit of the second amount is worth, from this call on."""
    lib = load()
    if rate is not None:
        lib.hd_piece_rate(arm.handle, rate)
    if not 0 <= count <= arm.counts:
        raise ValueError(f"{count} counted nodes of {arm.counts}")
    value, second = np.zeros(arm.top + 1, np.float32), np.full(arm.top + 1, np.nan, np.float32)
    lib.hd_piece_arm(arm.handle, root, own, count, value.ctypes.data, second.ctypes.data)
    return value, None if np.isnan(second[0]) else second


def green_list(arm: tb.Green, root: int) -> Greens:
    """Every purchase of the green arm under the root's class: `arm.nodes(root, entry)` is `nodes[entry]`."""
    room = 1024
    points, units, held = (np.zeros(room, np.int32) for _ in range(3))
    value, nodes = np.zeros(room, np.float32), np.zeros(room, np.uint32)
    out = points, units, held, value, nodes
    n = load().hd_piece_green(arm.handle, root, room, *(a.ctypes.data for a in out))
    assert n <= room
    return Greens(*(a[:n] for a in out))


def assign(worth: np.ndarray, stock: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
    """The class of each slot (row of `worth`; class 0 has no end) in the best deal of `stock` cards of each class
    (column), and what one more card of each class is worth."""
    worth, held = np.ascontiguousarray(worth, np.float64), np.ascontiguousarray(stock, np.int32)
    slots, classes = worth.shape
    if slots > tb.SLOTS or classes > tb.CLASSES or len(held) != classes:
        raise ValueError(f"{slots} slots, {classes} classes")
    to, price = np.zeros(slots, np.int32), np.zeros(classes)
    arrays = worth, held, to, price
    load().hd_piece_assign(slots, classes, *(a.ctypes.data for a in arrays))
    return to, price


def _counts(counts: Sequence[int]) -> np.ndarray:
    out = np.zeros(tb.BOARDS, np.int32)
    out[: len(counts)] = counts
    return out


def board_worth(
    team: tb.Team, board: int, cards: Sequence[int], counts: Sequence[int], prices: Prices, sets: int = 255
) -> float:
    """The best split of the board's points at the prices, in single precision. `cards`: the class in its root and
    in the blue, yellow and red arms' sockets; `counts`: the cooldown nodes of every board; `sets`: the sets of
    generation nodes it may hold, a bit each."""
    cls, k, z = np.array(cards, np.int32), _counts(counts), np.array(prices, float)
    arrays = (a.ctypes.data for a in (cls, k, z))
    return float(load().hd_piece_board(C.byref(team), board, *arrays, sets))


def points(
    team: tb.Team,
    cards: Sequence[Sequence[int]],
    counts: Sequence[int],
    prices: Prices,
    *,
    whole: bool = False,
) -> Points | None:
    """The purchase under those cards (per board, `board_worth`'s) and cooldown nodes, from those prices; None: no
    purchase. `whole`: the part of the song bonus that counts is looked for as well, instead of taken as given."""
    cls = np.zeros((tb.BOARDS, 4), np.int32)
    cls[: len(cards)] = cards
    k, z, sets, plan = _counts(counts), np.array(prices, float), np.zeros(tb.BOARDS, np.uint8), tb.Plan()
    given = (a.ctypes.data for a in (cls, k, z))
    value = load().hd_piece_points(C.byref(team), *given, whole, C.byref(plan), sets.ctypes.data)
    return Points(plan, Prices(*z.tolist()), sets[: team.nb]) if value > 0 else None
