"""The per-song scorer: what a team scores on one chart, as an absolute run score.

A second scoring entry point, never a parameter on `scoring.score_card_set` (that would
add a per-song term for every caller). `scoring.py` ranks with no song-length term:
`CalcScore` divides by `NotesPerfectCoefficientSum`, so length cancels. This module needs
a time axis, because three things do not cancel:

1. `LiveScoreMusicCoefficient = 1 + (Music.liveScoreCoefficientPermil/1000) x
   (difficultyLevel - 5)`, 0.968 .. 1.200 over the real charts, times the chart's own
   factor `MusicDifficultyChart.scoreCoefficientPermyriadMultiply / 10000` (x1 on most
   charts; `SongChart.music_coefficient`).
2. SPECIAL fire times are written into the chart (channel `#mmm0B`, one cue per deck
   slot, five on every real chart): not probabilistic, not uniformly spread.
3. A SPECIAL Score UP is a `ScoreUpBoostSkillEffect` (`scoring._score_up_implements_boost`):
   it multiplies the ACTIVE maximum and is worth nothing where no ACTIVE is live.

The premise is full-perfect play (LIFE never leaves 1000, every note PERFECT), or the
AUTO column (`cfg.song_auto`). What remains random is the ACTIVE activation roll, whose
exact expectation is taken (`_ratio_at`). The whole model is in `docs/score-model.md`.

Entry points: `score_song` (`score_card_set`'s positional signature, so a solver need not
know which it calls), `score_song_detailed` (with the slot order and the deck power),
`overall_power_for`, `timeline`, and `load_charts` / `ChartLibrary` (defined, with the
chart data types, in `song_chart` and re-exported here).

The model reproduces a fully recorded run (801,087 on `m0001` easy) within the five-run
scatter, and rejects the alternative "SPECIAL adds" reading at +4.4 standard errors.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
import operator
import os
import sys
from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from hbuilder.domain import targets
from hbuilder.domain.card import Card, EffectTarget, SlotRider
from hbuilder.domain.collection import _f32, member_power_up
from hbuilder.domain.gates import (
    ResolvedSkill,
    leader_gate_key,
    resolve_card_set_gates,
    resolve_leader_costume_skills,
)
from hbuilder.domain.schema import STAT_NAMES

# `scoring.py`'s own arithmetic, imported rather than re-implemented, so the
# per-song scorer and the ranking scorer cannot drift apart (a rename fails at
# import time).
#
# This must be `_board_bonus`, not the narrower `_board_score_rate`, which reads
# only `cfg.board_score_bonus`: `_board_bonus` dispatches to `cfg.board` and
# returns all three board channels (`test_song_board_skill_effect_up.py`).
from hbuilder.domain.scoring import (
    _FIXED_TARGET,
    STAT_NAMES_BY_EFFECT_TYPE,
    LeaderScore,
    ScoringError,
    _active_score_boost,
    _as_rate,
    _board_bonus,
    _bucket_entry,
    _effective_magnitude,
    _effective_stat_sum,
    _fold_activation_rate_up,
    _is_score_up_effect,
    _pool_for,
    _resolve_skill,
    _score_up_implements_boost,
    _score_up_pool,
    _support_targets,
    active_magnitude_by_card,
    deck_screen_unit_score,
    leader_activation_rate,
    passive_activation_rate_outcomes,
    score_with_breakdown,
    with_passive_activation_rates,
)
from hbuilder.domain.scoring_config import (
    ScoringConfig,
)

# The chart data types and chart loading live in `song_chart`; re-exported here so
# `song.X` keeps working for every importer and stays a module global for the hot code.
from hbuilder.domain.song_chart import _CHARTS_SCHEMA as _CHARTS_SCHEMA
from hbuilder.domain.song_chart import DEFAULT_FEVER_WINDOW as DEFAULT_FEVER_WINDOW
from hbuilder.domain.song_chart import DEFAULT_PLATFORM as DEFAULT_PLATFORM
from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT as FEVER_BONUS_COEFFICIENT
from hbuilder.domain.song_chart import FLICK_MOBILE_PERMIL as FLICK_MOBILE_PERMIL
from hbuilder.domain.song_chart import HIDDEN_POINT_PERMIL as HIDDEN_POINT_PERMIL
from hbuilder.domain.song_chart import LIVE_COMBO_TIERS as LIVE_COMBO_TIERS
from hbuilder.domain.song_chart import PLATFORMS as PLATFORMS
from hbuilder.domain.song_chart import SCORE_COEFFICIENT as SCORE_COEFFICIENT
from hbuilder.domain.song_chart import SPECIAL_CUE_COUNT as SPECIAL_CUE_COUNT
from hbuilder.domain.song_chart import ChartLibrary as ChartLibrary
from hbuilder.domain.song_chart import ChartNote as ChartNote
from hbuilder.domain.song_chart import SongChart as SongChart
from hbuilder.domain.song_chart import SongError as SongError
from hbuilder.domain.song_chart import SongScore as SongScore
from hbuilder.domain.song_chart import _chart_note as _chart_note
from hbuilder.domain.song_chart import charts_from_mapping as charts_from_mapping
from hbuilder.domain.song_chart import load_charts as load_charts
from hbuilder.domain.unknown import is_known

if TYPE_CHECKING:
    from hbuilder.domain.board import BoardModel

__all__ = [
    "ChartNote",
    "HIDDEN_POINT_PERMIL",
    "LIVE_COMBO_TIERS",
    "LeaderScore",
    "SCORE_COEFFICIENT",
    "SPECIAL_CUE_COUNT",
    "SongChart",
    "SongError",
    "SongScore",
    "ChartLibrary",
    "charts_from_mapping",
    "load_charts",
    "OverallPower",
    "PreparedChartOutcome",
    "cast_power_up",
    "overall_power_for",
    "prepare_chart_outcomes",
    "song_overall_power",
    "score_song",
    "score_song_detailed",
]


# ---------------------------------------------------------------------------
# The timeline
# ---------------------------------------------------------------------------
#
# A `_Term` is one effect placed on the time axis: the same `(bucket, magnitude,
# occupancy)` triple `scoring._bucket_entry` builds (family weight, override gate
# and `state != "applied"` zeroing shared), with the run-average occupancy replaced
# by an instantaneous one, plus the windows it is live in:
#
#   ACTIVE   `p` while a window is open, `0` otherwise, where `p` is the
#            activation probability — so the per-instant `E[max]` is an exact
#            expectation (see `_ratio_at`), not a sample.
#   SPECIAL  `1.0` inside its cue window. Deterministic: the chart says when.
#   PASSIVE  `1.0` for the whole run.
#   COSTUME  `1.0` for the whole run.


@dataclass(frozen=True, slots=True)
class _Term:
    bucket: str
    magnitude: float
    occupancy: float
    # Whether this term joins `B` (the boost maximum) or the ratio maximum.
    # `scoring._score_up_implements_boost`'s decision for a Score UP; always
    # `True` for a `score_support`.
    is_boost: bool
    # `None` = live for the whole run. `()` = never live (gate not met / data
    # missing). Otherwise the ACTIVE cooldown lattice's windows.
    windows: tuple[tuple[float, float], ...] | None
    # For a SPECIAL slot: the member's index in `members`, and the effect's
    # duration. Its window is `[cue[slot_of[member]], cue + duration)`, so it is
    # the one term whose liveness depends on the slot order. `None` otherwise.
    special_member: int | None
    special_duration: float
    # `scoring._score_up_pool`'s per-member targeting: the card that owns a ratio
    # term, and for a `score_support` `None` when it is team-wide or the resolved
    # recipient set when it is count-targeted.
    owner: str | None = None
    targets: frozenset[str] | None = None
    # An ACTIVE term's activation probability, kept apart: the tier's base and the
    # rate it was raised by (`team_rate_up` + the board's Act.Prob), so a SPECIAL
    # rider can raise it further on the checks it covers (`_rider_terms`).
    active_base: float | None = None
    active_rate: float = 0.0
    # A rider term's coverage, per SPECIAL slot: the `[start, end)` seconds it is
    # live for when its host sits in that slot, or `None` (not live there).
    slot_cover: tuple[tuple[float, float] | None, ...] | None = None
    # A rider term's ACTIVE term (its index among the terms): two riders of one ACTIVE
    # term live at one note cover the same check, and only the stronger counts
    # (`_strongest_riders`)
    rider_base: int | None = None
    active_boost: float = 0.0


def _active_windows(
    resolved: ResolvedSkill, cfg: ScoringConfig, song_seconds: float
) -> tuple[tuple[float, float], ...]:
    """Every window an ACTIVE skill can open, on its cooldown lattice.

    The clock starts at measure 0 of the beatmap, not at the first note, so check `k`
    sits at `k * interval` for `k = 1, 2, ...` (no check at `t = 0`).

    The Holomem Board shortens a cooldown by dividing (`interval / (1 + reduction)`),
    keyed by holomem, as `scoring._active_occupancy` does; that function returns a run
    average with the lattice collapsed, so the expression is restated here. Duration
    never reaches the cooldown in the real data, so a window cannot overlap the next
    check of the same skill.

    The window end is not clamped to `song_seconds` (unlike the display in
    `tools/refresh/chart_timeline.py`): windows are half-open `[start, end)`, so
    clamping would push the song's last note, the one with the highest combo
    multiplier, out of a window that covers it."""
    return _lattice_windows(*_active_lattice(resolved, cfg), song_seconds)


def _active_lattice(resolved: ResolvedSkill, cfg: ScoringConfig) -> tuple[float, float]:
    """`(interval, duration)` of an ACTIVE's cooldown lattice (`_active_windows`): no chart
    moves either."""
    # the board's Act.CD nodes (`uptime_for`) add to the hand-supplied reduction, as
    # in `scoring._active_occupancy`, so the two scorers agree on the interval
    board_cooldown = cfg.board.uptime_for(resolved.member)[1] if cfg.board is not None else 0.0
    reduction = cfg.active_cooldown_reduction.get(resolved.member, 0.0) + board_cooldown
    interval = float(resolved.skill.interval) / (1.0 + reduction)  # type: ignore[arg-type]
    duration = float(resolved.skill.duration)  # type: ignore[arg-type]
    return interval, duration


# `(interval, duration, song_seconds) -> the windows`, one tuple OBJECT per
# lattice: a search asks for the same few lattices millions of times, and the
# shared object lets `_window_note_ranges` key on identity.
_lattice_windows_cache: dict[tuple[float, float, float], tuple] = {}


def _lattice_windows(
    interval: float, duration: float, song_seconds: float
) -> tuple[tuple[float, float], ...]:
    key = (interval, duration, song_seconds)
    hit = _lattice_windows_cache.get(key)
    if hit is None:
        windows: list[tuple[float, float]] = []
        k = 1
        while k * interval <= song_seconds:
            start = k * interval
            windows.append((start, start + duration))
            k += 1
        if len(_lattice_windows_cache) > 65536:
            _lattice_windows_cache.clear()
        hit = tuple(windows)
        _lattice_windows_cache[key] = hit
    return hit


# `(times, windows) -> ((low, high), ...)`: the half-open note-INDEX range each
# window covers on one chart — the per-(skill lattice, song) table. Keyed by
# the identity of both tuples, each kept alive in the entry so a recycled
# `id()` cannot serve another chart's or another lattice's ranges.
_window_note_ranges_cache: dict[tuple[int, int], tuple] = {}


def _window_note_ranges(
    times: tuple[float, ...], windows: tuple[tuple[float, float], ...]
) -> tuple[tuple[int, int], ...]:
    key = (id(times), id(windows))
    hit = _window_note_ranges_cache.get(key)
    if hit is None or hit[0] is not times or hit[1] is not windows:
        if len(_window_note_ranges_cache) > 65536:
            _window_note_ranges_cache.clear()
        hit = (
            times,
            windows,
            tuple((bisect_left(times, start), bisect_left(times, end)) for start, end in windows),
        )
        _window_note_ranges_cache[key] = hit
    return hit[2]


def _term_for(
    resolved: ResolvedSkill,
    cfg: ScoringConfig,
    team_rate_up: float,
    state: str,
    song_seconds: float,
    member_index: int | None,
    targets: frozenset[str] | None = None,
) -> _Term:
    """One resolved Score UP or Score Support, placed on the time axis."""
    weight = cfg.family_weights[resolved.family]
    # The fourth field, `ActiveTerm`'s `exclusive`, is discarded on purpose: it is
    # the run-average path's corpus-level licence to sum the SPECIAL bucket. Here
    # the actual cue times are on the axis, so on the 0.64 % of cue pairs a long
    # SPECIAL can bridge, the overlap is seen and the maximum taken (`_ratio_at`
    # emits `exclusive=False` for every term).
    bucket, magnitude, _run_average_occupancy, _interval, _corpus_exclusive = _bucket_entry(
        resolved, cfg, team_rate_up, weight, state
    )
    is_boost = _pool_for(resolved) == "support" or _score_up_implements_boost(resolved)
    if state != "applied":
        # `_bucket_entry` already zeroed the magnitude; the occupancy is zeroed too,
        # or the zero term would still consume the `E[max]` walk's remaining
        # probability and let a gate that did not fire suppress a skill that did.
        return _Term(bucket, 0.0, 0.0, is_boost, (), None, 0.0, resolved.card_id, targets)

    kind = resolved.skill.kind
    if kind == "ACTIVE":
        # the board's activation-rate (Act.Prob) term joins the proc chance, as in
        # `scoring._active_occupancy` (`apply(base_prob, team_rate_up + board_rate)`)
        board_rate = cfg.board.uptime_for(resolved.member)[0] if cfg.board is not None else 0.0
        base_probability = cfg.probability_tiers[resolved.skill.probability_tier]
        probability = cfg.activation_rate_model.apply(base_probability, team_rate_up + board_rate)
        # `active_all_fire` is the CEILING: every active triggers. Lift the proc
        # chance to a full 1.0 — but never BELOW a rate-boosted probability the
        # model already put over 1.0, so the ceiling can't dip under the estimate.
        if cfg.active_all_fire:
            probability = max(1.0, probability)
        return _Term(
            bucket,
            magnitude,
            probability,
            is_boost,
            _active_windows(resolved, cfg, song_seconds),
            None,
            0.0,
            resolved.card_id,
            targets,
            None if cfg.active_all_fire else base_probability,
            team_rate_up + board_rate,
            active_boost=_active_score_boost(resolved, cfg),
        )
    if kind == "SPECIAL":
        if member_index is None:
            raise ScoringError(
                "a SPECIAL slot must belong to one of the five members — its "
                "window is a deck slot's chart cue, and the leader has no slot",
                card_id=resolved.card_id,
                slot_kind=kind,
            )
        # Occupancy 1.0, not the run-average `scoring._special_occupancy`: the chart
        # states the fire time, so on a concrete song a SPECIAL is certain.
        return _Term(
            bucket,
            magnitude,
            1.0,
            is_boost,
            None,
            member_index,
            float(resolved.skill.duration),  # type: ignore[arg-type]
            resolved.card_id,
            targets,
        )
    # PASSIVE and COSTUME: live for the whole run.
    return _Term(bucket, magnitude, 1.0, is_boost, None, None, 0.0, resolved.card_id, targets)


def _combo_split(
    resolved: ResolvedSkill,
    cfg: ScoringConfig,
    term: _Term,
    times: tuple[float, ...],
    cues: tuple[float, ...],
) -> list[_Term]:
    """A term whose override is COMBO-gated ("With a Combo of 40 or more, Score UP 100 %"),
    split by what the chart's own combo has reached (the notes before the moment, full-combo
    premise): the override's magnitude there, the base elsewhere. `gates` resolves the
    override once from the static `run_state.combo` (100), which would grant it from the
    start, so the combo is re-read here. AUTO keeps the static premise (the combo never
    accumulates there).

    An ACTIVE is split by window, read at each check: the value snapshots at the check, as
    the game's effect is registered then. The two parts never share a note (a skill's windows
    do not overlap). A SPECIAL is split by cue, read at the cue as its riders are
    (`_rider_gate_at`): two terms of the same member, each live only in the slots whose cue
    it holds (`slot_cover`), so one slot order keeps exactly one of them."""
    if term.special_member is not None:
        rule = _combo_override(resolved, cfg) if term.slot_cover is None and cues else None
        if rule is None:
            return [term]
        return [
            dataclasses.replace(
                term, magnitude=_combo_term_magnitude(resolved, cfg, percent), slot_cover=cover
            )
            for percent, cover in _combo_cue_groups(rule, cues, term.special_duration, times)
        ]
    rule = _combo_override(resolved, cfg) if term.windows else None
    if rule is None:
        return [term]
    return [
        dataclasses.replace(term, magnitude=_combo_term_magnitude(resolved, cfg, percent), windows=windows)
        for percent, windows in _combo_window_groups(rule, term.windows or (), times)
    ]


def _combo_reached(condition: Any, combo: int) -> bool:
    """Whether a COMBO gate holds with `combo` notes behind the moment it is read."""
    return combo <= condition.count if condition.operator == "lte" else combo >= condition.count


def _combo_window_groups(
    rule: tuple[float, float, Any], windows: tuple[tuple[float, float], ...], times: tuple[float, ...]
) -> list[tuple[float, tuple[tuple[float, float], ...]]]:
    """Group activation windows by the skill percentage that applies when each starts."""
    high, base, condition = rule
    hit = tuple(w for w in windows if _combo_reached(condition, bisect_left(times, w[0])))
    miss = tuple(w for w in windows if not _combo_reached(condition, bisect_left(times, w[0])))
    return [(mag, group) for mag, group in ((high, hit), (base, miss)) if group]


def _combo_cue_groups(
    rule: tuple[float, float, Any], cues: tuple[float, ...], duration: float, times: tuple[float, ...]
) -> list[tuple[float, tuple[tuple[float, float] | None, ...]]]:
    """A SPECIAL's `[cue, cue + duration)` per slot, grouped by the skill percentage the
    combo at each cue gives: `(magnitude, per-slot span or None)`, the override's first,
    a group only when some slot holds it."""
    high, base, condition = rule
    reached = [_combo_reached(condition, bisect_left(times, cue)) for cue in cues]
    spans = [(cue, cue + duration) for cue in cues]
    hit = tuple(span if r else None for span, r in zip(spans, reached, strict=True))
    miss = tuple(None if r else span for span, r in zip(spans, reached, strict=True))
    return [(mag, cover) for mag, cover in ((high, hit), (base, miss)) if any(s is not None for s in cover)]


def _combo_override(resolved: ResolvedSkill, cfg: ScoringConfig) -> tuple[float, float, Any] | None:
    """`(high, base, its condition)` of an ACTIVE or a SPECIAL whose override is COMBO-gated,
    as `_combo_split` splits it: the percentages the checks or cues reached and missed take
    (`_combo_term_magnitude` weighs them). The run's static gate plays no part, so a base of
    0 % still takes the override where the chart's combo reaches it. None for any other
    skill, or under AUTO / a no-combo premise."""
    override = resolved.skill.override
    condition = getattr(override, "condition", None)
    if (
        cfg.song_auto
        or cfg.run_state.combo <= 0  # a premise of no combo at all, as AUTO
        or resolved.skill.kind not in ("ACTIVE", "SPECIAL")
        or getattr(condition, "kind", None) != "run_state"
        or condition.target != "combo"  # type: ignore[union-attr]
        or not is_known(override.magnitude)  # type: ignore[attr-defined]
    ):
        return None
    base, high = (
        float(resolved.skill.magnitude),  # type: ignore[arg-type]
        max(float(override.magnitude), float(resolved.skill.magnitude)),  # type: ignore[attr-defined, arg-type]
    )
    if high == base:
        return None
    return high, base, condition


def _combo_term_magnitude(resolved: ResolvedSkill, cfg: ScoringConfig, percent: float) -> float:
    """A combo-gated term's magnitude at `percent`, as `scoring._bucket_entry` weighs an
    applied skill's (`weight * _magnitude_rate`)."""
    return cfg.family_weights[resolved.family] * _as_rate(percent)


