"""Multi Live FEVER: the bonus is paid on the awarded integer, as the client pays it.

`MultiLiveLogicControllerBase::UpdateScore` awards a note `A = ceil(v)` (`CalcScore`, times the
no-life factor, 1.0 while the life holds) and, for a note inside the fever section, hands that
integer to `TryCalcPersonalBonusScore`, which pays a separate `ceil(A x 1.5)`
(`liveMultiFeverScoreCoefficientPermilMultiply` 500, `liveMultiBonusScoreCoefficientPermilMultiply`
1000). A run is valued `SUM A + (fever_weight / 1.5) x SUM bonus` (`song.FeverBonus`)."""

from __future__ import annotations

import dataclasses
import math
from fractions import Fraction
from pathlib import Path

import pytest
from support.builders import CERTAIN_TIERS, certain_config, make_card, make_scoring_config, make_skill

from hbuilder.domain.card import Stats
from hbuilder.domain.song import (
    FEVER_BONUS_COEFFICIENT,
    ChartNote,
    OverallPower,
    SongChart,
    score_song_detailed,
)
from hbuilder.domain.song_chart import load_charts
from hbuilder.domain.song_distribution import run_expected_total, run_score_distribution

REPO = Path(__file__).resolve().parents[1]
CHARTS = REPO / "tools/recon/proxy/dumps/charts.json"
POWER = 300_013
# Event Points in Multi Live on a relay room (`marathon.multi_points_fever_weight(75_000)`)
EP_WEIGHT = FEVER_BONUS_COEFFICIENT * 15_000 / (75_000 + 15_000)


def _m0405():
    library = load_charts(CHARTS)
    if library is None or library.get("m0405", "EXPERT") is None:
        pytest.skip("the versioned charts.json does not carry m0405")
    return library.get("m0405", "EXPERT")


