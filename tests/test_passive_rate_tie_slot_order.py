"""A PASSIVE Activation Rate UP tied at its cut is paid by the slot order the walk chooses.

Himemori Luna 0121's and Ichijou Ririka 0128's PASSIVE carry a rider, Skill Activation Rate
UP 19 % to 2 members of their type. The game pays the qualifiers with the strongest ACTIVE
and gives an exact tie to the EARLIER SLOT, as for a count-limited Score Support. The slot
order also places each SPECIAL on its cue, and the model takes the best of the 120 orders:
so one order decides both the cues and who gets the rate. These tests pin that the song
score is the best over the 120 orders, each with the rate its own order hands out, whatever
order the members are passed in, in every shape the scorer answers (best order, the 120
totals, one order, note rows, cooldown variants and their screen, the run law's mean); and
that the real catalogue reproduces recorded runs (three decks of Ririka 0128 with two tied
Pure teammates, the earlier one paid whichever it is).
"""

from __future__ import annotations

import dataclasses
import itertools
from pathlib import Path

import pytest
from support.builders import make_card, make_scoring_config, make_skill

from hbuilder.domain import scoring, song
from hbuilder.domain.board import BoardModel
from hbuilder.domain.card import EffectTarget, GateCondition, SlotRider
from hbuilder.domain.loader import load_cards
from hbuilder.domain.scoring_config import load_scoring_config
from hbuilder.domain.song import ChartNote, OverallPower, SongChart, score_song_detailed
from hbuilder.domain.song_distribution import run_expected_total
from hbuilder.inputs import default_paths

ROOT = Path(__file__).resolve().parents[1]
CUTE3 = GateCondition(kind="type", target="Cute", count=3)
TWO_CUTE = EffectTarget(kind="type", value="Cute", count=2)
CHART = SongChart(
    music_id="m0001",
    difficulty="easy",
    difficulty_level=5,
    live_score_coefficient_permil=4,
    notes=tuple(ChartNote(time=float(t), perfect_permil=1000) for t in range(2, 120, 2)),
    special_cues=(12.0, 31.0, 52.0, 71.0, 93.0),
)
LEADER = make_card("lead", member="Lead", type_="Cool")
POWER = OverallPower.fixed(20000)


def _active(interval: float, duration: float, magnitude: float = 50.0):
    return make_skill(
        "ACTIVE",
        family="conditional_score_up",
        effect_type="score",
        duration=duration,
        interval=interval,
        probability_tier="Medium",
        magnitude=magnitude,
    )


def _special(magnitude: float):
    return make_skill(
        "SPECIAL", family="score_support", effect_type="score", duration=8.0, magnitude=magnitude
    )


def _rider_passive():
    return make_skill(
        "PASSIVE",
        family="stat_up",
        effect_type="sense",
        magnitude=17.0,
        condition=CUTE3,
        target=TWO_CUTE,
        rider=SlotRider(
            family="activation_rate_up",
            effect_type="activation_rate",
            magnitude=19.0,
            condition=CUTE3,
            target=TWO_CUTE,
        ),
    )


def _members(step: float = 0.0):
    """The carrier's ACTIVE (140) takes one place; four Cute members tie at 50 for the other
    (none with `step`, which spaces them), each with its own cooldown, and two carry SPECIAL
    boosts, so the order matters for the cues and for the rate at once."""
    return (
        make_card("luna", member="Luna", active=_active(21.0, 9.0, 140.0), passive=_rider_passive()),
        make_card("a", member="A", active=_active(20.0, 10.0), special=_special(80.0)),
        make_card("b", member="B", active=_active(25.0, 12.0, 50.0 - step)),
        make_card("c", member="C", active=_active(30.0, 9.0, 50.0 - 2 * step), special=_special(40.0)),
        make_card("d", member="D", active=_active(17.0, 6.0, 50.0 - 3 * step)),
    )


def _cfg():
    return dataclasses.replace(make_scoring_config(), board=BoardModel(characters={}))


def _ids(members) -> tuple[str, ...]:
    return tuple(card.id for card in members)


