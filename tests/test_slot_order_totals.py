"""Every slot order's total where two SPECIALs cover the same notes.

The totals do not split by slot there, so the scorer sums them by stretches of notes between the edges
of the SPECIALs' covers. They are held against the note-by-note walk (`note_rows` asks for it)."""

from __future__ import annotations

import dataclasses

import pytest
from support.builders import CERTAIN_TIERS, make_card, make_scoring_config, make_skill

from hbuilder.domain import song
from hbuilder.domain.card import EffectTarget
from hbuilder.domain.song import ChartNote, SongChart, score_song_detailed

LEADER = make_card("card-L", type_="Cool")


def _chart(gap: float) -> SongChart:
    """Notes of many weights, some at one time, and cues `gap` seconds apart."""
    return SongChart(
        music_id="m0001",
        difficulty="EXPERT",
        difficulty_level=26,
        live_score_coefficient_permil=4,
        notes=tuple(
            ChartNote(time=0.5 * (t - t % 3), perfect_permil=700 + 37 * (t % 23)) for t in range(2, 170)
        ),
        special_cues=tuple(12.0 + gap * k for k in range(5)),
        fever=(14.0, 41.0),
    )


def _members(tied: bool):
    """Three SPECIALs of different lengths and strengths over five ACTIVEs; `tied`: two ACTIVEs tie for a
    one-card support, which splits the orders between two recipients."""

    def active(interval, duration, magnitude):
        return make_skill(
            "ACTIVE",
            family="conditional_score_up",
            effect_type="score",
            duration=duration,
            interval=interval,
            probability_tier="High",
            magnitude=magnitude,
        )

    def special(duration, magnitude):
        return make_skill(
            "SPECIAL", family="score_support", effect_type="score", duration=duration, magnitude=magnitude
        )

    support = make_skill(
        "PASSIVE",
        family="score_support",
        effect_type="score",
        magnitude=60.0,
        target=EffectTarget(kind="type", value="Cute", count=1),
    )
    return (
        make_card("card-a", type_="Cute", active=active(20.0, 10.0, 50.0), special=special(8.0, 80.0)),
        make_card("card-b", type_="Cute", active=active(25.0, 12.0, 50.0 if tied else 49.0)),
        make_card("card-c", type_="Cool", active=active(30.0, 9.0, 40.0), special=special(11.0, 40.0)),
        make_card("card-d", type_="Cool", active=active(17.0, 6.0, 30.0), special=special(6.5, 65.0)),
        make_card("card-s", type_="Cute", passive=support),
    )


@pytest.mark.parametrize("tied", [False, True])
@pytest.mark.parametrize("fever_weight", [0.0, 1.5, 0.25])
@pytest.mark.parametrize("gap", [2.0, 4.5, 7.0, 10.0])
def test_every_order_s_total_is_the_reference_walk_s_where_specials_overlap(gap, fever_weight, tied):
    members, chart = _members(tied), _chart(gap)
    cfg = dataclasses.replace(make_scoring_config(probability_tiers=CERTAIN_TIERS), fever_weight=fever_weight)
    assert (song._member_setup(members, cfg)[-1] is not None) == tied
    reference: dict = {}
    score_song_detailed(members, (LEADER,), chart, cfg, order_totals=reference, note_rows={})
    totals: dict = {}
    best = score_song_detailed(members, (LEADER,), chart, cfg, order_totals=totals)[0]
    assert len(totals) == 120 and len(set(totals.values())) > 20
    assert list(totals.items()) == list(reference.items())
    assert best == score_song_detailed(members, (LEADER,), chart, cfg)[0]
    assert best.total_score == max(totals.values())
