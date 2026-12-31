"""ctypes binding for `cdvar.c` — the cooldown screen, compiled.

Web/recon side only: nothing under `src/hbuilder/` imports this. The domain exposes a seam
(`song.COOLDOWN_SCREEN_KERNEL`) and `enable()` injects `screen` into it, for this process and,
through the environment, for every worker it spawns. `screen(spec)` takes the dict
`song._cooldown_screen_spec` builds and returns one ESTIMATED total per variant (an order for
activation-frequency choices, never a served number), or None to make the caller score them
exactly.

    python tools/web/kernel/cdvar.py --build      # compile the shared library
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from refine_batch import RefineScores

    from hbuilder.domain.scoring_config import ScoringConfig
    from hbuilder.domain.song import FeverBonus, SongChart
    from hbuilder.domain.team import Team

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "cdvar.c"
if str(HERE) not in sys.path:  # loaded by file path in a worker too
    sys.path.insert(0, str(HERE))
import cbuild  # noqa: E402

LIBRARY = cbuild.library(HERE, "cdvar")
# the per-note `ceil`'s mean, added per note of a run
CEIL_BIAS = 0.5

_I32 = ctypes.POINTER(ctypes.c_int32)
_F64 = ctypes.POINTER(ctypes.c_double)
_U64 = ctypes.POINTER(ctypes.c_uint64)


class _PlainWalk(ctypes.Structure):
    _fields_ = [
        ("weights", _F64),
        ("base", _F64),
        ("extra", _U64),
        ("bits", _U64),
        ("fever", ctypes.POINTER(ctypes.c_uint8)),
        ("scale", ctypes.c_double),
        ("coefficient", ctypes.c_double),
        ("order", ctypes.c_int32 * 5),
    ]


def build(force: bool = False) -> Path:
    """Compile the kernel if the library is missing or older than its sources."""
    return cbuild.build(SOURCE, LIBRARY, "cooldown-screen", force)


_lib: ctypes.CDLL | None = None
_lock = threading.Lock()


def load() -> ctypes.CDLL:
    """The loaded library, built on first use. Raises if it cannot be built."""
    global _lib
    with _lock:
        if _lib is None:
            lib = ctypes.CDLL(str(build()))
            argtypes: list = [
                ctypes.c_int,
                _F64,
                _F64,
                ctypes.c_double,
                ctypes.c_double,
                ctypes.c_double,
                _F64,
                ctypes.c_int,
                ctypes.c_double,
                ctypes.c_int,
                _I32,
                _F64,
                ctypes.c_int,
                _I32,
                _F64,
                _I32,
                _F64,
                ctypes.c_int,
                _I32,
                _F64,
                ctypes.c_int,
                _I32,
                ctypes.c_int,
                _I32,
                ctypes.c_int,
                _F64,
                _F64,
                ctypes.POINTER(ctypes.c_uint8),
            ]
            # `hd_cdvar`: one term layout and one memo for every variant; `hd_cdvar_each`:
            # each variant's own layout, the reference the first is held to bit for bit
            lib.hd_cdvar.restype = ctypes.c_double
            lib.hd_cdvar.argtypes = argtypes
            lib.hd_cdvar_each.restype = ctypes.c_double
            lib.hd_cdvar_each.argtypes = argtypes
            if hasattr(lib, "hd_cdvar_lens"):
                lib.hd_cdvar_lens.restype = ctypes.c_double
                lib.hd_cdvar_lens.argtypes = [*argtypes, ctypes.POINTER(_PlainWalk)]
            if hasattr(lib, "hd_cdvar_planned"):
                # `hd_cdvar`'s arguments, the riders' count after their rates, and the plan
                lib.hd_cdvar_planned.restype = ctypes.c_double
                lib.hd_cdvar_planned.argtypes = [
                    *argtypes[:17],
                    ctypes.c_int,
                    *argtypes[17:],
                    ctypes.POINTER(ctypes.c_void_p),
                ]
                lib.hd_cdvar_plan_free.restype = None
                lib.hd_cdvar_plan_free.argtypes = [ctypes.c_void_p]
            if hasattr(lib, "hb_refine_prefix"):
                lib.hb_refine_prefix.restype = ctypes.c_int32
                lib.hb_refine_prefix.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_double,
                    ctypes.c_double,
                    _F64,
                    _U64,
                    _U64,
                    _F64,
                ]
            _lib = lib
    return _lib


# a chart's note times and the prefix sums of its note weights as C arrays, keyed by the
# identity of the tuples `song` hands (kept alive in the entry, so an id is never reused)
_chart_cache: dict[tuple[int, int], tuple] = {}


def _chart_arrays(times, note_weights):
    key = (id(times), id(note_weights))
    hit = _chart_cache.get(key)
    if hit is None or hit[0] is not times or hit[1] is not note_weights:
        prefix = [0.0]
        for w in note_weights:
            prefix.append(prefix[-1] + w)
        hit = (
            times,
            note_weights,
            (ctypes.c_double * len(times))(*times),
            (ctypes.c_double * len(prefix))(*prefix),
        )
        if len(_chart_cache) > 512:
            _chart_cache.clear()
        _chart_cache[key] = hit
    return hit[2], hit[3]


def _ints(values):
    return (ctypes.c_int32 * max(1, len(values)))(*values)


# the variants' cooldowns as a C array, keyed by the identity of the tuple `song` hands (one
# tuple for every chart a frequency-count chooser screens; held in the entry, so an id is never
# reused; a tuple never changes, so the array stays its copy). The kernel only reads it.
_cooldowns_cache: dict[int, tuple] = {}
_COOLDOWNS_HELD = 16


def _cooldowns(cd):
    if type(cd) is not tuple:
        return _doubles(cd)
    hit = _cooldowns_cache.get(id(cd))
    if hit is None or hit[0] is not cd:
        hit = (cd, _doubles(cd))
        if len(_cooldowns_cache) >= _COOLDOWNS_HELD:
            _cooldowns_cache.clear()
        _cooldowns_cache[id(cd)] = hit
    return hit[1]


def _doubles(values):
    return (ctypes.c_double * max(1, len(values)))(*values)


# The plans of the screen (`hd_cdvar_planned`) a thread holds, the latest first: the structures
# it met in more than one screen in a row (the rate cards of one plan, `joint_plan.couplings`).
PLANS_HELD = 2


class _Plan:
    """One `hd_cdvar_planned` record, freed with this object."""

    __slots__ = ("handle",)

    def __init__(self, handle: int) -> None:
        self.handle = handle

    def __del__(self) -> None:
        if _lib is not None and self.handle:
            _lib.hd_cdvar_plan_free(self.handle)
            self.handle = 0


class _Held(threading.local):
    def __init__(self) -> None:
        self.plans: list[tuple[tuple, _Plan]] = []
        self.last: tuple | None = None  # the structure of the last screen held in no plan


_held = _Held()


# the ints of a fixed term and of an ACTIVE in a spec, and those of the head each begins with
# (`song._cooldown_screen_spec`)
FIXED_INTS, ACTIVE_INTS, HEAD_INTS = 17, 10, 5


def _structure(spec: dict) -> tuple:
    """Every input of `spec` its walk's structure is a function of: the chart, the variants'
    cooldowns, each ACTIVE's lattice, where the terms stand and which riders there are. What a term
    pays and to whom (its head, rates, magnitudes, occupancies) is not in it, nor the orders allowed:
    the outcomes of a recipients tie share one structure."""
    ad = spec["active_d"]
    return (
        spec["times"],
        spec["note_weights"],
        spec["song_seconds"],
        spec["variants"],
        tuple(spec["cd"]),
        tuple(v for i, v in enumerate(spec["active_i"]) if i % ACTIVE_INTS >= HEAD_INTS),
        tuple(v for i, v in enumerate(ad) if i % 8 in (1, 2, 3)),
        tuple(v for i, v in enumerate(spec["fixed_i"]) if i % FIXED_INTS >= HEAD_INTS),
        tuple(spec["rider_host"]),
        tuple(q < 0.0 for q in spec["rider_q"]),
        tuple(spec["host_i"]),
        tuple(spec["host_d"]),
        tuple(spec["order"]),
        tuple(spec["costume"]),
    )


def screen(spec: dict) -> list[float] | None:
    """One estimated total per variant of `spec` (`song._cooldown_screen_spec`), or None when
    the kernel declines one of them (more terms than it holds).

    A spec whose structure (`_structure`) the thread met in the screen before it is recorded
    (`hd_cdvar_planned`), and a later one of that structure is screened from the record: the same
    doubles as `hd_cdvar`'s, with only the pool of each live set taken again."""
    lib = load()
    planned = getattr(lib, "hd_cdvar_planned", None)
    if planned is None:
        return _run(lib.hd_cdvar, spec)
    key = _structure(spec)
    held = _held
    for i, (seen, plan) in enumerate(held.plans):
        if seen == key:
            got = _run(planned, spec, plan=ctypes.c_void_p(plan.handle))
            if got is not _NO_PLAN:
                if i:
                    held.plans.insert(0, held.plans.pop(i))
                return got
            del held.plans[i]
            break
    if key != held.last:
        held.last = key
        return _run(lib.hd_cdvar, spec)
    held.last = None
    handle = ctypes.c_void_p()
    got = _run(planned, spec, plan=handle)
    if handle.value:
        held.plans.insert(0, (key, _Plan(handle.value)))
        del held.plans[PLANS_HELD:]
    return _run(lib.hd_cdvar, spec) if got is _NO_PLAN else got


