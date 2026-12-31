"""The cheap expected score that orders the team screen's teams (`team_expected.py`), against every
outcome of the ACTIVEs one by one, and against the screen's own Max when they all fire.

The catalogue of the repository; no dumps, no account."""

from __future__ import annotations

import itertools
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import ondemand
import pytest
import team_expected
import team_screen
import teamscreen as kernel
from test_team_screen_cards import FLARE, IRYS, LUI, NENE, PEKORA, RADEN, REINE, _boardless, _chart, _five
from test_team_screen_cards import cards as cards  # the fixture
from test_team_screen_cards import pytestmark as pytestmark

NO_CUE = (0,) * 5


def _tables(held):
    account = _boardless(held, _chart()).account
    account.curves = SimpleNamespace(wallet=None, boards={})
    return team_expected.ExpectedTables(account, _chart(), range(len(held)))


def _teams(five, count: int):
    """Teams of five holomems and the card that leads them, spread over the catalogue."""
    for k in range(count):
        team: list[int] = []
        for step in range(len(five)):
            i = (17 * k + 7 * step) % len(five)
            if len(team) < 5 and five[i].member not in {five[j].member for j in team}:
                team.append(i)
        yield (5 * k) % len(five), team


def test_a_gate_it_cannot_read_leaves_the_run_to_the_whole_search(cards, monkeypatch, capsys):
    """A rate raised under a gate of a new shape: the screen reads the card, whose rate it does not count,
    and the order by the expected score does not. `Engine.screen_first` then has no answer, which is what
    sends the run to the search, whichever teams the screen would propose, and the log says why."""
    assert team_expected.reads(cards.values())
    five = _five(cards)
    at = next(
        i for i, c in enumerate(five) if getattr(c.skill("SPECIAL").rider, "family", "") == team_expected.RATE
    )
    card, special = five[at], five[at].skill("SPECIAL")
    gate = SimpleNamespace(kind="weather", operator="gte", target="rain", count=1)
    strange = replace(special, rider=replace(special.rider, condition=gate))
    skills = tuple(strange if s is special else s for s in card.skills)
    five[at] = replace(card, skills=skills)
    team_screen._readable(five[at])
    assert not team_expected.reads(five)
    with pytest.raises(team_screen.Unreadable, match="a gate on weather rain"):
        _tables(five).tables._gate(gate)
    account = _tables(five).account
    others = [i for i, c in enumerate(five) if c.member != card.member]
    team = [at, *{five[i].member: i for i in others}.values()][:5]
    found = {"m1": [team_screen.Proposal(1.0, at, tuple(team))]}

    engine = object.__new__(ondemand.Engine)
    engine.assumptions, engine.basis = None, "maxed"
    engine.play, engine.reps = ("mobile", False, 0.0), five
    monkeypatch.setattr(ondemand.Engine, "_screened_teams", lambda *_a, **_k: dict(found))
    monkeypatch.setattr(ondemand.Engine, "_screen_tables", lambda *_a, **_k: account)
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    assert engine.screen_first({"m1": _chart()}, keep=1)["m1"][0][1] == card.id
    assert engine.screen_first({"m1": _chart()}, expected=True, keep=1) is None
    assert "a gate on a rate" in capsys.readouterr().err


def test_with_every_active_sure_to_fire_it_is_the_screens_max(cards):
    five = _five(cards)
    t = _tables(five)
    for leader, m in _teams(five, 40):
        _v, level = kernel.settled(t.tables.world, leader, m)
        (most,), (d,) = kernel.evaluate(t.tables.world, [(leader, tuple(m), level)])
        sure = np.ones((5, t.tables.lanes))
        walk = t.walk(team_expected._Team(t.tables.world, leader, m), level, d.skill, sure, None)
        w = t.tables.world
        assert w.unit * d.power * (1 + d.bonus) * walk + w.notes * 0.5 == pytest.approx(most, rel=1e-5)


