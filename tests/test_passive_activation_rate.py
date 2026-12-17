"""A PASSIVE that raises teammates' activation rate, and an ACTIVE behind a type gate.

Himemori Luna 5★ 0121's PASSIVE carries two effects: Sense UP to 2 Cute members (the slot's
own stat effect) and Skill Activation Rate UP 19 % to 2 Cute members (its rider), both on
"3 or more Cute". The rate joins each recipient's own activation-rate term
(`with_passive_activation_rates`), in the bracket the board's Act.Prob nodes use. The two
Cute members are ranked as a count-limited Score Support's are, by ACTIVE magnitude, a tie
going to the earlier slot; the deck screen's panel reads that tie on the slots shown
(`deck_panel_team`) and the song score on the order it chooses
(`tests/test_passive_rate_tie_slot_order.py`), whatever order the team was built in. Her
ACTIVE and Sakura Miko 0120's fire only with "2 or more Cute" members.
"""

from __future__ import annotations

import dataclasses
import itertools
from pathlib import Path

import pytest
from support.builders import make_card, make_scoring_config, make_skill, make_team

from hbuilder.domain.board import BoardEffect, BoardModel, BoardNode, CharacterBoard
from hbuilder.domain.card import EffectTarget, GateCondition, SlotRider
from hbuilder.domain.deck_panel_team import panel_cards_for_team, slot_order_groups
from hbuilder.domain.loader import load_cards
from hbuilder.domain.scoring import score_card_set, score_with_breakdown, with_passive_activation_rates
from hbuilder.domain.scoring_config import load_scoring_config
from hbuilder.domain.song import ChartNote, OverallPower, SongChart, score_song_detailed
from hbuilder.domain.song_chart import load_charts
from hbuilder.inputs import default_paths

CUTE3 = GateCondition(kind="type", target="Cute", count=3)
TWO_CUTE = EffectTarget(kind="type", value="Cute", count=2)


def _active(magnitude: float = 50.0, condition: GateCondition | None = None):
    return make_skill(
        "ACTIVE",
        family="conditional_score_up",
        effect_type="score",
        magnitude=magnitude,
        duration=10.0,
        interval=20.0,
        probability_tier="Medium",
        condition=condition,
    )


def _luna_passive(rate: float = 19.0):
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
            magnitude=rate,
            condition=CUTE3,
            target=TWO_CUTE,
        ),
    )


def _team(*, cute: int = 5, rate: float = 19.0):
    """Luna plus four members, `cute` of the five Cute; member i's ACTIVE is 10 x (i + 1)."""
    luna = make_card("luna", member="Luna", type_="Cute", active=_active(140.0), passive=_luna_passive(rate))
    others = [
        make_card(
            f"m{i}",
            member=f"Member {i}",
            type_="Cute" if i < cute - 1 else "Cool",
            active=_active(10.0 * (i + 1)),
        )
        for i in range(4)
    ]
    return make_team([make_card("lead", member="Lead"), luna, *others])


def test_the_rate_reaches_the_two_cute_members_with_the_strongest_active():
    team = _team()
    cfg = with_passive_activation_rates(team.members, make_scoring_config())
    assert cfg.board is not None
    got = {m: cfg.board.uptime_for(m)[0] for m in ("Luna", "Member 0", "Member 1", "Member 2", "Member 3")}
    # Luna (ACTIVE 140) and Member 3 (40) are the two strongest Cute ACTIVEs
    assert got == {"Luna": 0.19, "Member 0": 0.0, "Member 1": 0.0, "Member 2": 0.0, "Member 3": 0.19}


def test_it_raises_the_score_and_only_past_its_gate():
    base = make_scoring_config()
    with_rate = score_with_breakdown(_team(), base).total_score
    without = score_with_breakdown(_team(rate=0.0), base).total_score
    assert with_rate > without
    # two Cute members: the gate (3+) is not met, the rider adds nothing
    assert with_passive_activation_rates(_team(cute=2).members, base) is base


