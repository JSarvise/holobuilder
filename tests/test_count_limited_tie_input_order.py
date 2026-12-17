"""Every effect limited to `count` members gives the same total for one slot order whatever
order the members are passed in, with a tie at its cut.

The catalogue's count-limited effects are the PASSIVE stat ups (`type`/`generation` 2 or 3),
the count-limited Score Supports and the PASSIVE Activation Rate UP rider. The game breaks a
tie at the cut by the earlier slot. For the supports and the rider the song score splits the
120 orders by who is paid (`song._support_tie_outcomes`,
`scoring.passive_activation_rate_outcomes`); a stat up pays the qualifiers with the most of
the stat it raises, and under additive stacking a tie there adds the same amount whoever gets
it, so it needs no split. Each case scores one slot order with the tuple as given and
reversed, on the scorer's own deck power. The deck screen's Overall Power
(`song.overall_power_for`) is not covered: it reads a stat up's tie in the order the members
come in, and its per-card ceilings can tell the two tied cards apart by one.
"""

from __future__ import annotations

import itertools
import random
from pathlib import Path

import pytest
from support.builders import CERTAIN_TIERS, make_card, make_scoring_config, make_skill
from test_passive_rate_tie_slot_order import LEADER as RATE_LEADER
from test_passive_rate_tie_slot_order import POWER
from test_passive_rate_tie_slot_order import _cfg as rate_cfg
from test_passive_rate_tie_slot_order import _members as rate_members
from test_support_tie_slot_order import CHART
from test_support_tie_slot_order import LEADER as SUPPORT_LEADER
from test_support_tie_slot_order import _cfg as support_cfg
from test_support_tie_slot_order import _members as support_members

from hbuilder.domain import scoring, song, targets
from hbuilder.domain.card import EffectTarget, Stats
from hbuilder.domain.gates import resolve_card_set_gates
from hbuilder.domain.loader import load_cards
from hbuilder.domain.scoring_config import load_scoring_config
from hbuilder.domain.song import score_song_detailed
from hbuilder.inputs import default_paths

ROOT = Path(__file__).resolve().parents[1]
ORDERS = tuple(itertools.permutations(range(5)))


def _ids(members, permutation) -> tuple[str, ...]:
    return tuple(members[i].id for i in permutation)


def _at(members, order, leader, cfg, **kw) -> float:
    return score_song_detailed(members, (leader,), CHART, cfg, only_order=order, **kw)[0].total_score


def _active(magnitude: float, interval: float = 20.0, duration: float = 10.0):
    return make_skill(
        "ACTIVE",
        family="conditional_score_up",
        effect_type="score",
        duration=duration,
        interval=interval,
        probability_tier="High",
        magnitude=magnitude,
    )


def _stat_members(effect_type: str, b_stats: Stats):
    """card-s raises `effect_type` by 30 % on 2 Cute members; card-a and card-b (`b_stats`)
    tie on what it ranks by for the second place behind card-c."""
    up = make_skill(
        "PASSIVE",
        family="stat_up",
        effect_type=effect_type,
        magnitude=30.0,
        target=EffectTarget(kind="type", value="Cute", count=2),
    )
    return (
        make_card("card-a", type_="Cute", stats=Stats(3000, 2000, 1000), active=_active(50.0)),
        make_card("card-b", type_="Cute", stats=b_stats, active=_active(40.0, 25.0)),
        make_card("card-c", type_="Cute", stats=Stats(5000, 5000, 5000), active=_active(30.0, 30.0)),
        make_card("card-d", type_="Cool", stats=Stats(2000, 2000, 2000), active=_active(20.0, 17.0)),
        make_card("card-s", type_="Cool", stats=Stats(1000, 1000, 1000), passive=up),
    )