def test_each_note_is_worth_its_mean_over_every_outcome(cards):
    """Without SPECIALs or a lift, the walk is linear in the strongest ACTIVE that fired: the mean of the
    walks in which each one fires or not, by the chance of each outcome."""
    five = _five(cards)
    t = _tables(five)
    chance, tried = np.array([0.37, 0.46, 0.55, 0.6, 0.7]), 0
    for leader, m in _teams(five, 40):
        team = team_expected._Team(t.tables.world, leader, m)
        if any(team.lift):
            continue
        for s in range(5):
            for i in m:
                t.tables.world.cue_to[i * 5 + s] = 0
        mean = 0.0
        for fired in itertools.product((0.0, 1.0), repeat=5):
            f = np.array(fired)
            share = float(np.prod(np.where(f > 0, chance, 1 - chance)))
            mean += share * t.walk(team, NO_CUE, 0.0, np.repeat(f[:, None], t.tables.lanes, 1), None)
        every = np.repeat(chance[:, None], t.tables.lanes, 1)
        assert t.walk(team, NO_CUE, 0.0, every, None) == pytest.approx(mean, rel=1e-6)
        tried += 1
    assert tried > 10


def test_a_special_that_raises_the_chances_is_worth_something_only_by_the_expected_score(cards):
    held = [cards[c] for c in (LUI, NENE, FLARE, REINE, IRYS, RADEN, PEKORA)]
    t = _tables(held)
    hosts = [i for i, s in enumerate(t.special) if s is not None]
    assert hosts
    team = next(list(m) for m in itertools.combinations(range(1, 7), 5) if set(m) & set(hosts))
    with_riders = t.value(0, team)
    t.special = [None] * len(held)
    assert t.value(0, team) < with_riders


def test_rate_nodes_raise_a_team_and_never_past_its_max(cards):
    five = _five(cards)
    t = _tables(five)
    t.own = [0.3] * len(five)
    for leader, m in _teams(five, 10):
        most, _level = kernel.settled(t.tables.world, leader, m)
        assert t.value(leader, m, 0.0) < t.value(leader, m) < most


def test_the_teams_come_best_first_each_at_its_expected_score(cards):
    five = _five(cards)
    account = _tables(five).account
    teams = [team_screen.Proposal(1.0, leader, tuple(sorted(m))) for leader, m in _teams(five, 12)]
    got = team_expected.ordered(account, _chart(), teams)
    assert {p[1:] for p in map(_key, got)} == {p[1:] for p in map(_key, teams)}
    assert [p.value for p in got] == sorted((p.value for p in got), reverse=True)
    t = _tables(five)
    assert got[0].value == pytest.approx(t.value(got[0].leader, got[0].members))


@pytest.mark.parametrize("order", [team_expected.ordered, team_screen.ordered], ids=["expected", "max"])
def test_the_order_is_the_same_on_any_number_of_threads(cards, order):
    five = _five(cards)
    account = _tables(five).account
    teams = [team_screen.Proposal(1.0, leader, tuple(sorted(m))) for leader, m in _teams(five, 30)]
    alone, *others = [list(map(_key, order(account, _chart(), teams, n))) for n in (1, 3, 16)]
    assert len(alone) == len(teams) and all(got == alone for got in others)
    assert order(account, _chart(), [], 3) == []


def test_by_the_max_each_team_is_at_the_screen_s_value_of_its_best_nodes(cards):
    five = _five(cards)
    t = _tables(five)
    teams = [team_screen.Proposal(1.0, leader, tuple(sorted(m))) for leader, m in _teams(five, 12)]
    got = team_screen.ordered(t.tables.account, _chart(), teams)
    assert [p.value for p in got] == sorted((p.value for p in got), reverse=True)
    for p in got:
        assert p.value == kernel.settled(t.tables.world, p.leader, p.members)[0]


def _key(p):
    return p.value, p.leader, p.members
