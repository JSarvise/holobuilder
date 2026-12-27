"""The chart's score factor K (`SongChart.score_coefficient_permyriad`) on every path that scores.

Two charts that differ only in how their factor is written (K 1.1 on a music coefficient of 1.1, or
a music coefficient of 1.21 without K) pay the same on every note, so every path has to give them
the same figures. A path that dropped K, counted it twice or applied it to the finished score would
tell them apart."""

from __future__ import annotations

import dataclasses
import math
import shutil
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cdvar  # noqa: E402
import lens_leaves  # noqa: E402
import notewalk  # noqa: E402
import score_batch  # noqa: E402
from selfcheck import _team_and_chart  # noqa: E402

from hbuilder.domain import song  # noqa: E402
from hbuilder.domain.song_chart import FEVER_BONUS_COEFFICIENT, ChartLibrary  # noqa: E402
from hbuilder.domain.song_distribution import run_score_distribution  # noqa: E402
from hbuilder.domain.song_rank import (  # noqa: E402
    score_team_at_order,
    score_team_ceiling,
    score_team_notes,
    score_team_on_chart,
)
from hbuilder.domain.team import Team  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("gcc") is None, reason="requires kernel compiler")

# (level, permil, K) of a chart with K and of its twin without: 1.1 x 1.1 = 1.21, 1.1 x 0.95 = 1.045
TWINS = {"above 1": ((25, 5, 11000), (26, 10, 10000)), "below 1": ((25, 5, 9500), (20, 3, 10000))}
PLAYS = {
    "solo": {},
    "auto": {"song_auto": True},
    "multi": {"fever_weight": FEVER_BONUS_COEFFICIENT},
    "all fire": {"active_all_fire": True},
}


@pytest.fixture(autouse=True)
def python_reference(monkeypatch):
    """Each test names the kernels it runs; without them the Python walk answers."""
    for name in ("NOTE_WALK_KERNEL", "CHART_KERNEL", "COOLDOWN_SCREEN_KERNEL"):
        monkeypatch.setattr(song, name, None)


def _first(which, play, prepare, what):
    """`(its case, what `prepare` answers)` for the first team of the catalogue a kernel takes: a
    team with a skill it leaves to Python answers None, and the catalogue grows."""
    for seed in range(1, 60):
        case = _case(which, play, seed)
        got = prepare(*case)
        if got is not None:
            return case, got
    pytest.fail(f"{what} took no team")


def _case(which: str, play: str = "solo", seed: int = 1):
    """`(team, config, the chart with K, its twin, the same chart with K left out)`."""
    members, leader, chart, cfg = _team_and_chart(seed)
    chart = dataclasses.replace(chart, fever=(40.0, 70.0))
    with_k, twin = (
        dataclasses.replace(
            chart, difficulty_level=lv, live_score_coefficient_permil=coef, score_coefficient_permyriad=k
        )
        for lv, coef, k in TWINS[which]
    )
    without = dataclasses.replace(with_k, score_coefficient_permyriad=10000)
    cfg = dataclasses.replace(cfg, **PLAYS[play])
    if play == "stage":
        cfg = dataclasses.replace(cfg, formation=(200, ("chr-" + members[0].id.split("-")[1],)))
    return Team(leader=leader, members=tuple(members)), cfg, with_k, twin, without


PLAYS["stage"] = {}  # a Challenge Live stage's bonus, whose holomem `_case` names from the team
every_twin = pytest.mark.parametrize("which", TWINS)
every_play = pytest.mark.parametrize("play", PLAYS)


@every_twin
@every_play
@pytest.mark.parametrize("kernel", ["python", "walk", "chart"])
def test_a_teams_score(which, play, kernel, monkeypatch):
    team, cfg, with_k, twin, without = _case(which, play)
    if kernel != "python":
        monkeypatch.setattr(song, "NOTE_WALK_KERNEL", notewalk.walk)
    if kernel == "chart":
        monkeypatch.setattr(song, "CHART_KERNEL", notewalk.score_chart)
    got = score_team_on_chart(team, with_k, cfg)
    assert got == score_team_on_chart(team, twin, cfg)
    k = with_k.score_coefficient_permyriad / 10000
    base = score_team_at_order(team, without, cfg, got.member_order)
    assert got.total_score != base
    # K sits inside each note's ceiling (two of them on a fever note), not on the finished score
    assert abs(got.total_score - k * base) <= 2.5 * len(with_k.notes)
    assert got.total_score == score_team_at_order(team, with_k, cfg, got.member_order)


@every_twin
@every_play
def test_the_notes_of_a_run(which, play):
    """What the timeline, the exports and the pace read."""
    team, cfg, with_k, twin, _ = _case(which, play)
    score, notes = score_team_notes(team, with_k, cfg)
    same, twins = score_team_notes(team, twin, cfg)
    assert score == same
    for a, b in zip(notes, twins, strict=True):
        # a note's value before its ceiling can be one bit apart: 1.1 x 1.1 against 1.21
        assert a.base_value == pytest.approx(b.base_value, rel=1e-12)
        assert dataclasses.replace(a, base_value=b.base_value) == b
    bonus = sum(n.fever_bonus for n in notes) if cfg.fever_weight else 0
    assert score.total_score == sum(n.expected_value for n in notes) + bonus
    if play == "multi":
        assert bonus and all(n.fever_bonus in (0, math.ceil(1.5 * n.expected_value)) for n in notes)