def _rider_gate_at(resolved: ResolvedSkill, combo: int, cfg: ScoringConfig) -> bool:
    """Whether a SPECIAL's rider fires at a cue reached with `combo` notes behind
    it: a COMBO gate against the chart's own count there (full-combo premise), any
    other gate as resolved for the run (`gates`, the static run state). AUTO, or a
    premise of no combo at all, keeps the static gate for a combo gate too: the combo
    never accumulates there, as `_combo_split` reads a combo-gated override."""
    kind, count = _rider_gate(resolved, cfg)
    if kind == "lte":
        return combo <= count
    if kind == "gte":
        return combo >= count
    return kind == "on"


def _rider_gate(resolved: ResolvedSkill, cfg: ScoringConfig) -> tuple[str, Any]:
    """A SPECIAL rider's gate as no chart moves it: `("lte" | "gte", count)` for a COMBO gate
    read at each cue (`_rider_gate_at`), else `("on" | "off", None)` as resolved for the run."""
    condition = resolved.skill.rider.condition  # type: ignore[attr-defined]
    if (
        getattr(condition, "kind", None) == "run_state"
        and condition.target == "combo"
        and not cfg.song_auto
        and cfg.run_state.combo > 0
    ):
        return ("lte" if condition.operator == "lte" else "gte"), condition.count
    return ("on" if resolved.rider_gate is None or resolved.rider_gate.fired else "off"), None


def _rider_terms(
    normal_resolved,
    member_index_by_id: Mapping[str, int],
    member_terms: list[_Term],
    cfg: ScoringConfig,
    chart: SongChart,
    times: tuple[float, ...],
) -> list[_Term]:
    """The SPECIAL activation-rate riders, on the time axis.

    About 30 cards' SPECIAL carries a second in-run effect,
    `live_active_skill_activation_probability_up_permil_up` (350-550 permil), live for the
    SPECIAL's own duration. Every ACTIVE check in that window rolls
    `trunc(base x (1 + (maxACTIVE + maxSPECIAL + extra)/1000))`: the rider is
    `maxSPECIAL`, deck-wide (it raises every member's ACTIVE) and a maximum (two live
    riders do not stack). The run-average path folds it time-averaged
    (`scoring._fold_rider_activation_rate_up`); on a chart the cue times are known.

    A boosted check is the same roll with `p'` for `p`. Each becomes one extra term:
    the ACTIVE term's bucket, magnitude and owner, occupancy `q = (p' - p)/(1 - p)`,
    live on that window only when the rider's host sits in a slot whose SPECIAL window
    holds the check. In `E[max]` two terms of one magnitude and bucket with `p` and `q`
    are exactly one term with `1 - (1-p)(1-q) = p'`, so this is exact, and slot-dependent
    like a SPECIAL (`special_member` = the host). One term per (ACTIVE, host, k-th
    covered window), since a term's coverage is one range per slot.

    Two riders live on one check do not combine: the game rolls the check with the larger
    (`maxSPECIAL`), so each rider term names its ACTIVE term (`rider_base`) and only the
    strongest live one counts (`_strongest_riders`, `_dominated_riders`). SPECIAL windows
    rarely overlap (about 0.64 % of cue pairs)."""
    out: list[_Term] = []
    for member, rate, spans in _rider_hosts(normal_resolved, member_index_by_id, cfg, chart, times):
        for base, term in enumerate(member_terms):
            if term.active_base is None or not term.windows or term.occupancy <= 0.0:
                continue
            boosted = cfg.activation_rate_model.apply(term.active_base, term.active_rate + rate)
            if term.occupancy >= 1.0 or boosted <= term.occupancy:
                continue
            q = (boosted - term.occupancy) / (1.0 - term.occupancy)
            per_slot = [
                [w for w in term.windows if span is not None and span[0] <= w[0] < span[1]] for span in spans
            ]
            for k in range(max(len(ws) for ws in per_slot)):
                out.append(
                    _Term(
                        term.bucket,
                        term.magnitude,
                        q,
                        term.is_boost,
                        None,
                        member,
                        0.0,
                        term.owner,
                        term.targets,
                        slot_cover=tuple(ws[k] if k < len(ws) else None for ws in per_slot),
                        rider_base=base,
                        active_boost=term.active_boost,
                    )
                )
    return out


def _strongest_riders(live: list[_Term]) -> list[_Term]:
    """`live` with only the strongest SPECIAL rider of each ACTIVE term: the game rolls a
    check at `base x (1 + rate + the LARGEST live rider)` (`CalcActivationProbabilityPermil`
    takes the SPECIALs' maximum). Two rider terms of one ACTIVE term live at one note cover
    the same check, since an ACTIVE's windows never overlap. Ties keep the first."""
    best: dict[int, _Term] = {}
    riders = 0
    for t in live:
        if t.rider_base is None:
            continue
        riders += 1
        held = best.get(t.rider_base)
        if held is None or t.occupancy > held.occupancy:
            best[t.rider_base] = t
    if len(best) == riders:
        return live
    keep = {id(t) for t in best.values()}
    return [t for t in live if t.rider_base is None or id(t) in keep]


def _dominated_riders(terms: list[_Term], slot_of_member: Mapping[int, int]) -> set[int]:
    """The bits of the rider terms another rider of the same ACTIVE term outranks on the same
    window, in one fixed slot order (`slot_of_member`: member index -> slot): there each
    rider term covers one window, and only the strongest rider counts on its check."""
    best: dict[tuple, int] = {}
    live: list[int] = []
    for bit, t in enumerate(terms):
        if t.rider_base is None or t.slot_cover is None or t.occupancy <= 0.0:
            continue
        slot = slot_of_member[t.special_member]  # type: ignore[index]
        span = t.slot_cover[slot] if slot < len(t.slot_cover) else None
        if span is None:
            continue
        live.append(bit)
        key = (t.rider_base, span)
        if key not in best or t.occupancy > terms[best[key]].occupancy:
            best[key] = bit
    keep = set(best.values())
    return {bit for bit in live if bit not in keep}


def _riders_share_a_check(terms: list[_Term]) -> bool:
    """Whether two riders of one ACTIVE term, on different hosts, can cover the same window
    in some slot order (the compiled walk knows no `_strongest_riders`, so such a team is
    walked in Python)."""
    by_base: dict[int, list[_Term]] = {}
    for t in terms:
        if t.rider_base is not None and t.slot_cover is not None:
            by_base.setdefault(t.rider_base, []).append(t)
    for ts in by_base.values():
        for i, a in enumerate(ts):
            for b in ts[i + 1 :]:
                if a.special_member == b.special_member:
                    continue
                for sa, wa in enumerate(a.slot_cover or ()):
                    if wa is not None and any(
                        sb != sa and wb == wa for sb, wb in enumerate(b.slot_cover or ())
                    ):
                        return True
    return False


def _rider_hosts(
    normal_resolved,
    member_index_by_id: Mapping[str, int],
    cfg: ScoringConfig,
    chart: SongChart,
    times: tuple[float, ...],
) -> list[tuple[int, float, list]]:
    """`(host member index, rider rate, [(start, end) or None per cue])` of every SPECIAL
    activation-rate rider that can fire: its SPECIAL ungated, its own gate read at each
    cue (`_rider_gate_at`). The k-th span is live when the host sits in slot k. Shared by
    the scorer (`_rider_terms`) and the timeline, so both say the same about when a
    rider raises the chance."""
    out = []
    for host in _rider_host_skills(normal_resolved):
        duration = float(host.skill.duration)  # type: ignore[arg-type]
        spans = [
            (cue, cue + duration) if _rider_gate_at(host, bisect_left(times, cue), cfg) else None
            for cue in chart.special_cues
        ]
        rider_rate = _as_rate(float(host.skill.rider.magnitude))  # type: ignore[attr-defined]
        out.append((member_index_by_id[host.card_id], rider_rate, spans))
    return out


def _rider_host_skills(normal_resolved) -> list[ResolvedSkill]:
    """The SPECIALs whose activation-rate rider can fire (`_rider_hosts`), in skill order."""
    hosts = []
    for resolved in normal_resolved:
        rider = resolved.skill.rider
        if (
            resolved.skill.kind != "SPECIAL"
            or not isinstance(rider, SlotRider)
            or rider.family != "activation_rate_up"
            or not is_known(rider.magnitude)
            or not is_known(rider.condition)
            or not is_known(resolved.skill.duration)
        ):
            continue
        if resolved.gate is not None and not resolved.gate.fired:
            continue  # the SPECIAL itself is gated off
        hosts.append(resolved)
    return hosts


def _ratio_at(
    live_ratio: list[_Term],
    live_boost: list[_Term],
    cfg: ScoringConfig,
    skill_effect_up: float = 0.0,
) -> float:
    """`SkillScoreUpRatio` at one instant, through `scoring._score_up_pool`.

    The whole per-song model is this one substitution: `_score_up_pool` is handed the
    same `(bucket, magnitude, occupancy)` triples the ranking scorer builds, with
    `occupancy` meaning "is this effect live at this tick, and with what probability"
    instead of "what fraction of the run is it live". Everything downstream (both
    `E[max]` calls, the `B` multiplier, the SPECIAL collapse) is `scoring.py`'s.

    This is exact, not a simulation: at an instant each live ACTIVE is an independent
    Bernoulli(p) and `ExpectedMaximumActiveSkill` computes `E[max]` exactly, and the
    score is linear in the ratio, so summing per-note expectations gives the exact
    expectation of the run total (modulo the per-note `ceil`).

    `skill_effect_up` is the Holomem Board's `SkillEffectUpPermilUp`, in the slot
    `CalcScoreUpRatio` puts it: inside the `(1 + SkillEffectUpPermilUp/1000 + B)`
    parenthesis that multiplies the ACTIVE pool, never a summand of the combined rate.

    `exclusive` is `False` on every term: the caller has already filtered
    `live_ratio`/`live_boost` to the effects live at this instant, so the ordinary walk
    takes the true maximum (two SPECIALs live together give the bigger one), where
    `exclusive=True` would sum them."""
    # `interval` is 0 on every term: the per-song scorer runs under the default
    # `max` combiner, which ignores it; 0 keeps the 5-tuple `_score_up_pool` unpacks.
    return _score_up_pool(
        [(term.bucket, term.magnitude, term.occupancy, 0, False) for term in live_ratio],
        [(term.bucket, term.magnitude, term.occupancy, 0, False) for term in live_boost],
        cfg,
        skill_effect_up,
        [term.owner for term in live_ratio],
        [term.targets for term in live_boost],
        {term.owner: term.active_boost for term in live_ratio if term.active_boost and term.owner},
    )


# ---------------------------------------------------------------------------
# Deck power for the ABSOLUTE path
# ---------------------------------------------------------------------------


def overall_power_for(members: tuple[Card, ...], leader: Card, cfg: ScoringConfig) -> OverallPower:
    """The deck screen's own **Overall Power** for one (leader, members) pair —
    the right `deck_power` for an ABSOLUTE per-song score.

    `score_song_detailed`'s default is `stat_sum + board_power`, the modelled stat pool.
    Overall Power also carries the two account scalars (Memory Bonus and Member
    Power-Up) and the float32-ceiling stat block; it is the quantity the game multiplies,
    and this delegates to the scorer that matches the server bit-exact.

    It is a function of the leader (her board power and leader-scoped stat effects), so
    pass it per leader, not as a scalar computed for the first one:

        score_song_detailed(members, leaders, chart, cfg,
                            deck_power=lambda ldr: overall_power_for(members, ldr, cfg))

    The song-less figure (the deck screen with no song chosen), as an `OverallPower`
    that also carries the per-member Member Power-Up bases, so `score_song_detailed` can
    raise it to the song's own Overall Power (`song_overall_power`)."""
    from hbuilder.domain.team import Team

    breakdown = score_with_breakdown(Team(leader=leader, members=members), cfg)
    account = getattr(cfg, "account", None)
    return OverallPower(
        deck_screen_unit_score(breakdown).overall_power,
        power_up_bases=breakdown.power_up_bases,
        member_ids=tuple(card.id for card in members),
        power_up_permyriad=None if account is None else account.power_up_permyriad,
    )


def overall_power_board_key(members: tuple[Card, ...], leader: Card, board: BoardModel) -> tuple:
    """Everything of `board` that `overall_power_for(members, leader, cfg)` reads through
    `cfg.board`: two boards with the same key give the team the same `OverallPower`.

    The team scorer reaches the board three ways. Each skill's uptime reads
    `board.uptime_for` of its own holomem (a member's, or the leader's for an outfit skill).
    The Holomem Board line of Overall Power is `board.power_bonus_for(members, leader's
    holomem)`, and each member's Member Power-Up base adds that member's own
    `power_bonus_for`. The board's score bonus and its skill-effect-up enter the score
    rates only, never Overall Power, so they are not part of the key.

    A team is scored on one board per singer context, and those boards often differ only
    in nodes that pay on the song (a singer's own song-score nodes): with this key the
    contexts whose boards agree on the power share one Overall Power."""
    holomem = leader.member
    return (
        tuple(board.uptime_for(card.member) for card in (*members, leader)),
        tuple(board.power_bonus_for((card,), holomem) for card in members),
        board.power_bonus_for(members, holomem),
        # the leader's team-wide activation rate (R-064) moves every member's uptime
        board.leader_activation_rate(holomem),
    )


@dataclass(frozen=True, slots=True)
class OverallPower:
    """A song-less Overall Power and each member's Member Power-Up base.

    `value` is the deck screen's Overall Power. The other fields let a song add
    its singer-conditional board power the way the deck screen does: that power
    joins each member's power-up base and the power-up's per-member ceilings are
    paid again (`cast_power_up`).

    A type of its own, not a float: a bare float carries no bases and would silently
    pay 0 extra Power-Up on a song whose singer holds a conditional stat node.
    `overall_power_for` builds the real one; `OverallPower.fixed` asks for a raw
    figure and declares no bases."""

    value: float
    power_up_bases: tuple[float, ...] | None = None
    member_ids: tuple[str, ...] = ()
    power_up_permyriad: int | None = None

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise TypeError(f"OverallPower.value must be a number, got {self.value!r}")
        object.__setattr__(self, "value", float(self.value))

    @classmethod
    def fixed(cls, value: float) -> OverallPower:
        """A fixed raw deck power with no Member Power-Up bases.

        `cast_power_up` pays 0 on it, so a song's singer-conditional board power
        adds only its own stat power. For tests and studies that score at a
        chosen power on purpose; a real team's power is `overall_power_for`."""
        return cls(value)

    def __float__(self) -> float:
        return self.value


def _not_overall_power(where: str, got: object) -> TypeError:
    """The error for a bare number (or anything else) where an `OverallPower` belongs."""
    return TypeError(
        f"{where} must be an OverallPower, got {type(got).__name__} {got!r}. Pass "
        f"overall_power_for(members, leader, cfg) for a team's deck screen Overall "
        f"Power, or OverallPower.fixed(value) for a fixed raw figure with no Member "
        f"Power-Up bases."
    )


def cast_power_up(
    power: OverallPower,
    members: Sequence[Card],
    leader_holomem: str | None,
    cfg: ScoringConfig,
    singers: Sequence[str],
) -> int:
    """The Member Power-Up a song's singer-conditional board power adds.

    The deck screen pays Member Power-Up per member over
    `MemberParameter + Outfit + Passive + Holomem Board`; on a song whose singer
    holds a conditional stat node (R-044/062/063), that node's power is part of
    the Holomem Board line, so it is part of the base too.
    `power` is an `OverallPower` (from `overall_power_for`) for the same
    members; an `OverallPower.fixed` carries no bases and gets 0, and anything
    that is not an `OverallPower` raises `TypeError`."""
    if not isinstance(power, OverallPower):
        raise _not_overall_power("cast_power_up's power", power)
    bases = power.power_up_bases
    permyriad = power.power_up_permyriad
    if not bases or permyriad is None or cfg.board is None or not singers:
        return 0
    base_by_id = dict(zip(power.member_ids, bases))
    if any(card.id not in base_by_id for card in members):
        return 0
    old: list[float] = []
    new: list[float] = []
    for card in members:
        base = base_by_id[card.id]
        old.append(base)
        new.append(base + cfg.board.conditional_stat_power_for((card,), leader_holomem, singers))
    if new == old:
        return 0
    return (member_power_up(new, permyriad) or 0) - (member_power_up(old, permyriad) or 0)