def test_a_team_without_the_passive_is_scored_on_the_same_config():
    cfg = make_scoring_config()
    team = make_team([make_card(f"c{i}", member=f"M{i}", active=_active()) for i in range(6)])
    assert with_passive_activation_rates(team.members, cfg) is cfg


def test_the_three_drivers_agree():
    team = _team()
    cfg = make_scoring_config()
    single = score_with_breakdown(team, cfg).total_score
    batch = score_card_set(team.members, (team.leader,), cfg)[0].total_score
    assert batch == single
    chart = SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=t, perfect_permil=1000) for t in (1.0, 21.0, 25.0, 41.0, 45.0, 61.0)),
        special_cues=(10.0, 20.0, 30.0, 40.0, 50.0),
    )
    power = OverallPower.fixed(2000)
    up = score_song_detailed(team.members, (team.leader,), chart, cfg, deck_power=power)[0].total_score
    flat = score_song_detailed(_team(rate=0.0).members, (team.leader,), chart, cfg, deck_power=power)[
        0
    ].total_score
    assert up > flat


def test_an_active_behind_a_type_gate_fires_only_with_the_cute_members():
    """Sakura Miko 0120's ACTIVE: "With 2 or more Cute Type Members"."""
    miko = make_card(
        "miko", member="Miko", type_="Cute", active=_active(130.0, GateCondition("type", "Cute", 2))
    )

    def team(other_type: str):
        others = [
            make_card(f"o{i}", member=f"O{i}", type_=other_type, active=_active(10.0)) for i in range(4)
        ]
        return make_team([make_card("lead", member="Lead"), miko, *others])

    cfg = dataclasses.replace(make_scoring_config())
    alone = score_with_breakdown(team("Cool"), cfg)
    with_cute = score_with_breakdown(team("Cute"), cfg)
    state = {c.slot_kind: c.state for c in alone.contributions if c.card_id == "miko"}
    assert state["ACTIVE"] == "gate_not_met"
    assert with_cute.total_score > alone.total_score


def test_the_panel_pays_a_tied_passive_by_the_slots_shown():
    """Four Cute members tied by ACTIVE magnitude for Luna's two places: the panel pays the
    two in the earlier slots shown, whatever order the team's members were handed over in."""
    luna = make_card("luna", member="Luna", type_="Cute", active=_active(10.0), passive=_luna_passive())
    tied = [make_card(f"m{i}", member=f"Member {i}", type_="Cute", active=_active()) for i in range(4)]
    members = [luna, *tied]
    cfg = make_scoring_config()

    def holders(built, order) -> tuple[str, ...]:
        team = make_team([make_card("lead", member="Lead"), *built])
        shown = panel_cards_for_team(team, cfg, member_order=order)
        return tuple(
            card_id
            for card_id, card in zip(shown.card_ids, shown.cards, strict=True)
            if card.passive_probability_up_permil
        )

    ids = [card.id for card in members]
    for order, paid in ((ids, ("m0", "m1")), (ids[::-1], ("m3", "m2"))):
        assert {holders(built, order) for built in (members, members[::-1])} == {paid}


def _orders_by_panel(team, cfg) -> set[frozenset]:
    """The 120 slot orders of `team`, grouped by the panel inputs each card gets."""
    seen: dict[frozenset, set] = {}
    for order in itertools.permutations(card.id for card in team.members):
        shown = panel_cards_for_team(team, cfg, member_order=order)
        seen.setdefault(frozenset(zip(shown.card_ids, shown.cards, strict=True)), set()).add(order)
    return {frozenset(orders) for orders in seen.values()}


