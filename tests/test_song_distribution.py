"""The exact law of the run score (`hbuilder.domain.song_distribution`).

The one property that makes it trustworthy: its expectation path, built from
the same terms, reproduces `score_song_detailed`'s own number for the same
team, chart, deck power and slot order — so the law is OF the row's model, not
of a sibling. Plus the distribution's own invariants."""

from __future__ import annotations

import pytest
from support.builders import FIXTURE_CARDS_PATH, make_scoring_config

from hbuilder.domain.loader import load_cards
from hbuilder.domain.song import ChartNote, SongChart, overall_power_for, score_song_detailed
from hbuilder.domain.song_distribution import run_score_distribution


@pytest.fixture(scope="module")
def cards():
    return load_cards(FIXTURE_CARDS_PATH)


@pytest.fixture(scope="module")
def cfg():
    return make_scoring_config()


def _chart():
    return SongChart(
        music_id="m0001",
        difficulty="EXPERT",
        difficulty_level=26,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=0.5 * t, perfect_permil=1000) for t in range(1, 240)),
        special_cues=(10.0, 30.0, 50.0, 70.0, 90.0),
    )


@pytest.mark.parametrize("leader_index", [0, 1, 2])
def test_the_expectation_is_the_scorers_own_number(cards, cfg, leader_index):
    leader = cards[leader_index]
    members = tuple(c for i, c in enumerate(cards) if i != leader_index)[:5]
    chart = _chart()
    power = overall_power_for(members, leader, cfg)
    best = score_song_detailed(members, (leader,), chart, cfg, deck_power=power)[0]
    law = run_score_distribution(members, leader, chart, cfg, best.member_order, best.deck_power)
    assert law["expected_total"] == best.total_score
    assert law["min"] <= law["p50"] <= law["max"]
    assert law["min"] <= law["mean"] <= law["max"]
    assert abs(sum(law["pmf"]["mass"]) + law["pmf"]["below"] - 1.0) < 1e-9
    # E[ceil] vs ceil(E): the mean differs from the expectation by rounding only
    assert abs(law["mean"] - best.total_score) <= 0.5 * len(chart.notes)
    assert law["exact"] is True
    assert "law" not in law  # the whole law only on request (`keep_law`)


def test_a_bad_order_is_refused(cards, cfg):
    with pytest.raises(ValueError):
        run_score_distribution(tuple(cards[1:6]), cards[0], _chart(), cfg, ["x"] * 5, 1000.0)


def test_the_ceiling_is_at_the_rows_own_slot_order(cards, cfg):
    """`score_team_ceiling` is "every ACTIVE fires" at the order the row plays,
    so it is the top of that row's law. Running `active_all_fire` through the
    scorer instead re-chooses the slot order for the all-fire case — here it
    swaps two members' SPECIAL cues (21,708 vs the row's 21,696) — which would
    put the web's Max above the end of the histogram."""
    import dataclasses

    from hbuilder.domain.song_rank import score_team_ceiling, score_team_on_chart
    from hbuilder.domain.team import Team

    chart = _chart()
    team = Team(leader=cards[0], members=tuple(cards[1:6]))
    row = score_team_on_chart(team, chart, cfg)
    free = score_team_on_chart(team, chart, dataclasses.replace(cfg, active_all_fire=True))
    assert free.member_order != row.member_order  # the case that would go wrong
    law = run_score_distribution(team.members, team.leader, chart, cfg, row.member_order, row.deck_power)
    assert score_team_ceiling(team, chart, cfg, row.member_order) == law["max"]
    # at the order the free ceiling picked, nothing changes
    assert score_team_ceiling(team, chart, cfg, free.member_order) == free.total_score