def song_overall_power(
    members: tuple[Card, ...],
    leader: Card,
    cfg: ScoringConfig,
    chart: SongChart | None,
) -> float:
    """The deck screen's Overall Power with `chart` chosen: the song-less figure
    plus the singers' conditional board power (one ceiling per (card, stat)
    with the unconditional rate) plus the Member Power-Up that power earns.
    The song-less figure for no chart or a chart with no credited cast."""
    power = overall_power_for(members, leader, cfg)
    singers = tuple(getattr(chart, "singers", None) or ()) if chart is not None else ()
    if cfg.board is None or not singers:
        return power.value
    holomem = leader.member
    cast = cfg.board.conditional_stat_power_for(members, holomem, singers)
    return power.value + cast + cast_power_up(power, members, holomem, cfg, singers)


# ---------------------------------------------------------------------------
# The entry point
# ---------------------------------------------------------------------------


def score_song(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    chart: SongChart,
    cfg: ScoringConfig,
    *,
    deck_power: OverallPower | Callable[[Card], OverallPower] | None = None,
    auto: bool | None = None,
) -> tuple[LeaderScore, ...]:
    """The per-song sibling of `scoring.score_card_set`, with the identical
    positional signature so a solver can call either without knowing which.

    Returns one `LeaderScore` per entry in `leaders` order, whose `total_score`
    is an **absolute predicted run score**, not a ranking quantity — the sum
    over the chart's notes of

        ceil( DeckPower
            x ScoreCoefficient                     # 2.300
            x LiveScoreMusicCoefficient            # chart
            / NotesPerfectCoefficientSum           # chart
            x JudgementCoefficient[PERFECT][type]  # full-perfect premise
            x (1 + ComboCoefficient)
            x (1 + SkillScoreUpRatio(t))           # <- the time axis
            x (1 + ScoreUpBonusRatioBySkillTree) )

    maximised over the 120 slot orders, which decide the chart cue that fires each
    member's SPECIAL (see `score_song_detailed`). The `ceil` is per note, as in
    `CalcScore`.

    `deck_power` defaults to the modelled stat pool `score_card_set` uses
    (`_effective_stat_sum`), not the game's deck power: for an absolute number pass
    the deck screen's Overall Power (`overall_power_for`, per leader). A bare number
    raises `TypeError`; a fixed raw figure is `OverallPower.fixed(value)`.

    Use `score_song_detailed` when the slot order matters to the caller."""
    return tuple(
        LeaderScore(leader_id=score.leader_id, total_score=score.total_score)
        for score in score_song_detailed(members, leaders, chart, cfg, deck_power=deck_power, auto=auto)
    )


def timeline(
    members: tuple[Card, ...],
    chart: SongChart,
    cfg: ScoringConfig,
    member_order: tuple[str, ...],
    leader: Card | None = None,
) -> dict:
    """When each of the five members' skills is actually live, on one axis.

    `leader`: the team's leader, whose board may raise every member's activation rate
    (`scoring.leader_activation_rate`, R-064) and who decides the members' leader gates
    ("When Gen 5 is the Leader"); None reads no leader term, and raises on a leader gate.

    Five lanes, the chart's own SPECIAL cues, and each ACTIVE's cooldown
    lattice.

    Everything is read off the functions `score_song` scores with (`_active_windows`,
    `chart.special_cues`, `_rider_hosts`), so the picture cannot disagree with the
    score. `member_order` is the slot order: lane `i` is the member the chart's `i`-th
    cue fires.

    Returns plain data. Times are seconds from measure 0, and windows are half-open
    `[start, end)`, unclamped, exactly as `_active_windows` produces them."""
    by_id = {card.id: card for card in members}
    # a tie of a PASSIVE Activation Rate UP goes to the earlier slot of `member_order`
    cfg = with_passive_activation_rates(tuple(by_id[cid] for cid in member_order), cfg, leader)
    gates = resolve_card_set_gates(members, cfg.run_state, leader)
    song_seconds = chart.notes[-1].time if chart.notes else 0.0
    times = _chart_times(chart)
    # each check's chance as the scorer rolls it: the ACTIVE term's own probability (the
    # team's and the board's Activation Rate UP folded in) and, inside a SPECIAL rider's
    # window, the boosted roll -- the same hosts, gates and spans `_rider_terms` scores
    normal = [r for cid in member_order for r in gates.normal_by_card_id.get(cid, ())]
    team_rate_up = _fold_activation_rate_up(tuple(normal), cfg) + leader_activation_rate(cfg, leader)
    active_rank = active_magnitude_by_card(normal)
    slot_of = {cid: slot for slot, cid in enumerate(member_order)}
    riders = _rider_hosts(normal, slot_of, cfg, chart, times)

    def chance_at(term: _Term, start: float) -> tuple[float, list[str]]:
        p = float(term.occupancy)
        if term.active_base is None or p >= 1.0:
            return p, []
        # the check rolls with the LARGEST live rider (two never combine)
        best, hosts = p, []
        for slot, rate, spans in riders:
            span = spans[slot] if slot < len(spans) else None
            if span is None or not span[0] <= start < span[1]:
                continue
            boosted = cfg.activation_rate_model.apply(term.active_base, term.active_rate + rate)
            if boosted > best:
                best, hosts = boosted, [by_id[member_order[slot]].member]
        return best, hosts

    lanes = []
    for slot, card_id in enumerate(member_order):
        card = by_id.get(card_id)
        if card is None:
            continue
        cue = chart.special_cues[slot] if slot < len(chart.special_cues) else None
        active: list[dict] = []
        special: list[dict] = []
        for resolved in gates.normal_by_card_id.get(card_id, ()):
            kind = resolved.skill.kind
            if kind not in ("ACTIVE", "SPECIAL"):
                continue
            _rate, state, _missing = _resolve_skill(resolved, cfg, team_rate_up)
            if _pool_for(resolved) == "support":
                state, _targets = _support_state(resolved, members, cfg, state, active_rank)
            magnitude = float(_effective_magnitude(resolved)) if state == "applied" else 0.0  # type: ignore[arg-type]
            if kind == "ACTIVE":
                term = _term_for(resolved, cfg, team_rate_up, state, song_seconds, slot)
                windows = _active_windows(resolved, cfg, song_seconds)
                rule = _combo_override(resolved, cfg) if term.windows else None
                by_start = {
                    start: mag
                    for mag, group in (_combo_window_groups(rule, windows, times) if rule else ())
                    for start, _ in group
                }
                for start, end in windows:
                    probability, rider_from = chance_at(term, start)
                    active.append(
                        {
                            "start": start,
                            "end": end,
                            # An ACTIVE window is a chance, a SPECIAL window a fact.
                            # `probability`: this check's chance as scored (the team's and
                            # the board's rate-up, and `rider_from`'s SPECIAL riders live at
                            # its start); `probability_base`: the card's tier alone.
                            "probability": probability,
                            "probability_base": _activation_probability(resolved, cfg),
                            "rider_from": rider_from,
                            "magnitude": by_start.get(start, magnitude),
                        }
                    )
            elif kind == "SPECIAL" and cue is not None:
                duration = float(resolved.skill.duration or 0.0)
                if state == "applied":
                    # a combo-gated override as `_combo_split` scores it: the combo at the cue
                    rule = _combo_override(resolved, cfg)
                    if rule is not None:
                        reached = _combo_reached(rule[2], bisect_left(times, cue))
                        magnitude = rule[0] if reached else rule[1]
                special.append(
                    {
                        "start": cue,
                        "end": cue + duration,
                        "magnitude": magnitude,
                    }
                )
        lanes.append(
            {
                "slot": slot + 1,
                "card_id": card_id,
                "member": card.member,
                "cue": cue,
                "active": active,
                "special": special,
            }
        )

    return {
        "music_id": chart.music_id,
        "difficulty": chart.difficulty,
        "song_seconds": song_seconds,
        "notes": len(chart.notes),
        "special_cues": list(chart.special_cues),
        # where the score is: the chart's own note times binned per second, so a
        # drawing can show the density without a second read of charts.json
        "notes_per_second": notes_per_second(tuple(n.time for n in chart.notes)),
        "lanes": lanes,
    }


def notes_per_second(note_times: Sequence[float]) -> list[int]:
    """Notes per 1-second bin, bin `k` = `[k, k+1)` seconds from measure 0.

    One bin per started second up to the last note, so `len()` is
    `floor(last) + 1` and `sum()` is the chart's note count: no note is dropped
    and none is counted twice. A note before 0 s (none exist; guarded) goes in
    bin 0. An empty chart gives `[]`."""
    if not note_times:
        return []
    bins = [0] * (int(max(note_times)) + 1)
    for t in note_times:
        bins[max(0, int(t))] += 1
    return bins


# An optional compiled replacement for the note walk in `score_song_detailed`,
# injected by the web layer (`tools/web/kernel`), never imported here, so this
# package keeps `dependencies = []`. It is called as
#
#     kernel(note_weights, liveness, constant, terms, score_rates,
#            board_skill_effect_up, special_terms, cover_range, member_ids, cfg)
#
# where `liveness` is `(always_mask, ((bit, note-index ranges), ...))`, the
# live-term bitmask before it is spread over the notes (`_window_note_ranges`),
# and returns `(total, permutation)`, or `None` to decline (the Python below then
# runs). The contract is bit-identity with that Python
# (`tools/web/kernel/test_notewalk.py`); a kernel that approximates is a bug.
NOTE_WALK_KERNEL: Callable | None = None

# The same hook for worker processes: a spawned interpreter does not inherit
# `NOTE_WALK_KERNEL`, but it inherits the environment. `HBUILDER_NOTE_WALK_KERNEL`
# names a Python file and an attribute, `<dir>/notewalk.py:walk`, loaded by path on
# first use. A kernel that fails to load is reported once on stderr and the Python
# path is used.
NOTE_WALK_KERNEL_ENV = "HBUILDER_NOTE_WALK_KERNEL"
_env_kernel_state: tuple[str, Callable | None] = ("", None)


def _note_walk_kernel() -> Callable | None:
    """The injected kernel: the module attribute if set, else the one the
    environment names (resolved once per distinct value)."""
    global _env_kernel_state
    if NOTE_WALK_KERNEL is not None:
        return NOTE_WALK_KERNEL
    spec = os.environ.get(NOTE_WALK_KERNEL_ENV, "")
    if spec == _env_kernel_state[0]:
        return _env_kernel_state[1]
    kernel: Callable | None = None
    if spec:
        try:
            import importlib.util

            file_name, _, attribute = spec.rpartition(":")
            module_spec = importlib.util.spec_from_file_location("_hbuilder_note_walk_kernel", file_name)
            module = importlib.util.module_from_spec(module_spec)  # type: ignore[arg-type]
            module_spec.loader.exec_module(module)  # type: ignore[union-attr]
            kernel = getattr(module, attribute)
        except Exception as exc:  # noqa: BLE001 - any failure means "use Python"
            print(
                f"note-walk kernel {spec!r} could not be loaded ({exc!r}); "
                "scoring continues on the Python path",
                file=sys.stderr,
            )
    _env_kernel_state = (spec, kernel)
    return kernel


# THE COOLDOWN SCREEN: an estimate of `score_song_cooldown_variants`' totals, for ORDERING
# activation-frequency choices (`screen_song_cooldown_variants`). The kernel is handed the
# team's terms once (`_cooldown_screen_spec`) and builds each variant's ACTIVE windows and
# riders itself; it walks the chart by runs of notes instead of note by note, so its totals
# are within a few 1e-5 of the exact ones and are never served. `None` (or a kernel that
# declines) scores every variant exactly. Same injection as the note walk: the attribute in
# this process, `HBUILDER_COOLDOWN_SCREEN_KERNEL` (`<file>.py:<attribute>`) in spawned ones.
COOLDOWN_SCREEN_KERNEL: Callable | None = None
COOLDOWN_SCREEN_KERNEL_ENV = "HBUILDER_COOLDOWN_SCREEN_KERNEL"
_screen_kernel_state: tuple[str, Callable | None] = ("", None)


def _cooldown_screen_kernel() -> Callable | None:
    """The injected cooldown-screen kernel: the module attribute if set, else the one the
    environment names (resolved once per distinct value)."""
    global _screen_kernel_state
    if COOLDOWN_SCREEN_KERNEL is not None:
        return COOLDOWN_SCREEN_KERNEL
    spec = os.environ.get(COOLDOWN_SCREEN_KERNEL_ENV, "")
    if spec == _screen_kernel_state[0]:
        return _screen_kernel_state[1]
    kernel: Callable | None = None
    if spec:
        try:
            import importlib.util

            file_name, _, attribute = spec.rpartition(":")
            module_spec = importlib.util.spec_from_file_location(
                "_hbuilder_cooldown_screen_kernel", file_name
            )
            module = importlib.util.module_from_spec(module_spec)  # type: ignore[arg-type]
            module_spec.loader.exec_module(module)  # type: ignore[union-attr]
            kernel = getattr(module, attribute)
        except Exception as exc:  # noqa: BLE001 - any failure means "score exactly"
            print(
                f"cooldown-screen kernel {spec!r} could not be loaded ({exc!r}); "
                "cooldown variants are scored exactly",
                file=sys.stderr,
            )
    _screen_kernel_state = (spec, kernel)
    return kernel


# THE CHART KERNEL: a leader's whole per-chart step in one compiled call -- the terms placed on
# the chart (ACTIVE windows, combo splits, SPECIAL riders, the outfit's terms), the live masks,
# the cover ranges and the walk -- from the team's terms with everything no chart moves
# (`_chart_kernel_spec`), built once per board. Bit-identical to the Python it replaces; a
# kernel that declines a team (`None`) leaves it to the Python. Same injection as the others:
# the attribute here, `HBUILDER_CHART_KERNEL` (`<file>.py:<attribute>`) in spawned processes.
# `False` turns it off in this process whatever the environment names (a comparison with the
# Python path).
CHART_KERNEL: Callable | None | bool = None
CHART_KERNEL_ENV = "HBUILDER_CHART_KERNEL"
_chart_kernel_state: tuple[str, Callable | None] = ("", None)


def _chart_kernel() -> Callable | None:
    """The injected chart kernel: the module attribute if set (`False`: none), else the one
    the environment names (resolved once per distinct value)."""
    global _chart_kernel_state
    if CHART_KERNEL is not None:
        return CHART_KERNEL or None  # type: ignore[return-value]
    spec = os.environ.get(CHART_KERNEL_ENV, "")
    if spec == _chart_kernel_state[0]:
        return _chart_kernel_state[1]
    kernel: Callable | None = None
    if spec:
        try:
            import importlib.util

            file_name, _, attribute = spec.rpartition(":")
            module_spec = importlib.util.spec_from_file_location("_hbuilder_chart_kernel", file_name)
            module = importlib.util.module_from_spec(module_spec)  # type: ignore[arg-type]
            module_spec.loader.exec_module(module)  # type: ignore[union-attr]
            kernel = getattr(module, attribute)
        except Exception as exc:  # noqa: BLE001 - any failure means "use Python"
            print(
                f"chart kernel {spec!r} could not be loaded ({exc!r}); scoring continues on the Python path",
                file=sys.stderr,
            )
    _chart_kernel_state = (spec, kernel)
    return kernel


# `(note_weights, perfect_sum)` per chart, platform and judgement column: functions
# of the chart alone, which cost ~7 % of every call to rebuild. Keyed by object
# identity with the chart kept alive in the entry, so a recycled `id()` can never
# serve another chart's weights.
_chart_weights_cache: dict[tuple[int, str, bool], tuple] = {}

# The chart's note times as one tuple, per chart, keyed as the weights above.
_chart_times_cache: dict[int, tuple] = {}

# The notes judged inside the chart's fever section, per chart, keyed as the weights above.
_fever_notes_cache: dict[int, tuple] = {}


class FeverBonus(NamedTuple):
    """How a Multi Live run pays its fever section, for the walks (`ScoringConfig.fever_weight`).

    The client awards a note `A = ceil(v)` (`CalcScore`) and, for a note inside the fever
    section, a separate `ceil(A x FEVER_BONUS_COEFFICIENT)` (`TryCalcPersonalBonusScore`, on
    the integer already awarded). The run is valued `SUM A + scale x B`, `B` the sum of those
    bonuses: `scale` = `fever_weight / FEVER_BONUS_COEFFICIENT`, so a weight of 1.5 values
    the player's contribution to the room's MULTI SCORE exactly and a smaller one weighs the
    bonus as Event Points in Multi Live do. Both sums are integers, kept apart so any order of
    adding them gives the same floats."""

    notes: tuple[bool, ...]
    scale: float
    coefficient: float


def _fever_bonus(chart: SongChart, fever: float) -> FeverBonus | None:
    """The run's `FeverBonus`, or None for a solo run (`fever` 0)."""
    if not fever:
        return None
    hit = _fever_notes_cache.get(id(chart))
    if hit is None or hit[0] is not chart:
        if len(_fever_notes_cache) > 4096:
            _fever_notes_cache.clear()
        hit = (chart, tuple(chart.in_fever(note.time) for note in chart.notes))
        _fever_notes_cache[id(chart)] = hit
    return FeverBonus(hit[1], fever / FEVER_BONUS_COEFFICIENT, FEVER_BONUS_COEFFICIENT)