def test_the_slot_orders_are_grouped_by_who_the_rate_and_a_tied_support_pay():
    """Two Cute members tie for the rate's second place and two Cool ones for a support's only
    one: the groups are the four ways the two ties fall, each with one panel."""
    support = make_skill(
        "PASSIVE",
        family="score_support",
        effect_type="score",
        magnitude=60.0,
        target=EffectTarget(kind="type", value="Cool", count=1),
    )
    members = [
        make_card("luna", member="Luna", type_="Cute", active=_active(140.0), passive=_luna_passive()),
        make_card("a", member="A", type_="Cute", active=_active(50.0)),
        make_card("b", member="B", type_="Cute", active=_active(50.0)),
        make_card("c", member="C", type_="Cool", active=_active(30.0), passive=support),
        make_card("d", member="D", type_="Cool", active=_active(30.0)),
    ]
    cfg = make_scoring_config()
    lead = make_card("lead", member="Lead")
    team = make_team([lead, *members])
    groups = {frozenset(orders) for orders in slot_order_groups(team, cfg)}
    assert sorted(len(orders) for orders in groups) == [30, 30, 30, 30]
    assert groups == _orders_by_panel(team, cfg)
    # the order the team is built in changes neither
    assert groups == {
        frozenset(orders) for orders in slot_order_groups(make_team([lead, *members[::-1]]), cfg)
    }


def test_a_rate_no_tie_decides_leaves_the_order_no_say():
    team = _team()  # Luna 140, then 10, 20, 30 and 40: the second place is Member 3's
    cfg = make_scoring_config()
    assert slot_order_groups(team, cfg) == ()
    assert len(_orders_by_panel(team, cfg)) == 1


def _leader_rate_board(member: str) -> BoardModel:
    rate = BoardEffect(
        family="live_active_skill_activation_probability_up_permil_up",
        kind="activation_rate_up",
        stat="",
        value=0.1,
        scope="leader",
        conditional=False,
    )
    return BoardModel(
        characters={member: CharacterBoard(holomem=member, nodes=(BoardNode("R-064", (rate,)),))}
    )


def test_leaders_split_by_their_board_rate_add_the_passive_rate_once():
    board = _leader_rate_board("Pekora")
    cfg = dataclasses.replace(make_scoring_config(), board=board)
    members = _team().members
    leaders = (
        make_card("pekora", member="Pekora"),
        make_card("lead-a", member="Lead A"),
        make_card("lead-b", member="Lead B"),
    )
    assert board.leader_activation_rate("Pekora") == pytest.approx(0.1)
    chart = SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=t, perfect_permil=1000) for t in (1.0, 21.0, 25.0, 41.0, 45.0, 61.0)),
        special_cues=(10.0, 20.0, 30.0, 40.0, 50.0),
    )
    power = OverallPower.fixed(2000)
    batch = score_song_detailed(members, leaders, chart, cfg, deck_power=power)
    alone = tuple(score_song_detailed(members, (ldr,), chart, cfg, deck_power=power)[0] for ldr in leaders)
    assert batch == alone
    assert score_card_set(members, leaders, cfg) == tuple(
        score_card_set(members, (ldr,), cfg)[0] for ldr in leaders
    )


def test_lunas_rate_across_board_and_leader_generation_splits_on_m0405_hard():
    root = Path(__file__).resolve().parents[1]
    charts = load_charts(root / "tools/recon/proxy/dumps/charts_all.json")
    if charts is None:
        pytest.skip("requires the private chart dataset")
    chart = charts.get("m0405", "HARD")
    assert chart is not None
    cards = {card.id: card for card in load_cards(root / default_paths().cards)}
    cards.update((card.id, card) for card in load_cards(root / "tests/fixtures/leader_gate/cards.json"))
    members = tuple(
        cards[f"card-{suffix}-00"]
        for suffix in (
            "00030-5-uniq-0125",
            "00037-5-uniq-0124",
            "00028-5-uniq-0121",
            "00001-5-uniq-0000",
            "00004-5-uniq-0005",
        )
    )
    leaders = tuple(
        cards[f"card-{suffix}-00"]
        for suffix in ("00031-5-uniq-0025", "00032-5-uniq-0026", "00035-5-uniq-0028")
    )
    cfg = dataclasses.replace(
        load_scoring_config(root / "config.json"), board=_leader_rate_board(leaders[0].member)
    )
    alone = tuple(score_song_detailed(members, (leader,), chart, cfg)[0] for leader in leaders)
    assert score_song_detailed(members, leaders, chart, cfg) == alone