def _order_reference(members, order: tuple[str, ...], cfg=None, **kw):
    """The team at slot order `order`, the rate handed out on that order: the members passed
    in slot order to `with_passive_activation_rates`, the order scored alone."""
    cfg = _cfg() if cfg is None else cfg
    by_id = {card.id: card for card in members}
    slotted = scoring.with_passive_activation_rates(tuple(by_id[c] for c in order), cfg, LEADER)
    return song._score_song(
        members,
        (LEADER,),
        CHART,
        slotted,
        deck_power=POWER,
        only_order=order,
        rider_orders=song._ALL_ORDERS,
        **kw,
    )[0]


def _reference_rows(members, order: tuple[str, ...]) -> dict:
    """The note rows of the team at slot order `order`, the rate handed out on that order."""
    by_id = {card.id: card for card in members}
    slotted = scoring.with_passive_activation_rates(tuple(by_id[c] for c in order), _cfg(), LEADER)
    position = {card.id: i for i, card in enumerate(members)}
    at = song._PERMUTATION_INDEX[tuple(position[c] for c in order)]
    rows: dict = {}
    song._score_song(
        members,
        (LEADER,),
        CHART,
        slotted,
        deck_power=POWER,
        note_rows=rows,
        rider_orders=tuple(i == at for i in range(120)),
    )
    return rows


def _game_optimum(members) -> float:
    return max(
        _order_reference(members, order).total_score for order in itertools.permutations(_ids(members))
    )


def _score(members, cfg=None, **kw):
    return score_song_detailed(members, (LEADER,), CHART, cfg or _cfg(), deck_power=POWER, **kw)[0]


SHUFFLES = ((0, 1, 2, 3, 4), (4, 3, 2, 1, 0), (2, 0, 4, 1, 3), (1, 4, 0, 3, 2))


def test_the_tie_splits_the_orders_and_no_tie_leaves_one_config():
    members = _members()
    outcomes = scoring.passive_activation_rate_outcomes(members, _cfg(), LEADER)
    # one of four tied members takes the second place: four outcomes
    assert len(outcomes) == 4
    assert [sum(allowed[i] for _cfg_o, allowed in outcomes) for i in range(120)] == [1] * 120
    untied = _members(step=1.0)
    cfg = _cfg()
    assert scoring.passive_activation_rate_outcomes(untied, cfg, LEADER) == (
        (scoring.with_passive_activation_rates(untied, cfg, LEADER), None),
    )


def test_each_outcome_pays_the_earliest_tied_slot():
    members = _members()
    by_id = {card.id: card for card in members}
    for cfg_o, allowed in scoring.passive_activation_rate_outcomes(members, _cfg(), LEADER):
        paid = {m for m in ("A", "B", "C", "D") if cfg_o.board.uptime_for(m)[0]}
        assert len(paid) == 1 and cfg_o.board.uptime_for("Luna")[0] == pytest.approx(0.19)
        for order, held in zip(itertools.permutations(range(5)), allowed, strict=True):
            if held:
                first = next(by_id[_ids(members)[i]].member for i in order if i != 0)
                assert paid == {first}


@pytest.mark.parametrize("shuffle", SHUFFLES)
def test_the_score_is_the_game_optimum_whatever_the_input_order(shuffle):
    members = _members()
    given = tuple(members[i] for i in shuffle)
    got = _score(given)
    assert got.total_score == _game_optimum(members)
    # an exact tie between two orders goes to the earlier one in the order the members are
    # handed in, so only the total is the same; the order given reaches it
    assert got.total_score == _score(members).total_score
    assert _order_reference(members, got.member_order).total_score == got.total_score


@pytest.mark.parametrize("shuffle", SHUFFLES)
def test_every_order_total_is_that_order_with_its_own_recipients(shuffle):
    members = _members()
    given = tuple(members[i] for i in shuffle)
    totals: dict = {}
    _score(given, order_totals=totals)
    assert len(totals) == 120
    for (_leader, order), total in totals.items():
        assert total == _order_reference(members, order).total_score, order


