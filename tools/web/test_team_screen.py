"""The team screen in a search by the Max (`Engine.screen`): what it covers, what the filters leave
it, and that it steps aside when it cannot answer.

Real dumps (catalogue, skill trees, charts, the account's cards); skips when they are absent."""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

import ondemand
import plan_cut
import pytest
import rating_mode
import team_screen
from ondemand import Filters

REPO = Path(__file__).resolve().parents[2]
HOLOMEM, NAME = "chr-00002", "Robocosan"
SINGLE = ("mobile", False, 0.0)
MATERIALS = ondemand.Assumptions(boards="plan", reset_min_gain=0.0)


@pytest.mark.parametrize(
    ("basis", "assumptions", "objective", "play", "covered"),
    [
        ("maxed", None, "max", SINGLE, True),
        ("account", MATERIALS, "max", SINGLE, True),
        ("account", ondemand.Assumptions(boards="plan", infinite=True), "max", SINGLE, True),
        ("account", MATERIALS, "max", ("ipad", True, 0.0), True),  # AUTO
        ("account", MATERIALS, "max", (*SINGLE, 1200), True),  # the Power-Up typed by hand
        ("account", None, "max", SINGLE, False),  # the boards as they are
        ("account", ondemand.Assumptions(), "max", SINGLE, False),
        ("account", MATERIALS, "expected", SINGLE, False),
        ("maxed", None, "expected", SINGLE, False),
        ("account", MATERIALS, "max", ("mobile", False, 1.5), False),  # a Multi run
        ("account", MATERIALS, "max", (*SINGLE, (100, ("card-1",))), False),  # a stage's formation
    ],
)
def test_what_the_screen_covers(monkeypatch, basis, assumptions, objective, play, covered):
    monkeypatch.delenv("HBUILDER_NO_KERNEL", raising=False)
    assert ondemand.screen_covers(basis, assumptions, objective, play) is covered
    monkeypatch.setenv("HBUILDER_NO_KERNEL", "1")
    assert not ondemand.screen_covers(basis, assumptions, objective, play)


def _engine(basis: str, **kw):
    from leaf_inputs import MissingInput

    if basis == "account" and not (REPO / "data" / "owned.json").is_file():
        pytest.skip("needs the account's cards (data/owned.json, gitignored)")
    try:
        return ondemand.Engine(basis, "EXPERT", workers=2, **kw).acquire()
    except (OSError, MissingInput, KeyError) as exc:
        pytest.skip(f"the real inputs are not available here: {exc!r}")


@pytest.fixture(scope="module")
def songs():
    try:
        pool, _ = rating_mode.song_pool(HOLOMEM, max_level=40, owned_only=False)
        table = rating_mode.chart_table()
    except (OSError, KeyError) as exc:
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    keys = [(s["music_id"], d) for s in pool[:2] for d in ("EXPERT", "HARD") if d in table[s["music_id"]]]
    return {k: table[k[0]][k[1]] for k in keys}


@pytest.fixture(scope="module")
def maxed(compiled_kernels):
    eng = _engine("maxed")
    yield eng
    eng.release()


def _holomem(card: str) -> str:
    return "chr-" + card.split("-")[1]


def _teams(eng, charts, filters, **kw):
    kw = {"objective": "max", "keep": 3, **kw}
    return eng.screen(charts, filters, **kw)


def test_every_filter_reaches_the_screen(maxed, songs):
    """The teams keep the leader, the cards that must be in and out, the leader's holomem out of
    the members and the five-star pool; each has five holomems, best value first."""
    chart = dict(list(songs.items())[:1])
    lead = Filters(leader_member=NAME)
    (free,) = _teams(maxed, chart, lead).values()
    best = free[0]
    seen = {m for team in free for m in team[2]}
    out = best[2][0]
    need = next(c.id for c in maxed.reps if c.id not in seen and _holomem(c.id) != HOLOMEM)
    asks = [
        lead,
        Filters(leader_member=NAME, exclude=(out,)),
        Filters(leader_member=NAME, require=(need,)),
        Filters(leader_member=NAME, no_leader_overlap=True),
        Filters(leader_card=best[1]),
        Filters(leader_member=NAME, members_five_star=True),
    ]
    rarity = {c.id: c.rarity for c in maxed.reps}
    for f in asks:
        (teams,) = _teams(maxed, chart, f).values()
        assert len(teams) >= 3 and [t[0] for t in teams] == sorted((t[0] for t in teams), reverse=True)
        for _value, leader, members in teams:
            assert _holomem(leader) == HOLOMEM and len({_holomem(m) for m in members}) == 5
            assert out not in members or not f.exclude
            assert not f.require or need in members
            assert not f.no_leader_overlap or HOLOMEM not in map(_holomem, members)
            assert f.leader_card in ("", leader)
            assert not f.members_five_star or {rarity[m] for m in members} == {"5★"}


