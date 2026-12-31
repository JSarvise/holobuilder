"""ctypes binding for `teambuy.c`: a team's boards and Connect cards bought together from exact tables.

Web/recon side only: `tools/web/team_buy.py` fills the structures and reads the purchase. The kernel
proposes a plan; the exact scorer values it and `joint_plan.check` holds it to the request's rules.

    python tools/web/kernel/teambuy.py --build      # compile the shared library
"""

from __future__ import annotations

import ctypes as C
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "teambuy.c"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import cbuild  # noqa: E402

LIBRARY = cbuild.library(HERE, "teambuy")
# the most of each thing one purchase holds: boards, members (and sets of members a generation's green
# raises), classes of Connect card, sockets dealt together, points of a board or an arm (one less), members with
# cooldown nodes, boards with a yellow arm and steps of a generation's green (one less); and the units a board's
# green arm may ask for
BOARDS, GENS, CLASSES, SLOTS, POINTS, DIGITS, SINGERS, PLACES = 64, 5, 96, 96, 400, 5, 16, 37
MOST_UNITS = 255
ARMS = 3  # the arms beside the green one: blue, yellow, red
I, D, P = C.c_int, C.c_double, C.c_void_p


class Board(C.Structure):
    """One board: its points, its place in the vector of cooldown counts (-1: none), its arms, and per set of
    its generation nodes what each set of members gets."""

    _fields_ = [
        ("budget", I),
        ("digit", I),
        ("green", P),
        ("arm", P * ARMS),
        ("group", (D * GENS) * 8),
    ]


class Team(C.Structure):
    """What one purchase is made for (`teambuy.c` says what each field is)."""

    _fields_ = [
        ("nb", I),
        ("nc", I),
        ("ng", I),
        ("digits", I),
        ("units", I),
        ("armed", I),
        ("stock", I * CLASSES),
        ("p0", D),
        ("y0", D),
        ("cap", D),
        ("group0", D * GENS),
        ("group_cap", D),
        ("group_step", D),
        ("group_worth", D * GENS),
        ("s0", D),
        ("s1", D),
        ("w", P),
        ("slope", P),
        ("walk", P),
        ("moves", P),
        ("notes", I),
        ("unit", D),
        ("expected", I),
        ("actives", I),
        ("blue_of", I * GENS),
        ("lead_node", I),
        ("lead_rate", D),
        ("p_real", D),
        ("rate0", D * GENS),
        ("b", Board * BOARDS),
    ]


class Plan(C.Structure):
    """A purchase: per board the class of the root's card and of each arm's, its cooldown nodes, the points of
    each arm at most and the green purchase; and the product's logarithm with its three factors."""

    _fields_ = [
        ("cls", (I * (ARMS + 1)) * BOARDS),
        ("k", I * BOARDS),
        ("p", (I * (ARMS + 1)) * BOARDS),
        ("q", I * BOARDS),
        ("entry", I * BOARDS),
        ("value", D),
        ("power", D),
        ("bonus", D),
        ("skill", D),
    ]


class Unread(ValueError):
    """An arm or a purchase the tables do not hold."""


_lib: C.CDLL | None = None
# why the library cannot be had in this process, once building or loading it has failed
_failed: str | None = None


def build(force: bool = False) -> Path:
    """Compile the kernel if the library is missing or older than its source. RuntimeError when
    this tree has neither a library nor a way to make one."""
    if not SOURCE.is_file():
        if LIBRARY.is_file():
            return LIBRARY
        raise RuntimeError(f"{SOURCE.name} is not in this tree")
    try:
        return cbuild.build(SOURCE, LIBRARY, "team purchase", force)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{SOURCE.name} does not compile (gcc exit {exc.returncode})") from exc


def load() -> C.CDLL:
    """The loaded library, built on first use. RuntimeError when it cannot be built or loaded, or
    lays its structures out otherwise than this file; it is tried once a process."""
    global _lib, _failed
    if _failed is not None:
        raise RuntimeError(_failed)
    if _lib is None:
        try:
            lib = C.CDLL(str(build()))
            found = (I * 11)()
            lib.hd_buy_layout.restype = None
            lib.hd_buy_layout(found)
            sizes = [C.sizeof(s) for s in (Team, Plan, Board)]
            if list(found) != [*sizes, BOARDS, GENS, CLASSES, SLOTS, POINTS, DIGITS, SINGERS, PLACES]:
                raise RuntimeError(f"{SOURCE.name} and {Path(__file__).name} are of two versions")
        except (OSError, RuntimeError, AttributeError) as exc:
            _failed = str(exc)
            raise RuntimeError(_failed) from exc
        for name, answer, asked in (
            ("sweep", P, [I, P, P, P]),
            ("sweep_free", None, [P]),
            ("arm", P, [P, *[I] * 4, *[P] * 6]),
            ("arm_more", None, [P] * 4),
            ("arm_nodes", I, [P, *[I] * 4, P]),
            ("arm_free", None, [P]),
            ("green", P, [P, *[I] * 3, *[P] * 6]),
            ("green_nodes", C.c_uint32, [P, I, I]),
            ("green_free", None, [P]),
            ("team", D, [C.POINTER(Team), C.POINTER(Plan), D, P]),
        ):
            call = getattr(lib, f"hd_buy_{name}")
            call.restype, call.argtypes = answer, asked
        _lib = lib
    return _lib