def test_one_slot_order_is_that_orders_total_in_the_full_walk(cards, cfg):
    """`score_song_detailed(only_order=)` walks one slot order: its total is the total that
    order gets among the 120 (`order_totals`, the reference walk), bit for bit, for orders the
    best is not, on the expectation and on the all-fire config. A list of totals is refused."""
    import dataclasses

    import pytest as _pytest

    from hbuilder.domain.song import SongError

    leader, members = cards[0], tuple(cards[1:6])
    chart = _chart()
    for c in (cfg, dataclasses.replace(cfg, active_all_fire=True)):
        power = overall_power_for(members, leader, c)
        totals: dict = {}
        score_song_detailed(members, (leader,), chart, c, deck_power=power, order_totals=totals)
        orders = sorted(totals.items(), key=lambda kv: kv[1])
        for (_leader_id, order), total in (orders[0], orders[len(orders) // 2], orders[-1]):
            got = score_song_detailed(members, (leader,), chart, c, deck_power=power, only_order=order)[0]
            assert tuple(got.member_order) == tuple(order)
            assert got.total_score == total
    with _pytest.raises(SongError):
        score_song_detailed(members, (leader,), chart, cfg, only_order=orders[0][0][1], order_totals={})


def test_the_ceiling_takes_the_rows_power_and_gives_the_same_figure(cards, cfg):
    """`score_team_ceiling(deck_power=)`: the expectation's Overall Power gives the same Max
    as the power computed on the all-fire config (the switch moves only the skills' chances)."""
    from hbuilder.domain.song_rank import score_team_ceiling, score_team_on_chart
    from hbuilder.domain.team import Team

    chart = _chart()
    team = Team(leader=cards[0], members=tuple(cards[1:6]))
    row = score_team_on_chart(team, chart, cfg)
    alone = score_team_ceiling(team, chart, cfg, row.member_order)
    power = overall_power_for(tuple(team.members), team.leader, cfg)
    assert score_team_ceiling(team, chart, cfg, row.member_order, deck_power=power) == alone


@pytest.mark.parametrize("cap", [12, 24])
def test_a_binned_law_keeps_the_exact_extremes_and_an_unbiased_body(cards, cfg, cap):
    """A long chart's law is binned once its support passes `cap`. Binning must not
    drift: the extremes stay exact (Max is the ceiling the row shows), the mean stays
    the exact law's (mass split between grid neighbours, not floored), and every
    percentile stays within one bin of the exact one -- a floor at each merge pulled
    them all down, more the more windows merged (15-29 points on a real chart). The
    mean moves only by the mass held at an extreme, well under half a bin."""
    leader, members = cards[0], tuple(cards[1:6])
    chart = _chart()
    power = overall_power_for(members, leader, cfg)
    best = score_song_detailed(members, (leader,), chart, cfg, deck_power=power)[0]
    exact = run_score_distribution(members, leader, chart, cfg, best.member_order, best.deck_power)
    binned = run_score_distribution(members, leader, chart, cfg, best.member_order, best.deck_power, cap=cap)
    assert exact["exact"] is True and binned["exact"] is False
    w = binned["bin_width"]
    assert binned["min"] == exact["min"] and binned["max"] == exact["max"]
    assert abs(binned["mean"] - exact["mean"]) <= 0.5 * w
    for q in (1, 5, 10, 50, 90, 95, 99):
        assert abs(binned[f"p{q}"] - exact[f"p{q}"]) <= w, q
    assert abs(sum(binned["pmf"]["mass"]) + binned["pmf"]["below"] - 1.0) < 1e-9


def test_best_of_n_on_a_small_law():
    """Best of n: `P(best <= x) = F(x) ** n`. On a fair coin between 0 and 10, the best
    of two is 10 three times in four (expected 7.5); a score of 10 is beaten by no run,
    reached by one run in two and by a best-of-two session three times in four."""
    from hbuilder.domain.song_distribution import best_of_n

    law = [(0, 0.5), (10, 0.5)]
    one, two = best_of_n(law, 1), best_of_n(law, 2)
    assert one["expected"] == 5.0 and two["expected"] == 7.5
    assert two["p25"] == 0 and two["p50"] == 10
    hit = best_of_n(law, 2, score=10)
    assert hit["run_percentile"] == 0.5 and hit["best_percentile"] == 0.25
    assert hit["chance_to_reach"] == 0.75
    with pytest.raises(ValueError):
        best_of_n(law, 0)


def test_best_of_n_on_a_runs_law(cards, cfg):
    """On a real law: best of one is the law's mean, more runs never expect less, and
    the best of many tends to the law's Max."""
    from hbuilder.domain.song_distribution import best_of_n

    leader, members = cards[0], tuple(cards[1:6])
    chart = _chart()
    power = overall_power_for(members, leader, cfg)
    best = score_song_detailed(members, (leader,), chart, cfg, deck_power=power)[0]
    law = run_score_distribution(
        members, leader, chart, cfg, best.member_order, best.deck_power, keep_law=True
    )
    values = law["law"]
    assert values == sorted(values) and abs(sum(p for _v, p in values) - 1.0) < 1e-9
    assert abs(best_of_n(values, 1)["expected"] - law["mean"]) < 1e-6 * law["mean"]
    expected = [best_of_n(values, n)["expected"] for n in (1, 2, 5, 26, 10_000)]
    assert expected == sorted(expected)
    assert expected[-1] <= law["max"] and law["max"] - expected[-1] < law["max"] - law["mean"]
    at_max = best_of_n(values, 26, score=law["max"])
    assert abs(at_max["run_percentile"] - (1.0 - law["p_max"])) < 1e-12


# ---------------------------------------------------------------------------
# forced windows: any ACTIVE window made to fire (True) or miss (False)
# ---------------------------------------------------------------------------
def _row(cards, cfg):
    from hbuilder.domain.song_rank import score_team_on_chart
    from hbuilder.domain.team import Team

    team = Team(leader=cards[0], members=tuple(cards[1:6]))
    return team, score_team_on_chart(team, _chart(), cfg)


def _law(team, row, cfg, chart=None, **kw):
    chart = chart or _chart()
    return run_score_distribution(
        team.members, team.leader, chart, cfg, row.member_order, row.deck_power, keep_law=True, **kw
    )


def _every_window(team, row, cfg, fire, chart=None):
    from hbuilder.domain.song_distribution import active_window_starts

    starts = active_window_starts(team.members, chart or _chart(), cfg, row.member_order)
    assert starts  # the fixture team has ACTIVE windows
    return {(card, start): fire for card, card_starts in starts.items() for start in card_starts}


# one tier at 100 %: Lamy's ACTIVE (High) is certain, so it sits in the fixed bits
_CERTAIN_HIGH = {"Low": 0.37, "Medium": 0.46, "High": 1.0}


@pytest.mark.parametrize("tiers", [None, _CERTAIN_HIGH])
def test_every_window_forced_to_fire_is_the_ceiling(cards, tiers):
    from hbuilder.domain.song_rank import score_team_ceiling

    cfg = make_scoring_config(probability_tiers=tiers)
    team, row = _row(cards, cfg)
    law = _law(team, row, cfg, forced=_every_window(team, row, cfg, True))
    ceiling = score_team_ceiling(team, _chart(), cfg, row.member_order)
    assert law["min"] == law["max"] == law["mean"] == ceiling
    # no score window to force: Mio's ACTIVE has no magnitude in the fixture, and Fubuki's
    # raises activation rates (folded into the others' chances, not a window of its own)
    assert {card for card, _start in law["unmatched"]} == {"mio_01", "fubuki_01"}


@pytest.mark.parametrize("tiers", [None, _CERTAIN_HIGH])
def test_every_window_forced_to_miss_is_the_score_with_no_active(cards, tiers):
    from hbuilder.domain.song import OverallPower

    cfg = make_scoring_config(probability_tiers=tiers)
    team, row = _row(cards, cfg)
    law = _law(team, row, cfg, forced=_every_window(team, row, cfg, False))
    never = make_scoring_config(probability_tiers={"Low": 0.0, "Medium": 0.0, "High": 0.0})
    power = OverallPower.fixed(row.deck_power)
    floor = score_song_detailed(
        team.members, (team.leader,), _chart(), never, deck_power=power, only_order=row.member_order
    )[0].total_score
    assert law["min"] == law["max"] == law["mean"] == floor


def test_one_window_forced_to_miss_lowers_the_mean_not_the_expectation(cards, cfg):
    team, row = _row(cards, cfg)
    free = _law(team, row, cfg)
    missed = _law(team, row, cfg, forced={("lamy_01", 22.0): False})
    assert missed["mean"] < free["mean"]
    assert missed["expected_total"] == free["expected_total"]


def test_a_forced_window_that_matches_nothing_is_reported_and_changes_nothing(cards, cfg):
    team, row = _row(cards, cfg)
    free = _law(team, row, cfg)
    stray = _law(team, row, cfg, forced={("lamy_01", 23.0): False, ("nobody", 22.0): True})
    assert sorted(stray["unmatched"]) == [("lamy_01", 23.0), ("nobody", 22.0)]
    assert stray["law"] == free["law"]
    assert "unmatched" not in free  # the answer is unchanged without `forced`


def test_a_certain_window_forced_to_miss_lowers_the_min(cards):
    cfg = make_scoring_config(probability_tiers=_CERTAIN_HIGH)
    team, row = _row(cards, cfg)
    free = _law(team, row, cfg)
    missed = _law(team, row, cfg, forced={("lamy_01", 22.0): False})
    assert missed["min"] < free["min"]


def _chance(team, row, cfg, card_id, start, chart=None):
    from hbuilder.domain.song import timeline

    lanes = timeline(team.members, chart or _chart(), cfg, tuple(row.member_order), team.leader)["lanes"]
    lane = next(lane for lane in lanes if lane["card_id"] == card_id)
    return next(w["probability"] for w in lane["active"] if w["start"] == start)


def _rider_team():
    """A host whose SPECIAL (cue 15 s, 20 s long, +55 % activation rider) covers two of its
    own ACTIVE's checks (20 s and 30 s; one every 10 s, 5 s long, Medium) at slot 1."""
    from support.builders import make_card, make_skill

    from hbuilder.domain.card import SlotRider
    from hbuilder.domain.team import Team

    active = make_skill("ACTIVE", duration=5.0, interval=10.0, probability_tier="Medium", magnitude=40.0)
    rider = SlotRider(
        family="activation_rate_up",
        effect_type="activation_rate",
        magnitude=55.0,
        condition=None,
        target=None,
    )
    host = make_skill("SPECIAL", family="score_support", duration=20.0, magnitude=20.0, rider=rider)
    plain = make_skill("SPECIAL", family="score_support", duration=5.0, magnitude=20.0)
    members = (
        make_card("card-a", member="A", active=active, special=host),
        *(make_card(f"card-{i}", member=f"M{i}", special=plain) for i in range(4)),
    )
    chart = SongChart(
        music_id="m9999",
        difficulty="EXPERT",
        difficulty_level=20,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=0.5 * k, perfect_permil=1000) for k in range(1, 121)),
        special_cues=(15.0, 40.0, 45.0, 50.0, 55.0),
    )

    class _Row:
        member_order = tuple(card.id for card in members)
        deck_power = 10_000.0

    return Team(leader=make_card("leader", member="L"), members=members), _Row, chart


