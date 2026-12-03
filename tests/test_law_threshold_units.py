"""A threshold on a run law is compared in published points, not in the law's scaled units.

A Multi Live law is built in units of `1 / m` score (`m = 1.5 / fever_weight`). The row's figure,
in points, times `m` is not always the whole number of units it stands for (145.0714... x 14 =
2031.0000000000002), so a single atom AT the threshold must still count as reached."""

from __future__ import annotations

import dataclasses
import math

import pytest
from support.builders import FIXTURE_CARDS_PATH, make_scoring_config

from hbuilder.domain.loader import load_cards
from hbuilder.domain.song import ChartNote, SongChart
from hbuilder.domain.song_distribution import _summary, best_of_n, run_score_distribution


def _one_note_in_fever() -> SongChart:
    return SongChart(
        music_id="m0001",
        difficulty="EXPERT",
        difficulty_level=26,
        live_score_coefficient_permil=4,
        notes=(ChartNote(time=15.0, perfect_permil=1000),),
        special_cues=(1.0, 2.0, 3.0, 4.0, 5.0),
        fever=(10.0, 20.0),
    )


def _law(score=None, keep_law=False, divisor=14, power=35.0):
    cards = load_cards(FIXTURE_CARDS_PATH)
    leader, members = cards[0], tuple(cards[1:6])
    cfg = dataclasses.replace(make_scoring_config(), fever_weight=1.5 / divisor)
    order = [c.id for c in members]
    return run_score_distribution(
        members, leader, _one_note_in_fever(), cfg, order, power, score=score, keep_law=keep_law
    )


def test_a_single_atom_at_a_fractional_expected_is_reached():
    plain = _law(keep_law=True)
    assert plain["support"] == 1 and plain["min"] == plain["max"]
    expected = plain["expected_total"]
    assert expected != int(expected)  # a fractional score: the case the units got wrong
    got = _law(score=expected)
    assert got["below_score"] == 0.0
    assert got["at_least_score"] == pytest.approx(1.0)
    # and the best of n on the same (points) law
    bon = best_of_n(plain["law"], 3, score=expected)
    assert bon["run_percentile"] == 0.0 and bon["chance_to_reach"] == pytest.approx(1.0)


def test_a_threshold_a_hair_above_the_atom_is_not_reached():
    plain = _law(keep_law=True)
    atom = plain["max"]
    above = atom + 1.0 / 28  # half a law unit above, in points
    got = _law(score=above)
    assert got["below_score"] == pytest.approx(1.0) and got["at_least_score"] == 0.0
    assert best_of_n(plain["law"], 1, score=above)["chance_to_reach"] == 0.0


@pytest.mark.parametrize(("divisor", "power"), [(14, 35.0), (7, 120.0), (14, 120.0), (7, 35.0)])
def test_the_atom_and_its_neighbouring_doubles(divisor, power):
    """At the atom and one ulp below it the run reaches the threshold; one ulp above it, it does
    not (nothing is published there). Each tail is summed on its own: 0, not -4e-16."""
    plain = _law(keep_law=True, divisor=divisor, power=power)
    atom = plain["max"]
    for t in (atom, math.nextafter(atom, -math.inf)):
        got = _law(score=t, divisor=divisor, power=power)
        assert got["below_score"] == 0.0 and got["at_least_score"] == pytest.approx(1.0), t
        assert best_of_n(plain["law"], 1, score=t)["chance_to_reach"] == pytest.approx(1.0), t
    above = math.nextafter(atom, math.inf)
    got = _law(score=above, divisor=divisor, power=power)
    assert got["at_least_score"] == 0.0 and got["below_score"] == pytest.approx(1.0)
    assert best_of_n(plain["law"], 5, score=above)["chance_to_reach"] == 0.0


def test_two_large_neighbouring_atoms_do_not_tie():
    """Two whole scores one point apart at 2.5e12: at the top one, only its own mass reaches."""
    law = [(2493200000001, 0.54), (2493200000002, 0.46)]
    top = 2493200000002
    out = _summary({v: p for v, p in law}, 0, 10, 1, score=top)
    assert out["at_least_score"] == pytest.approx(0.46) and out["below_score"] == pytest.approx(0.54)
    assert best_of_n(law, 1, score=top)["chance_to_reach"] == pytest.approx(0.46)
    assert best_of_n(law, 1, score=math.nextafter(top, math.inf))["chance_to_reach"] == 0.0
    assert best_of_n(law, 1, score=math.nextafter(top, -math.inf))["chance_to_reach"] == pytest.approx(0.46)


def _many_notes_in_fever() -> SongChart:
    return SongChart(
        music_id="m0001",
        difficulty="EXPERT",
        difficulty_level=26,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=0.5 * t, perfect_permil=1000) for t in range(1, 240)),
        special_cues=(10.0, 30.0, 50.0, 70.0, 90.0),
        fever=(40.0, 80.0),
    )


@pytest.mark.parametrize("divisor", [2**40, 14])
def test_every_published_atom_and_its_neighbours(divisor):
    """With a divisor as fine as 2**40 (the law admits it) every published atom is its own: P(S
    >= a) is the published mass at and above `a`, the same one ulp below it, and one ulp above it
    the mass strictly above `a` (a relative tolerance merged two interior atoms near 1683 points,
    2.56e-10 points apart)."""
    cards = load_cards(FIXTURE_CARDS_PATH)
    leader, members = cards[0], tuple(cards[1:6])
    cfg = dataclasses.replace(make_scoring_config(), fever_weight=1.5 / divisor)
    order = [c.id for c in members]
    chart = _many_notes_in_fever()
    whole = run_score_distribution(members, leader, chart, cfg, order, 600.0, keep_law=True)
    law = whole["law"]
    assert whole["exact"] and len(law) > 2
    atoms = [law[0], law[len(law) // 2], law[-2], law[-1]]
    for a, _p in atoms:
        at_or_above = sum(p for v, p in law if v >= a)
        above = sum(p for v, p in law if v > a)
        for t, want in (
            (a, at_or_above),
            (math.nextafter(a, -math.inf), at_or_above),
            (math.nextafter(a, math.inf), above),
        ):
            got = run_score_distribution(members, leader, chart, cfg, order, 600.0, score=t)
            assert got["at_least_score"] == pytest.approx(want, abs=1e-12), (a, t)
            assert best_of_n(law, 1, score=t)["chance_to_reach"] == pytest.approx(want, abs=1e-12), (a, t)