def test_one_order_alone_is_scored_with_its_own_recipients():
    members = _members()
    for order in itertools.islice(itertools.permutations(_ids(members)), 0, 120, 7):
        for given in (members, members[::-1]):
            got = score_song_detailed(given, (LEADER,), CHART, _cfg(), deck_power=POWER, only_order=order)[0]
            assert got.total_score == _order_reference(members, order).total_score
            assert got.member_order == order


def test_the_note_rows_are_the_best_orders_own():
    members = _members()
    given = members[::-1]
    rows: dict = {}
    best = _score(given, note_rows=rows)
    assert rows and rows == _reference_rows(given, best.member_order)


def test_cooldown_variants_and_their_screen_take_each_variants_best_outcome(monkeypatch):
    # the screen's own estimate is `tools/web/kernel/test_cdvar.py`'s; without it the screen is
    # the exact walk of each variant
    monkeypatch.setattr(song, "_cooldown_screen_kernel", lambda: None)
    members = _members()
    cfg = _cfg()
    variants = ({}, {"B": 0.1}, {"A": 0.05, "D": 0.1})
    for given in (members, members[::-1]):
        scored = song.score_song_cooldown_variants(given, LEADER, CHART, cfg, variants, deck_power=POWER)
        screened = song.screen_song_cooldown_variants(given, LEADER, CHART, cfg, variants, deck_power=POWER)
        plain, estimates = song.score_song_and_screen(given, LEADER, CHART, cfg, variants, deck_power=POWER)
        for variant, got, estimate in zip(variants, scored, screened, strict=True):
            cfg_v = dataclasses.replace(cfg, board=cfg.board.with_cooldowns(variant))
            assert got.total_score == _score(members, cfg_v).total_score
            assert got.member_order == _score(given, cfg_v).member_order
            assert estimate == got.total_score
        assert plain == _score(given)
        assert estimates == screened


def test_the_run_law_mean_reads_the_rate_on_the_rows_order():
    members = _members()
    for order in itertools.islice(itertools.permutations(_ids(members)), 0, 120, 23):
        reference = _order_reference(members, order).total_score
        for given in (members, members[::-1]):
            mean = run_expected_total(given, LEADER, CHART, _cfg(), order, POWER.value)
            assert mean == pytest.approx(reference, rel=1e-12)


# --- the recorded run -------------------------------------------------------------------

RIRIKA = "card-06003-5-uniq-0128-00"
MATSURI = "card-00007-4-cmmn-0000-00"
MIKO = "card-00015-4-cmmn-0000-00"
POLKA = "card-00034-4-cmmn-0000-00"
ROBOCO = "card-00002-4-cmmn-0000-00"


def _recorded_team():
    cards = {card.id: card for card in load_cards(ROOT / default_paths().cards)}
    if not all(c in cards for c in (MATSURI, MIKO, POLKA, ROBOCO)):
        pytest.skip("the catalogue lacks a card of the recorded deck")
    (ririka,) = load_cards(ROOT / "tests/fixtures/special_combo/cards.json")
    cards[ririka.id] = ririka
    return cards