def test_a_miss_on_a_host_removes_its_riders_roll_on_that_window_only(cfg):
    team, row, chart = _rider_team()
    p20 = _chance(team, row, cfg, "card-a", 20.0, chart)
    p30 = _chance(team, row, cfg, "card-a", 30.0, chart)
    assert p20 == p30 > cfg.probability_tiers["Medium"]  # both checks ride the SPECIAL

    def mean(**forced):
        return _law(team, row, cfg, chart, forced={("card-a", float(s[1:])): v for s, v in forced.items()})[
            "mean"
        ]

    # with the rider zeroed too, the window's two outcomes average to its boosted chance
    assert mean() == pytest.approx(p20 * mean(t20=True) + (1.0 - p20) * mean(t20=False), rel=1e-12)
    # and the rider on the 30 s check still rolls when the 20 s one is forced to miss
    assert mean(t20=False) == pytest.approx(
        p30 * mean(t20=False, t30=True) + (1.0 - p30) * mean(t20=False, t30=False), rel=1e-12
    )


def test_a_fire_and_a_miss_on_one_card_both_apply(cfg):
    # one window is independent of the rest: with the 20 s check forced to fire, the law
    # with only that forced is the 40 s check's chance between its fired and missed laws
    team, row, chart = _rider_team()
    p = _chance(team, row, cfg, "card-a", 40.0, chart)

    def mean(forced):
        return _law(team, row, cfg, chart, forced={("card-a", s): v for s, v in forced.items()})["mean"]

    first, both, fired = mean({20.0: True}), mean({20.0: True, 40.0: False}), mean({20.0: True, 40.0: True})
    assert both < first < fired
    assert first == pytest.approx(p * fired + (1.0 - p) * both, rel=1e-12)