def screen_each(spec: dict) -> list[float] | None:
    """`screen` with each variant's own term layout and memo (`hd_cdvar_each`): the same
    doubles, slower; what `screen` is tested against."""
    return _run(load().hd_cdvar_each, spec)


def screen_with_plain(
    spec: dict, cooldowns: Sequence[float], weights: tuple[float, ...], fever: FeverBonus | None
) -> tuple[float, tuple[int, ...], list[float]] | None:
    """Ordinary exact score and order, followed by the unchanged frequency estimates."""
    import notewalk

    fn = getattr(load(), "hd_cdvar_lens", None)
    if fn is None:
        return None
    _, w, base, extra, bits = notewalk._weights(weights)
    fever_args = (None, 0.0, 0.0) if fever is None else notewalk._fever_args(fever)
    plain = _PlainWalk(w, base, extra, bits, *fever_args)
    scores = _run(fn, spec, plain, cooldowns)
    if scores is None:
        return None
    return scores[-1], tuple(plain.order), scores[:-1]


screen.with_plain = screen_with_plain  # type: ignore[attr-defined]


def _lens_adapter():
    try:
        import lens_leaves

        lens_leaves.function()
        return lens_leaves
    except (AttributeError, ImportError, OSError, RuntimeError):
        return None


screen.lens_adapter = _lens_adapter  # type: ignore[attr-defined]