@pytest.mark.parametrize(
    ("order", "earlier"),
    [
        # the recorded decks: the rate reached Ririka and whichever of Matsuri and Miko sat
        # earlier, Matsuri in slot 2 of the first two and Miko in slot 2 of the third (Miko
        # has the higher id and less Performance and Sense than Matsuri, so neither the id
        # nor the stats break the tie)
        ((RIRIKA, MATSURI, MIKO, POLKA, ROBOCO), MATSURI),
        ((ROBOCO, MATSURI, MIKO, POLKA, RIRIKA), MATSURI),
        ((ROBOCO, MIKO, MATSURI, POLKA, RIRIKA), MIKO),
    ],
)
def test_the_recorded_decks_pay_ririka_and_the_earlier_of_two_tied_pure(order, earlier):
    """Ririka 0128's rider (19 %, 2 Pure, 3+ Pure) with Ririka's own ACTIVE the strongest and
    Matsuri and Miko 4★ tied (their 2+ Pure and full-life overrides at the same value): the
    run paid Ririka and the earlier of the two in each deck. The model pays the same members
    in that order, whatever order the team is handed over in, and the other one when the two
    swap slots."""
    cards = _recorded_team()
    cfg = load_scoring_config(ROOT / "config.json")
    team = tuple(cards[c] for c in order)
    rank = scoring.active_magnitude_by_card(
        r
        for card in team
        for r in scoring.resolve_card_set_gates(team, cfg.run_state, None).normal_by_card_id[card.id]
    )
    assert rank is not None and rank[RIRIKA] > rank[MATSURI] == rank[MIKO]

    def paid(cfg_o) -> set[str]:
        return {
            card.id for card in team if cfg_o.board is not None and cfg_o.board.uptime_for(card.member)[0]
        }

    later = {MATSURI: MIKO, MIKO: MATSURI}[earlier]
    assert paid(scoring.with_passive_activation_rates(team, cfg)) == {RIRIKA, earlier}
    swapped = tuple(cards[{MATSURI: MIKO, MIKO: MATSURI}.get(c, c)] for c in order)
    assert paid(scoring.with_passive_activation_rates(swapped, cfg)) == {RIRIKA, later}
    index = song._PERMUTATION_INDEX
    for given in (team, team[::-1], (team[2], team[0], team[4], team[1], team[3])):
        position = {card.id: i for i, card in enumerate(given)}
        at = index[tuple(position[c] for c in order)]
        (held,) = [
            cfg_o
            for cfg_o, allowed in scoring.passive_activation_rate_outcomes(given, cfg)
            if allowed is None or allowed[at]
        ]
        assert paid(held) == {RIRIKA, earlier}


def test_the_slot_orders_of_the_scorer_and_the_rate_are_one_enumeration():
    assert scoring._SLOT_ORDERS == song._PERMUTATIONS


@pytest.mark.parametrize("step", [0.0, 1.0])
def test_a_cooldown_variant_scored_exactly_adds_the_rate_once(step):
    """A member's ACTIVE that raises a stat reads its cooldown outside its own terms
    (`active_elsewhere`), so each cooldown variant is scored by a whole `_score_song` on the
    variant's board: that board already carries the PASSIVE rates, which are not added again,
    tied (`step` 0) or not."""
    stat_active = make_skill(
        "ACTIVE",
        family="stat_up",
        effect_type="sense",
        duration=10.0,
        interval=22.0,
        probability_tier="Medium",
        magnitude=30.0,
    )
    luna, a, b, c, _d = _members(step)
    members = (luna, a, b, c, make_card("e", member="E", active=stat_active))
    cfg = _cfg()
    assert song._member_setup(members, scoring.with_passive_activation_rates(members, cfg, LEADER))[8]
    variants = ({}, {"B": 0.1}, {"Luna": 0.05})
    for given in (members, members[::-1]):
        scored = song.score_song_cooldown_variants(given, LEADER, CHART, cfg, variants, deck_power=POWER)
        for variant, got in zip(variants, scored, strict=True):
            cfg_v = dataclasses.replace(cfg, board=cfg.board.with_cooldowns(variant))
            assert got.total_score == _score(members, cfg_v).total_score


@pytest.mark.parametrize("all_fire", [False, True])
def test_the_order_totals_come_in_the_walk_s_order_so_a_first_maximum_is_the_scorer_s(all_fire):
    """`song_rank.score_team_orders` gives the orders in `itertools.permutations` order of the
    members' ids whatever outcome scored them, so a caller keeping the first maximum (a
    Highlight pool's common order, by Max or Expected) picks the order the scorer serves."""
    from hbuilder.domain.song_rank import score_team_on_chart, score_team_orders
    from hbuilder.domain.team import Team

    cfg = dataclasses.replace(_cfg(), active_all_fire=all_fire, song_absolute_deck_power=False)
    for members in (_members(), _members()[::-1], _members(1.0)):
        team = Team(LEADER, members)
        totals = score_team_orders(team, CHART, cfg)
        assert list(totals) == list(itertools.permutations(_ids(members)))
        first = max(totals, key=totals.__getitem__)
        assert first == score_team_on_chart(team, CHART, cfg).member_order
