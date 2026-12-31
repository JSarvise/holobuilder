"""How the team screen reads a card's skills (`team_screen.ChartTables`), against the scorer the
served numbers come from: on boards that are empty the kernel's value of a team is its Max
(`song_rank.score_team_ceiling`), whoever leads. And what it proposes over those cards
(`team_screen.propose`): the best teams there are, best first.

The catalogue of the repository and two cards whose skills ask for the leader's generation
(`tests/fixtures/leader_gate`); no dumps, no account."""

from __future__ import annotations

import ctypes
import dataclasses
import itertools
import shutil
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hbuilder.domain.loader import load_cards
from hbuilder.domain.scoring_config import load_scoring_config
from hbuilder.domain.song import ChartNote, SongChart, overall_power_for
from hbuilder.domain.song_rank import score_team_ceiling
from hbuilder.domain.team import Team

REPO = Path(__file__).resolve().parents[2]
for part in ("web", "web/kernel", "refresh"):
    if str(REPO / "tools" / part) not in sys.path:
        sys.path.insert(0, str(REPO / "tools" / part))

import board_curves as bc  # noqa: E402
import team_screen  # noqa: E402
import teamscreen as kernel  # noqa: E402

pytestmark = pytest.mark.skipif(
    shutil.which("gcc") is None and not kernel.LIBRARY.is_file(), reason="no gcc to build the kernel"
)

# her outfit, with four Happy members: All Stats to 2 members of Gen 5; her PASSIVE: All Stats to
# herself when the leader is Gen 5
LAMY = "card-00030-5-uniq-0125-00"
# her PASSIVE: Score Support to herself when the leader is holoX; her ACTIVE lifts every ACTIVE when
# two members are of holoX
KOYORI = "card-00037-5-uniq-0124-00"
# Gen 5, Happy
NENE, BOTAN, POLKA = (f"card-{c}-00" for c in ("00031-5-uniq-0105", "00032-5-uniq-0026", "00034-5-uniq-0027"))
# of other generations, Happy
FLARE, REINE, IRYS, RADEN = (
    f"card-{c}-00"
    for c in ("00021-5-uniq-0064", "03006-5-uniq-0038", "04007-5-uniq-0047", "06004-5-uniq-0060")
)
LAPLUS, LUI = "card-00035-5-uniq-0028-00", "card-00036-5-uniq-0078-00"  # holoX
PEKORA = "card-00019-5-uniq-0108-00"


@pytest.fixture(scope="module")
def cards():
    fixture = REPO / "tests" / "fixtures" / "leader_gate" / "cards.json"
    return {c.id: c for c in [*load_cards(REPO / "data" / "cards.json"), *load_cards(fixture)]}


def _cfg():
    return load_scoring_config(REPO / "config.json")


def _chart() -> SongChart:
    return SongChart(
        music_id="m0001",
        difficulty="easy",
        difficulty_level=5,
        live_score_coefficient_permil=4,
        notes=tuple(ChartNote(time=1.0 + 0.5 * i, perfect_permil=1000) for i in range(240)),
        special_cues=(10.0, 30.0, 50.0, 70.0, 90.0),
    )


def _exact(card, k: int, without: str):
    """The card as the kernel's value is exact for it. Its ACTIVE a hair stronger, no two alike: which
    of two equal ones an effect on the strongest reaches is the slot order's to say, and the screen
    settles it by the chart. And `without` its SPECIAL, or without an effect on some members' ACTIVEs
    (`support`): under a SPECIAL another ACTIVE may count on a note than without it, and the kernel
    keeps the one that counts without."""
    active, special, passive = (card.skill(kind) for kind in ("ACTIVE", "SPECIAL", "PASSIVE"))
    more, over = k * 0.01, active.override
    if over is not None:
        over = dataclasses.replace(over, magnitude=over.magnitude + more)
    changed = {active: dataclasses.replace(active, magnitude=active.magnitude + more, override=over)}
    if without == "SPECIAL":
        changed[special] = dataclasses.replace(special, magnitude=0.0, override=None)
    elif passive is not None and passive.effect_type == "score":
        changed[passive] = None
    return dataclasses.replace(card, skills=tuple(changed.get(s, s) for s in card.skills))