def _client_awards(chart: SongChart) -> list[int]:
    """Each note's `A` for a team without skills or board at `POWER`, in exact fractions:
    `ceil(OP x 2.3 x MC x K / PS x w x (1 + combo))`."""
    weights = [1050 if n.flick else n.perfect_permil for n in chart.notes]
    ps = Fraction(sum(weights) + 100 * chart.hidden_points, 1000)
    mc = 1 + Fraction(chart.live_score_coefficient_permil * (chart.difficulty_level - 5), 1000)
    base = POWER * Fraction(23, 10) * mc * Fraction(chart.score_coefficient_permyriad, 10000) / ps
    return [
        math.ceil(base * Fraction(w, 1000) * (1 + Fraction(min(10, j // 100), 100)))
        for j, w in enumerate(weights, 1)
    ]


def _plain_team():
    cards = [make_card(f"card-{i}") for i in range(6)]
    return tuple(cards[1:]), cards[0]


def _score(chart, members, leader, weight):
    cfg = dataclasses.replace(certain_config(platform="mobile"), fever_weight=weight)
    return score_song_detailed(
        members, (leader,), chart, cfg, deck_power=OverallPower.fixed(POWER), auto=False
    )[0].total_score


def test_m0405_multi_contribution_is_the_clients_integer():
    chart = _m0405()
    members, leader = _plain_team()
    awards = _client_awards(chart)
    inside = [chart.in_fever(n.time) for n in chart.notes]
    bonus = sum(math.ceil(Fraction(3, 2) * a) for a, f in zip(awards, inside) if f)
    assert _score(chart, members, leader, 0.0) == sum(awards)  # solo: unchanged
    # the room's contribution: every A, plus ceil(1.5 A) on the fever notes
    assert _score(chart, members, leader, FEVER_BONUS_COEFFICIENT) == sum(awards) + bonus
    if (chart.score_coefficient_permyriad, len(chart.notes), sum(inside)) == (10904, 1262, 196):
        # the chart of client 1.3.0 (K 10904, 1,262 notes, 196 of them of fever): its exact figures
        assert (sum(awards), sum(awards) + bonus) == (827_347, 1_059_552)
    # Event Points in Multi: the same bonuses at the room's weight
    assert _score(chart, members, leader, EP_WEIGHT) == pytest.approx(
        sum(awards) + EP_WEIGHT / FEVER_BONUS_COEFFICIENT * bonus, rel=0, abs=1e-6
    )


def test_m0405_holds_a_note_where_weighing_before_the_ceiling_differs():
    """Weighing a fever note before its ceiling, `ceil(2.5 v)`, is not the client's `A + ceil(1.5 A)`."""
    chart = _m0405()
    weights = [1050 if n.flick else n.perfect_permil for n in chart.notes]
    ps = Fraction(sum(weights) + 100 * chart.hidden_points, 1000)
    mc = 1 + Fraction(chart.live_score_coefficient_permil * (chart.difficulty_level - 5), 1000)
    base = POWER * Fraction(23, 10) * mc * Fraction(chart.score_coefficient_permyriad, 10000) / ps
    differ = 0
    for j, (w, note) in enumerate(zip(weights, chart.notes), 1):
        if not chart.in_fever(note.time):
            continue
        v = base * Fraction(w, 1000) * (1 + Fraction(min(10, j // 100), 100))
        a = math.ceil(v)
        differ += math.ceil(Fraction(5, 2) * v) != a + math.ceil(Fraction(3, 2) * a)
    assert differ > 0


# A short chart with SPECIAL cues inside the fever section, so the slot order moves the bonus.
CHART = SongChart(
    music_id="m0001",
    difficulty="EXPERT",
    difficulty_level=26,
    live_score_coefficient_permil=4,
    notes=tuple(ChartNote(time=float(t), perfect_permil=1000) for t in range(1, 80)),
    special_cues=(10.0, 25.0, 40.0, 55.0, 70.0),
    fever=(30.0, 62.0),
)


def _special_team():
    big, small = (
        Stats(performance=900, technique=870, sense=910),
        Stats(performance=13, technique=11, sense=17),
    )
    members = tuple(
        make_card(
            f"card-{x}",
            stats=big if i < 3 else small,
            special=make_skill(
                "SPECIAL",
                family="conditional_score_up",
                effect_type="score",
                duration=7.0 + i,
                magnitude=300.0 + 170.0 * i,
            ),
        )
        for i, x in enumerate("ABCDE")
    )
    return members, make_card("card-L", stats=small)


def _cfg(weight):
    return dataclasses.replace(
        make_scoring_config(probability_tiers=CERTAIN_TIERS),
        song_absolute_deck_power=False,
        fever_weight=weight,
    )


@pytest.mark.parametrize("weight", [FEVER_BONUS_COEFFICIENT, EP_WEIGHT])
def test_the_decomposition_and_the_reference_walk_agree_in_multi(weight):
    members, leader = _special_team()
    fast = score_song_detailed(members, (leader,), CHART, _cfg(weight))[0]
    totals: dict = {}
    score_song_detailed(members, (leader,), CHART, _cfg(weight), order_totals=totals, note_rows={})
    decomposed: dict = {}
    score_song_detailed(members, (leader,), CHART, _cfg(weight), order_totals=decomposed)
    assert list(decomposed.items()) == list(totals.items())
    # the reference walk's best: the highest total, the first order reaching it
    best = max(totals.values())
    first = next(order for (_leader, order), total in totals.items() if total == best)
    assert (fast.total_score, fast.member_order) == (best, first)


@pytest.mark.parametrize("weight", [FEVER_BONUS_COEFFICIENT, EP_WEIGHT])
def test_note_rows_add_up_to_the_multi_total(weight):
    members, leader = _special_team()
    rows: dict = {}
    best = score_song_detailed(members, (leader,), CHART, _cfg(weight), note_rows=rows)[0]
    notes = rows[leader.id]
    paid = [r for r in notes if r.fever_bonus]
    assert paid and all(r.fever_bonus == math.ceil(1.5 * r.expected_value) for r in paid)
    assert all(not CHART.in_fever(r.time) for r in notes if not r.fever_bonus)
    total = sum(r.expected_value for r in notes) + weight / FEVER_BONUS_COEFFICIENT * sum(
        r.fever_bonus for r in notes
    )
    assert total == best.total_score
    # the awarded integers are the solo run's at the same order
    solo_rows: dict = {}
    solo = score_song_detailed(members, (leader,), CHART, _cfg(0.0), note_rows=solo_rows)[0]
    if tuple(solo.member_order) == tuple(best.member_order):
        assert [r.expected_value for r in notes] == [r.expected_value for r in solo_rows[leader.id]]


def test_the_run_law_takes_the_room_contribution_and_refuses_a_weight_without_whole_units():
    members, leader = _special_team()
    best = score_song_detailed(members, (leader,), CHART, _cfg(FEVER_BONUS_COEFFICIENT))[0]
    law = run_score_distribution(
        members, leader, CHART, _cfg(FEVER_BONUS_COEFFICIENT), best.member_order, best.deck_power
    )
    assert law["expected_total"] == best.total_score
    # 1.5 / 0.7 is no whole number of units
    with pytest.raises(ValueError, match="whole number"):
        run_score_distribution(members, leader, CHART, _cfg(0.7), best.member_order, best.deck_power)


# A short chart, so the few ACTIVE windows can be enumerated
SHORT = SongChart(
    music_id="m0001",
    difficulty="EXPERT",
    difficulty_level=26,
    live_score_coefficient_permil=4,
    notes=tuple(ChartNote(time=0.5 * t, perfect_permil=1000) for t in range(1, 60)),
    special_cues=(2.0, 6.0, 10.0, 14.0, 18.0),
    fever=(8.0, 24.0),
)


@pytest.mark.parametrize("weight", [EP_WEIGHT, FEVER_BONUS_COEFFICIENT * 15_000 / (60_000 + 15_000)])
def test_the_event_points_law_is_the_enumerated_law_of_the_weighted_score(weight):
    """Event Points in Multi Live (`m = 1.5 / w` = 6 relay, 5 normal): the law in units of
    `1 / m`, back in scores, against every combination of the random windows, each weighed
    as `SUM A + (w / 1.5) SUM ceil(1.5 A)` from the solo run's awarded integers."""
    import itertools

    from support.builders import FIXTURE_CARDS_PATH

    from hbuilder.domain.loader import load_cards
    from hbuilder.domain.song_distribution import _Sweep

    cards = load_cards(FIXTURE_CARDS_PATH)
    leader, members = cards[0], tuple(cards[1:6])
    cfg_w = dataclasses.replace(make_scoring_config(), fever_weight=weight)
    best = score_song_detailed(members, (leader,), SHORT, cfg_w)[0]
    law = run_score_distribution(
        members, leader, SHORT, cfg_w, best.member_order, best.deck_power, keep_law=True
    )
    assert law["expected_total"] == best.total_score
    assert law["exact"] is True
    solo = _Sweep(members, leader, SHORT, make_scoring_config(), best.member_order, best.deck_power, 400_000)
    keys = sorted(solo.first)
    assert 2 <= len(keys) <= 14
    inside = [SHORT.in_fever(n.time) for n in SHORT.notes]
    enumerated: dict[float, float] = {}
    for fired_mask in itertools.product((False, True), repeat=len(keys)):
        fired = {key for key, on in zip(keys, fired_mask) if on}
        chance = 1.0
        for key, on in zip(keys, fired_mask):
            q = solo.occupancy[key]
            chance *= q if on else 1.0 - q
        if chance == 0.0:
            continue
        awards = [
            solo.note_value(k, [key for key in fired if key in solo.windows_at[k].items()])
            for k in range(solo.n)
        ]
        value = sum(awards) + weight / FEVER_BONUS_COEFFICIENT * sum(
            math.ceil(1.5 * a) for a, f in zip(awards, inside) if f
        )
        key = round(value, 6)
        enumerated[key] = enumerated.get(key, 0.0) + chance
    got: dict[float, float] = {}
    for value, chance in law["law"]:
        key = round(value, 6)
        got[key] = got.get(key, 0.0) + chance
    assert sorted(got) == sorted(enumerated)
    for key, chance in enumerated.items():
        assert got[key] == pytest.approx(chance, rel=1e-9, abs=1e-15)
    assert law["mean"] == pytest.approx(sum(v * p for v, p in enumerated.items()), rel=1e-9)


@pytest.mark.parametrize("weight", [FEVER_BONUS_COEFFICIENT, EP_WEIGHT])
def test_the_rebuilt_expectation_is_the_scorers_at_every_order_and_weight(weight):
    """`run_expected_total` (the Max's fallback when one order cannot be walked alone) adds up a
    Multi run as the scorer does, for the room's weight and for the Event Points one."""
    members, leader = _special_team()
    totals: dict = {}
    best = score_song_detailed(members, (leader,), CHART, _cfg(weight), order_totals=totals)[0]
    for (_leader, order), total in list(totals.items())[::17]:
        assert run_expected_total(members, leader, CHART, _cfg(weight), order, best.deck_power) == total