def _screen_weights(note_weights: tuple[float, ...], fever: FeverBonus) -> tuple[float, ...]:
    """The fever bonus folded linearly into the note weights, `w x (1 + scale x coefficient)`
    inside the section: what the cooldown screen (`COOLDOWN_SCREEN_KERNEL`), a ranking of one
    team's cooldown variants without ceilings, weighs a note by."""
    key = (id(note_weights), id(fever.notes), fever.scale)
    hit = _screen_weights_cache.get(key)
    if hit is None or hit[0] is not note_weights or hit[1] is not fever.notes:
        lift = 1.0 + fever.scale * fever.coefficient
        if len(_screen_weights_cache) > 4096:
            _screen_weights_cache.clear()
        hit = (
            note_weights,
            fever.notes,
            tuple(w * lift if inside else w for w, inside in zip(note_weights, fever.notes)),
        )
        _screen_weights_cache[key] = hit
    return hit[2]


_screen_weights_cache: dict[tuple[int, int, float], tuple] = {}

# The kernels' keywords on a solo run: none (never written to)
_NO_KEYWORDS: dict = {}

# The mean of a fever bonus `ceil(1.5 A)` beyond `1.5 v`, with `A = ceil(v)`: `A` adds 0.5 on
# average, and `1.5 A` is a whole or a half number, so its ceiling adds 0.25 more.
FEVER_SCREEN_BIAS = FEVER_BONUS_COEFFICIENT * 0.5 + 0.25


def _chart_times(chart: SongChart) -> tuple[float, ...]:
    hit = _chart_times_cache.get(id(chart))
    if hit is None or hit[0] is not chart:
        if len(_chart_times_cache) > 4096:
            _chart_times_cache.clear()
        hit = (chart, tuple(note.time for note in chart.notes))
        _chart_times_cache[id(chart)] = hit
    return hit[1]


def _chart_weights(chart: SongChart, platform: str, auto: bool) -> tuple[tuple[float, ...], float]:
    """`(note_weights, perfect_sum)`: each note's chart-side weight inside its `ceil`. A Multi
    Live fever bonus is paid on the awarded integer, outside it (`_fever_bonus`)."""
    key = (id(chart), platform, auto)
    hit = _chart_weights_cache.get(key)
    if hit is None or hit[0] is not chart:
        # the n-th note of a full-perfect manual run carries the LiveCombo tier of combo
        # n; on AUTO the combo never accumulates (a live run's trace), so no note does
        note_weights = tuple(
            (note.auto_permil / 1000.0)
            if auto
            else (note.perfect_permil_for(platform) / 1000.0) * (1.0 + chart.combo_coefficient(index + 1))
            for index, note in enumerate(chart.notes)
        )
        if len(_chart_weights_cache) > 4096:
            _chart_weights_cache.clear()
        hit = (chart, note_weights, chart.notes_perfect_coefficient_sum(platform))
        _chart_weights_cache[key] = hit
    return hit[1], hit[2]


def run_coefficient(chart: SongChart, members: Sequence[Card], cfg: ScoringConfig) -> float:
    """The factor of `members`' run on every note of `chart`, inside the note's ceiling: the
    chart's own, times `1 + p / 1000` in Challenge Live (`ScoringConfig.formation`), as the float32
    the client holds. The game multiplies the unrounded note by that bonus last, so every constant
    that holds `music_coefficient()` holds it too. The client rounds each product of the note to
    float32 as well, which this walk does not, with a bonus or without: about one note in a thousand
    is a point apart. Without a bonus the chart's float is returned as it is."""
    permil = cfg.formation_permil(members)
    if not permil:
        return chart.music_coefficient()
    return chart.music_coefficient() * _f32(1.0 + _f32(permil / 1000.0))


def _activation_probability(resolved, cfg: ScoringConfig) -> float | None:
    """The ACTIVE's per-check proc chance, or `None` when it cannot be stated.

    The base tier only: `team_rate_up` and the board's rate need the whole team's
    rate-up fold, so this is a lower bound on the real chance and the caller labels it
    as one. `None`, not a default, when the tier is missing."""
    tier = getattr(resolved.skill, "probability_tier", None)
    if not tier:
        return None
    return cfg.probability_tiers.get(str(tier))


def score_song_detailed(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    chart: SongChart,
    cfg: ScoringConfig,
    *,
    deck_power: OverallPower | Callable[[Card], OverallPower] | None = None,
    auto: bool | None = None,
    order_totals: dict | None = None,
    note_rows: dict | None = None,
    team_setup: dict | None = None,
    only_order: Sequence[str] | None = None,
) -> tuple[SongScore, ...]:
    """`score_song`, plus the slot order and the deck power each total used.

    `team_setup` (a dict the caller keeps, opt-in): what a call prepares of the team that
    no chart moves -- the members' resolved skills, recipes and stat entries, each
    leader's board terms, outfit and stat sum -- is left in it under the config, and a
    later call with the SAME `members` tuple and `cfg` object reads it back instead of
    preparing it again. One team scored on many charts is then prepared once per board
    and only its terms are placed on each chart. The scores are the same floats.

    `deck_power` is `None` (the modelled stat pool), an `OverallPower`, or a
    per-leader callable returning one (`lambda ldr: overall_power_for(members,
    ldr, cfg)`). Anything else raises `TypeError` (a bare number carries no Member
    Power-Up bases); `OverallPower.fixed(value)` asks for a raw figure.

    `order_totals` (a dict, opt-in): records each slot order's exact score under
    `(leader_id, member_order)`. Highlight uses these to compare boards at one order
    over several songs. Requesting `note_rows` as well uses the reference walk.

    `note_rows` (a dict, opt-in): the same reference walk, and for each leader's best
    slot order the note-by-note breakdown, `note_rows[leader_id]` = one `NoteRow` per
    note, whose `expected_value`s add up to that leader's `total_score` exactly (they
    are the walk's own per-note terms); in Multi Live the total also takes the fever bonuses,
    `FeverBonus.scale` x the rows' `fever_bonus`. For an export, never inside a search.

    The slot order is the best of the 120 orders. The slot order assigns SPECIAL cues and
    breaks ties for count-limited Score Support and PASSIVE Activation Rate UP.

    `only_order` (member ids in slot order): that one slot order is scored, not the best of
    the 120: the total that order gets in the full walk, as one walk of it (a run's Max at
    the order its expectation plays, `song_rank.score_team_ceiling`). It takes no
    `order_totals`, `note_rows` or several leaders."""
    return _score_song(
        members,
        leaders,
        chart,
        cfg,
        deck_power=deck_power,
        auto=auto,
        order_totals=order_totals,
        note_rows=note_rows,
        team_setup=team_setup,
        only_order=only_order,
    )


def score_song_cooldown_variants(
    members: tuple[Card, ...],
    leader: Card,
    chart: SongChart,
    cfg: ScoringConfig,
    variants: Sequence[Mapping[str, float]],
    *,
    deck_power: OverallPower | None = None,
    auto: bool | None = None,
) -> list[SongScore]:
    """`score_song_detailed(members, (leader,), chart, cfg_v)[0]` for each variant, where
    `cfg_v`'s board is `cfg.board.with_cooldowns(variant)` (`{holomem: cooldown_shorten}`):
    the same numbers, bit for bit, for many activation-frequency choices at once.

    A cooldown moves only the ACTIVE windows, so everything else -- the stat stage, the
    supports, the board terms, the leader's outfit, the deck power -- is built once and
    only the ACTIVE terms (and the SPECIAL riders that ride on their checks) are rebuilt
    per variant. When a member's ACTIVE feeds anything else (a team activation-rate up, a
    stat or a flat rate, all of which read the cooldown through the run-average uptime),
    each variant is scored whole instead. Needs `cfg.board`."""
    if cfg.board is None:
        raise ValueError("cooldown variants need a board")
    return [
        scores[0]
        for scores in _score_song(
            members,
            (leader,),
            chart,
            cfg,
            deck_power=deck_power,
            auto=auto,
            cooldown_variants=tuple(variants),
        )
    ]


def screen_song_cooldown_variants(
    members: tuple[Card, ...],
    leader: Card,
    chart: SongChart,
    cfg: ScoringConfig,
    variants: Sequence[Mapping[str, float]],
    *,
    deck_power: OverallPower | None = None,
    auto: bool | None = None,
    team_setup: dict | None = None,
) -> list[float]:
    """`score_song_cooldown_variants`' totals ESTIMATED, to order activation-frequency
    choices: each variant's ACTIVE windows and riders are rebuilt exactly, but the chart is
    walked by runs of notes with a constant live set, the per-note `ceil` replaced by its
    mean, so a total is within a few 1e-5 of the exact one. For a screen, never a served
    number. With no kernel (`COOLDOWN_SCREEN_KERNEL`), or a team the kernel does not express
    (an ACTIVE that feeds anything but its own terms, an outfit ACTIVE, more terms than it
    holds), the totals are the exact ones. `team_setup`: `score_song_detailed`'s."""
    if cfg.board is None:
        raise ValueError("cooldown variants need a board")
    return list(
        _score_song(
            members,
            (leader,),
            chart,
            cfg,
            deck_power=deck_power,
            auto=auto,
            cooldown_variants=tuple(variants),
            cooldown_screen=True,
            team_setup=team_setup,
        )
    )