def test_a_score_request_takes_its_teams_from_the_screen_only_when_asked(maxed, songs, monkeypatch):
    """`Engine.search(screened=True)`: any holomem may lead, the rows are the screen's teams on their
    best boards, best first; a screen that steps aside leaves the search as it was."""
    song = next(song for song, difficulty in songs if difficulty == "EXPERT")
    asked = []
    own = maxed.screen

    def screen(charts, filters, **kw):
        asked.append(own(charts, filters, **kw))
        return asked[-1]

    monkeypatch.setattr(maxed, "screen", screen)
    few = Filters(members_five_star=True, no_leader_overlap=True)
    got = maxed.search(song, few, objective="max", screened=True)
    teams = {(leader, tuple(sorted(m))) for _v, leader, m in asked[0][song]}
    rows = got["ranking"]
    assert len(rows) >= min(ondemand.RANKING, len(teams)) and len(asked) == 1
    # one team per leader: the best of each of the first, past the rows of the ranking if need be
    first = list(dict.fromkeys(leader for _v, leader, _m in asked[0][song]))[: ondemand.SCREEN_LEADERS]
    assert len(first) == ondemand.SCREEN_LEADERS and set(first) <= {r["leader"] for r in rows}
    assert len(rows) <= ondemand.RANKING + ondemand.SCREEN_LEADERS
    assert {(r["leader"], tuple(sorted(r["members"]))) for r in rows} <= teams
    assert [r["song_max"] for r in rows] == sorted((r["song_max"] for r in rows), reverse=True)

    def searched(*_a, **_kw):
        raise AssertionError("the search before it")

    monkeypatch.setattr(ondemand.joint_search, "search", searched)
    maxed.search(song, few, objective="max", screened=True)
    with pytest.raises(AssertionError, match="the search before it"):
        maxed.search(song, few, objective="max")
    monkeypatch.setattr(maxed, "screen", lambda *_a, **_kw: None)
    with pytest.raises(AssertionError, match="the search before it"):
        maxed.search(song, few, objective="max", screened=True)


def test_the_best_team_of_each_leader_is_planned_wherever_it_ranks(compiled_kernels, songs):
    """On boards bought with the materials: planned as the rows shown are, beside the best teams of all."""
    eng = _engine("account", assumptions=MATERIALS)
    try:
        song = next(song for song, difficulty in songs if difficulty == "EXPERT")
        proposed = eng.screen(
            {song: eng.charts[eng.index[song]]}, objective="max", keep=50, led=ondemand.SCREEN_LEADERS
        )[song]
        got = eng.search(song, objective="max", screened=True)
    finally:
        eng.release()
    first = list(dict.fromkeys(leader for _v, leader, _m in proposed))[: ondemand.SCREEN_LEADERS]
    failed = len(got["materials_failed"])
    assert len(set(first) - {r["leader"] for r in got["ranking"]}) <= failed


def test_the_best_team_is_worth_what_the_screen_says(maxed, songs):
    """The screen's value is the Max the product serves for that team, but for what its tables
    leave out (the caps of the sheet, the activation nodes): a few percent, never half."""
    for (song, difficulty), teams in _teams(maxed, songs, Filters(leader_member=NAME)).items():
        if difficulty == "EXPERT":
            value, leader, members = teams[0]
            served = maxed.served_value(song, leader, members, None, "max")
            assert 0.98 < value / served < 1.08, (song, value, served)


