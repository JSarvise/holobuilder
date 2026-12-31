"""ctypes binding for `teamscreen.c`: the team screen by the Max, and the board curves it reads.

Web/recon side only. `tools/web/board_curves.py` buys single boards with `arm` and `join`;
`tools/web/team_screen.py` fills a `World` with one chart's tables and searches it with `search`.
It proposes teams and nothing else: no number it computes is ever reported.

`teamscreen_ref.py` is the same arithmetic in Python, bit for bit; `test_teamscreen.py` compares
them.

    python tools/web/kernel/teamscreen.py --build      # compile the shared library
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from collections.abc import Sequence
from ctypes import POINTER, c_double, c_float, c_int, c_ulonglong, c_void_p
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "teamscreen.c"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import cbuild  # noqa: E402

LIBRARY = cbuild.library(HERE, "teamscreen")
NONE = -1e18  # a team the leader has no board for, a purchase no points reach
LEVELS = 4  # the cooldown nodes a member's board may hold: 0..3
TYPES, GENS = 8, 64  # the counters of a team's types and generations
NO_TYPE = TYPES - 1  # the type no card has: a gate on it never opens
CARD_GENS = 4  # the generations a card may belong to
# a gate's kinds; of whom a passive or an outfit raises, 0 is herself or every member
ALWAYS, OF_TYPE, OF_GENERATION, OF_LEADER = 0, 1, 2, 3


class Gate(ctypes.Structure):
    _fields_ = [("kind", c_int), ("value", c_int), ("count", c_int)]


class Card(ctypes.Structure):
    _fields_ = [
        ("chr", c_int),
        ("type", c_int),
        ("gen", c_int * CARD_GENS),
        ("stat", c_double * 3),
        ("active", Gate),
        ("rank", c_double),
        ("active_more", Gate),
        ("active_more_row", c_int),
        ("more_rank", c_double),
        ("special_more", Gate),
        ("special_more_row", c_int),
        ("passive_what", c_int),
        ("passive", c_double),
        ("passive_gate", Gate),
        ("to_kind", c_int),
        ("to_value", c_int),
        ("to_count", c_int),
        ("lift_gate", Gate),
        ("lift", c_double),
        ("outfit_what", c_int),
        ("outfit", c_double),
        ("outfit_kind", c_int),
        ("outfit_value", c_int),
        ("outfit_count", c_int),
        ("outfit_gate", Gate),
        ("rider", c_double),
        ("rider_gate", Gate),
        ("memory", c_double),
        ("power", c_double * LEVELS),
        ("bonus", c_double * LEVELS),
        ("kept_power", c_double * LEVELS),
        ("kept_bonus", c_double * LEVELS),
        ("must", c_int),
    ]


class Lead(ctypes.Structure):
    _fields_ = [
        ("power", c_double),
        ("rate", c_double * 3),
        ("skill", c_double),
        ("bonus", c_double),
        ("with_", c_int),
        ("level", c_int),
    ]


class Chance(ctypes.Structure):
    _fields_ = [
        ("base", c_double),
        ("own", c_double),
        ("led", c_double),
        ("raise_", c_double),
        ("raise_gate", Gate),
        ("raise_kind", c_int),
        ("raise_value", c_int),
        ("raise_count", c_int),
        ("cue_row", c_int),
        ("cue_raise", c_double),
        ("cue_gate", Gate),
    ]


class World(ctypes.Structure):
    pass  # its fields below: it points to another


World._fields_ = [
    ("notes", c_int),
    ("lanes", c_int),
    ("gens", c_int),
    ("apart", c_int),
    ("levels", c_int),
    ("cards", c_int),
    ("card", POINTER(Card)),
    ("weight", POINTER(c_float)),
    ("active", POINTER(c_float)),
    ("cue_from", POINTER(c_int)),
    ("cue_to", POINTER(c_int)),
    ("cue", POINTER(c_float)),
    ("group", POINTER(c_double)),
    ("flat", POINTER(c_double)),
    ("base", c_double),
    ("up", c_double),
    ("unit", c_double),
    ("bonus", c_double),
    ("cap", c_double),
    ("weight_sum", c_double),
    ("lead_from", POINTER(c_int)),
    ("lead", POINTER(Lead)),
    ("chance", POINTER(Chance)),
    ("checks", POINTER(c_int)),
    ("next", POINTER(World)),
    ("share", c_double),
    ("live", POINTER(c_double)),
    ("plus", c_double),
]


class Detail(ctypes.Structure):
    _fields_ = [
        ("score", c_double),
        ("power", c_double),
        ("walk", c_double),
        ("skill", c_double),
        ("bonus", c_double),
        ("option", c_int),
        ("keep", c_int),
        ("order", c_int * 5),
    ]


class Team(ctypes.Structure):
    _fields_ = [
        ("score", c_double),
        ("leader", c_int),
        ("member", c_int * 5),
        ("level", c_int * 5),
    ]


_lib: ctypes.CDLL | None = None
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
        return cbuild.build(SOURCE, LIBRARY, "team screen", force)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{SOURCE.name} does not compile (gcc exit {exc.returncode})") from exc


def load() -> ctypes.CDLL:
    """The loaded library, built on first use. RuntimeError when it cannot be built or loaded, or
    lays its structures out otherwise than this file; it is tried once a process."""
    global _lib, _failed
    if _failed is not None:
        raise RuntimeError(_failed)
    if _lib is None:
        try:
            lib = ctypes.CDLL(str(build()))
            sizes = (c_int * 6)()
            lib.hd_screen_layout.restype = None
            lib.hd_screen_layout(sizes)
            if list(sizes) != [ctypes.sizeof(s) for s in (Card, World, Lead, Detail, Team, Chance)]:
                raise RuntimeError(f"{SOURCE.name} and {Path(__file__).name} are of two versions")
        except (OSError, RuntimeError, AttributeError) as exc:
            _failed = str(exc)
            raise RuntimeError(_failed) from exc
        lib.hd_screen_eval.restype = c_int
        lib.hd_screen_eval.argtypes = [POINTER(World), c_int, c_void_p, c_void_p, c_void_p]
        lib.hd_screen_settled.restype = c_double
        lib.hd_screen_settled.argtypes = [POINTER(World), c_int, c_void_p, c_void_p]
        lib.hd_screen_search.restype = ctypes.c_long
        lib.hd_screen_search.argtypes = [
            POINTER(World),
            c_int,
            c_void_p,
            c_int,
            c_void_p,
            c_int,
            c_int,
            c_double,
            c_ulonglong,
            c_int,
            c_void_p,
            POINTER(c_int),
            c_void_p,
        ]
        lib.hd_board_arm.restype = c_int
        lib.hd_board_arm.argtypes = [c_int, *[c_void_p] * 6, c_int, *[c_void_p] * 3]
        lib.hd_board_join.restype = None
        lib.hd_board_join.argtypes = [c_int, *[c_void_p] * 4]
        _lib = lib
    return _lib


def missing() -> str | None:
    """Why this process has no team screen, or None when it has one."""
    try:
        load()
    except RuntimeError as exc:
        return str(exc)
    return None


Row = tuple[int, tuple[int, ...], tuple[int, ...]]  # (leader, members, their cooldown nodes)


def evaluate(world: World, rows: Sequence[Row]) -> tuple[list[float], Any]:
    """Each team's value (`NONE` when it has none) and its `Detail`."""
    flat = (c_int * (11 * len(rows)))(*(x for lead, m, k in rows for x in (lead, *m, *k)))
    values, details = (c_double * len(rows))(), (Detail * len(rows))()
    if load().hd_screen_eval(ctypes.byref(world), len(rows), flat, values, details):
        raise MemoryError("the team screen")
    return list(values), details