def _recipients(members, cfg) -> set[frozenset[str]]:
    """What card-s's count-limited effect pays with `members` as given and reversed."""
    (resolved,) = [
        r
        for r in resolve_card_set_gates(members, cfg.run_state, None).normal_by_card_id["card-s"]
        if r.skill.kind == "PASSIVE"
    ]
    names = scoring.STAT_NAMES_BY_EFFECT_TYPE[resolved.skill.effect_type]
    return {
        targets.resolve_target_card_ids(
            resolved.skill.target,
            "card-s",
            given,
            names,
            cfg.target_selection_model,
            cfg.target_under_supply,
        )
        for given in (members, members[::-1])
    }


@pytest.mark.parametrize(
    ("effect_type", "b_stats"),
    [
        ("performance", Stats(3000, 1000, 2000)),
        # a tie on the sum of the three stats, not on any one of them
        ("all_stats", Stats(4000, 1500, 500)),
    ],
)
def test_a_stat_up_tied_at_its_cut_gives_one_total_per_order(effect_type, b_stats):
    members = _stat_members(effect_type, b_stats)
    cfg = make_scoring_config(probability_tiers=CERTAIN_TIERS)
    assert len(_recipients(members, cfg)) == 2  # the tuple order decides who is paid
    for permutation in ORDERS:
        order = _ids(members, permutation)
        given = _at(members, order, SUPPORT_LEADER, cfg)
        assert given == _at(members[::-1], order, SUPPORT_LEADER, cfg)


def test_a_count_limited_score_support_tied_at_its_cut_gives_one_total_per_order():
    members = support_members()
    cfg = support_cfg()
    assert len(song._member_setup(members, cfg)[-1]) == 2
    totals = set()
    for permutation in ORDERS:
        order = _ids(members, permutation)
        given = _at(members, order, SUPPORT_LEADER, cfg)
        assert given == _at(members[::-1], order, SUPPORT_LEADER, cfg)
        totals.add(given)
    assert len(totals) > 1


def test_a_passive_activation_rate_tied_at_its_cut_gives_one_total_per_order():
    members = rate_members()
    cfg = rate_cfg()
    assert len(scoring.passive_activation_rate_outcomes(members, cfg, RATE_LEADER)) > 1
    for permutation in ORDERS:
        order = _ids(members, permutation)
        given = _at(members, order, RATE_LEADER, cfg, deck_power=POWER)
        assert given == _at(members[::-1], order, RATE_LEADER, cfg, deck_power=POWER)


def _catalogue_stat_ties(cards, cfg, wanted: int, rng: random.Random):
    """Random 5★ teams of the catalogue with a PASSIVE stat up tied at its cut."""
    found = []
    while len(found) < wanted:
        members = tuple(rng.sample(cards, 5))
        if len({card.member for card in members}) < 5:
            continue
        gates = resolve_card_set_gates(members, cfg.run_state, None)
        for card in members:
            for r in gates.normal_by_card_id[card.id]:
                target = r.skill.target
                if r.skill.kind != "PASSIVE" or r.skill.family != "stat_up":
                    continue
                if not isinstance(target, EffectTarget) or not target.count:
                    continue
                names = scoring.STAT_NAMES_BY_EFFECT_TYPE[r.skill.effect_type]
                paid = {
                    targets.resolve_target_card_ids(
                        target, card.id, given, names, cfg.target_selection_model, cfg.target_under_supply
                    )
                    for given in (members, members[::-1])
                }
                if len(paid) == 2 and members not in found:
                    found.append(members)
    return found


def test_catalogue_teams_with_a_stat_up_tie_give_one_total_per_order():
    cfg = load_scoring_config(ROOT / "config.json")
    cards = [card for card in load_cards(ROOT / default_paths().cards) if "-5-" in card.id]
    rng = random.Random(5)
    teams = _catalogue_stat_ties(cards, cfg, 12, rng)
    for members in teams:
        leader = rng.choice(cards)
        order = _ids(members, rng.choice(ORDERS))
        assert _at(members, order, leader, cfg) == _at(members[::-1], order, leader, cfg)