def test_a_bonus_brings_its_card_in(maxed, songs):
    """`bonus`: a card that no team kept without it has leads every one kept when her share is large, and
    the values have the share in."""
    (key, chart), *_ = songs.items()
    lead = Filters(leader_member=NAME)
    free = _teams(maxed, {key: chart}, lead)[key]
    seen = {m for team in free for m in team[2]}
    card = next(
        c.id for c in maxed.reps if c.id not in seen and c.rarity == "5★" and _holomem(c.id) != HOLOMEM
    )
    with_her = _teams(maxed, {key: chart}, Filters(leader_member=NAME, require=(card,)))[key][0]
    got = _teams(maxed, {key: chart}, lead, bonus={card: 1.0})[key]
    assert all(card in team[2] for team in got[:3])
    assert got[0][0] >= 2 * with_her[0] * (1 - 1e-9)
    # a card outside the pool brings nothing
    assert (
        _teams(maxed, {key: chart}, Filters(leader_member=NAME, exclude=(card,)), bonus={card: 1.0})[key]
        == _teams(maxed, {key: chart}, Filters(leader_member=NAME, exclude=(card,)))[key]
    )


def test_a_cancel_stops_the_screen(maxed, songs):
    stop = threading.Event()
    seen = []

    def told(key):
        seen.append(key)
        stop.set()

    with pytest.raises(ondemand.Cancelled):
        _teams(maxed, songs, Filters(leader_member=NAME), cancel=stop, told=told)
    assert len(seen) == 1


def test_the_screen_steps_aside_and_the_log_says_so(maxed, songs, monkeypatch, capsys):
    lead = Filters(leader_member=NAME)

    def unreadable(*_a, **_kw):
        raise team_screen.Unreadable("card-1: a skill of a new shape")

    def missing(*_a, **_kw):
        raise RuntimeError("teamscreen: no library")

    for fails, says in ((unreadable, "a skill of a new shape"), (missing, "no library")):
        monkeypatch.setattr(team_screen, "propose", fails)
        assert _teams(maxed, songs, lead) is None
        assert says in capsys.readouterr().err
    monkeypatch.setattr(team_screen, "propose", lambda *_a, **_kw: {k: [] for k in songs})
    assert _teams(maxed, songs, lead) is None
    assert "no team on" in capsys.readouterr().err
    # a card no team can hold is the search's to refuse, in its own words
    assert _teams(maxed, songs, Filters(leader_member=NAME, require=("card-none",))) is None


@pytest.mark.parametrize(
    "assumptions",
    [
        MATERIALS,
        ondemand.Assumptions(boards="plan", branches="GB"),
        ondemand.Assumptions(boards="plan", all_invited=True, max_points=True),
        ondemand.Assumptions(boards="plan", infinite=True),
    ],
    ids=["materials", "two-branches", "all-points", "unlimited"],
)
def test_the_boards_options_are_read(compiled_kernels, songs, assumptions):
    """Under every option of the boards the screen reads the account and answers with teams of the
    cards it owns."""
    eng = _engine("account", assumptions=assumptions)
    try:
        got = eng.screen(songs, Filters(leader_member=NAME), objective="max", keep=3)
        assert got is not None and set(got) == set(songs)
        owned = {c.id for c in eng.reps}
        for teams in got.values():
            assert len(teams) >= 3 and all({t[1], *t[2]} <= owned for t in teams)
    finally:
        eng.release()


def test_a_rating_run_has_the_screens_teams_by_the_expected_score_and_under_a_cap(compiled_kernels, songs):
    """`Engine.screen_first`, where `Engine.screen` steps aside. By the Max with nothing capped it names
    the same teams; by the expected score, some of those the screen keeps, in another order and worth less;
    a cap on the resets is read, and what the screen has no table for has no answer."""
    eng = _engine("account", assumptions=MATERIALS)
    lead = Filters(leader_member=NAME)
    song = dict(list(songs.items())[:1])
    (key,) = song
    try:
        most = team_screen.ROOM
        by_max = eng.screen_first(song, lead, keep=most)[key]
        assert eng.screen(song, lead, objective="max", keep=3)[key][:3] == by_max[:3]
        by_expected = eng.screen_first(song, lead, expected=True, keep=12)[key]
        assert len(by_expected) == min(12, len(by_max))
        assert {t[1:] for t in by_expected} <= {t[1:] for t in by_max}
        values = [t[0] for t in by_expected]
        assert values == sorted(values, reverse=True) and values[0] < by_max[0][0]
        none = dataclasses.replace(MATERIALS, max_resets=0)
        assert eng.screen_first(song, lead, assumptions=none, keep=1)[key][0][0] <= by_max[0][0]
        as_is = ondemand.Assumptions(boards="as_is")
        assert eng.screen_first(song, lead, assumptions=as_is, keep=1) is None
        stop = threading.Event()
        stop.set()
        with pytest.raises(ondemand.Cancelled):
            eng.screen_first(song, lead, expected=True, keep=1, cancel=stop)
    finally:
        eng.release()