def missing() -> str | None:
    """Why this process cannot buy a team's boards from tables, or None when it can."""
    try:
        load()
    except RuntimeError as exc:
        return str(exc)
    return None


class _Held:
    """Something the library made, given back with this object. `needs`: what it reads while it lives."""

    def __init__(self, handle: int | None, free: Callable[[int], None], needs: Any = None) -> None:
        if not handle:
            raise Unread("an arm with more nodes or purchases than the tables hold")
        self.handle, self._free, self._needs = handle, free, needs

    def __del__(self) -> None:
        if getattr(self, "handle", None):
            self._free(self.handle)


def _at(a: np.ndarray) -> int:
    return a.ctypes.data


def address(call: Any) -> int | None:
    """Where a function of a loaded library is, for the kernel to call it."""
    return C.cast(call, P).value


def _ints(a: Sequence[int] | np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(a, np.int32)


def _floats(a: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(a, np.float32)


def _within(classes: int, top: int) -> None:
    if not 0 < classes <= CLASSES or not 0 <= top < POINTS:
        raise Unread(f"an arm of {top} points for {classes} classes of card")


def _marks(a: Sequence[int] | np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(a, np.uint8)


class Sweep(_Held):
    """The shape of an arm: its nodes in order, the root first, per node its earlier neighbours
    (`prev[start[i]:start[i + 1]]`) and the position of its last one."""

    def __init__(self, start: np.ndarray, prev: np.ndarray, last: np.ndarray) -> None:
        lib = load()
        start, prev, last = _ints(start), _ints(prev), _ints(last)
        super().__init__(lib.hd_buy_sweep(len(last), _at(start), _at(prev), _at(last)), lib.hd_buy_sweep_free)
        self.nodes = len(last)


class Arm(_Held):
    """A blue, yellow or red arm: per node its points, its count (a cooldown node: 1), what it gives (`base`)
    and whether it must be bought (1) or cannot be (2); per class of card and node, what the card in the root
    (`root`) and in the arm's own socket (`own`, the node `socket`; -1: none) adds: nothing in an arm without that
    socket, nor in one where it cannot be bought. The root is bought, and is neither paid for nor counted. `top`:
    the most points."""

    def __init__(self, sweep: Sweep, top: int, socket: int, points, counts, base, root, own, must) -> None:
        lib = load()
        points, counts, must = _ints(points), _ints(counts), _marks(must)
        base, root, own = _floats(base), _floats(root), _floats(own)
        _within(len(root), top)
        self.sweep, self.top, self.counts, self.classes = sweep, top, int(counts.sum()), len(root)
        given = (points, counts, base, root, own, must)
        handle = lib.hd_buy_arm(sweep.handle, top, self.counts, len(root), socket, *map(_at, given))
        super().__init__(handle, lib.hd_buy_arm_free, sweep)

    def more(self, base, root, own) -> None:
        """A second amount per node, with its own two rows of cards: the leader's skill effect up, or an
        ACTIVE's activation rate."""
        given = tuple(map(_floats, (base, root, own)))
        load().hd_buy_arm_more(self.handle, *map(_at, given))

    def nodes(self, root: int, own: int, count: int, points: int) -> np.ndarray:
        """Whether each node is in the best purchase of at most `points` with `count` counted nodes, under the
        classes `root` and `own`."""
        out = np.zeros(self.sweep.nodes, np.uint8)
        there = 0 <= count <= self.counts and points >= 0 and {root, own} <= set(range(self.classes))
        if not there or load().hd_buy_arm_nodes(self.handle, root, own, count, points, _at(out)):
            raise Unread("a purchase the arm's table does not hold")
        return out


class Green(_Held):
    """The green arm: per node its points, its units of the scarce material, what it gives, the bit of a
    generation node (0: none) and whether it must be bought; per class of card what the root's adds."""

    def __init__(self, sweep: Sweep, top: int, points, units, base, root, mark, must) -> None:
        lib = load()
        points, units, mark, must = _ints(points), _ints(units), _marks(mark), _marks(must)
        base, root = _floats(base), _floats(root)
        _within(len(root), top)
        self.sweep, self.top, self.units = sweep, top, int(units.sum())
        if self.units > MOST_UNITS:
            raise Unread("a green arm of more units than the tables count")
        given = (points, units, base, root, mark, must)
        handle = lib.hd_buy_green(sweep.handle, top, self.units, len(root), *map(_at, given))
        super().__init__(handle, lib.hd_buy_green_free, sweep)

    def nodes(self, root: int, entry: int) -> int:
        """The nodes of one purchase of the table, a bit each."""
        held = load().hd_buy_green_nodes(self.handle, root, entry)
        if not held:
            raise Unread("a purchase the arm's list does not hold")
        return held


def buy(team: Team, power: float, counts: Sequence[int]) -> Plan | None:
    """The best purchase found for the team; None: none, or a team past what one holds. `power`: about what it comes to; `counts`: the cooldown
    nodes each board begins with. The team's arms are written while it runs: one call at a time holds them."""
    out, begin = Plan(), (I * BOARDS)(*counts)
    return out if load().hd_buy_team(C.byref(team), C.byref(out), power, begin) > 0 else None


if __name__ == "__main__":
    if sys.argv[1:] != ["--build"]:
        raise SystemExit(f"usage: {Path(__file__).name} --build")
    print(build(force=True))