def _boardless(cards, chart, total: float = 0.0) -> team_screen.ChartTables:
    """The tables of an account that holds `cards` and no Holomem Board, on a song whose bonus is
    `total` whoever plays it."""
    n, gens = len(cards), sorted({g for c in cards for g in c.generations})
    names = [c.member for c in cards]
    nothing = np.zeros((n, kernel.LEVELS))
    of_gens = np.zeros((len(gens) + 1, 6))

    def lead(name):
        mine = (i for i in range(n) if names[i] == name)
        return [kernel.Lead(0.0, (ctypes.c_double * 3)(), 0.0, 0.0, i, 0) for i in (-1, *mine)]

    cast = SimpleNamespace(group=of_gens, flat=of_gens, total=total, power=nothing, bonus=nothing, lead=lead)
    cast.kept_power, cast.kept_bonus = nothing, nothing
    account = SimpleNamespace(
        cfg=_cfg(),
        lock=threading.RLock(),
        cards=cards,
        types=sorted({c.type for c in cards}),
        gens=[*gens, "-"],
        chrs=sorted(set(names)),
        holomem=names,
        stats=np.array([[getattr(c.stats, s) for s in team_screen.STATS] for c in cards], float),
        levels=team_screen.LEVELS,
        room=team_screen.ROOM,
        closed=0,
        shortened=lambda _card, _level: 0.0,
        curves=SimpleNamespace(wallet=None),
        price=0.0,
        cast=lambda _chart: cast,
    )
    return team_screen.ChartTables(account, chart, range(n))


def _screen_and_max(cards, leader, members, without="SPECIAL") -> tuple[float, float]:
    """The kernel's value of the team, and its Max by the scorer at the kernel's order."""
    cards = {c: _exact(cards[c], k, without) for k, c in enumerate(dict.fromkeys((leader, *members)))}
    held = list(cards.values())
    chart, cfg = _chart(), _cfg()
    tables = _boardless(held, chart)
    at = {c.id: i for i, c in enumerate(held)}
    row = (at[leader], tuple(at[m] for m in members), (0,) * 5)
    (value,), (detail,) = kernel.evaluate(tables.world, [row])
    team = Team(leader=cards[leader], members=tuple(cards[m] for m in members))
    order = [members[k] for k in detail.order]
    power = overall_power_for(team.members, team.leader, cfg)
    return value, score_team_ceiling(team, chart, cfg, order, deck_power=power)


OUTFIT = {
    "none": (LUI, FLARE, REINE, IRYS, RADEN),
    "one": (NENE, FLARE, REINE, IRYS, RADEN),
    "two": (NENE, POLKA, REINE, IRYS, RADEN),
    "three": (NENE, POLKA, BOTAN, IRYS, RADEN),
    "four, she among them": (NENE, POLKA, BOTAN, LAMY, RADEN),
}


@pytest.mark.parametrize("members", OUTFIT.values(), ids=OUTFIT)
def test_an_outfit_on_two_of_a_generation_raises_no_more_than_two(cards, members):
    outfit = cards[LAMY].costume_skill
    assert (outfit.target.kind, outfit.target.value, outfit.target.count) == ("generation", "5期生", 2)
    value, served = _screen_and_max(cards, LAMY, members)
    assert value == pytest.approx(served, rel=1e-3)


@pytest.mark.parametrize(
    ("card", "leader", "met"),
    [(LAMY, NENE, True), (LAMY, PEKORA, False), (KOYORI, LUI, True), (KOYORI, PEKORA, False)],
    ids=["gen5-led", "not-gen5-led", "holox-led", "not-holox-led"],
)
def test_a_passive_that_asks_for_the_leaders_generation_reads_the_leader(cards, card, leader, met):
    """The card is of the generation it asks for, so a count of the members would always meet it."""
    passive = cards[card].skill("PASSIVE")
    assert passive.condition.kind == "leader_generation"
    assert passive.condition.target in cards[card].generations
    assert (passive.condition.target in cards[leader].generations) is met
    members = (card, LAPLUS, FLARE, REINE, IRYS)
    value, served = _screen_and_max(cards, leader, members)
    assert value == pytest.approx(served, rel=1e-3)
    # what the gate is worth: without her PASSIVE the team is worth less only when it is met
    skills = tuple(None if s is passive else s for s in cards[card].skills)
    without, _ = _screen_and_max(
        {**cards, card: dataclasses.replace(cards[card], skills=skills)}, leader, members
    )
    assert (value > without * 1.01) if met else value == pytest.approx(without)