def score_song_and_screen(
    members: tuple[Card, ...],
    leader: Card,
    chart: SongChart,
    cfg: ScoringConfig,
    variants: Sequence[Mapping[str, float]],
    *,
    deck_power: OverallPower | None = None,
    auto: bool | None = None,
    team_setup: dict | None = None,
) -> tuple[SongScore, list[float]]:
    """`(score_song_detailed(members, (leader,), chart, cfg)[0], screen_song_cooldown_variants(
    ..., variants))` from ONE set-up of the team on the chart: the exact score of the board as
    it is and the estimated totals of its cooldown variants (the search's count-aware value
    reads both for every team it scores). `team_setup`: `score_song_detailed`'s."""
    if cfg.board is None:
        raise ValueError("cooldown variants need a board")
    return _score_song(
        members,
        (leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=auto,
        cooldown_variants=tuple(variants),
        cooldown_screen="with_plain",
        team_setup=team_setup,
    )


def prepare_lens_outcomes(members, leader, chart, cfg, deck_power, tie_groups, *, changing_cooldowns):
    """Resolve the cooldown lens on an already measured deck power, before placing terms at notes.

    One `(spec, sources, allowed)` per recipients outcome: a count-limited Score Support's tie
    (`_support_tie_outcomes`) within each outcome of the members' PASSIVE Activation Rate UPs
    (`scoring.passive_activation_rate_outcomes`), each allowed the orders that give both.
    None when the lens cannot take the team, or when the rate outcomes differ in a flat score
    rate (an ACTIVE's rate read through its uptime) the leaves share."""
    if (
        deck_power is None
        or len(members) != SPECIAL_CUE_COUNT
        or len(chart.special_cues) != SPECIAL_CUE_COUNT
        or cfg.stacking_model.name != "additive"
        or cfg.active_stacking_model.name != "max"
    ):
        return None
    result = []
    shared_rates: list | None = None
    for cfg_o, orders in passive_activation_rate_outcomes(members, cfg, leader):
        gates, normal, rate, rank, index, recipes, rates, _, elsewhere, ties = _member_setup(
            members, cfg_o, leader_activation_rate(cfg_o, leader), tie_groups, leader=leader
        )
        if (changing_cooldowns and elsewhere) or len(_rider_host_skills(normal)) > 1:
            return None
        rates = list(rates)
        costume_recipes = []
        for r in resolve_leader_costume_skills(leader, gates.aggregates, cfg_o.run_state):
            if r.skill.kind == "ACTIVE":
                return None
            pool = _pool_for(r)
            if pool in ("none", "stat"):
                continue
            value, state, _ = _resolve_skill(r, cfg_o, rate)
            if pool == "support":
                state, targets = _support_state(r, members, cfg_o, state, rank)
                costume_recipes.append((r, state, (targets,)))
            elif _is_score_up_effect(r):
                costume_recipes.append((r, state, ()))
            else:
                rates.append(value * cfg_o.family_weights[r.family])
        if shared_rates is None:
            shared_rates = rates
        elif rates != shared_rates:
            return None
        outcomes = (
            ((o, r, allowed) for o, (r, allowed) in enumerate(ties or ((recipes, None),)))
            if orders is None
            else _outcomes_within(orders, recipes, ties)
        )
        for _o, outcome, allowed in outcomes:
            spec = _chart_kernel_spec(members, outcome, costume_recipes, cfg_o, rate, normal, index)
            if spec is None:
                return None
            sources = {
                i: (float(r.skill.interval), cfg_o.active_cooldown_reduction.get(r.member, 0.0))
                for i, (r, state, _, _) in enumerate(outcome)
                if r.skill.kind == "ACTIVE" and state == "applied"
            }
            result.append((spec, sources, allowed))
    times = _chart_times(chart)
    weights, perfect = _chart_weights(chart, cfg.platform, bool(cfg.song_auto))
    fever = _fever_bonus(chart, cfg.fever_weight) if cfg.fever_weight else None
    # the members' PASSIVE rates move only an ACTIVE's own rate: the board's other terms are
    # read on the config as handed in
    board = cfg.board
    power = deck_power.value
    skill_up = board.skill_effect_up_for(members, leader.member)
    if chart.singers:
        yellow = board.song_score_bonus_for(chart.singers, scope=chart.singer_type)
        skill_up += board.conditional_skill_effect_up_for(members, leader.member, chart.singers)
        cast = board.conditional_stat_power_for(members, leader.member, chart.singers)
        if cast:
            cast += cast_power_up(deck_power, members, leader.member, cfg, chart.singers)
        power += cast
    else:
        yellow = board.score_bonus_rate()
    return (result, times, weights, perfect, fever, power, shared_rates, skill_up, yellow)


def _member_setup(
    members: tuple[Card, ...],
    cfg: ScoringConfig,
    leader_rate: float = 0.0,
    tie_groups=None,
    *,
    leader: Card | None = None,
) -> tuple:
    """The member half of `_score_song` that no chart moves: the resolved skills, the team
    activation-rate fold, each term-bearing skill's recipe, the flat score rates and the
    members' stat entries. A function of the members, the config (its board included), the
    leader's activation rate (`scoring.leader_activation_rate`, R-064) and the members'
    leader gates `leader` satisfies (`gates.leader_gate_key`) alone, so one call serves
    every chart the same members are scored on with that config, that rate and those
    gates. The lists are read, never written, by `_score_song`."""
    card_set_gates = resolve_card_set_gates(members, cfg.run_state, leader)

    normal_resolved: list[ResolvedSkill] = []
    for card in members:
        normal_resolved.extend(card_set_gates.normal_by_card_id[card.id])
    team_rate_up = _fold_activation_rate_up(tuple(normal_resolved), cfg) + leader_rate
    active_rank = active_magnitude_by_card(normal_resolved)

    # --- the member half, shared by every candidate leader ------------------
    member_index_by_id = {card.id: index for index, card in enumerate(members)}
    # each term-bearing skill as `(resolved, state, member index, targets)`, in walk order:
    # `member_terms_for` places them on the axis, so a cooldown variant rebuilds only the
    # ACTIVE ones
    recipes: list[tuple[ResolvedSkill, str, int, frozenset | None]] = []
    member_score_rates: list[float] = []
    stat_entries: list = []
    # whether a member's ACTIVE reaches past its own terms (a team rate up, a stat, a flat
    # rate: each reads the cooldown through the run-average uptime)
    active_elsewhere = False

    for resolved in normal_resolved:
        pool = _pool_for(resolved)
        if pool == "none":
            continue
        rate, state, _missing = _resolve_skill(resolved, cfg, team_rate_up)
        weight = cfg.family_weights[resolved.family]
        index = member_index_by_id[resolved.card_id]
        if pool == "stat":
            active_elsewhere |= resolved.skill.kind == "ACTIVE"
            target_ids: frozenset = frozenset()
            if state == "applied":
                target_ids = targets.resolve_target_card_ids(
                    resolved.skill.target,
                    resolved.card_id,
                    members,
                    STAT_NAMES_BY_EFFECT_TYPE[resolved.skill.effect_type],
                    cfg.target_selection_model,
                    cfg.target_under_supply,
                )
            stat_entries.append(
                (
                    rate * weight,
                    STAT_NAMES_BY_EFFECT_TYPE[resolved.skill.effect_type],
                    target_ids,
                    resolved.skill.target if state == "applied" else _FIXED_TARGET,
                    resolved.card_id,
                )
            )
        elif pool == "support":
            support_state, support_targets = _support_state(resolved, members, cfg, state, active_rank)
            recipes.append((resolved, support_state, index, support_targets))
        elif _is_score_up_effect(resolved):
            recipes.append((resolved, state, index, None))
        else:
            active_elsewhere |= resolved.skill.kind == "ACTIVE"
            # `life` / `judgment` effects, and PASSIVE/COSTUME Score UPs: summed
            # individually, exactly as `_score_team` sums them
            # (`scoring._is_score_up_effect`).
            member_score_rates.append(rate * weight)

    active_elsewhere |= any(
        r.family == "activation_rate_up" and r.skill.kind == "ACTIVE" for r in normal_resolved
    )
    return (
        card_set_gates,
        normal_resolved,
        team_rate_up,
        active_rank,
        member_index_by_id,
        recipes,
        member_score_rates,
        stat_entries,
        active_elsewhere,
        _support_tie_outcomes(members, recipes, active_rank, tie_groups),
    )


_BOARDLESS = operator.attrgetter(*(f.name for f in dataclasses.fields(ScoringConfig) if f.name != "board"))


def _leader_key(leader: Card, cfg: ScoringConfig) -> tuple:
    """The leader and what her outfit's skills read of the board."""
    return leader.id, None if cfg.board is None else cfg.board.uptime_for(leader.member)


def _shared_setup(
    team_setup: dict | None, members, cfg: ScoringConfig, leader_rate: float, leader: Card | None, gates
) -> tuple:
    """`(the member half, the chart kernel's specs, the leaders' outfit skills, the leaders'
    halves)`, one for every config of `team_setup` whose boards give these members the same: a team
    has a board per singer context, and `_member_setup` reads only the members' uptimes there."""
    board = cfg.board
    key = (
        members,
        None if board is None else tuple(board.uptime_for(card.member) for card in members),
        leader_rate,
        gates,
        _BOARDLESS(cfg),
    )
    kept: list = [] if team_setup is None else team_setup.setdefault("shared", [])
    for had, shared in kept:
        if had[0] is members and had[1:] == key[1:]:
            return shared
    shared = (_member_setup(members, cfg, leader_rate, leader=leader), {}, {}, {})
    kept.append((key, shared))
    return shared


# The 120 slot orders in `itertools.permutations` order (`permutation[slot]` = the index of
# the member in that slot), and each one's index: the walks enumerate them in this order and
# keep the first maximum.
_PERMUTATIONS: tuple[tuple[int, ...], ...] = tuple(itertools.permutations(range(SPECIAL_CUE_COUNT)))
_PERMUTATION_INDEX: dict[tuple[int, ...], int] = {p: i for i, p in enumerate(_PERMUTATIONS)}
# every order allowed: `_score_song`'s `rider_orders` for a config that already carries the
# members' PASSIVE rates and no tie of theirs to split the orders
_ALL_ORDERS: tuple[bool, ...] = (True,) * len(_PERMUTATIONS)


def _support_tie_outcomes(
    members: tuple[Card, ...],
    recipes: list,
    active_rank: Mapping[str, float] | None,
    tie_groups=None,
) -> tuple[tuple[list, tuple[bool, ...]], ...] | None:
    """The outcomes of a count-limited Score Support tie, or `None` when no tie binds.

    A support with `count` k pays the k qualifiers with the strongest ACTIVE, and an exact
    tie goes to the EARLIER SLOT (`scoring_models.TopNByBuffedStat`, measured 8/8 on the
    server). The slot order is also what places each SPECIAL on its cue, and the walk takes
    the best of the 120 orders; so when the cut falls inside a group of equal magnitudes,
    who is paid depends on the order, and one order decides both. Each outcome is `(the
    recipe list with that outcome's recipients, 120 flags marking the orders that give
    it)`; the walk maximises each outcome over its own orders only. Without a tie every
    order pays the same members and the input order of `members` decides nothing.

    `active_rank` is `None` when an ACTIVE magnitude is not known; the recipients are then
    ranked by total parameter (`targets.resolve_target_card_ids`), and so is the tie."""

    def rank(card: Card) -> float:
        if active_rank is not None:
            return active_rank.get(card.id, 0.0)
        return float(sum(getattr(card.stats, name) for name in STAT_NAMES))

    tied = []
    for k, (resolved, state, _index, support_targets) in enumerate(recipes):
        if state != "applied" or support_targets is None:
            continue
        target = resolved.skill.target
        if (
            not isinstance(target, EffectTarget)
            or not target.count
            or target.kind not in ("type", "generation")
        ):
            continue
        if target.kind == "type":
            qualifying = [i for i, card in enumerate(members) if card.type == target.value]
        else:
            qualifying = [i for i, card in enumerate(members) if target.value in card.generations]
        count = int(target.count)
        if len(qualifying) <= count:
            continue  # every qualifier is paid (or, under-supplied, the configured rule): no tie
        values = sorted((rank(members[i]) for i in qualifying), reverse=True)
        cut = values[count - 1]
        if values[count] != cut:
            continue
        above = frozenset(members[i].id for i in qualifying if rank(members[i]) > cut)
        group = [i for i in qualifying if rank(members[i]) == cut]
        tied.append((k, resolved, above, group, count - len(above)))
    if not tied:
        return None
    if tie_groups is not None:
        return tie_groups(members, recipes, tied)
    flags: dict[tuple, list[bool]] = {}
    for index, permutation in enumerate(_PERMUTATIONS):
        slot_of = [0] * SPECIAL_CUE_COUNT
        for slot, member in enumerate(permutation):
            slot_of[member] = slot
        key = tuple(
            above | frozenset(members[i].id for i in sorted(group, key=slot_of.__getitem__)[:places])
            for _k, _resolved, above, group, places in tied
        )
        flags.setdefault(key, [False] * len(_PERMUTATIONS))[index] = True
    outcomes = []
    for key, allowed in flags.items():
        outcome = list(recipes)
        for (k, resolved, _above, _group, _places), paid in zip(tied, key):
            r, state, index, _old = recipes[k]
            outcome[k] = (r, state, index, _support_targets(resolved, paid))
        outcomes.append((outcome, tuple(allowed)))
    return tuple(outcomes)


def _score_song_by_rate(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    rates: list,
    chart: SongChart,
    cfg: ScoringConfig,
    **kw,
):
    """`_score_song` for leaders that differ in what they give the member half: the
    activation rate they add (R-064), or the members' leader gates they satisfy
    (`gates.leader_gate_key`); `rates[i]` is leader `i`'s value of it. One call per value,
    the per-leader answers put back in `leaders` order, in each shape `_score_song` returns
    (a tuple per leader; with `cooldown_variants`, a list per variant of such tuples). A
    screen (`cooldown_screen`) answers for `leaders[0]`, so only its value is scored."""
    by_rate: dict[object, list[int]] = {}
    for index, rate in enumerate(rates):
        by_rate.setdefault(rate, []).append(index)
    if kw.get("cooldown_screen"):
        first = by_rate[rates[0]]
        return _score_song(members, tuple(leaders[i] for i in first), chart, cfg, **kw)
    parts = {
        rate: (indices, _score_song(members, tuple(leaders[i] for i in indices), chart, cfg, **kw))
        for rate, indices in by_rate.items()
    }

    def stitch(pick) -> tuple:
        out: list = [None] * len(leaders)
        for indices, answer in parts.values():
            for index, value in zip(indices, pick(answer), strict=True):
                out[index] = value
        return tuple(out)

    if kw.get("cooldown_variants") is None:
        return stitch(lambda answer: answer)
    variants = len(kw["cooldown_variants"])
    return [stitch(lambda answer, v=v: answer[v]) for v in range(variants)]


def _forced_outcomes(
    only_order: Sequence[str], member_index_by_id: Mapping[str, int], recipes: list, support_outcomes
) -> tuple:
    """`((outcome index, recipes, allowed), ...)`: the team's recipients outcomes
    (`_support_tie_outcomes`; one, the team's recipes, without a tie) that hold the slot
    order `only_order`, each allowed that order alone. The outcomes split the 120 orders, so
    one of them holds it."""
    index = _PERMUTATION_INDEX[tuple(member_index_by_id[c] for c in only_order)]
    mask = tuple(k == index for k in range(len(_PERMUTATIONS)))
    outcomes = [(recipes, None)] if support_outcomes is None else list(support_outcomes)
    return tuple((o, r, mask) for o, (r, allowed) in enumerate(outcomes) if allowed is None or allowed[index])


def _outcomes_within(orders: tuple[bool, ...], recipes: list, support_outcomes) -> tuple:
    """`((outcome index, recipes, allowed), ...)`: the team's recipients outcomes
    (`_support_tie_outcomes`; one, the team's recipes, without a tie), each allowed only those
    of its orders that are also in `orders` (one outcome of the members' PASSIVE Activation
    Rate UPs); an outcome left with no order is dropped."""
    outcomes = [(recipes, None)] if support_outcomes is None else list(support_outcomes)
    out = []
    for o, (r, allowed) in enumerate(outcomes):
        mask = orders if allowed is None else tuple(a and b for a, b in zip(allowed, orders, strict=True))
        if any(mask):
            out.append((o, r, mask))
    return tuple(out)


def _order_index(score: SongScore, position: Mapping[str, int]) -> int:
    """`score`'s slot order as its index in `_PERMUTATIONS` (`position`: card id -> its index
    in the members as handed in)."""
    return _PERMUTATION_INDEX[tuple(position[c] for c in score.member_order)]


def _score_song_by_rider(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    chart: SongChart,
    outcomes: tuple,
    **kw,
):
    """`_score_song` for members whose PASSIVE Activation Rate UP ties at its cut: once per
    outcome (`scoring.passive_activation_rate_outcomes`, a config and the orders that give
    it), each over its own orders, and per leader the best of them, the earliest order on an
    exact tie, as one walk of the 120 orders (each with its own recipients) keeps the first
    maximum. The outcomes split the 120 orders, so `order_totals` gets each order once; with
    `only_order`, the outcome that holds it alone is scored. Answers in each shape
    `_score_song` returns; None when an outcome's chart kernel declines (`prepared`)."""
    position = {card.id: i for i, card in enumerate(members)}
    only_order = kw.get("only_order")
    if only_order is not None:
        index = _PERMUTATION_INDEX[tuple(position[c] for c in only_order)]
        cfg_o, allowed = next((c, a) for c, a in outcomes if a[index])
        return _score_song(members, leaders, chart, cfg_o, rider_orders=allowed, **kw)
    note_rows = kw.pop("note_rows")
    parts = []
    for cfg_o, allowed in outcomes:
        rows: dict | None = {} if note_rows is not None else None
        got = _score_song(members, leaders, chart, cfg_o, rider_orders=allowed, note_rows=rows, **kw)
        if got is None:
            return None
        parts.append((got, rows))

    def best_of(scores: Sequence[SongScore]) -> int:
        best = 0
        for k in range(1, len(scores)):
            a, b = scores[k], scores[best]
            if a.total_score > b.total_score or (
                a.total_score == b.total_score and _order_index(a, position) < _order_index(b, position)
            ):
                best = k
        return best

    def per_leader(answers: Sequence[tuple]) -> tuple:
        out = []
        for scores in zip(*answers, strict=True):
            k = best_of(scores)
            out.append(scores[k])
            rows = parts[k][1]
            if note_rows is not None and rows and scores[k].leader_id in rows:
                note_rows[scores[k].leader_id] = rows[scores[k].leader_id]
        return tuple(out)

    def best_values(values: Sequence[list]) -> list:
        return [max(column) for column in zip(*values, strict=True)]

    screen = kw.get("cooldown_screen")
    answers = [got for got, _rows in parts]
    if screen == "with_plain":
        plain = per_leader([(score,) for score, _values in answers])[0]
        return plain, best_values([values for _score, values in answers])
    if screen:
        return best_values(answers)
    if kw.get("cooldown_variants") is not None:
        return [per_leader(variant) for variant in zip(*answers, strict=True)]
    return per_leader(answers)


@dataclass(frozen=True)
class PreparedChartOutcome:
    """One resolved recipient outcome and its chart, before walking any notes."""

    spec: tuple
    times: tuple
    weights: tuple
    cues: tuple
    seconds: float
    power: float
    music: float
    perfect: float
    yellow: float
    rates: Sequence[float]
    skill_up: float
    allowed: Sequence[bool] | None
    fever: FeverBonus | None
    active_sources: tuple
    rider_rates: tuple[float, ...]
    fixed_stat_sum: float
    active_elsewhere: bool
    # each member's own activation rate on the board scored, a PASSIVE rider's included
    # (`scoring.passive_activation_rate_outcomes`); the outcomes of a rider tie differ in it
    member_rates: tuple[float, ...] = ()


def prepare_chart_outcomes(
    members: tuple[Card, ...],
    leader: Card,
    chart: SongChart,
    cfg: ScoringConfig,
    *,
    deck_power: OverallPower | None = None,
    auto: bool | None = None,
    only_order: Sequence[str] | None = None,
) -> tuple[PreparedChartOutcome, ...] | None:
    """Resolve one legal board and team for the chart kernel, including each tied outcome.

    Return None when the scorer requires its general Python walk. The caller owns
    the returned views and may batch independent candidates before scoring.
    """
    prepared: list[PreparedChartOutcome] = []
    result = _score_song(
        members,
        (leader,),
        chart,
        cfg,
        deck_power=deck_power,
        auto=auto,
        only_order=only_order,
        prepared=prepared,
    )
    return tuple(prepared) if result is not None and prepared else None


def _score_song(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    chart: SongChart,
    cfg: ScoringConfig,
    *,
    deck_power: OverallPower | Callable[[Card], OverallPower] | None = None,
    auto: bool | None = None,
    order_totals: dict | None = None,
    note_rows: dict | None = None,
    cooldown_variants: tuple[Mapping[str, float], ...] | None = None,
    cooldown_screen: bool | str = False,
    team_setup: dict | None = None,
    only_order: Sequence[str] | None = None,
    prepared: list[PreparedChartOutcome] | None = None,
    rider_orders: tuple[bool, ...] | None = None,
):
    """`score_song_detailed`'s body; with `cooldown_variants`, one result tuple per variant
    (`score_song_cooldown_variants`); with `cooldown_screen` too, one estimated total per
    variant (`screen_song_cooldown_variants`). `team_setup`: `score_song_detailed`'s.
    `rider_orders`: set by `_score_song` itself (`_score_song_by_rider`, a cooldown variant):
    `cfg` then already carries the members' PASSIVE Activation Rate UPs, one outcome of their
    tie, and only these orders (120 flags) give it."""
    if only_order is not None and (
        cooldown_variants is not None
        or order_totals is not None
        or note_rows is not None
        or len(leaders) != 1
    ):
        raise SongError(
            "only_order scores one leader's one slot order: no variants, order totals or note rows"
        )
    if len(members) != SPECIAL_CUE_COUNT:
        raise SongError(
            f"score_song needs exactly {SPECIAL_CUE_COUNT} members — one per "
            f"deck slot, because the chart carries one `#mmm0B` cue per slot; "
            f"got {len(members)}"
        )
    if deck_power is None or isinstance(deck_power, OverallPower):
        resolve_power = None
    elif callable(deck_power):
        resolve_power = deck_power
    else:
        raise _not_overall_power("deck_power", deck_power)
    # The member half below holds one reading of what the leader gives the members, so
    # leaders that differ in it are scored apart and their answers put back in `leaders`
    # order: the activation rate a leader-scoped board adds to every member (R-064,
    # `leader_activation_rate`), and the members' leader gates she satisfies ("When Gen 5
    # is the Leader", `gates.leader_gate_key`). The split is read on the config as handed
    # in, before the members' PASSIVE rates are added to it just below: each part adds
    # them once, on its own leader.
    rates = [leader_activation_rate(cfg, leader) for leader in leaders]
    gate_key: tuple = ()
    split: list = rates
    if any(card.leader_gate_targets for card in members):
        keys = [leader_gate_key(members, leader) for leader in leaders]
        split = list(zip(keys, rates, strict=True))
        gate_key = keys[0] if keys else ()
    if len(set(split)) > 1:
        return _score_song_by_rate(
            members,
            leaders,
            split,
            chart,
            cfg,
            deck_power=deck_power,
            auto=auto,
            order_totals=order_totals,
            note_rows=note_rows,
            cooldown_variants=cooldown_variants,
            cooldown_screen=cooldown_screen,
            team_setup=team_setup,
        )
    leader_rate = rates[0] if rates else 0.0
    # every leader here resolves the members alike: the first stands for them all
    gate_leader = leaders[0] if leaders else None
    # a member's PASSIVE Activation Rate UP to N members: its recipients' rate on the board. A
    # tie at its cut goes to the earlier slot, so each outcome is scored over the orders that
    # give it and the best kept (`scoring.passive_activation_rate_outcomes`)
    if rider_orders is None:
        rider_outcomes = passive_activation_rate_outcomes(members, cfg, gate_leader)
        if len(rider_outcomes) > 1:
            return _score_song_by_rider(
                members,
                leaders,
                chart,
                rider_outcomes,
                deck_power=deck_power,
                auto=auto,
                order_totals=order_totals,
                note_rows=note_rows,
                cooldown_variants=cooldown_variants,
                cooldown_screen=cooldown_screen,
                team_setup=team_setup,
                only_order=only_order,
                prepared=prepared,
            )
        cfg = rider_outcomes[0][0]
    times = _chart_times(chart)
    song_seconds = times[-1]
    # the member half no chart moves, and each leader's (`leader_base`): built once per
    # call, or held in the caller's `team_setup` for every chart it scores these members
    # on with this config and this leader rate
    held = None if team_setup is None else team_setup.get(id(cfg))
    if held is None or held[0] is not cfg or held[1] is not members or held[7] != (leader_rate, gate_key):
        shared = _shared_setup(team_setup, members, cfg, leader_rate, gate_leader, gate_key)
        # (config, members, the member half, each leader's base, the chart kernel's specs,
        # each leader's outfit skills, each (leader, cast)'s singer-conditional terms, the
        # leader rate and leader gates the member half was built with, each leader's half
        # that no board's stats move)
        held = (cfg, members, shared[0], {}, shared[1], shared[2], {}, (leader_rate, gate_key), shared[3])
        if team_setup is not None:
            team_setup[id(cfg)] = held
    (
        card_set_gates,
        normal_resolved,
        team_rate_up,
        active_rank,
        member_index_by_id,
        recipes,
        member_score_rates,
        stat_entries,
        active_elsewhere,
        support_outcomes,
    ) = held[2]
    # `only_order`: the recipients outcome that holds that order, walked over it alone; with
    # `rider_orders`, each recipients outcome over those of its orders that give this rate
    forced = (
        None
        if only_order is None
        else _forced_outcomes(only_order, member_index_by_id, recipes, support_outcomes)
    )
    if forced is None and rider_orders is not None and not all(rider_orders):
        forced = _outcomes_within(rider_orders, recipes, support_outcomes)
    if forced is not None:
        support_outcomes = tuple((r, allowed) for _o, r, allowed in forced)

    variant_terms: dict = {}

    def member_terms_for(
        cfg_terms: ScoringConfig, reuse: list | None = None, recipes_use: list | None = None
    ):
        """The member terms on `cfg_terms`' board, the SPECIAL riders last, and the terms
        of each recipe. `reuse`: a previous call's per-recipe terms, kept for every skill
        that is not an ACTIVE (a cooldown moves nothing else). `recipes_use`: one outcome
        of a recipients tie (`_support_tie_outcomes`) instead of the team's recipes."""
        per_recipe = []
        for k, (resolved, state, index, support_targets) in enumerate(
            recipes if recipes_use is None else recipes_use
        ):
            if reuse is not None and resolved.skill.kind != "ACTIVE":
                per_recipe.append(reuse[k])
                continue
            # a variant's ACTIVE term is a function of its member's uptime alone: built
            # once per (skill, uptime), whichever variant asks first
            key = (k, cfg_terms.board.uptime_for(resolved.member)) if reuse is not None else None  # type: ignore[union-attr]
            hit = variant_terms.get(key) if key is not None else None
            if hit is None:
                hit = _combo_split(
                    resolved,
                    cfg_terms,
                    _term_for(resolved, cfg_terms, team_rate_up, state, song_seconds, index, support_targets),
                    times,
                    chart.special_cues,
                )
                if key is not None:
                    variant_terms[key] = hit
            per_recipe.append(hit)
        out = [term for terms in per_recipe for term in terms]
        # the SPECIAL activation-rate riders, slot-dependent extra rolls on the ACTIVE checks
        out.extend(_rider_terms(normal_resolved, member_index_by_id, out, cfg_terms, chart, times))
        return out, per_recipe

    # --- the leader half ----------------------------------------------------
    # The principal, then the outfit's scored `score_support` rider
    # (`gates.resolve_leader_costume_skills`), in `score_card_set`'s order.
    # (no chart moves them: resolved once per leader with the member half)
    costumes_held: dict = held[5]
    leader_costumes: dict[str, tuple[ResolvedSkill, ...]] = {}
    for card in leaders:
        costume_skills = costumes_held.get(card.id)
        if costume_skills is None:
            costume_skills = costumes_held[card.id] = resolve_leader_costume_skills(
                card, card_set_gates.aggregates, cfg.run_state
            )
        if costume_skills:
            leader_costumes[card.id] = costume_skills

    music_coefficient = run_coefficient(chart, members, cfg)
    # The client's column: `cfg.platform` (mobile by default) decides whether a
    # FLICK weighs 1050 or 1000, in BOTH the divisor and the per-note numerator.
    platform = cfg.platform

    # `w_n x (1 + combo_n)`, the note's whole chart-side weight, built once. The
    # judgement numerator swaps to the AUTO column for an auto-play run; the divisor
    # (`perfect_sum`) stays on PERFECT, as `GetNotesPerfectCoefficientSum` does.
    # `auto` None: the config's own premise (`cfg.song_auto`), so a caller that does
    # not pass it (e.g. `parallel_refine`) still scores an AUTO config on the AUTO column
    if auto is None:
        auto = bool(cfg.song_auto)
    note_weights, perfect_sum = _chart_weights(chart, platform, auto)
    # Multi Live: the fever section's bonus, paid on each awarded integer (None: solo), and the
    # keyword the kernels take it by (none on a solo run, which calls their plain entry points)
    fever = _fever_bonus(chart, cfg.fever_weight) if cfg.fever_weight else None
    fever_kw = _NO_KEYWORDS if fever is None else {"fever": fever}

    # The stat entries are per leader (a leader's stat outfit is one of them), so
    # they cannot be hoisted out of the loop below.
    member_stat_entries = stat_entries
    orderings_cache: dict = {}
    leader_bases: dict = held[3]
    cast_terms: dict = held[6]

    def leader_base(leader):
        """One leader's walk without the chart: the board's two score terms, the outfit's
        term-bearing skills resolved (`(skill, state, extra arguments of its term)`, in
        walk order), the flat score rates and the stat sum. A function of the leader, the
        members and the config alone, so it is kept with the member half (`team_setup`)."""
        base = leader_bases.get(leader.id)
        if base is not None:
            return base
        half_key = _leader_key(leader, cfg)
        half = held[8].get(half_key)
        if half is None:
            half = held[8][half_key] = leader_half(leader)
        # Read per leader: `skill_effect_up` is leader-scoped (a red node applies to
        # the whole team only while its own holomem leads), the board channel that
        # can reorder leaders. Its power term is `prepare_leader`'s.
        base = leader_bases[leader.id] = (_board_bonus(leader, members, cfg, power=False)[1:], *half)
        return base

    def leader_half(leader):
        """`leader_base` past the board's own terms: of the board it reads the uptimes alone."""
        costume_recipes: list[tuple] = []
        score_rates = list(member_score_rates)
        leader_stat_entry = None
        for costume in leader_costumes.get(leader.id, ()):
            pool = _pool_for(costume)
            if pool != "none":
                rate, state, _missing = _resolve_skill(costume, cfg, team_rate_up)
                weight = cfg.family_weights[costume.family]
                if pool == "support":
                    support_state, support_targets = _support_state(costume, members, cfg, state, active_rank)
                    costume_recipes.append((costume, support_state, (support_targets,)))
                elif pool == "score":
                    if _is_score_up_effect(costume):
                        costume_recipes.append((costume, state, ()))
                    else:
                        score_rates.append(rate * weight)
                elif pool == "stat":
                    # The leader contributes no stats of her own card, but her
                    # outfit raises the members' stats: `score_card_set` builds
                    # `stat_entries` per leader starting with this entry, and almost
                    # every outfit is `stat_up`.
                    target_ids = frozenset()
                    if state == "applied":
                        target_ids = targets.resolve_target_card_ids(
                            costume.skill.target,
                            costume.card_id,
                            members,
                            STAT_NAMES_BY_EFFECT_TYPE[costume.skill.effect_type],
                            cfg.target_selection_model,
                            cfg.target_under_supply,
                        )
                    leader_stat_entry = (
                        rate * weight,
                        STAT_NAMES_BY_EFFECT_TYPE[costume.skill.effect_type],
                        target_ids,
                        costume.skill.target if state == "applied" else _FIXED_TARGET,
                        costume.card_id,
                    )

        # The leader's outfit goes first (`Team.effective_skill_instances()`'s and
        # `score_card_set`'s order): `_order_varying_indices` returns indices into
        # this list and `_stat_sum` aligns `recipients` with it positionally.
        stat_entries = (
            [leader_stat_entry, *member_stat_entries]
            if leader_stat_entry is not None
            else member_stat_entries
        )
        # The stat stage is order-invariant (`scoring_config.SLOT_ORDER_RULES`), so one
        # call answers every permutation — `_effective_stat_sum`'s own call, so the
        # number is bit-identical to `score_card_set`'s.
        fixed_stat_sum, _order = _effective_stat_sum(members, stat_entries, cfg, orderings_cache)
        return tuple(costume_recipes), score_rates, fixed_stat_sum

    # `deck_power` may be a per-leader callable (see `overall_power_for`), resolved
    # and type-checked once per leader here, never inside the note walk or the
    # 120-order loop.
    def prepare_leader(leader, with_costume_terms=True):
        """Everything of one leader's walk that no cooldown moves. `with_costume_terms`
        False: the outfit's terms are left out (the chart kernel places them itself)."""
        if resolve_power is not None:
            raw_power = resolve_power(leader)
            if not isinstance(raw_power, OverallPower):
                raise _not_overall_power("deck_power's per-leader result", raw_power)
        else:
            raw_power = deck_power
        leader_power = None if raw_power is None else raw_power.value
        (board_score_rate, board_skill_effect_up), costume_recipes, score_rates, fixed_stat_sum = leader_base(
            leader
        )
        # The board's power joins the modelled stat pool only when the caller passes no
        # `deck_power`: a caller's Overall Power carries it.
        board_power = _board_bonus(leader, members, cfg)[0] if leader_power is None else 0.0
        # the singer-conditional stat power below, kept apart so it survives a
        # caller's Overall Power (`leader_power`), which has no song cast
        cast_power = 0.0
        # The two terms that are functions of the SONG'S CAST rather than of the
        # chart. Both are no-ops for a chart with no cast. Kept per (leader, cast, scope)
        # with the member half: the charts a team is scored on share a few casts.
        cast_key = (leader.id, chart.singers, chart.singer_type)
        cast_hit = cast_terms.get(cast_key) if cfg.board is not None and chart.singers else None
        if cast_hit is not None and cast_hit[0] is raw_power:
            _power, board_score_rate, cast_effect_up, cast_power, cast_up = cast_hit
            board_skill_effect_up += cast_effect_up
            board_power += cast_power
            cast_power += cast_up
        elif cfg.board is not None and chart.singers:
            # `song_score_bonus` at this song's own scope supersedes the pooled
            # `all` bucket `_board_bonus` returned (pooling over-counts `solo` and
            # `group`; on `all` the two agree exactly).
            board_score_rate = cfg.board.song_score_bonus_for(chart.singers, scope=chart.singer_type)
            # ...and the conditional `skill_effect_up` joins the unconditional one:
            # the same addend in `CalcScoreUpRatio`'s parenthesis.
            cast_effect_up = cfg.board.conditional_skill_effect_up_for(
                members, None if leader is None else leader.member, chart.singers
            )
            board_skill_effect_up += cast_effect_up
            # ...and the singer-conditional STAT power (R-044/062/063: "+stat% to
            # all when this holomem sings") joins the board's Overall-Power summand,
            # since `_board_bonus`/`_terms` leave it out as conditional. It also rides
            # on top of a caller's `deck_power`, which has no song cast.
            cast_power = cfg.board.conditional_stat_power_for(
                members, None if leader is None else leader.member, chart.singers
            )
            board_power += cast_power
            # On a caller's Overall Power the cast power also joins each member's
            # Member Power-Up base, as on the deck screen with this song chosen;
            # `overall_power_for` carries the bases (`OverallPower`).
            cast_up = 0.0
            if cast_power and leader_power is not None:
                cast_up = cast_power_up(
                    raw_power, members, None if leader is None else leader.member, cfg, chart.singers
                )
            cast_terms[cast_key] = (raw_power, board_score_rate, cast_effect_up, cast_power, cast_up)
            cast_power += cast_up
        # the outfit's terms on this song's axis (its length places their windows)
        costume_terms: list[_Term] = (
            [
                _term_for(costume, cfg, team_rate_up, state, song_seconds, None, *extra)
                for costume, state, extra in costume_recipes
            ]
            if with_costume_terms
            else []
        )
        return (
            leader,
            leader_power,
            cast_power,
            board_power,
            board_score_rate,
            board_skill_effect_up,
            costume_terms,
            score_rates,
            fixed_stat_sum,
        )

    def walk(
        prepared,
        member_terms: list[_Term],
        cfg: ScoringConfig,
        allowed: tuple[bool, ...] | None = None,
        rows_out: dict | None = None,
    ) -> SongScore:
        """One leader's best slot order over `member_terms` (and its outfit's terms).
        `allowed`: the only orders considered (120 flags in `_PERMUTATIONS` order, one
        outcome of a recipients tie); `None` is every order. `rows_out`: where the note rows
        go (`note_rows` by default)."""
        (
            leader,
            leader_power,
            cast_power,
            board_power,
            board_score_rate,
            board_skill_effect_up,
            costume_terms,
            score_rates,
            fixed_stat_sum,
        ) = prepared
        terms = list(member_terms) + costume_terms

        # Liveness as a bitmask per note (bit `i` is `terms[i]`), so the
        # 120-permutation walk is dict lookups. `times` is ascending
        # (`SongChart.__post_init__`), so `[bisect_left(times, start),
        # bisect_left(times, end))` is exactly `{i : start <= times[i] < end}`
        # (`tests/test_score_song.py` keeps the per-note scan as the reference).
        note_count = len(times)
        # The always-live terms first, so every note starts from their mask (bitwise
        # OR: the order the bits arrive in cannot change the result).
        always_mask = 0
        for bit, term in enumerate(terms):
            if term.special_member is None and term.windows is None:
                always_mask |= 1 << bit  # live for the whole run
        special_terms: list[int] = []
        window_ranges: list[tuple[int, tuple]] = []
        for bit, term in enumerate(terms):
            if term.special_member is not None:
                special_terms.append(bit)
                continue
            if term.windows is None:
                continue
            # `windows == []` falls through here and sets nothing: never live.
            window_ranges.append((bit, _window_note_ranges(times, term.windows)))

        def _spread_liveness() -> list[int]:
            """`fixed_bits`: the mask of non-SPECIAL terms live at each note.
            Only the Python walks need it spread out; a kernel is handed
            `(always_mask, window_ranges)` and spreads it itself."""
            bits = [always_mask] * note_count
            for bit, ranges in window_ranges:
                mask = 1 << bit
                for low, high in ranges:
                    for note_index in range(low, high):
                        bits[note_index] |= mask
            return bits

        fixed_bits: list[int] | None = None

        # `cover_range[bit][slot]`: the half-open note-INDEX range a SPECIAL covers
        # when its member sits in that slot (`cue <= t < cue + duration`).
        cover_range = {
            bit: [
                (
                    bisect_left(times, cue),
                    bisect_left(times, cue + terms[bit].special_duration),
                )
                for cue in chart.special_cues
            ]
            if terms[bit].slot_cover is None
            # a rider term: the boosted ACTIVE window its host's slot covers
            else [
                (0, 0) if span is None else (bisect_left(times, span[0]), bisect_left(times, span[1]))
                for span in terms[bit].slot_cover
            ]
            for bit in special_terms
        }

        pool_cache: dict[int, float] = {}

        def _combined(live: int) -> float:
            """The score rate for a live-set bitmask, memoised per leader."""
            combined = pool_cache.get(live)
            if combined is None:
                live_ratio = _strongest_riders(
                    [term for bit, term in enumerate(terms) if live >> bit & 1 and not term.is_boost]
                )
                live_boost = [term for bit, term in enumerate(terms) if live >> bit & 1 and term.is_boost]
                combined = cfg.stacking_model.combine(
                    [
                        *score_rates,
                        _ratio_at(live_ratio, live_boost, cfg, board_skill_effect_up),
                    ]
                )
                pool_cache[live] = combined
            return combined

        # ------------------------------------------------------------------
        # The 5x5 assignment decomposition, and the two conditions it needs.
        # ------------------------------------------------------------------
        # The permutation-dependent part of the total is a 5x5 (member -> slot)
        # cost matrix, i.e. a linear assignment, under two conditions, both
        # checked here:
        #
        # 1. Only scores are asked for: `note_rows` needs the note walk.
        #    (Power never varies with the order: the stat
        #    stage is order-invariant, `scoring_config.SLOT_ORDER_RULES`.)
        # 2. No note is reachable from two different slots' cue windows by two
        #    different members' SPECIALs (the per-note `max` across them would not
        #    split per slot). This happens on about 3 % of (team, chart) pairs.
        #
        # When both hold, every note is touched by at most one assigned member:
        #
        #     total(perm) = fixed_total + SUM over slots s of delta[perm[s]][s]
        #
        # Every per-note value is `math.ceil(...)` of the walk's expression, so every
        # summand is an integer-valued float far below 2^53 and re-associating the
        # sum is exact: the 120 totals are bit-identical to the walk's, and the
        # strict-`>` tie-break picks the same `member_order`.
        separable_power = note_rows is None
        coupled = False
        if separable_power and special_terms:
            spans = [
                (slot, terms[bit].special_member, lo, hi)
                for bit in special_terms
                for slot, (lo, hi) in enumerate(cover_range[bit])
                if lo < hi
            ]
            for index, (slot_a, member_a, lo_a, hi_a) in enumerate(spans):
                for slot_b, member_b, lo_b, hi_b in spans[index + 1 :]:
                    if slot_a != slot_b and member_a != member_b and lo_a < hi_b and lo_b < hi_a:
                        coupled = True
                        break
                if coupled:
                    break

        if separable_power and not coupled:
            power = (fixed_stat_sum + board_power) if leader_power is None else leader_power + cast_power
            # The identical expression in the identical order as the walk's.
            constant = power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
            kernel_result = None
            # (not when two riders can share a check: the kernel would combine them)
            note_walk_kernel = None if _riders_share_a_check(terms) else _note_walk_kernel()
            if note_walk_kernel is not None and order_totals is None:
                kernel_result = note_walk_kernel(
                    note_weights,
                    (always_mask, window_ranges),
                    constant,
                    terms,
                    score_rates,
                    board_skill_effect_up,
                    special_terms,
                    cover_range,
                    tuple(card.id for card in members),
                    cfg,
                    **({} if allowed is None else {"allowed": allowed}),
                    **fever_kw,
                )
            if kernel_result is not None:
                best_total, best_permutation = kernel_result
                return SongScore(
                    leader_id=leader.id,
                    total_score=best_total,
                    member_order=tuple(members[i].id for i in best_permutation),
                    deck_power=power,
                )
            fixed_bits = _spread_liveness()
            base_values = [0.0] * note_count
            fixed_total = 0.0
            # the fever section's bonuses, `ceil(c x A)` on each awarded `A`, summed apart
            in_fever = None if fever is None else fever.notes
            fixed_bonus = 0.0
            for note_index in range(note_count):
                value = math.ceil(
                    constant * note_weights[note_index] * (1.0 + _combined(fixed_bits[note_index]))
                )
                base_values[note_index] = value
                fixed_total += value
                if in_fever is not None and in_fever[note_index]:
                    fixed_bonus += math.ceil(fever.coefficient * value)  # type: ignore[union-attr]

            bits_by_member: dict[int, list[int]] = {}
            for bit in special_terms:
                bits_by_member.setdefault(terms[bit].special_member, []).append(bit)

            delta = [[0.0] * SPECIAL_CUE_COUNT for _ in range(SPECIAL_CUE_COUNT)]
            delta_bonus = [[0.0] * SPECIAL_CUE_COUNT for _ in range(SPECIAL_CUE_COUNT)]
            for owner, owner_bits in bits_by_member.items():
                for slot in range(SPECIAL_CUE_COUNT):
                    note_extra: dict[int, int] = {}
                    for bit in owner_bits:
                        mask = 1 << bit
                        low, high = cover_range[bit][slot]
                        for note_index in range(low, high):
                            note_extra[note_index] = note_extra.get(note_index, 0) | mask
                    change = 0.0
                    bonus_change = 0.0
                    for note_index, extra in note_extra.items():
                        value = math.ceil(
                            constant
                            * note_weights[note_index]
                            * (1.0 + _combined(fixed_bits[note_index] | extra))
                        )
                        change += value - base_values[note_index]
                        if in_fever is not None and in_fever[note_index]:
                            bonus_change += math.ceil(fever.coefficient * value) - math.ceil(  # type: ignore[union-attr]
                                fever.coefficient * base_values[note_index]  # type: ignore[union-attr]
                            )
                    delta[owner][slot] = change
                    delta_bonus[owner][slot] = bonus_change

            # The 120 sums are enumerated rather than solved (Hungarian): at n=5 the
            # argmax is ~600 additions against a cost-matrix build that is the whole
            # cost, and enumeration reproduces the walk's strict-`>` tie-break.
            best_total: float | None = None  # type: ignore[no-redef]
            best_permutation: tuple[int, ...] | None = None  # type: ignore[no-redef]
            for index, permutation in enumerate(_PERMUTATIONS):
                if allowed is not None and not allowed[index]:
                    continue
                total = fixed_total
                for slot, owner in enumerate(permutation):
                    total += delta[owner][slot]
                if fever is not None:
                    bonus = fixed_bonus
                    for slot, owner in enumerate(permutation):
                        bonus += delta_bonus[owner][slot]
                    total = total + fever.scale * bonus
                if order_totals is not None:
                    order_totals[(leader.id, tuple(members[i].id for i in permutation))] = total
                if best_total is None or total > best_total:
                    best_total = total
                    best_permutation = permutation
            assert best_permutation is not None  # 120 is never an empty walk
            return SongScore(
                leader_id=leader.id,
                total_score=best_total,
                member_order=tuple(members[i].id for i in best_permutation),
                deck_power=power,
            )

        if separable_power and coupled and order_totals is None:
            # The coupled case with an order-invariant power: the kernel walks the
            # 120 orders itself (`hd_walk_general`), bit-identical to the walk below.
            # A SPECIAL rider's boosted ACTIVE window running into the next slot's
            # SPECIAL makes this common, and the Python walk is ~100x the kernel.
            # (not when two riders can share a check: the kernel would combine them)
            note_walk_kernel = None if _riders_share_a_check(terms) else _note_walk_kernel()
            if note_walk_kernel is not None:
                power = (fixed_stat_sum + board_power) if leader_power is None else leader_power + cast_power
                constant = (
                    power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
                )
                kernel_result = note_walk_kernel(
                    note_weights,
                    (always_mask, window_ranges),
                    constant,
                    terms,
                    score_rates,
                    board_skill_effect_up,
                    special_terms,
                    cover_range,
                    tuple(card.id for card in members),
                    cfg,
                    general=True,
                    **({} if allowed is None else {"allowed": allowed}),
                    **fever_kw,
                )
                if kernel_result is not None:
                    best_total, best_permutation = kernel_result
                    return SongScore(
                        leader_id=leader.id,
                        total_score=best_total,
                        member_order=tuple(members[i].id for i in best_permutation),
                        deck_power=power,
                    )

        if separable_power and coupled and order_totals is not None:
            # Every order's total in the coupled case. The notes are cut where a SPECIAL's cover
            # begins or ends at some slot: over the notes between two cuts an order adds one mask to
            # the fixed ones, and few masks occur there over the 120 orders. Each summand is an
            # integer-valued float (see the decomposition above), so summing stretch by stretch is
            # exact and the totals are the walk's below, bit for bit.
            power = (fixed_stat_sum + board_power) if leader_power is None else leader_power + cast_power
            constant = power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
            live_bits = _spread_liveness()
            cuts = sorted(
                {
                    0,
                    note_count,
                    *(edge for bit in special_terms for span in cover_range[bit] for edge in span),
                }
            )

            def _stretch(low: int, high: int, extra: int) -> tuple[float, float]:
                """The notes `[low, high)` with `extra` live too: their sum, and their fever bonuses'."""
                total = bonus = 0.0
                for note_index in range(low, high):
                    value = math.ceil(
                        constant * note_weights[note_index] * (1.0 + _combined(live_bits[note_index] | extra))
                    )
                    total += value
                    if fever is not None and fever.notes[note_index]:
                        bonus += math.ceil(fever.coefficient * value)
                return total, bonus

            always_total = always_bonus = 0.0  # the stretches no slot's SPECIAL reaches
            # the others: their notes, `(mask, member, slots that cover them)` and the sums by mask
            reached: list[tuple[int, int, list[tuple[int, int, tuple[bool, ...]]], dict]] = []
            for low, high in zip(cuts, cuts[1:]):
                covers = [
                    (1 << bit, terms[bit].special_member, tuple(a <= low and high <= b for a, b in spans_of))
                    for bit in special_terms
                    for spans_of in [cover_range[bit]]
                    if any(a <= low and high <= b for a, b in spans_of)
                ]
                if covers:
                    reached.append((low, high, covers, {}))  # type: ignore[arg-type]
                else:
                    total, bonus = _stretch(low, high, 0)
                    always_total, always_bonus = always_total + total, always_bonus + bonus
            walked: SongScore | None = None
            for index, permutation in enumerate(_PERMUTATIONS):
                if allowed is not None and not allowed[index]:
                    continue
                slot_of = [0] * SPECIAL_CUE_COUNT
                for slot, member in enumerate(permutation):
                    slot_of[member] = slot
                total, bonus = always_total, always_bonus
                for low, high, covers, sums in reached:
                    extra = 0
                    for mask, member, slots in covers:
                        if slots[slot_of[member]]:
                            extra |= mask
                    held = sums.get(extra)
                    if held is None:
                        held = sums[extra] = _stretch(low, high, extra)
                    total += held[0]
                    bonus += held[1]
                if fever is not None:
                    total = total + fever.scale * bonus
                member_order = tuple(members[i].id for i in permutation)
                order_totals[(leader.id, member_order)] = total
                if walked is None or total > walked.total_score:
                    walked = SongScore(
                        leader_id=leader.id, total_score=total, member_order=member_order, deck_power=power
                    )
            assert walked is not None  # 120 is never an empty walk
            return walked

        # The reference 120-permutation walk: the fallback for the cases the
        # decomposition cannot serve, and what the tests compare the fast paths to.
        best: SongScore | None = None
        if fixed_bits is None:
            fixed_bits = _spread_liveness()
        for index, permutation in enumerate(_PERMUTATIONS):
            if allowed is not None and not allowed[index]:
                continue
            # `permutation[s]` is the index (into `members`) of the card in slot
            # `s`, so `slot_of[i]` is the slot member `i` occupies.
            slot_of = [0] * SPECIAL_CUE_COUNT
            for slot, member in enumerate(permutation):
                slot_of[member] = slot

            stat_sum = fixed_stat_sum
            power = (stat_sum + board_power) if leader_power is None else leader_power + cast_power

            bits = list(fixed_bits)
            for bit in special_terms:
                mask = 1 << bit
                low, high = cover_range[bit][slot_of[terms[bit].special_member]]
                for note_index in range(low, high):
                    bits[note_index] |= mask

            constant = power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
            total = 0.0
            for note_index in range(len(times)):
                total += math.ceil(constant * note_weights[note_index] * (1.0 + _combined(bits[note_index])))
            if fever is not None:
                bonus = 0.0
                for note_index in range(len(times)):
                    if fever.notes[note_index]:
                        bonus += math.ceil(
                            fever.coefficient
                            * math.ceil(
                                constant * note_weights[note_index] * (1.0 + _combined(bits[note_index]))
                            )
                        )
                total = total + fever.scale * bonus
            candidate = SongScore(
                leader_id=leader.id,
                total_score=total,
                member_order=tuple(members[i].id for i in permutation),
                deck_power=power,
            )
            if order_totals is not None:
                order_totals[(leader.id, candidate.member_order)] = total
            # Strict `>`: ties go to the first permutation
            # `itertools.permutations` reaches, and `members` is caller-fixed,
            # so the reported order is deterministic across runs.
            if best is None or candidate.total_score > best.total_score:
                best = candidate
        assert best is not None  # 120 permutations is never an empty walk
        rows = note_rows if rows_out is None else rows_out
        if rows is not None:
            rows[leader.id] = _note_rows(
                best,
                members,
                terms,
                fixed_bits,
                special_terms,
                cover_range,
                times,
                note_weights,
                _combined,
                music_coefficient,
                perfect_sum,
                board_score_rate,
                chart,
                auto,
                platform,
                fever,
            )
        return best

    def walk_outcomes(prepared, terms_by_outcome: list, cfg_w: ScoringConfig) -> SongScore:
        """`walk` once per outcome of a recipients tie, each over its own orders, and the
        best of them; on an exact tie the earliest order in `_PERMUTATIONS`, as one walk of the
        120 orders (each with its own recipients) keeps the first maximum. Without a tie, the
        one walk."""
        if support_outcomes is None:
            return walk(prepared, terms_by_outcome[0], cfg_w)
        best: SongScore | None = None
        best_index = 0
        best_rows = None
        for (_recipes_o, allowed), terms in zip(support_outcomes, terms_by_outcome):
            rows: dict | None = {} if note_rows is not None else None
            score = walk(prepared, terms, cfg_w, allowed=allowed, rows_out=rows)
            index = _PERMUTATION_INDEX[tuple(member_index_by_id[c] for c in score.member_order)]
            if (
                best is None
                or score.total_score > best.total_score
                or (score.total_score == best.total_score and index < best_index)
            ):
                best, best_index, best_rows = score, index, rows
        if note_rows is not None and best_rows:
            note_rows.update(best_rows)
        assert best is not None  # an outcome always holds at least one order
        return best

    if cooldown_variants is None and note_rows is None:
        scored = _score_by_chart_kernel(
            members,
            leaders,
            chart,
            cfg,
            held,
            prepare_leader,
            leader_base,
            times,
            note_weights,
            perfect_sum,
            music_coefficient,
            forced,
            fever,
            prepared,
            order_totals,
        )
        if scored is not None or prepared is not None:
            return scored

    leader_preps = [prepare_leader(leader) for leader in leaders]
    outcome_recipes = [None] if support_outcomes is None else [r for r, _allowed in support_outcomes]
    built = [member_terms_for(cfg, recipes_use=r) for r in outcome_recipes]
    terms_by_outcome = [terms for terms, _per in built]
    member_terms, per_recipe = built[0]
    if cooldown_variants is None:
        return tuple(walk_outcomes(prepared, terms_by_outcome, cfg) for prepared in leader_preps)
    costume_active = any(c.skill.kind == "ACTIVE" for cs in leader_costumes.values() for c in cs)
    values = None
    plain_result: SongScore | None = None
    lens_mode = os.environ.get("HB_NATIVE_LENS", "0") if cooldown_screen == "with_plain" else "0"
    if cooldown_screen:
        kernel = _cooldown_screen_kernel()
        if (
            kernel is not None
            and cooldown_variants
            and len(leaders) == 1
            and not active_elsewhere
            and not costume_active
            and cfg.stacking_model.name == "additive"
            and cfg.active_stacking_model.name == "max"
        ):
            # with a recipients tie, each outcome's estimate over its own orders and the best
            # of them per variant, as the exact walk takes them
            hosts = _rider_hosts(normal_resolved, member_index_by_id, cfg, chart, times)
            allowed_by_outcome = [None] if support_outcomes is None else [a for _r, a in support_outcomes]
            plain_kernel = getattr(kernel, "with_plain", None) if lens_mode != "0" else None
            if plain_kernel is not None and any(_riders_share_a_check(terms) for terms, _ in built):
                plain_kernel = None
            best_plain: tuple[float, tuple[int, ...]] | None = None
            for recipes_o, (_terms_o, per_o), allowed_o in zip(outcome_recipes, built, allowed_by_outcome):
                spec = _cooldown_screen_spec(
                    members,
                    chart,
                    cfg,
                    times,
                    note_weights if fever is None else _screen_weights(note_weights, fever),
                    perfect_sum,
                    music_coefficient,
                    recipes if recipes_o is None else recipes_o,
                    per_o,
                    team_rate_up,
                    song_seconds,
                    hosts,
                    leader_preps[0],
                    cooldown_variants,
                )
                if spec is not None and allowed_o is not None:
                    spec["allowed"] = allowed_o
                combined = None
                if spec is not None and plain_kernel is not None and cfg.board is not None:
                    combined = plain_kernel(
                        spec, tuple(cfg.board.uptime_for(c.member)[1] for c in members), note_weights, fever
                    )
                if combined is None:
                    plain_kernel = None
                    got = kernel(spec) if spec is not None else None
                else:
                    total, permutation, got = combined
                    if lens_mode == "check" and got != kernel(spec):
                        raise AssertionError("native lens cooldown estimates differ")
                    if (
                        best_plain is None
                        or total > best_plain[0]
                        or (total == best_plain[0] and permutation < best_plain[1])
                    ):
                        best_plain = (total, permutation)
                if got is None:
                    values = None
                    break
                values = list(got) if values is None else [max(a, b) for a, b in zip(values, got)]
            if values is not None and plain_kernel is not None and best_plain is not None:
                leader, leader_power, cast_power, board_power, *_, fixed_stat_sum = leader_preps[0]
                power = fixed_stat_sum + board_power if leader_power is None else leader_power + cast_power
                plain_result = SongScore(
                    leader_id=leader.id,
                    total_score=best_plain[0],
                    member_order=tuple(members[i].id for i in best_plain[1]),
                    deck_power=power,
                )
            if values is not None and fever is not None:
                # the screen takes each note's ceiling at its mean (+0.5); a fever note's bonus
                # `ceil(1.5 A)` on `A = ceil(v)` is on average `1.5 v + FEVER_SCREEN_BIAS`, which
                # its linear weight (`_screen_weights`) leaves out
                lift = fever.scale * FEVER_SCREEN_BIAS * sum(fever.notes)
                values = [v + lift for v in values]
    if values is None:
        # every variant exactly (also the screen's answer when the kernel cannot give one)
        out = []
        for cooldowns in cooldown_variants:
            cfg_v = dataclasses.replace(cfg, board=cfg.board.with_cooldowns(cooldowns))  # type: ignore[union-attr]
            if active_elsewhere or costume_active:
                # `cfg_v` already carries the members' PASSIVE rates (and this call's orders)
                out.append(
                    _score_song(
                        members,
                        leaders,
                        chart,
                        cfg_v,
                        deck_power=deck_power,
                        auto=auto,
                        rider_orders=_ALL_ORDERS if rider_orders is None else rider_orders,
                    )
                )
                continue
            terms_v = [
                member_terms_for(cfg_v, per, recipes_use=r)[0] for r, (_t, per) in zip(outcome_recipes, built)
            ]
            out.append(tuple(walk_outcomes(prepared, terms_v, cfg_v) for prepared in leader_preps))
        if not cooldown_screen:
            return out
        values = [scores[0].total_score for scores in out]
    if cooldown_screen == "with_plain":
        if plain_result is not None:
            if lens_mode == "check" and plain_result != walk_outcomes(leader_preps[0], terms_by_outcome, cfg):
                raise AssertionError("native ordinary lens score or permutation differs")
            return plain_result, values
        return walk_outcomes(leader_preps[0], terms_by_outcome, cfg), values
    return values


def _score_by_chart_kernel(
    members: tuple[Card, ...],
    leaders: tuple[Card, ...],
    chart: SongChart,
    cfg: ScoringConfig,
    held: tuple,
    prepare_leader: Callable,
    leader_base: Callable,
    times: tuple[float, ...],
    note_weights: tuple[float, ...],
    perfect_sum: float,
    music_coefficient: float,
    forced: tuple | None = None,
    fever: FeverBonus | None = None,
    prepared: list[PreparedChartOutcome] | None = None,
    order_totals: dict | None = None,
) -> tuple[SongScore, ...] | None:
    """`_score_song`'s answer with each leader's per-chart step in the chart kernel
    (`CHART_KERNEL`), the team's terms built once per board (`_chart_kernel_spec`, kept in
    `held` with the member half); None when there is no kernel, a model it does not take, or a
    team it declines -- the caller then walks in Python, which gives the same floats. A
    recipients tie is walked outcome by outcome over each one's own orders and the best kept,
    the earliest order on an exact tie, as `walk_outcomes` does."""
    kernel = _chart_kernel()
    if (
        (prepared is None and (kernel is None or _note_walk_kernel() is None))
        or len(chart.special_cues) != SPECIAL_CUE_COUNT
        or cfg.stacking_model.name != "additive"
        or cfg.active_stacking_model.name != "max"
    ):
        return None
    (
        _gates,
        normal_resolved,
        team_rate_up,
        _active_rank,
        member_index_by_id,
        recipes,
        _member_score_rates,
        _stat_entries,
        _active_elsewhere,
        support_outcomes,
    ) = held[2]
    specs = held[4]
    outcomes = [(recipes, None)] if support_outcomes is None else list(support_outcomes)
    # each outcome under its index among the team's outcomes (the key its spec is held
    # under); `forced` (`_forced_outcomes`): only the one holding the asked order
    indexed = list(enumerate(outcomes)) if forced is None else [(o, (r, allowed)) for o, r, allowed in forced]
    song_seconds = times[-1]
    fever_kw = _NO_KEYWORDS if fever is None else {"fever": fever}
    out = []
    for leader in leaders:
        (
            _leader,
            leader_power,
            cast_power,
            board_power,
            board_score_rate,
            board_skill_effect_up,
            _costume_terms,
            score_rates,
            fixed_stat_sum,
        ) = prepare_leader(leader, with_costume_terms=False)
        power = (fixed_stat_sum + board_power) if leader_power is None else leader_power + cast_power
        # the walk's own expression, in its order
        constant = power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
        best: tuple[float, tuple[int, ...]] | None = None
        best_index = 0
        for o, (recipes_o, allowed) in indexed:
            key = (o, *_leader_key(leader, cfg))
            spec = specs.get(key, False)
            if spec is False:
                spec = specs[key] = _chart_kernel_spec(
                    members,
                    recipes_o,
                    leader_base(leader)[1],
                    cfg,
                    team_rate_up,
                    normal_resolved,
                    member_index_by_id,
                )
            if spec is None:
                return None
            if prepared is not None:
                skills = [r for r, _, _, _ in recipes_o] + [r for r, _, _ in leader_base(leader)[1]]
                active_sources = tuple(
                    (
                        t,
                        r.member,
                        float(r.skill.interval),
                        cfg.active_cooldown_reduction.get(r.member, 0.0),
                        cfg.probability_tiers[r.skill.probability_tier],
                        team_rate_up,
                    )
                    for t, (r, row) in enumerate(zip(skills, spec[0], strict=True))
                    if row[0] == 2
                )
                rider_rates = tuple(
                    _as_rate(float(host.skill.rider.magnitude))  # type: ignore[attr-defined]
                    for host in _rider_host_skills(normal_resolved)
                )
                prepared.append(
                    PreparedChartOutcome(
                        spec,
                        times,
                        note_weights,
                        chart.special_cues,
                        song_seconds,
                        power,
                        music_coefficient,
                        perfect_sum,
                        board_score_rate,
                        score_rates,
                        board_skill_effect_up,
                        allowed,
                        fever,
                        active_sources,
                        rider_rates,
                        fixed_stat_sum,
                        _active_elsewhere
                        or any(r.skill.kind == "ACTIVE" for r in held[5].get(leader.id, ())),
                        tuple(
                            cfg.board.uptime_for(card.member)[0] if cfg.board is not None else 0.0
                            for card in members
                        ),
                    )
                )
                continue
            assert kernel is not None
            if order_totals is not None:
                totals: list[float] = []
                fever_kw = {**fever_kw, "orders": totals}
            got = kernel(
                spec,
                times,
                note_weights,
                chart.special_cues,
                song_seconds,
                constant,
                score_rates,
                board_skill_effect_up,
                allowed,
                **fever_kw,
            )
            if got is None:
                return None
            if order_totals is not None:
                order_totals.update(
                    ((leader.id, tuple(members[i].id for i in p)), t)
                    for k, (p, t) in enumerate(zip(_PERMUTATIONS, totals, strict=True))
                    if allowed is None or allowed[k]
                )
            index = _PERMUTATION_INDEX[got[1]]
            if best is None or got[0] > best[0] or (got[0] == best[0] and index < best_index):
                best, best_index = got, index
        if prepared is not None:
            continue
        assert best is not None  # an outcome always holds at least one order
        out.append(
            SongScore(
                leader_id=leader.id,
                total_score=best[0],
                member_order=tuple(members[i].id for i in best[1]),
                deck_power=power,
            )
        )
    return tuple(out)


def _chart_kernel_spec(
    members: tuple[Card, ...],
    recipes: list,
    costume_recipes: Sequence[tuple],
    cfg: ScoringConfig,
    team_rate_up: float,
    normal_resolved,
    member_index_by_id: Mapping[str, int],
) -> tuple | None:
    """One leader's terms as the chart kernel reads them (`CHART_KERNEL`), with everything no
    chart moves: per term, in the walk's order (the members' recipes, then the outfit's), `(kind,
    bucket, is_boost, owner, has recipients, recipients mask, SPECIAL member, combo gate (0 none,
    1 at least, 2 at most), its count, a member's term, magnitude, occupancy, an ACTIVE's interval
    or a SPECIAL's duration..., the magnitudes a combo-gated override takes on the checks or cues
    reached and missed)`; per term and rider host, the occupancy of the boosted extra roll (-1: none,
    `_rider_terms`); per host `(member, gate (0 off, 1 on, 2 at least, 3 at most), count,
    duration)`. Owners and recipients are indices into `members`; buckets are numbered in order
    of first appearance, as `notewalk.pack_terms` numbers them. None for a team the kernel does
    not take."""
    index = {card.id: i for i, card in enumerate(members)}
    gates = {"off": 0, "on": 1, "gte": 2, "lte": 3}
    hosts = []
    for host in _rider_host_skills(normal_resolved):
        kind, count = _rider_gate(host, cfg)
        if kind in ("gte", "lte") and type(count) is not int:
            return None
        hosts.append(
            (
                member_index_by_id[host.card_id],
                _as_rate(float(host.skill.rider.magnitude)),  # type: ignore[attr-defined]
                gates[kind],
                count or 0,
                float(host.skill.duration),  # type: ignore[arg-type]
            )
        )
    buckets: dict = {}
    rows: list[tuple] = []
    rider_q: list[float] = []

    def place(term: _Term, resolved: ResolvedSkill, state: str, member_term: bool) -> bool:
        interval = duration = hit = miss = 0.0
        combo = count = 0
        if state != "applied":
            kind = 1
        elif resolved.skill.kind == "ACTIVE":
            kind = 2
            interval, duration = _active_lattice(resolved, cfg)
        elif term.special_member is not None:
            kind, duration = 3, float(term.special_duration)
        else:
            kind = 0
        # `_combo_split`'s rule: an ACTIVE split by check, a SPECIAL by cue
        rule = _combo_override(resolved, cfg) if member_term and kind in (2, 3) else None
        if rule is not None:
            high, base, condition = rule
            if type(condition.count) is not int:
                return False
            combo, count = (2 if condition.operator == "lte" else 1), condition.count
            hit = _combo_term_magnitude(resolved, cfg, high)
            miss = _combo_term_magnitude(resolved, cfg, base)
        targets_ = term.targets
        rows.append(
            (
                kind,
                buckets.setdefault(term.bucket, len(buckets)),
                1 if term.is_boost else 0,
                index.get(term.owner, -1),  # type: ignore[arg-type]
                0 if targets_ is None else 1,
                0 if targets_ is None else sum(1 << index[c] for c in targets_ if c in index),
                -1 if term.special_member is None else term.special_member,
                combo,
                count,
                1 if member_term else 0,
                float(term.magnitude),
                float(term.occupancy),
                interval,
                duration,
                hit,
                miss,
                term.active_boost,
            )
        )
        for _member, rate, _gate, _count, _duration in hosts:
            q = -1.0
            if member_term and term.active_base is not None and term.occupancy > 0.0:
                boosted = cfg.activation_rate_model.apply(term.active_base, term.active_rate + rate)
                if not (term.occupancy >= 1.0 or boosted <= term.occupancy):
                    q = (boosted - term.occupancy) / (1.0 - term.occupancy)
            rider_q.append(q)
        return True

    for resolved, state, member, member_targets in recipes:
        term = _term_for(resolved, cfg, team_rate_up, state, -1.0, member, member_targets)
        if not place(term, resolved, state, True):
            return None
    for costume, state, extra in costume_recipes:
        term = _term_for(costume, cfg, team_rate_up, state, -1.0, None, *extra)
        if not place(term, costume, state, False):
            return None
    return (
        tuple(rows),
        tuple(rider_q),
        tuple((member, gate, count, duration) for member, _rate, gate, count, duration in hosts),
    )


# `_variant_cooldowns`' last answers. A frequency-count chooser screens ONE tuple of variants
# on chart after chart (`parallel_refine.ChartCounts`: up to 1,024 variants, every chart of a
# team); the key is that tuple's identity (held in the entry, so the id is never reused) and
# everything else the list reads
_VARIANT_COOLDOWNS: dict[tuple, tuple] = {}
_VARIANT_COOLDOWNS_HELD = 16


def _variant_cooldowns(
    variants: tuple[Mapping[str, float], ...], holomems: tuple[str, ...], base: tuple[float, ...]
) -> tuple[float, ...]:
    """Each variant's cooldown shortening of each member, flat (`[variant][member]`): the
    variant's own, else the board's (`base`), as the cooldown-screen kernel reads them."""
    key = (id(variants), holomems, base)
    hit = _VARIANT_COOLDOWNS.get(key)
    if hit is not None and hit[0] is variants:
        return hit[1]
    cd = tuple(float(variant.get(h, b)) for variant in variants for h, b in zip(holomems, base))
    if len(_VARIANT_COOLDOWNS) >= _VARIANT_COOLDOWNS_HELD:
        _VARIANT_COOLDOWNS.clear()
    _VARIANT_COOLDOWNS[key] = (variants, cd)
    return cd


def _cooldown_screen_spec(
    members,
    chart,
    cfg,
    times,
    note_weights,
    perfect_sum,
    music_coefficient,
    recipes,
    per_recipe,
    team_rate_up,
    song_seconds,
    hosts,
    prepared,
    variants,
) -> dict | None:
    """The team as the cooldown-screen kernel reads it (`screen_song_cooldown_variants`):
    the terms no cooldown moves (with their liveness), each ACTIVE skill's lattice and
    combo-gated override, the SPECIAL activation-rate riders on its checks, and each
    variant's per-member cooldown. Term fields are `notewalk.pack_terms`' (owner and
    recipients as member indices). None when a term has a shape the kernel does not model."""
    (
        _leader,
        leader_power,
        cast_power,
        board_power,
        board_score_rate,
        board_skill_effect_up,
        costume_terms,
        score_rates,
        fixed_stat_sum,
    ) = prepared
    power = (fixed_stat_sum + board_power) if leader_power is None else leader_power + cast_power
    constant = power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
    index = {card.id: i for i, card in enumerate(members)}
    buckets: dict = {}

    def head(term) -> list[int]:
        targets = term.targets
        return [
            buckets.setdefault(term.bucket, len(buckets)),
            1 if term.is_boost else 0,
            index.get(term.owner, -1),
            0 if targets is None else 1,
            0 if targets is None else sum(1 << index[c] for c in targets if c in index),
        ]

    def cover(term) -> list[int]:
        flat: list[int] = []
        if term.slot_cover is not None:  # a SPECIAL split by the combo at each cue
            for span in term.slot_cover:
                flat += (0, 0) if span is None else (bisect_left(times, span[0]), bisect_left(times, span[1]))
            return flat
        for cue in chart.special_cues:
            flat += (bisect_left(times, cue), bisect_left(times, cue + term.special_duration))
        return flat

    fixed_i: list[int] = []
    fixed_d: list[float] = []

    def add_fixed(term) -> int | None:
        if term.special_member is not None:
            if term.rider_base is not None or len(chart.special_cues) != SPECIAL_CUE_COUNT:
                return None
            live, member, slots = 2, term.special_member, cover(term)
        elif term.windows is None:
            live, member, slots = 0, -1, [0] * (2 * SPECIAL_CUE_COUNT)
        elif term.windows == ():
            live, member, slots = 1, -1, [0] * (2 * SPECIAL_CUE_COUNT)
        else:
            return None
        fixed_i.extend(head(term) + [live, member] + slots)
        fixed_d.extend((float(term.magnitude), float(term.occupancy)))
        return len(fixed_d) // 2 - 1

    active_i: list[int] = []
    active_d: list[float] = []
    rider_host: list[int] = []
    rider_q: list[float] = []
    order: list[int] = []
    for k, (resolved, state, member, member_targets) in enumerate(recipes):
        if resolved.skill.kind != "ACTIVE":
            for term in per_recipe[k]:
                at = add_fixed(term)
                if at is None:
                    return None
                order += (0, at)
            continue
        if state != "applied":
            continue  # never live: no term to place
        term = _term_for(resolved, cfg, team_rate_up, state, song_seconds, member, member_targets)
        if term.special_member is not None or term.windows is None:
            return None
        # `_combo_split`'s rule, read once: the override's magnitude on the checks reached
        combo, count, single, hit, miss = 0, 0, float(term.magnitude), 0.0, 0.0
        rule = _combo_override(resolved, cfg)
        if rule is not None:
            high, base, condition = rule
            combo = 2 if condition.operator == "lte" else 1
            count = int(condition.count)
            hit = _combo_term_magnitude(resolved, cfg, high)
            miss = _combo_term_magnitude(resolved, cfg, base)
        first = len(rider_q)
        if term.active_base is not None and 0.0 < term.occupancy < 1.0:
            for h, (_member, rate, _spans) in enumerate(hosts):
                boosted = cfg.activation_rate_model.apply(term.active_base, term.active_rate + rate)
                if boosted > term.occupancy:
                    rider_host.append(h)
                    rider_q.append((boosted - term.occupancy) / (1.0 - term.occupancy))
        active_i.extend(head(term) + [member, combo, count, first, len(rider_q) - first])
        active_d.extend(
            (
                float(term.occupancy),
                float(resolved.skill.interval),
                float(resolved.skill.duration),
                float(cfg.active_cooldown_reduction.get(resolved.member, 0.0)),
                single,
                hit,
                miss,
                term.active_boost,
            )
        )
        order += (1, len(active_d) // 8 - 1)
    host_i: list[int] = []
    host_d: list[float] = []
    for member, _rate, spans in hosts:
        if len(spans) != SPECIAL_CUE_COUNT:
            return None
        host_i.append(member)
        host_i.extend(0 if span is None else 1 for span in spans)
        for span in spans:
            host_d.extend((0.0, 0.0) if span is None else (float(span[0]), float(span[1])))
    costume: list[int] = []
    for term in costume_terms:
        at = add_fixed(term)
        if at is None:
            return None
        costume.append(at)
    cd = _variant_cooldowns(
        variants,
        tuple(card.member for card in members),
        tuple(cfg.board.uptime_for(card.member)[1] for card in members),
    )
    return {
        "times": times,
        "note_weights": note_weights,
        "song_seconds": float(song_seconds),
        "constant": constant,
        "score_rates": [float(r) for r in score_rates],
        "skill_effect_up": float(board_skill_effect_up),
        "fixed_i": fixed_i,
        "fixed_d": fixed_d,
        "active_i": active_i,
        "active_d": active_d,
        "rider_host": rider_host,
        "rider_q": rider_q,
        "host_i": host_i,
        "host_d": host_d,
        "order": order,
        "costume": costume,
        "cd": cd,
        "variants": len(variants),
    }


@dataclass(frozen=True, slots=True)
class NoteRow:
    """One note of a team's run at its best slot order (`score_song_detailed(note_rows=)`).

    `base_value` is the note's score with no skill (`constant x judgement x (1 + combo)`,
    unrounded); `skill_rate` the expected skill multiplier at that instant (the `E[max]` of
    the live ACTIVEs times the live boosts, plus the always-on rates); `expected_value` =
    `ceil(base_value x (1 + skill_rate))`, the term the run's Expected adds up. `actives`:
    the ACTIVE score-up effects live at the note, strongest first, as `(card id, multiplier,
    chance it fired)`; `boosts`: the live SPECIAL / support boosts, `(card id, boost)`."""

    index: int
    time: float
    combo: int
    judgement: float
    combo_bonus: float
    base_value: float
    skill_rate: float
    expected_value: int
    actives: tuple[tuple[str | None, float, float], ...]
    boosts: tuple[tuple[str | None, float], ...]
    # Multi Live: the fever section's bonus on this note, `ceil(1.5 x expected_value)` (0
    # outside the section or solo); the run adds `FeverBonus.scale` x these
    fever_bonus: int = 0


def _note_rows(
    best,
    members,
    terms,
    fixed_bits,
    special_terms,
    cover_range,
    times,
    note_weights,
    combined,
    music_coefficient,
    perfect_sum,
    board_score_rate,
    chart,
    auto,
    platform,
    fever: FeverBonus | None = None,
) -> list[NoteRow]:
    """`best`'s note-by-note terms, rebuilt with the reference walk's own expressions (same
    liveness, same constant, same `ceil`), so they add up to `best.total_score` exactly: the
    `expected_value`s, plus `fever.scale` x the `fever_bonus`es in Multi Live."""
    index_of = {card.id: i for i, card in enumerate(members)}
    permutation = [index_of[card_id] for card_id in best.member_order]
    slot_of = [0] * SPECIAL_CUE_COUNT
    for slot, member in enumerate(permutation):
        slot_of[member] = slot
    bits = list(fixed_bits)
    for bit in special_terms:
        mask = 1 << bit
        low, high = cover_range[bit][slot_of[terms[bit].special_member]]
        for note_index in range(low, high):
            bits[note_index] |= mask
    constant = (
        best.deck_power * SCORE_COEFFICIENT * music_coefficient / perfect_sum * (1.0 + board_score_rate)
    )
    rows: list[NoteRow] = []
    for note_index, note in enumerate(chart.notes):
        live = bits[note_index]
        rate = combined(live)
        base = constant * note_weights[note_index]
        actives = sorted(
            (
                (term.owner, term.magnitude, term.occupancy)
                for bit, term in enumerate(terms)
                if live >> bit & 1 and not term.is_boost
            ),
            key=lambda a: -a[1],
        )
        boosts = tuple(
            (term.owner, term.magnitude)
            for bit, term in enumerate(terms)
            if live >> bit & 1 and term.is_boost
        )
        combo = 0 if auto else note_index + 1
        awarded = int(math.ceil(base * (1.0 + rate)))
        rows.append(
            NoteRow(
                index=note_index,
                time=times[note_index],
                combo=combo,
                judgement=(note.auto_permil if auto else note.perfect_permil_for(platform)) / 1000.0,
                combo_bonus=0.0 if auto else chart.combo_coefficient(combo),
                base_value=base,
                skill_rate=rate,
                expected_value=awarded,
                actives=tuple(actives),
                boosts=boosts,
                fever_bonus=(
                    int(math.ceil(fever.coefficient * awarded))
                    if fever is not None and fever.notes[note_index]
                    else 0
                ),
            )
        )
    return rows


def _support_state(
    resolved: ResolvedSkill,
    members: tuple[Card, ...],
    cfg: ScoringConfig,
    state: str,
    active_rank: dict[str, float] | None,
) -> tuple[str, frozenset[str] | None]:
    """`scoring._bucket_term`'s support rule, restated for the timeline: a support
    whose resolved target set is empty contributes nothing.

    Returned as a state, so `_term_for` zeroes both magnitude and occupancy through
    the shared `_bucket_entry` path. The second element is
    `scoring._support_targets`' answer (`None` for a team-wide support, the resolved
    recipient set for a count-targeted one), the targeting the ranking drivers use."""
    if state != "applied":
        return state, None
    target_ids = targets.resolve_target_card_ids(
        resolved.skill.target,
        resolved.card_id,
        members,
        STAT_NAMES,
        cfg.target_selection_model,
        cfg.target_under_supply,
        rank_values=active_rank,
    )
    if not target_ids:
        return "gate_not_met", None
    return "applied", _support_targets(resolved, target_ids)