def _refinement(team: Team, charts: Sequence[SongChart], cfg: ScoringConfig) -> RefineScores | None:
    try:
        import score_batch
        from refine_batch import RefineScores

        score_batch.load()
    except (ImportError, OSError, RuntimeError):
        return None

    return RefineScores(team, charts, cfg)


screen.refinement = _refinement  # type: ignore[attr-defined]


# `_run`'s answer when a planned screen gives none (`hd_cdvar_planned` -1)
_NO_PLAN: list = []


def _run(fn, spec: dict, plain=None, cooldowns=(), plan=None):
    times, prefix = _chart_arrays(spec["times"], spec["note_weights"])
    count = spec["variants"] + (plain is not None)
    out = (ctypes.c_double * max(1, count))()
    rates = spec["score_rates"]
    riders = () if plan is None else (len(spec["rider_q"]),)
    status = fn(
        len(spec["times"]),
        times,
        prefix,
        spec["song_seconds"],
        spec["constant"],
        CEIL_BIAS,
        _doubles(rates),
        len(rates),
        spec["skill_effect_up"],
        len(spec["fixed_d"]) // 2,
        _ints(spec["fixed_i"]),
        _doubles(spec["fixed_d"]),
        len(spec["active_d"]) // 8,
        _ints(spec["active_i"]),
        _doubles(spec["active_d"]),
        _ints(spec["rider_host"]),
        _doubles(spec["rider_q"]),
        *riders,
        len(spec["host_d"]) // 10,
        _ints(spec["host_i"]),
        _doubles(spec["host_d"]),
        len(spec["order"]) // 2,
        _ints(spec["order"]),
        len(spec["costume"]),
        _ints(spec["costume"]),
        count,
        _cooldowns(spec["cd"]) if plain is None else _doubles((*spec["cd"], *cooldowns)),
        out,
        None
        if spec.get("allowed") is None
        else (ctypes.c_uint8 * 120)(*(1 if a else 0 for a in spec["allowed"])),
        *((ctypes.byref(plain),) if plain is not None else ()),
        *((ctypes.byref(plan),) if plan is not None else ()),
    )
    if plan is not None and status < 0.0:
        return _NO_PLAN
    values = list(out[:count])
    if any(math.isnan(v) for v in values):
        return None
    return values


def enable() -> bool:
    """Switch the compiled screen on for this process AND every worker it spawns (the
    module attribute here, `HBUILDER_COOLDOWN_SCREEN_KERNEL` for the children). False,
    having changed nothing, when it cannot be built: the variants are then scored exactly."""
    import os

    try:
        load()
    except Exception as exc:  # noqa: BLE001 - no compiler, a failed build
        print(f"cooldown-screen kernel unavailable ({exc!r}); variants are scored exactly", file=sys.stderr)
        return False
    from hbuilder.domain import song

    os.environ[song.COOLDOWN_SCREEN_KERNEL_ENV] = f"{Path(__file__).resolve()}:screen"
    song.COOLDOWN_SCREEN_KERNEL = screen
    return True


if __name__ == "__main__":
    print(build(force="--build" in sys.argv))