def _five(cards) -> list:
    return sorted((c for c in cards.values() if c.rarity == "5★"), key=lambda c: c.id)


@pytest.mark.parametrize("without", ["SPECIAL", "support"])
def test_every_card_is_read_as_the_scorer_reads_it(cards, without):
    """Each five-star card in a team drawn for it, that she leads and that another card leads."""
    five, off = _five(cards), {}
    for k, card in enumerate(five):
        team = [card]
        for step in range(1, len(five)):
            other = five[(k + 7 * step) % len(five)]
            if len(team) < 5 and other.member not in {c.member for c in team}:
                team.append(other)
        for leader in (card, five[(k + 3) % len(five)]):
            value, served = _screen_and_max(cards, leader.id, tuple(c.id for c in team), without)
            if abs(value / served - 1) > 1e-3:
                off[card.id, leader.id] = round(value / served, 4)
    assert not off


def _propose(held, leaders, keep: int, *, total: float = 0.0, **kw) -> list[team_screen.Proposal]:
    chart = _chart()
    account = _boardless(held, chart, total).account
    return team_screen.propose(account, {0: chart}, leaders=leaders, pool=range(len(held)), keep=keep, **kw)[
        0
    ]


def test_the_teams_proposed_are_the_best_there_are_best_first(cards):
    """Against every team of a pool small enough to try them all."""
    held = list({c.member: c for c in _five(cards)}.values())[:9]
    tables = _boardless(held, _chart())  # kept: its world points into its arrays
    rows = [(0, team, (0,) * 5) for team in itertools.combinations(range(len(held)), 5)]
    values, _details = kernel.evaluate(tables.world, rows)
    best = sorted(zip(values, (r[1] for r in rows)), reverse=True)[:6]
    got = _propose(held, [0], 6)
    assert [p.members for p in got] == [team for _value, team in best]
    assert [p.value for p in got] == pytest.approx([value for value, _team in best])


@pytest.mark.parametrize("nth", [0, 13, 104])
def test_a_search_reaches_the_best_team_a_far_longer_one_finds(cards, nth):
    """Over every five-star card, for leaders whose best team no single climb reaches."""
    held = _five(cards)
    leader = [nth % len(held)]
    longer = _propose(held, leader, 1, effort=team_screen.Effort(starts=12, kicks=400))
    assert _propose(held, leader, 1)[0].value == pytest.approx(longer[0].value, rel=1e-9)


def test_any_holomem_leading_reaches_the_best_teams_of_a_whole_search_under_each(cards):
    """Over every five-star card: the best teams of the walk over the leaders are those of one search
    per holomem as long as when she alone leads, whatever the threads."""
    held, chart = _five(cards), _chart()
    account = _boardless(held, chart).account
    groups = {name: [i for i, c in enumerate(held) if c.member == name] for name in account.chrs}
    whole = [p for leaders in groups.values() for p in _propose(held, leaders, 12)]
    best = sorted(whole, key=lambda p: (-p.value, p.leader, p.members))[:12]
    got, again = (
        team_screen.propose_led(
            account, chart, leaders=range(len(held)), pool=range(len(held)), keep=12, threads=threads
        )
        for threads in (1, 4)
    )
    assert got == again
    assert all(p.value >= q.value * (1 - 1e-9) for p, q in zip(got, best))


def test_the_best_team_of_each_of_the_first_leaders_is_proposed_too(cards):
    """`led`: past the teams kept, the best one of each of the first leaders, which is that of a search
    under her alone; the teams kept are the same or better."""
    held, chart = _five(cards), _chart()
    account = _boardless(held, chart).account
    how = {"leaders": range(len(held)), "pool": range(len(held)), "keep": 6, "threads": 4}
    plain = team_screen.propose_led(account, chart, **how)
    got = team_screen.propose_led(account, chart, led=8, **how)
    assert all(p.value >= q.value * (1 - 1e-9) for p, q in zip(got[:6], plain, strict=True))
    first = list({p.leader: p for p in reversed(got)}.values())
    assert len(first) == 8 and len(got) == 6 + len({p.leader for p in got[6:]})
    assert not {p.leader for p in got[:6]} & {p.leader for p in got[6:]}
    for p in first:
        assert p.value >= _propose(held, [p.leader], 1)[0].value * (1 - 1e-9)
    # one holomem's outfits, by the search of a holomem
    mine = [i for i, c in enumerate(held) if c.member == held[got[0].leader].member]
    assert len(mine) > 1
    one = team_screen.propose(
        account, {0: chart}, leaders=mine, pool=range(len(held)), keep=1, led=len(mine)
    )[0]
    assert sorted(p.leader for p in one) == mine


