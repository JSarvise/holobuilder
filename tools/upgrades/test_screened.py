"""The upgrades on the team screen: its search on drawn charts, and what the shortlist does with it."""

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

WEB = Path(__file__).resolve().parents[1] / "web"
for folder in (WEB, WEB.parent / "refresh", WEB / "kernel"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import team_screen  # noqa: E402
import teamscreen as kernel  # noqa: E402
import test_team_screen_cards as real  # noqa: E402
import test_teamscreen as drawn  # noqa: E402

from upgrades import engine as en  # noqa: E402
from upgrades import proposals, screened, shortlist  # noqa: E402

no_kernel = pytest.mark.skipif(
    shutil.which("gcc") is None and not kernel.LIBRARY.is_file(), reason="no gcc to build the kernel"
)
OWNED, HOLOMEMS = 14, 8
LEAD = "card-1-1"


def _screen(seed: int) -> screened.Screen:
    """An account of fourteen cards; `new:` is a card of its own and `bloom:` another state of the card at
    position 7, of the same holomem."""
    s = object.__new__(screened.Screen)
    table = SimpleNamespace(world=drawn.world(seed, cards=16, holomems=HOLOMEMS)[0])
    s.ids = [f"card-{i % HOLOMEMS}-{i}" for i in range(15)] + ["card-7-7"]
    s.own = {c: i for i, c in enumerate(s.ids[:OWNED])}
    s.at = {"new:card-6-14": 14, "bloom:card-7-7": 15}
    s.leaders, s.tables, s.rows, s.leading, s.found = [6, 7, 14, 15], {"k": table}, {}, {}, {}
    s.stop, s.check, s.threads, s.points = ctypes.c_int(0), lambda: None, 2, {}
    s._about_the_cards()
    return s


@no_kernel
@pytest.mark.parametrize("name", ["new:card-6-14", "bloom:card-7-7"])
def test_an_actions_teams_use_its_card_and_are_the_best_that_do(name):
    s = _screen(3)
    assert s.base()["k"]
    found = s.actions([("k", name)], screened.DEEP)["k", name]
    card = name.split(":")[1]
    assert found and all(card == lead or card in members for _, (lead, members) in found)
    assert [v for v, _ in found] == pytest.approx([s.value("k", team, name) for _, team in found])
    pool = s._pool(name)
    assert (7 in pool) == name.startswith("new:")  # a bloomed card is not there twice
    world, best = s.tables["k"].world, 0.0
    for lead in (i for i in s.leaders if i in pool):
        for team in itertools.combinations(pool, 5):
            if len({i % HOLOMEMS for i in team}) == 5 and (s.at[name] in team or lead == s.at[name]):
                best = max(best, kernel.settled(world, lead, team)[0])
    assert found[0][0] == pytest.approx(best)


@no_kernel
@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("lead", [False, True])
def test_a_card_that_completes_what_an_outfit_asks_for_is_tried_with_the_others_it_takes(count, lead):
    """The account's cards of one generation are too few for the outfit of a leader the base never leads
    with, or the new card is that leader. No single change from the base's teams shows it, and the quick
    search has to come near all the same, as the deeper one is made only then."""
    s = _screen(3)
    world = s.tables["k"].world
    s.leaders = [5, 6, 14]
    outfit = 14 if lead else 5
    counted = [0, 1, 2][: count - 1] + ([3] if lead else [14])
    for i in range(16):
        world.card[i].gen[:] = [5 if i in counted else 0, -1, -1, -1]
        world.card[i].rider = 0.0
    for i in s.leaders:
        world.card[i].outfit_what, world.card[i].outfit, world.card[i].outfit_kind = 4, 0.8, 0
        world.card[i].outfit_gate = kernel.Gate(0, 0, 0)
    world.card[outfit].outfit, world.card[outfit].outfit_gate = (
        3.0,
        kernel.Gate(kernel.OF_GENERATION, 5, count),
    )
    s._about_the_cards()
    assert s.base()["k"][0][1][0] != s.ids[outfit]
    name = "new:card-6-14"
    quick, deep = (s.actions([("k", name)], how)["k", name][0] for how in (screened.QUICK, screened.DEEP))
    assert quick[1][0] == s.ids[outfit] and sum(s.ids[i] in quick[1][1] for i in counted) == count
    assert quick[0] >= deep[0] * (1 - shortlist.DEEPER)


@no_kernel
@pytest.mark.parametrize("count", [2, 3])
def test_a_new_leader_is_tried_with_all_the_cards_its_outfit_asks_for(count):
    """None of the cards it counts is in the base's best teams, so no single change brings them."""
    s = _screen(3)
    world = s.tables["k"].world
    s.leaders = [5, 6, 14]
    s.base()
    heads = {i for row in s.rows["k"][: screened.PARENTS] for i in row[2]}
    counted: list[int] = []
    for i in range(OWNED):
        if i not in heads and i % HOLOMEMS not in {6, *(c % HOLOMEMS for c in counted)}:
            counted.append(i)
    counted = counted[:count]
    assert len(counted) == count
    for i in range(16):
        world.card[i].gen[:] = [5 if i in counted else 0, -1, -1, -1]
    world.card[14].outfit_what, world.card[14].outfit, world.card[14].outfit_kind = 4, 9.0, 0
    world.card[14].outfit_gate = kernel.Gate(kernel.OF_GENERATION, 5, count)
    s._about_the_cards()
    tried = s._starts("k", world, 14, s._pool("new:card-6-14"), True)
    assert any(set(counted) <= set(row[1]) for row in tried)


@no_kernel
@pytest.mark.parametrize("leads", [False, True])
def test_a_bloomed_card_takes_the_place_of_its_other_state(monkeypatch, leads):
    """The account's best teams led by the card, and those that have it: no team tried for its bloom
    keeps the card as it was, as the leader or beside it."""
    s = _screen(3)
    s.base()
    row = s.rows["k"][0]
    others = [i for i in range(OWNED) if i % HOLOMEMS != 7][:4]
    s.rows["k"] = [(row[0], 7, (7, *others), *row[3:]), (row[0], 6, (7, *others), *row[3:])]
    tried = []

    def every(world, count, rows, values, _):
        size = count * 11
        tried.append(np.ctypeslib.as_array((ctypes.c_int32 * size).from_address(rows)).reshape(-1, 11).copy())
        (ctypes.c_double * count).from_address(values)[:] = [1.0] * count

    monkeypatch.setattr(kernel, "load", lambda: SimpleNamespace(hd_screen_eval=every))
    s._starts("k", s.tables["k"].world, 15, s._pool("bloom:card-7-7"), leads)
    (rows,) = tried
    assert len(rows) and not (rows[:, :6] == 7).any()
    assert ((rows[:, :6] == 15).any(axis=1)).all()


@no_kernel
def test_the_card_an_action_asks_for_is_asked_in_a_copy_of_the_chart():
    s = _screen(5)
    table = s.tables["k"]
    world = s._with(table, 14)
    assert world.card[14].must == 1 and table.world.card[14].must == 0
    assert kernel.settled(world, 0, [1, 2, 3, 4, 5]) == kernel.settled(table.world, 0, [1, 2, 3, 4, 5])


def _list(found, monkeypatch):
    """A shortlist on two charts of a Rating: the first counts from the base's own score, the second
    from 10 % over it."""
    team = ["l", list("abcde")]
    s = object.__new__(shortlist.Shortlist)
    s.names = ["new:x", "new:far", "bloom:none", "new:unread"]
    s.charts = [dict(key=k, song=k, difficulty="HARD") for k in ("one", "two")]
    s.bases = {
        k: dict(plan_team=team, plan_best=100, plan_pu=100, rows=[[*team, 100]]) for k in ("one", "two")
    }
    s.rating, s.effects, s.connects = True, {}, {}
    s.casts = {"one": set(), "two": set()}
    s.on_screen = proposals.Purchases(lambda *_: False, shortlist.SCREEN_MARGIN)
    asked = []

    def actions(asks, effort):
        asks = list(asks)
        asked.append((asks, effort))
        return {a: found[a] if effort == screened.QUICK else [(103.0, ("l", ("x",)))] for a in asks}

    s.screen = SimpleNamespace(
        at={"new:x": 0, "new:far": 1, "bloom:none": 2}, actions=actions, value=lambda *_: 100.0
    )
    taken = []
    monkeypatch.setattr(s, "_bar", lambda c, n: 100 if c["key"] == "one" else 110)
    monkeypatch.setattr(s, "_propose", lambda c, n, rows, full, book: taken.append((c["key"], n, full)))
    return s, asked, taken


def test_an_action_near_counting_is_searched_deeper_and_offered(monkeypatch):
    team = ("l", ("x",))
    found = {(k, n): [(99.0, team)] for k in ("one", "two") for n in ("new:x", "bloom:none")}
    found |= {(k, "new:far"): [(97.0, team)] for k in ("one", "two")}
    found["two", "bloom:none"] = []
    s, asked, taken = _list(found, monkeypatch)
    # one it has no table for and one without a team on a chart are left for a search of their own
    assert s._search_screen() == ["bloom:none", "new:unread"]
    assert [a for a, e in asked if e == screened.DEEP] == [[("one", "new:x")]]
    # what cannot count is still recorded, without teams to buy for
    assert taken == [
        ("one", "new:x", {team: 103.0}),
        ("one", "new:far", None),
        ("two", "new:x", None),
        ("two", "new:far", None),
    ]


def test_with_no_value_for_the_bases_team_every_action_is_searched_on_its_own(monkeypatch):
    s, asked, taken = _list({}, monkeypatch)
    s.screen.value = lambda key, team: 100.0 if key == "one" else 0.0
    assert s._search_screen() == s.names and not asked and not taken


def _shortlist(tmp_path, monkeypatch, **run):
    path = tmp_path / "collection.json"
    path.write_bytes(b"{}")
    monkeypatch.setattr(en.li, "COLLECTION_PATH", path)
    chart = dict(key="one", song="one", difficulty="HARD", objective="max")
    job = SimpleNamespace(objectives=[chart], base="account", rank="mine", new=[], difficulties=["HARD"])
    run = dict(grants=lambda *_: {}, raised=lambda *_: False) | run
    return shortlist.Shortlist(SimpleNamespace(job=job, doc={}, _progress=lambda *_, **__: None, **run))


def test_each_purchase_is_learnt_by_the_book_that_has_its_action(tmp_path, monkeypatch):
    """The actions of the screen and those searched apart are estimated from different values, each
    with its own margin."""
    s = _shortlist(tmp_path, monkeypatch)
    assert (s.on_screen.margin, s.purchases.margin) == (shortlist.SCREEN_MARGIN, proposals.MARGIN)
    learnt = []
    picks = []
    for book, name in ((s.on_screen, "new:read"), (s.purchases, "new:apart")):
        pick = ("one", name, ("l", (name,)))
        book.where = {pick: 0}
        monkeypatch.setattr(book, "bought", lambda *a, book=book: learnt.append((book, *a)))
        picks.append(pick)
    s.names = [n for _, n, _ in picks]
    s.bases = {"one": dict(plan_team=["l", []], plan_best=1.0)}
    rows = {n: [["l", list(team[1]), 5.0], ["l", [], 1.0]] for _, n, team in picks}
    scr = {n: dict(proposals=rows[n][:1], reprice=False) for n in s.names}
    monkeypatch.setattr(s, "_scr", lambda c, n: scr[n])
    monkeypatch.setattr(s, "_rows", lambda c, n: rows[n])
    monkeypatch.setattr(s, "_price", lambda *_: None)
    s._first_purchases(picks, 0)
    assert learnt == [(s.on_screen, *picks[0], 5.0), (s.purchases, *picks[1], 5.0)]


def test_a_bloom_is_offered_for_the_teams_of_the_screen_too(tmp_path, monkeypatch):
    answer = SimpleNamespace(rows=[["l", ["a"], 5.0]], deal={}, focus=None)
    s = _shortlist(
        tmp_path,
        monkeypatch,
        _wallet_search=lambda charts: {"one": answer},
        _today=lambda *_: None,
        account=None,
    )
    teams = [(100.0 - i, ("l", (f"m{i}",))) for i in range(shortlist.BLOOM_TEAMS + 1)]

    def look():
        s.heads = {"one": teams}

    class Asked(Exception):
        pass

    def blooms_for(account, bases, job):
        raise Asked({m for b in bases.values() for _, members, _ in b["rows"] for m in members})

    monkeypatch.setattr(s, "_look", look)
    monkeypatch.setattr(en, "blooms_for", blooms_for)
    with pytest.raises(Asked) as asked:
        s._base()
    assert asked.value.args[0] == {"a", *(f"m{i}" for i in range(shortlist.BLOOM_TEAMS))}


@pytest.mark.parametrize("rating", [False, True])
def test_the_boards_as_they_are_are_searched_while_the_account_is_read(tmp_path, monkeypatch, rating):
    """Neither waits for the other, and the figure and its time are in the result as before."""
    answer = SimpleNamespace(rows=[["l", ["a"], 5.0]], deal={}, focus=None, board=None)
    searched = threading.Event()

    def today(obj, times):
        assert obj["key"] == "one"
        times["today_s"] = 2.0
        searched.set()

    account = SimpleNamespace(base_power_up=lambda: 0)
    s = _shortlist(
        tmp_path,
        monkeypatch,
        _wallet_search=lambda charts: {"one": answer},
        _today=today,
        account=account,
    )
    s.rating = rating
    s.doc["difficulties"] = {}
    monkeypatch.setattr(s, "_look", lambda: rating or searched.wait(10) or pytest.fail("one after the other"))
    monkeypatch.setattr(en, "blooms_for", lambda *_: [])
    monkeypatch.setattr(en, "blooms_undetermined", lambda *_: [])
    monkeypatch.setattr(en, "scorable", lambda *_: ([], []))
    s._base()
    assert searched.is_set() is not rating
    assert s.doc["difficulties"]["HARD"]["times"] == ({} if rating else {"today_s": 2.0})


@pytest.mark.parametrize("setting, threads", [(None, 7), ("3", 3)])
def test_the_screen_takes_the_workers_of_the_machine_when_none_are_set(
    tmp_path, monkeypatch, setting, threads
):
    monkeypatch.delenv("HBUILDER_WEB_WORKERS", raising=False)
    if setting:
        monkeypatch.setenv("HBUILDER_WEB_WORKERS", setting)
    monkeypatch.setattr(shortlist.od, "default_workers", lambda: 7)
    s = _shortlist(tmp_path, monkeypatch, _check=lambda: None, account=None)
    tree = dict(card_connect={})
    engine = SimpleNamespace(
        acquire=lambda: None,
        release=lambda: None,
        close=lambda: None,
        reps=[],
        pool=SimpleNamespace(ctx=SimpleNamespace(skilltree=tree)),
    )
    monkeypatch.setattr(s, "_engine", lambda _: engine)
    monkeypatch.setattr(screened, "covers", lambda *_: True)
    monkeypatch.setattr(en, "blooms_for", lambda *_: [])
    monkeypatch.setattr(en, "scorable", lambda *_: ([], []))
    monkeypatch.setattr(proposals, "additions", lambda *_: {})
    chart = SimpleNamespace(singers=())
    monkeypatch.setattr(shortlist.rating_mode, "chart_table", lambda: {"one": {"HARD": chart}})
    asked = []

    def screen(*_, **how):
        asked.append(how["threads"])
        return SimpleNamespace(base=dict)

    monkeypatch.setattr(screened, "Screen", screen)
    s._look()
    assert asked == [threads]


@pytest.mark.parametrize("why", ["not covered", "unreadable", "another base", "expected"])
def test_without_the_screen_every_action_is_searched_on_its_own(monkeypatch, why):
    s = object.__new__(shortlist.Shortlist)
    s.first = dict(key="one", song="one", difficulty="HARD", objective="max", leader_member="H")
    if why == "expected":
        s.first["objective"] = why
    s.charts, s.names, s.rating, s.a = [s.first], ["new:x"], True, None
    s.screen, s.heads, s.counts, s.bars = None, {}, {}, {}
    s.job = SimpleNamespace(base="account" if why != "another base" else "maxed", rank="mine", new=[])
    closed = []
    engine = SimpleNamespace(
        acquire=lambda: None, release=lambda: None, close=lambda: closed.append(1), reps=[]
    )
    s.run = SimpleNamespace(account=None, _check=lambda: None, _progress=lambda *_: None)
    monkeypatch.setattr(en, "build", lambda *_: engine)
    monkeypatch.setattr(en, "set_budget", lambda *_: None)
    monkeypatch.setattr(screened, "covers", lambda *_: why != "not covered")

    def unreadable(*_):
        if why != "unreadable":
            pytest.fail("the screen does not answer for this run and is made all the same")
        raise team_screen.Unreadable("a skill of a shape it does not know")

    monkeypatch.setattr(en, "blooms_for", unreadable)
    s._look()
    assert s.screen is None and closed == ([] if why in ("another base", "expected") else [1])
    searched = []
    monkeypatch.setattr(s, "_bars", dict)
    monkeypatch.setattr(s, "_search_each", searched.extend)
    s._search()
    assert searched == ["new:x"] and s.counts == dict(screened=0, searched=1)


def _both_ways(tmp_path, monkeypatch):
    """A song with an action on the screen and another it has no table for, up to where each one's teams
    are recorded. The search of its own is drawn; the rest is the shortlist's."""
    team = [LEAD, ["a"]]
    s = _shortlist(tmp_path, monkeypatch, _check=lambda: None, proposal_seeds={}, account=None)
    s.names, s.casts = ["new:read", "new:apart"], {"one": set()}
    s.bases = {"one": dict(plan_team=team, plan_best=100, plan_pu=100, plan_focus=None, rows=[[*team, 100]])}
    s.doc["difficulties"] = {"HARD": dict(variants={n: dict(objectives={}) for n in s.names})}
    s.doc["difficulties"]["HARD"]["plan"] = dict(cards={"one": {}})
    s.heads = {"one": [(50.0, (LEAD, ("a",)))]}
    s.screen = SimpleNamespace(
        at={"new:read": 0},
        value=lambda *_: 50.0,
        actions=lambda asks, effort: {a: [(51.0, (LEAD, (a[1][4:],)))] for a in asks},
    )
    tree = dict(card_connect={})
    engine = SimpleNamespace(
        acquire=lambda: None,
        release=lambda: None,
        close=lambda: None,
        pool=SimpleNamespace(ctx=SimpleNamespace(skilltree=tree)),
        charts=[SimpleNamespace(singers=())],
        index={"one": 0},
    )
    monkeypatch.setattr(en, "build", lambda *_: engine)
    monkeypatch.setattr(en, "set_budget", lambda *_: None)
    monkeypatch.setattr(en, "unchanged_bloom", lambda *_: True)
    asked = []

    class Search:
        def __init__(self, engine, account, names, check, leader, points):
            self.names = names
            asked.append(list(names))

        def search(self, song, rows):
            teams = {n: (LEAD, (n[4:],)) for n in self.names}
            rows = {n: [[LEAD, list(ms), 71.0], [*team, 70.0]] for n, (_, ms) in teams.items()}
            return rows, {n: {t: 80.0, (LEAD, ("a",)): 79.0} for n, t in teams.items()}

        def owned(self, chart, rows):
            return {(LEAD, ("a",)): (70.0, 79.0)}

    monkeypatch.setattr(proposals, "Search", Search)
    return s, asked


def _kept(book):
    return {(name, team[1]) for _, name, team in book.teams}


def test_actions_on_the_screen_and_searched_apart_share_a_request(tmp_path, monkeypatch):
    s, asked = _both_ways(tmp_path, monkeypatch)
    s._search()
    assert s.counts == dict(screened=1, searched=1) and asked == [["new:apart"]]
    # each in its own book, beside the base's team on that book's scale
    assert _kept(s.on_screen) == {("", ("a",)), ("new:read", ("read",))}
    assert _kept(s.purchases) == {("", ("a",)), ("new:apart", ("apart",))}
    chart = s.charts[0]
    assert {n: s._scr(chart, n)["proposals"] for n in s.names} == {
        "new:read": [[LEAD, ["read"], 51.0]],
        "new:apart": [[LEAD, ["apart"], 71.0]],
    }


@pytest.mark.parametrize("when", ["quick", "deeper", "the base's teams"])
def test_a_screen_out_of_memory_leaves_every_action_to_a_search_of_its_own(
    tmp_path, monkeypatch, capsys, when
):
    s, asked = _both_ways(tmp_path, monkeypatch)
    actions, values = s.screen.actions, iter([50.0])

    def fails(asks, effort):
        if effort == (screened.QUICK if when == "quick" else screened.DEEP):
            raise MemoryError("the team screen")
        return actions(asks, effort)

    def value(*_):
        for v in values:
            return v
        raise MemoryError("the team screen")

    if when == "the base's teams":
        s.screen.value = value
    else:
        s.screen.actions = fails
    s._search()
    assert s.counts == dict(screened=0, searched=2) and asked == [["new:read", "new:apart"]]
    assert not s.on_screen.teams and s.screen is None
    assert _kept(s.purchases) == {("", ("a",)), ("new:read", ("read",)), ("new:apart", ("apart",))}
    assert "the team screen; every action is searched without the screen" in capsys.readouterr().err


@dataclasses.dataclass
class _Board:
    budget: int


def _tables(cards: list, budget: dict[str, int], leaders: list[int]) -> team_screen.ChartTables:
    """The tables of `cards` on boards worth 100 of power, 3 % of bonus and a skill per point: off the
    team they give the same whatever the points, so all of a rank is in the card's and the leader's."""
    names = [c.member for c in cards]

    def purchase(self, role, level=0, rates=(0, 0), skill_worth=0.0, **_):
        n = 0 if role == "bench" else self.budget
        gives = {"own": 100.0 * n + (level or 0), "bonus": 0.0003 * n, "skill": 0.001 * n * bool(skill_worth)}
        return SimpleNamespace(gives=gives, green=0, drops=0, nodes=(n, level, skill_worth), cards={})

    def buy(self, c, role, **how):
        return purchase(self.boards[c], role, **how)

    curves = type("Curves", (), {"buy": buy})()
    curves.boards = {c: _Board(n) for c, n in budget.items()}
    curves.wallet, curves.reset_price, curves.max_resets = None, 0.0, None
    curves.most, curves._curves = max(budget.values()), {}
    account = object.__new__(team_screen.AccountTables)
    gens = sorted({g for c in cards for g in c.generations})
    vars(account).update(
        cfg=real._cfg(),
        lock=threading.RLock(),
        cards=cards,
        types=sorted({c.type for c in cards}),
        gens=[*gens, "-"],
        chrs=sorted(set(names)),
        holomem=names,
        stats=np.array([[getattr(c.stats, s) for s in team_screen.STATS] for c in cards], float),
        good_stats=np.array([5000.0] * 3),
        cooldown_step=0.0,
        curves=curves,
        price=0.0,
        pays=dict.fromkeys(budget, len(gens)),
        classes=[],
        common=[],
        _casts={},
    )
    return team_screen.ChartTables(account, real._chart(), leaders)


def _entries(world, cards: int, chrs: int) -> tuple:
    """What the kernel reads of the boards: each card's rows, and each holomem's leader boards."""
    rows = [
        [list(getattr(world.card[i], row)) for row in ("power", "bonus", "kept_power", "kept_bonus")]
        for i in range(cards)
    ]
    start = [world.lead_from[i] for i in range(chrs + 1)]
    leads = [
        [(x.power, x.skill, x.bonus, x.with_, x.level) for x in world.lead[a:b]]
        for a, b in itertools.pairwise(start)
    ]
    return rows, leads


@no_kernel
def test_an_action_is_scored_with_the_boards_of_the_rank_it_brings():
    """Its card and the boards its holomem leads with are those the tables would have, had they been
    made with those points for her; the account's own tables, and the other cards, stay as they are."""
    held = {c.id: c for c in real.load_cards(real.REPO / "data" / "cards.json")}
    cards = [held[c] for c in (real.LUI, real.NENE, real.REINE, real.IRYS, real.RADEN, real.BOTAN)]
    mine = cards[0].member
    points = {c.member: 40 for c in cards}
    leaders = [0, 1]
    account, richer = (_tables(cards, p, leaders) for p in (points, {**points, mine: 55}))
    s = object.__new__(screened.Screen)
    s.points, s.richer, s.ids, s.leaders = {0: 55}, {}, [c.id for c in cards], leaders
    size = len(cards), len(points)
    before, held_power = _entries(account.world, *size), account.cast.power.copy()
    wanted = _entries(richer.world, *size)
    assert before != wanted
    for must in (True, False):
        world = s._with(account, 0, must)
        assert _entries(world, *size) == wanted and world.card[0].must == must
    assert _entries(account.world, *size) == before and (account.cast.power == held_power).all()
    # another card's action leaves her where she is
    assert _entries(s._with(account, 1), *size) == before
    # and the value of a team is that of its own tables
    s.tables, s.own, s.at = {"k": account}, {c: i for i, c in enumerate(s.ids)}, {"new:x": 0}
    team = s.ids[0], tuple(s.ids[1:])
    assert s.value("k", team, "new:x") == kernel.settled(richer.world, 0, [1, 2, 3, 4, 5])[0]
    assert s.value("k", team, "new:x") > s.value("k", team)