def settled(world: World, leader: int, members: Sequence[int]) -> tuple[float, tuple[int, ...]]:
    """The team's value at its best cooldown nodes, and those."""
    level = (c_int * 5)(*[world.levels // 2] * 5)
    value = load().hd_screen_settled(ctypes.byref(world), leader, (c_int * 5)(*members), level)
    return value, tuple(level)


def search(
    world: World,
    leaders: Sequence[int],
    pool: Sequence[int],
    *,
    starts: int,
    kicks: int,
    slack: float,
    seed: int,
    room: int,
    given: Sequence[Row] = (),
    stop: Any = None,
) -> tuple[list[tuple[float, int, tuple[int, ...], tuple[int, ...]]], int]:
    """The best teams found, `(value, leader, members, cooldown nodes)` best first, and how many
    were evaluated. `given`: teams it climbs from first. `stop`: a `c_int` that ends it early once
    it is set (the call leaves the interpreter free, so another thread may set it)."""
    top, held = (Team * room)(), c_int(min(len(given), room))
    for i, (leader, members, level) in enumerate(given[:room]):
        top[i] = Team(0.0, leader, (c_int * 5)(*members), (c_int * 5)(*level))
    evaluated = load().hd_screen_search(
        ctypes.byref(world),
        len(leaders),
        (c_int * max(1, len(leaders)))(*leaders),
        len(pool),
        (c_int * max(1, len(pool)))(*pool),
        starts,
        kicks,
        slack,
        seed,
        room,
        top,
        ctypes.byref(held),
        ctypes.byref(stop) if stop is not None else None,
    )
    if evaluated < 0:
        raise MemoryError("the team screen")
    return [(t.score, t.leader, tuple(t.member), tuple(t.level)) for t in top[: held.value]], evaluated


def main(argv: Sequence[str] | None = None) -> int:
    if "--build" in (sys.argv[1:] if argv is None else argv):
        print(build(force=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