@every_twin
@every_play
def test_the_ceiling_and_the_law_of_a_run(which, play):
    team, cfg, with_k, twin, _ = _case(which, play)
    row = score_team_on_chart(team, with_k, cfg)
    order = row.member_order
    top = score_team_ceiling(team, with_k, cfg, order)
    assert top == score_team_ceiling(team, twin, cfg, order)
    laws = [
        run_score_distribution(team.members, team.leader, c, cfg, order, row.deck_power)
        for c in (with_k, twin)
    ]
    assert laws[0] == laws[1]
    if play != "all fire":
        assert laws[0]["expected_total"] == row.total_score


RUNS = pytest.mark.parametrize("play", ["solo", "auto", "multi", "stage"])


def _variants(team):
    return [{m.member: 0.05 * k for m in team.members} for k in range(3)]


@every_twin
@RUNS
def test_the_cooldown_variants_and_their_screen(which, play, monkeypatch):
    asked = []

    def screen(spec):
        asked.append(cdvar.screen(spec))
        return asked[-1]

    monkeypatch.setattr(song, "COOLDOWN_SCREEN_KERNEL", screen)

    def screened(team, cfg, with_k, twin, _):
        asked.clear()
        near = song.screen_song_cooldown_variants(team.members, team.leader, with_k, cfg, _variants(team))
        return near if asked and None not in asked else None

    (team, cfg, with_k, twin, _), near = _first(which, play, screened, "the cooldown screen")
    args = (team.members, team.leader)
    # an estimate has no ceiling, so the twins' last bits can differ
    other = song.screen_song_cooldown_variants(*args, twin, cfg, _variants(team))
    assert near == pytest.approx(other, rel=1e-12)
    exact = song.score_song_cooldown_variants(*args, with_k, cfg, _variants(team))
    assert exact == song.score_song_cooldown_variants(*args, twin, cfg, _variants(team))
    assert near == pytest.approx([s.total_score for s in exact], rel=1e-3)


@every_twin
@RUNS
def test_the_native_lens_leaves(which, play, monkeypatch):
    monkeypatch.setenv("HB_NATIVE_LENS", "1")

    def leaf_of(team, cfg, chart):
        power = song.overall_power_for(team.members, team.leader, cfg)
        item = lens_leaves.prepare(team, chart, cfg, power, _variants(team))
        return item and lens_leaves.score([item])[0]

    (team, cfg, with_k, twin, _), leaf = _first(
        which, play, lambda team, cfg, with_k, *_: leaf_of(team, cfg, with_k), "the native leaves"
    )
    other = leaf_of(team, cfg, twin)
    power = song.overall_power_for(team.members, team.leader, cfg)
    plain = song.score_song_detailed(team.members, (team.leader,), with_k, cfg, deck_power=power)[0]
    assert leaf[:2] == other[:2]
    assert leaf[2] == pytest.approx(other[2], rel=1e-12)  # estimates: no ceiling, last bits can differ
    assert leaf[0] == plain.total_score


@every_twin
@every_play
def test_the_board_batch(which, play):
    def batch_of(team, cfg, chart):
        power = song.overall_power_for(team.members, team.leader, cfg)
        outcomes = song.prepare_chart_outcomes(team.members, team.leader, chart, cfg, deck_power=power)
        return score_batch.score([score_batch.candidate(outcomes)])[0] if outcomes else None

    (team, cfg, with_k, twin, _), answer = _first(
        which, play, lambda team, cfg, with_k, *_: batch_of(team, cfg, with_k), "the board batch"
    )
    power = song.overall_power_for(team.members, team.leader, cfg)
    plain = song.score_song_detailed(team.members, (team.leader,), with_k, cfg, deck_power=power)[0]
    assert answer == batch_of(team, cfg, twin)
    assert answer[0] == plain.total_score


@every_twin
def test_what_a_chart_pays_before_a_team(which):
    _, _, with_k, twin, without = _case(which)
    k = with_k.score_coefficient_permyriad / 10000
    assert with_k.team_free_base() == pytest.approx(twin.team_free_base(), rel=1e-12)
    assert with_k.team_free_base() == pytest.approx(k * without.team_free_base(), rel=1e-12)


def test_each_difficulty_contends_with_its_own_k():
    """K is a chart's, not a song's: HARD is tried against EXPERT by what each one pays."""
    _, _, _, _, chart = _case("above 1")

    def contends(expert: int, hard: int) -> bool:
        charts = {
            f"{chart.music_id}/{name}": dataclasses.replace(
                chart, difficulty=name, score_coefficient_permyriad=k
            )
            for name, k in (("EXPERT", expert), ("HARD", hard))
        }
        return ChartLibrary(charts).contender(chart.music_id, "EXPERT") is not None

    assert contends(10000, 10000) and contends(11000, 11000)
    assert not contends(11000, 10000) and not contends(10000, 9000)
    assert contends(9000, 10000)