def test_the_teams_close_to_the_last_row_are_planned_beside_it(compiled_kernels, songs, monkeypatch):
    """On boards bought with the materials: the rows asked for, then the teams `plan_cut.SCREENED`
    takes below the last of them."""
    last = 1e6
    worth = {
        "close": [
            2 * last,
            1.5 * last,
            last,
            *(last * (1 - plan_cut.SCREENED.within / 20 * k) for k in range(18)),
        ],
        "one": [2 * last, 1.5 * last, last, last * 0.999, last * 0.99, last * 0.98],
        "none": [2 * last, 1.5 * last, last, last * 0.99],
        "few": [2 * last, last],
    }
    eng = _engine("account", assumptions=MATERIALS)
    chart = next(iter(songs.values()))

    def propose(_tables, charts, *, keep, **_kw):
        return {k: [team_screen.Proposal(v, 0, (1, 2, 3, 4, 5)) for v in worth[k][:keep]] for k in charts}

    monkeypatch.setattr(team_screen, "propose", propose)
    try:
        got = eng.screen(dict.fromkeys(worth, chart), Filters(leader_member=NAME), objective="max", keep=3)
    finally:
        eng.release()
    assert {k: len(v) for k, v in got.items()} == {
        "close": 3 + plan_cut.SCREENED.spare,
        "one": 4,
        "none": 3,
        "few": 2,
    }


@pytest.mark.parametrize(
    ("basis", "assumptions", "rows", "most"),
    [
        ("account", MATERIALS, 3, 3 + plan_cut.SCREENED.spare),
        ("account", MATERIALS, 5, 5 + plan_cut.SCREENED.spare),
        # nothing to pay for: the first of the screen, however close the next one is
        ("maxed", None, 3, plan_cut.SCREENED_MORE.first),
        ("maxed", None, 5, plan_cut.SCREENED_MORE.first),
    ],
)
def test_no_request_plans_more_teams_than_its_limit(
    compiled_kernels, songs, monkeypatch, basis, assumptions, rows, most
):
    """Every team of the chart worth the same: the limit alone ends the list."""
    eng = _engine(basis, assumptions=assumptions)

    def propose(_tables, charts, *, keep, **_kw):
        return {k: [team_screen.Proposal(1e6, 0, (1, 2, 3, 4, 5))] * min(keep, 60) for k in charts}

    monkeypatch.setattr(team_screen, "propose", propose)
    chart = {"song": next(iter(songs.values()))}
    try:
        got = eng.screen(
            chart, Filters(leader_member=NAME), objective="max", assumptions=assumptions, keep=rows
        )
    finally:
        eng.release()
    assert len(got["song"]) == most


def test_a_skill_of_a_new_shape_is_refused_not_read_as_another():
    """Every card of the catalogue and those whose skill asks for the leader's generation are read;
    a skill changed to a target or an effect the tables have no place for is not."""
    from hbuilder.domain.loader import load_cards

    fixture = REPO / "tests" / "fixtures" / "leader_gate" / "cards.json"
    cards = [*load_cards(REPO / "data" / "cards.json"), *load_cards(fixture)]
    for card in cards:
        team_screen._readable(card)
    card = next(c for c in cards if c.skill("PASSIVE") is not None)
    some = next(t for c in cards if (p := c.skill("PASSIVE")) and (t := p.target).kind != "all")
    changed = {"ACTIVE": {"target": some}, "SPECIAL": {"effect_type": "life"}, "PASSIVE": {"target": None}}
    for kind, change in changed.items():
        skills = tuple(dataclasses.replace(s, **change) if s is card.skill(kind) else s for s in card.skills)
        with pytest.raises(team_screen.Unreadable, match=card.id):
            team_screen._readable(dataclasses.replace(card, skills=skills))