def test_any_holomem_leading_keeps_the_filters(cards):
    held, chart = _five(cards)[:40], _chart()
    account = _boardless(held, chart).account
    must = [7, 20]
    how = {"leaders": range(12), "pool": range(4, len(held)), "keep": 20, "threads": 2}
    got = team_screen.propose_led(account, chart, must=must, apart=True, **how)
    assert got and [p.value for p in got] == sorted((p.value for p in got), reverse=True)
    for p in got:
        assert p.leader < 12 and set(must) <= set(p.members) and min(p.members) >= 4
        assert len({held[i].member for i in (p.leader, *p.members)}) == 6
    with pytest.raises(ZeroDivisionError):
        team_screen.propose_led(account, chart, check=lambda: 1 // 0, **how)


def test_a_teams_bonus_is_the_largest_of_its_members(cards):
    """`bonus`, against every team of a pool small enough to try them all: the share the members add is
    the largest of theirs, wherever the card with it would rank without."""
    held = list({c.member: c for c in _five(cards)}.values())[:9]
    tables = _boardless(held, _chart())
    teams = list(itertools.combinations(range(len(held)), 5))
    rows = [(leader, team, (0,) * 5) for leader in (0, 1) for team in teams]
    values, _details = kernel.evaluate(tables.world, rows)
    plain = {(r[0], r[1]): value for value, r in zip(values, rows)}
    how = {"leaders": [0, 1], "pool": range(len(held)), "keep": 6}
    # the cards the best teams have least: a bonus brings each one in
    rare = sorted(range(len(held)), key=lambda i: max(v for (_l, team), v in plain.items() if i in team))
    for bonus in (
        {},
        {rare[0]: 0.1},
        {rare[0]: 0.1, rare[1]: 0.1, rare[2]: 0.05},
        {rare[0]: 0.001},
        dict.fromkeys(range(len(held)), 0.2),
    ):
        share = [bonus.get(i, 0.0) for i in range(len(held))]
        worth = {k: v * (1 + max(share[i] for i in k[1])) for k, v in plain.items()}
        got = team_screen.propose_led(tables.account, _chart(), bonus=share, **how)
        assert [p.value for p in got] == pytest.approx(sorted(worth.values(), reverse=True)[:6])
        assert [p.value for p in got] == pytest.approx([worth[p.leader, p.members] for p in got])


def test_a_bonus_reaches_the_best_team_with_each_card_that_has_one(cards):
    """The best team is no worse than the best of a whole search per card with a bonus, and per holomem
    that leads; and the filters hold."""
    held, chart = _five(cards)[:64], _chart()
    account = _boardless(held, chart).account
    share = [0.0] * len(held)
    for i, worth in ((3, 0.1), (31, 0.1), (32, 0.1), (60, 0.05)):
        share[i] = worth
    leaders, pool = range(10), range(len(held))
    groups: dict[str, list[int]] = {}
    for i in leaders:
        groups.setdefault(held[i].member, []).append(i)
    best = max(
        _propose(held, group, 1, must=[i])[0].value * (1 + share[i])
        for group in groups.values()
        for i in (3, 31, 32)
    )
    how = {"leaders": leaders, "pool": pool, "keep": 12, "bonus": share}
    got, again = (team_screen.propose_led(account, chart, threads=n, **how) for n in (1, 4))
    assert got == again and got[0].value >= best * (1 - 1e-9)
    # a carrier out of the pool, one more asked for, the leader's holomem out of the members
    how |= {"pool": [i for i in pool if i != 31], "must": [60], "apart": True}
    for p in team_screen.propose_led(account, chart, threads=4, **how):
        assert 60 in p.members and 31 not in p.members
        assert len({held[i].member for i in (p.leader, *p.members)}) == 6


def test_a_bonus_of_no_card_changes_nothing(cards):
    held, chart = _five(cards)[:40], _chart()
    account = _boardless(held, chart).account
    how = {"leaders": range(12), "pool": range(len(held)), "keep": 12, "led": 3}
    plain = team_screen.propose_led(account, chart, **how)
    assert team_screen.propose_led(account, chart, bonus=[0.0] * len(held), **how) == plain


@pytest.mark.parametrize("share", [0.0, 0.1], ids=["no-bonus", "a-bonus"])
def test_a_pool_that_makes_no_team_proposes_none(cards, share):
    """Cards of four holomems, one of them with a bonus: no error."""
    held = list({c.member: c for c in _five(cards)}.values())[:9]
    account = _boardless(held, _chart()).account
    bonus = [share, *[0.0] * (len(held) - 1)]
    assert (
        team_screen.propose_led(account, _chart(), leaders=[7, 8], pool=range(4), keep=6, bonus=bonus) == []
    )


def test_the_opening_team_meets_the_outfits_gate(cards):
    """An outfit that asks for two cards of a type or a generation starts from a team that has them."""
    held = _five(cards)
    account = _boardless(held, _chart()).account
    asked = 0
    for leader, card in enumerate(held):
        gate = card.costume_skill.condition
        row = team_screen._opening(account, leader, range(len(held)), (), False)
        assert row is not None and len({held[i].member for i in row[1]}) == 5
        if gate is not None and gate.kind in ("type", "generation") and gate.operator == "gte":
            there = {c.member for c in held if team_screen._opens(c, gate)}
            assert sum(team_screen._opens(held[i], gate) for i in row[1]) >= min(5, len(there), gate.count)
            asked += 1
    assert asked


def test_the_song_bonus_counts_up_to_its_cap_and_no_further(cards):
    held = _five(cards)[:12]
    none, half, full, past = (
        _propose(held, [0], 1, total=share * team_screen.BONUS_CAP)[0].value for share in (0, 0.5, 1, 5)
    )
    assert half == pytest.approx(none * (1 + team_screen.BONUS_CAP / 2), rel=1e-3)
    assert past == full == pytest.approx(none * (1 + team_screen.BONUS_CAP), rel=1e-3)


def test_an_arm_bought_for_fewer_points_is_not_one_for_more():
    """`BoardCurves.most` may go up after some boards are bought: an arm kept from before it has no
    place for the new points, and is bought again."""
    nodes = [bc.ROOT, "G1", "G2", "G3"]
    near = {n: {m for i, m in enumerate(nodes) if abs(i - k) == 1} for k, n in enumerate(nodes)}
    points = dict.fromkeys(nodes, 2)
    board = bc._Board("m", nodes, near, points, dict.fromkeys(nodes, 0), set(), set(), {}, 9, {}, {}, ())
    curves = bc.BoardCurves.__new__(bc.BoardCurves)
    curves.lib, curves.reset_price, curves.pins, curves._arms = kernel.load(), 0.0, {}, {}
    worth = {bc.ROOT: 0.0, "G1": 1.0, "G2": 5.0, "G3": 9.0}
    way = bc._Worths("bench", False, worth, {}, 0.0, 0.0, [], 0.1)
    sockets = bc._Sockets(curves, "a", worth, [], set())
    arm = bc.Sweep(near, nodes[1:])

    def best(most):
        curves.most = most
        return curves._arm(board, way, arm, sockets, {}, {})[0].best

    assert [len(best(most)) for most in (4, 6, 4)] == [5, 7, 5]
    assert [round(best(most)[most]) for most in (4, 6, 4)] == [6, 15, 6]


def test_a_card_with_a_skill_of_a_new_shape_is_told_before_any_table_is_made(cards):
    """`reads` answers for a whole pool what making the tables would find out card by card."""
    held = list(cards.values())
    assert team_screen.reads(held)
    card = cards[KOYORI]
    active, passive = card.skill("ACTIVE"), card.skill("PASSIVE")
    outfit = card.costume_skill
    new = dataclasses.replace(passive.condition, kind="weather")
    changed = [
        {"skills": tuple(dataclasses.replace(s, condition=new) if s is k else s for s in card.skills)}
        for k in (active, passive)
    ]
    lift = dataclasses.replace(active.rider, condition=new)
    changed.append(
        {"skills": tuple(dataclasses.replace(s, rider=lift) if s is active else s for s in card.skills)}
    )
    changed.append({"costume_skill": dataclasses.replace(outfit, condition=new)})
    for change in changed:
        odd = dataclasses.replace(card, **change)
        assert not team_screen.reads([*held, odd])
        with pytest.raises(team_screen.Unreadable):
            _boardless([odd, *held[:6]], _chart())
