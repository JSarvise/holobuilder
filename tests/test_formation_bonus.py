"""Challenge Live's formation bonus on the run score (`ScoringConfig.formation`).

The game multiplies each unrounded note by `1 + p / 1000` and rounds it up, `p` the stage's permil
times the five members of its holomems. The whole engine takes it in the note's constant
(`song.run_coefficient`), so what is checked here is that the search's figure, the ceiling and the
exact law are all that very walk, and that a run without a bonus is untouched."""

from __future__ import annotations

import dataclasses
import math

import pytest
from support.builders import FIXTURE_CARDS_PATH, make_scoring_config

from hbuilder.domain import live_tower
from hbuilder.domain.loader import load_cards
from hbuilder.domain.song import SCORE_COEFFICIENT, ChartNote, SongChart, run_coefficient
from hbuilder.domain.song_distribution import run_score_distribution
from hbuilder.domain.song_rank import (
    score_team_at_order,
    score_team_ceiling,
    score_team_notes,
    score_team_on_chart,
)
from hbuilder.domain.team import Team


def _chr(card) -> str:
    return "chr-" + card.id.split("-")[1]


@pytest.fixture(scope="module")
def cards():
    # the fixtures' ids name no holomem: the game's do ("card-<holomem>-...")
    holomems: dict = {}
    return [
        dataclasses.replace(c, id=f"card-{holomems.setdefault(c.member, len(holomems)):05d}-5-{k}")
        for k, c in enumerate(load_cards(FIXTURE_CARDS_PATH))
    ]


@pytest.fixture(scope="module")
def team(cards):
    return Team(leader=cards[0], members=tuple(cards[1:6]))


@pytest.fixture(scope="module")
def plain():
    return make_scoring_config()


@pytest.fixture(scope="module")
def chart():
    return SongChart(
        music_id="m0001",
        difficulty="EXPERT",
        difficulty_level=26,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=0.5 * t, perfect_permil=1000) for t in range(1, 240)),
        special_cues=(10.0, 30.0, 50.0, 70.0, 90.0),
    )


def _boosted(plain, permil, *cards):
    return dataclasses.replace(plain, formation=(permil, tuple(_chr(c) for c in cards)))


def test_each_note_is_raised_before_it_is_rounded_up(team, plain, chart):
    """The figure the search ranks by is the note-by-note walk, not the finished score raised."""
    cfg = _boosted(plain, 200, team.members[0], team.members[3])
    assert cfg.formation_permil(team.members) == 400
    score, notes = score_team_notes(team, chart, plain)
    walk = sum(math.ceil(n.base_value * (1.0 + n.skill_rate) * 1.4) for n in notes)
    # at the order the notes were walked in: with the bonus another one may be a few points better
    got = score_team_at_order(team, chart, cfg, score.member_order)
    assert got == walk <= score_team_on_chart(team, chart, cfg).total_score
    finished = sum(n.expected_value for n in notes)
    assert got != math.ceil(finished * 1.4)  # what multiplying afterwards would say
    assert score.total_score == finished


def test_the_bonus_is_the_clients_float32(team, plain):
    """In the client 1.2 is a little over it, so a note the bonus raises to a whole number pays the
    point above: 700 x 2.3 x 1.2 is 1932 and it pays 1933."""
    chart = SongChart("m1", "NORMAL", 5, 7, (ChartNote(time=1.0, perfect_permil=1000),), (1.0,) * 5)
    raised = run_coefficient(chart, team.members, _boosted(plain, 200, team.members[0]))
    assert raised == 1.2000000476837158
    assert math.ceil(700 * SCORE_COEFFICIENT * raised) == 1933
    # without a bonus the chart's own, untouched
    assert run_coefficient(chart, team.members, plain) == chart.music_coefficient()


def test_the_ceiling_and_the_law_are_of_the_raised_run(team, plain, chart):
    cfg = _boosted(plain, 200, team.members[1])
    row = score_team_on_chart(team, chart, cfg)
    law = run_score_distribution(
        team.members,
        team.leader,
        chart,
        cfg,
        row.member_order,
        row.deck_power,
        keep_law=True,
        score=row.total_score,
    )
    assert law["expected_total"] == row.total_score
    assert law["max"] == score_team_ceiling(team, chart, cfg, row.member_order)
    before = run_score_distribution(
        team.members, team.leader, chart, plain, row.member_order, row.deck_power, keep_law=True
    )
    # the same run, each of its notes raised: within a point a note of the score raised whole
    for edge in ("min", "max"):
        assert 0 <= abs(law[edge] - before[edge] * 1.2) <= len(chart.notes)
    assert math.fsum(p for _v, p in law["law"]) == pytest.approx(1.0)


def test_only_the_five_members_count_and_each_card_does(team, plain, chart):
    """The leader's outfit adds nothing unless its holomem is also a member."""
    cfg = _boosted(plain, 200, team.leader)
    assert cfg.formation_permil(team.members) == 0
    assert score_team_on_chart(team, chart, cfg) == score_team_on_chart(team, chart, plain)
    assert cfg.formation_permil((team.leader, *team.members)) == 200


def test_a_stages_bonus_is_the_configs(team, plain):
    stage = live_tower.Stage(
        "t", 1, (), 1, bonus_chr_ids=(_chr(team.members[2]), _chr(team.members[0])), bonus_permil=150
    )
    cfg = dataclasses.replace(plain, formation=stage.formation)
    assert cfg.formation_permil(team.members) == stage.team_permil(map(_chr, team.members)) == 300
    assert live_tower.Stage("t", 1, (), 1, bonus_permil=150).formation is None
    assert live_tower.Stage("t", 1, (), 1, bonus_chr_ids=("chr-1",)).formation is None


def test_a_stated_order_is_raised_too(team, plain, chart):
    cfg = _boosted(plain, 200, *team.members)
    order = tuple(c.id for c in team.members)
    raised = score_team_at_order(team, chart, cfg, order)
    assert raised / score_team_at_order(team, chart, plain, order) == pytest.approx(2.0, rel=1e-2)
