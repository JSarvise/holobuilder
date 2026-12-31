"""Read a Challenge Live chart's thresholds and percentiles from its completed run law."""

from __future__ import annotations

import ctypes
import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from hbuilder.domain import song_distribution as sd


def _atoms(dist, base: int):
    if hasattr(dist, "_handle"):
        n = len(dist)
        keys = (ctypes.c_int64 * n)()
        prob = (ctypes.c_double * n)()
        dist._lib.hd_law_copy(dist._handle, keys, prob)
        scores = np.ctypeslib.as_array(keys)
        mass = np.ctypeslib.as_array(prob)
    else:
        scores = np.fromiter(dist, dtype=np.int64)
        mass = np.fromiter((p for _, p in dist.items()), dtype=np.float64)
    order = np.argsort(scores)
    return scores[order] + base, mass[order]


def _clamp(scores, mass, low: int, high: int, top: float):
    if low == high:
        scores = np.array([high])
        mass = np.array([np.cumsum(mass)[-1]])
    else:
        start = int(scores.searchsorted(low, side="right"))
        end = int(scores.searchsorted(high))
        if start:
            scores[start - 1] = low
            mass[start - 1] = np.cumsum(mass[:start])[-1]
        if end < len(mass):
            scores[end] = high
            mass[end] = np.cumsum(mass[end:])[-1]
        scores, mass = scores[max(0, start - 1) : end + 1], mass[max(0, start - 1) : end + 1]

    has_top = scores[-1] == high
    have = float(mass[-1]) if has_top else 0.0
    if top > have:
        need = top - have
        for i in range(len(mass) - 1 - int(has_top), -1, -1):
            take = min(need, float(mass[i]))
            mass[i] -= take
            need -= take
            if need <= 0.0:
                break
        corrected = top - max(need, 0.0)
        if has_top:
            mass[-1] = corrected
        else:
            scores, mass = np.append(scores, high), np.append(mass, corrected)
    elif top < have:
        mass[-1] = top
        if len(mass) == 1:
            scores, mass = np.insert(scores, 0, high - 1), np.insert(mass, 0, have - top)
        else:
            mass[-2] += have - top
    return scores, mass


def _tails(probs: list[float], starts) -> dict[int, float]:
    """`{i: math.fsum(probs[i:])}` of each of `starts`, each value added once: what a tail adds up to
    exactly goes on to the next one as the few floats that hold it (`fsum` rounds the exact sum, and
    its rounding error is another exact sum). One that is no finite number has no rest."""
    out: dict[int, float] = {}
    held: list[float] = []
    end = len(probs)
    for i in sorted(set(starts), reverse=True):
        left = probs[i:end] + held
        held, end = [], i
        while part := math.fsum(left):
            held.append(part)
            if not math.isfinite(part):
                break
            left.append(-part)
        out[i] = held[0] if held else 0.0
    return out


def project(final, width: int, targets: Sequence[int], near_targets: Sequence[float]) -> dict:
    _, base, dist, low, high, top = final
    scores, mass = _atoms(dist, base)
    if width > 1:
        scores, mass = _clamp(scores, mass, base + low, base + high, top)
    acc = np.cumsum(mass)
    out: dict[str, Any] = {
        "floor": int(scores[0]),
        "max": int(scores[-1]),
        "exact": width == 1,
        "bin_width": width,
    }
    for q in (10, 50, 90):
        i = acc.searchsorted(q / 100 - 1e-12)
        out[f"p{q}"] = int(scores[min(i, len(scores) - 1)])
    starts = scores.searchsorted(targets).tolist()
    tails = _tails(mass.tolist(), [0, *starts])
    out["reach"] = {t: 1.0 if i == 0 else tails[i] / tails[0] for t, i in zip(targets, starts, strict=True)}
    if near_targets:
        tail = np.append(np.cumsum(mass[::-1])[::-1], 0.0)
        out["near"] = tuple(
            min(1.0, float(tail[i]) / float(tail[0])) for i in scores.searchsorted(near_targets)
        )
    return out


def figures(team, chart, cfg, fig, ask, near_targets):
    sweep = sd._Sweep(
        tuple(team.members), team.leader, chart, cfg, fig["member_order"], fig["deck_power"], ask.cap
    )
    final, _, width = sweep.run()
    out = project(final, width, ask.targets, near_targets)
    peak = out.pop("max")
    out["verified"] = sweep.expected_total == fig["song_est"] and peak == fig["song_max"]
    return out
