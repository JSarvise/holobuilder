"""Candidate search, promotion of estimates, and the saved-result contract."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from upgrades import detail, proposals, report
from upgrades.run import parse_objectives
from upgrades.shortlist import Shortlist, priorities, within
from upgrades.test_actions import route
from upgrades.test_scenarios import _planned_result


def test_new_leader_can_require_two_members_missing_from_every_base():
    cards = {
        c: SimpleNamespace(id=c, member=c, type="Cute" if c in "xy" else "Pure", stat_sum=lambda: 80)
        for c in "labcdexy"
    }
    eng = SimpleNamespace(
        mf=SimpleNamespace(gate_of=lambda c: ("type", "Cute", 2)),
        reps=list(cards.values())[1:],
        pool=SimpleNamespace(ctx=None),
    )
    s = object.__new__(proposals.Search)
    s.eng = eng
    s.check = lambda: None
    s.by_id = cards
    s.groups = {"new:l": {}}
    s.leader = None
    s.pos = {c: i for i, c in enumerate(cards)}
    s.scores = {}
    s.pending = set()
    s.fills = {}
    s.high = list("abcdexy")
    s._seed([["a", list("abcde"), 100]])
    assert ("l", tuple("abcxy")) in s.pending
    assert all(l == "l" or "l" in ms for l, ms in s.pending)
    assert all(len(set(ms)) == 5 for _, ms in s.pending)


def test_a_new_card_can_complete_the_condition_of_an_owned_leader():
    """The owned leader `m` asks for two of a generation and only `x` has it: with the new `n` its
    team exists. No base team has `m`, `x` or `n`, and the new card has no condition of its own."""
    gen = {c: {"3"} for c in "nx"}
    cards = {
        c: SimpleNamespace(id=c, member=c, type="Cute", generations=gen.get(c, set()), stat_sum=lambda: 80)
        for c in "labcdemxyn"
    }
    s = object.__new__(proposals.Search)
    s.eng = SimpleNamespace(
        mf=SimpleNamespace(gate_of=lambda c: ("generation", "3", 2) if c.id == "m" else None)
    )
    s.check = lambda: None
    s.by_id = cards
    s.groups = {"new:n": {}, "bloom:x": {}}
    s.leader = None
    s.pos = {c: i for i, c in enumerate(cards)}
    s.scores = {}
    s.pending = set()
    s.fills = {}
    s.high = list("labcdemxy")
    s._seed([["l", list("abcde"), 100]])
    assert ("m", tuple("abcxn")) in s.groups["new:n"]
    fills = s.fills["new:n"]["m", ("x",)]
    assert set(fills) <= set(s.groups["new:n"])
    assert all(l == "m" and {"x", "n"} <= set(ms) for l, ms in fills)
    assert not any(l == "m" for l, _ in s.groups["bloom:x"]), "an owned card's bloom completes nothing"
    # its neighbours are scored while it is close to the action's best team, and not under it
    for start, grown in [(98, True), (90, False)]:
        s.pending.clear()
        s.scores = {k: (start if k in fills else 100 - i * 1e-3) for i, k in enumerate(s.groups["new:n"])}
        s.full = dict(s.scores)
        s.groups["bloom:x"] = {}
        before = set(s.groups["new:n"])
        s.groups = {"new:n": dict.fromkeys(before)}
        s._neighbours()
        assert any(l == "m" and "y" in ms for l, ms in set(s.groups["new:n"]) - before) == grown


def test_the_changes_go_on_from_the_team_that_leads_with_full_boards():
    """It is far behind with the account's boards, and its leader is also one of its members."""
    cards = {c: SimpleNamespace(id=c, member=c) for c in "labcdefn"}
    s = object.__new__(proposals.Search)
    s.check, s.by_id, s.leader, s.fills = (lambda: None), cards, None, {}
    s.pos = {c: i for i, c in enumerate(cards)}
    s.high = list("labcdef")
    first, second, other, late = (
        ("l", tuple("abcdn")),
        ("l", tuple("abcen")),
        ("n", tuple("abcde")),
        ("l", tuple("labcn")),
    )
    for full, grown in [({late: 200}, True), ({}, False)]:
        s.groups, s.pending = {"new:n": dict.fromkeys((first, second, other, late))}, set()
        s.scores = {first: 100, second: 99, other: 98, late: 80}
        s.full = {**s.scores, **full}
        s._neighbours()
        assert (("l", tuple("labfn")) in s.groups["new:n"]) == grown


def test_a_team_that_rises_when_refined_has_its_own_changes_tried(monkeypatch):
    """With the plain boards other teams lead. The third is the second once its nodes are refined, and
    the action's best is one change away from it: `e` instead of `d`."""
    cards = {c: SimpleNamespace(id=c, member=c) for c in "labcdefghn"}
    s = object.__new__(proposals.Search)
    s.check, s.by_id, s.leader, s.ctx, s.fills = (lambda: None), cards, None, None, {}
    s.pos = {c: i for i, c in enumerate(cards)}
    s.high = list("labcdefgh")
    s.eng = SimpleNamespace(index={"song": 0}, pool=None)
    pool = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(proposals.en, "pool_for", lambda *_: pool)
    s._filled = lambda _: pool
    rises, best = ("a", tuple("bcdgn")), ("a", tuple("bcegn"))
    leading = [("l", tuple("abcdn")), ("l", tuple("abcen"))]
    plain = {leading[0]: 100, leading[1]: 99, ("a", tuple("bcdhn")): 98, rises: 97, best: 96}
    s.groups = {"new:n": dict.fromkeys(k for k in plain if k != best)}
    s.scores, s.full, s.pending = {}, {}, set(s.groups["new:n"])
    s._seed = lambda _: None
    s._batch = lambda _, keys, index, refine=False: [
        {rises: 99.5, best: 104}.get(k, 0) if refine else plain.get(k, 50) for k in keys
    ]
    rows, full = s.search("song", [])
    assert rows["new:n"][0] == ["a", list("bcegn"), 104]
    assert set(full["new:n"]) >= {proposals.pair(r) for r in rows["new:n"]}


def test_the_fit_is_the_ridge_one_with_shares_of_very_different_size():
    rng = np.random.default_rng(3)
    x = (rng.random((60, 25)) < 0.2).astype(float)
    a = x.T @ x + np.diag([1e-6] * 3 + [1e-2] * 2 + [1.0] * 20)
    np.testing.assert_allclose(proposals._inverse(a) @ a, np.eye(25), atol=1e-8)


def _purchases(known, singers=()):
    """The base's teams with what buying boards multiplied each one by, from the same score."""
    p = proposals.Purchases(lambda _, team: team[0] in singers)
    for (chart, team), lift in known.items():
        p.base(chart, team, 100, 120, 100 * lift)
    return p


def _offer(p, name, rows, bar=1.0, chart="k"):
    p.offer(chart, name, rows, {proposals.pair(r): r[2] * 1.2 for r in rows}, bar)


BASE = {("k", ("l", tuple(ms))): 1.1 if "c" in ms else 1.02 for ms in ("ab", "ad", "bd", "ac", "bc", "cd")}


def test_teams_are_bought_for_by_what_buying_boards_adds_to_their_cards():
    """The base's teams that hold `c` are lifted by it, so the action's team with `c` is the one to
    buy for, from third and 6 % behind."""
    rows = [["l", ["a", "d"], 102], ["l", ["b", "d"], 97], ["l", ["b", "c"], 96]]
    for bar, chosen in [(1, ["bc", "ad"]), (107, ["bc"]), (111, [])]:
        p = _purchases(BASE)
        _offer(p, "bloom:x", rows, bar)
        assert p.examples() == [], "the base's teams have shown every card"
        assert ["".join(team[1]) for *_, team in p.close()] == chosen, "best first, down to the margin"
        assert p.close() == [], "once each"


def test_a_narrower_margin_buys_for_fewer_teams():
    """The team screen's values are closer to the plans than the scores before buying are."""
    rows = [["l", ["a", "d"], 100.9], ["l", ["b", "d"], 100]]
    for margin, chosen in [(0.0175, ["ad", "bd"]), (0.005, ["ad"])]:
        p = _purchases(BASE)
        p.margin = margin
        _offer(p, "bloom:x", rows)
        assert ["".join(team[1]) for *_, team in p.close()] == chosen


def test_a_card_no_purchase_has_shown_is_bought_for_before_it_is_estimated():
    """`x` and `y` are in no team of the base, and what they add is learnt from the one team that has
    both. It decides that the second action's is worth it. `z` is only in a team too far behind."""
    p = _purchases(BASE)
    _offer(p, "bloom:x", [["l", ["a", "b"], 100], ["l", ["x", "y"], 98], ["l", ["b", "x"], 90]])
    _offer(p, "bloom:y", [["l", ["a", "d"], 100], ["l", ["a", "y"], 94]])
    _offer(p, "bloom:z", [["l", ["a", "b"], 100], ["l", ["a", "z"], 60]])
    assert p.examples() == [("k", "bloom:x", ("l", ("x", "y")))]
    assert p.examples() == []
    p.bought("k", "bloom:x", ("l", ("x", "y")), 98 * 1.25)
    chosen = {(name, "".join(team[1])) for _, name, team in p.close()}
    assert ("bloom:y", "ay") in chosen
    assert ("bloom:x", "ab") not in chosen and ("bloom:z", "az") not in chosen


def test_what_a_leader_that_sings_adds_is_shown_by_one_purchase():
    """A kind of leader is one more trait: with none of the base's teams led by a singer, one is bought
    for, and what it teaches holds for the other singers and not for the rest."""
    known = {("k", ("l", tuple(ms))): 1.02 for ms in ("ab", "ac", "bc")}
    offers = {
        "new:s": [["s", ["a", "b"], 100]],
        "new:t": [["t", ["a", "b"], 95]],
        "new:o": [["o", ["a", "b"], 95]],
    }
    p = _purchases(known, singers="st")
    for name, rows in offers.items():
        _offer(p, name, rows, 102)
    first = p.examples()
    assert first[0] == ("k", "new:s", ("s", ("a", "b")))
    alone = _purchases(known, singers="st")
    for name, rows in offers.items():
        _offer(alone, name, rows, 102)
    alone.asked.add(alone.where[first[0]])
    alone.bought(*first[0], 100 * 1.12)
    assert [name for _, name, _ in alone.close()] == ["new:t"]


def test_the_margin_is_wider_for_a_team_little_is_known_of():
    """Two teams at the same distance: the cards of one were seen several times, and one of the other's once."""
    p = _purchases({**BASE, ("k", ("l", ("a", "x"))): 1.02, ("two", ("l", ("a", "b"))): 1.02})
    _offer(p, "bloom:d", [["l", ["a", "d"], 100]], 105, chart="two")
    _offer(p, "bloom:x", [["l", ["a", "x"], 100]], 105, chart="two")
    assert [name for _, name, _ in p.close()] == ["bloom:x"]


def test_a_chart_with_one_planned_team_takes_its_cards_from_the_others():
    """On a chart of a Rating that serves its best team alone, the cards add what they add on the
    other charts, over that chart's own level."""
    p = _purchases({**BASE, ("two", ("l", ("a", "b"))): 1.05})
    _offer(p, "bloom:x", [["l", ["a", "d"], 100], ["l", ["a", "c"], 98]], chart="two")
    assert [team[1] for *_, team in p.close()] == [("a", "c")]


def test_the_first_purchases_go_in_rounds_and_show_each_action_once_they_teach(monkeypatch):
    """The example is not shown, since the rest of its action is still to be asked. One that cannot be
    planned is neither learnt from nor asked for again."""
    s = object.__new__(Shortlist)
    s.names = ["new:x", "new:y", "bloom:a"]
    s.effects, s.rating, s.counts, s.original = {}, False, {}, None
    s.first = dict(key="k", song="s", difficulty="HARD")
    s.charts = [s.first]
    s.bases = {
        "k": dict(plan_team=["l", ["a", "b"]], plan_best=102, plan_pu=102, plan_deal={}, plan_focus=None)
    }
    before = {
        "new:x": [["l", ["a", "x"], 100], ["l", ["b", "x"], 99]],
        "new:y": [["l", ["a", "y"], 100]],
        "bloom:a": [["l", ["a", "d"], 80]],
    }
    s.doc = dict(
        difficulties={
            "HARD": dict(
                variants={
                    n: dict(objectives={"k": dict(proposals=rows, reprice=False, plan_details={})})
                    for n, rows in before.items()
                },
                plan={"cards": {"k": {n: [["l", ["a", "b"], 102]] for n in s.names}}},
            )
        }
    )
    s.purchases = _purchases(BASE)
    s.books = [s.purchases]
    for n, rows in before.items():
        _offer(s.purchases, n, rows, 102)
    rounds, shown = [], []

    def dispatch(batches, _):
        rounds.append([(b.name, "".join(r[1])) for b in batches for r in b.rows])
        for i, b in enumerate(batches):
            fail = ValueError("no plan") if b.name == "new:y" else None
            yield i, fail or {("k", r[0], tuple(r[1])): (r[2] * 1.05, {}, None) for r in b.rows}

    s.run = SimpleNamespace(representatives={}, _dispatch_plans=dispatch)
    monkeypatch.setattr(
        s, "_request", lambda n, obj, rows, opening: SimpleNamespace(name=n, rows=rows, asks=rows)
    )
    monkeypatch.setattr(s, "_publish", lambda n, _, done, total: shown.append((n, done, total)))
    s._openings()
    assert rounds == [[("new:x", "ax"), ("new:y", "ay")], [("new:x", "bx")]]
    assert sorted(n for n, *_ in shown) == sorted(s.names)
    assert all(total == 3 for *_, total in shown)
    assert [len(s._rows(s.first, n)) for n in s.names] == [3, 1, 1]
    assert s.counts["opening"] == 3


@pytest.mark.parametrize("rating", [False, True])
def test_an_action_has_to_reach_the_base_or_what_changes_the_rating(rating):
    """On a song out of the three that count, a team has to reach the third one's rating."""
    s = object.__new__(Shortlist)
    s.rating, s.bars = rating, {"s": 610}
    s.bases = {"k": dict(plan_best=2_900_000, plan_pu=2_929_000)}
    bar = s._bar(dict(key="k", song="s"), "bloom:x")
    assert bar == (609 * 5000 if rating else 2_900_000)
    # the shared Power-Up of a new card is not in its teams' scores
    if rating:
        assert s._bar(dict(key="k", song="s"), "new:x") == pytest.approx(609 * 5000 / 1.01)


def _chart_search(scores, refined=()):
    refined = dict(refined)
    cards = {c: SimpleNamespace(id=c, member=c) for c in "labcdemfghijx"}
    s = object.__new__(proposals.Search)
    pool = SimpleNamespace(
        close=lambda: None,
        batch_score_per_chart=lambda teams, chart_indices, **_: [
            [scores[i].get((t.leader.id, "".join(sorted(m.id for m in t.members))), 1) for i in chart_indices]
            for t in teams
        ],
        batch_both_per_chart=lambda teams, on, *_, **__: [
            [(0, refined.get((t.leader.id, "".join(sorted(m.id for m in t.members))), 0))] for t in teams
        ],
    )
    s.eng = SimpleNamespace(index={"one": 0, "two": 1}, pool=pool)
    s._filled = lambda pool: pool
    s.account = SimpleNamespace(view=lambda *_: SimpleNamespace(pool=pool))
    s.check = lambda: None
    s.leader = None
    s.by_id = cards
    s.pos = {c: i for i, c in enumerate(cards)}
    s._team = lambda k: SimpleNamespace(leader=cards[k[0]], members=[cards[c] for c in k[1]])
    return s


def test_a_rating_tries_the_card_in_each_charts_own_team():
    """The proposals come from the first song; on the second, the best team is its own base's with one
    card changed."""
    s = _chart_search([{}, {("m", "fghix"): 9}])
    charts = [dict(key=k, song=k, objective="max") for k in ("one", "two")]
    bases = {"one": dict(rows=[["l", list("abcde"), 5]]), "two": dict(rows=[["m", list("fghij"), 5]])}
    got, _ = s.per_chart(charts, {"bloom:x": [["l", list("abcdx"), 3]]}, bases, lambda *_: False)
    assert got["two"]["bloom:x"][0] == ["m", list("fghix"), 9]
    assert ["l", list("abcdx"), 1] in got["two"]["bloom:x"], "the shared proposals stay"


def test_a_rating_tries_a_bloom_in_the_teams_the_base_planned_on_other_charts():
    """The best team on the second song is one the base planned on the first alone, and none of the
    proposals. A new card is in none of those teams."""
    team = ["m", list("fghix")]
    s = _chart_search([{}, {("m", "fghix"): 9}])
    charts = [dict(key=k, song=k, objective="max") for k in ("one", "two")]
    base = ["l", list("abcde"), 5]
    bases = {"one": dict(rows=[*[base] * proposals.CHART_PARENTS, [*team, 4]]), "two": dict(rows=[base])}
    got, _ = s.per_chart(charts, {"bloom:x": [], "bloom:c": []}, bases, lambda *_: False)
    assert got["two"]["bloom:x"][0] == [*team, 9]
    assert team not in [r[:2] for r in got["two"]["bloom:c"]], "only those that hold the card"


def test_a_charts_teams_go_by_their_refined_boards_where_the_action_can_count():
    """Every team is refined on the first chart, and the ones that lead there on the other too, where
    the plain boards put the best one last of all. A chart the action cannot count on is left plain, and
    without the scores on full boards that a purchase is chosen with."""
    first, second = ("l", "abcdx"), ("l", "abcex")
    s = _chart_search([{first: 100, second: 0.5}] * 2, {first: 101, second: 104})
    charts = [dict(key=k, song=k, objective="max") for k in ("one", "two")]
    bases = {k: dict(rows=[["l", list("abcde"), 5]]) for k in ("one", "two")}
    for counted, two in [(("one", "two"), [104, 101]), (("one",), [100, 1])]:
        got, full = s.per_chart(charts, {"bloom:x": []}, bases, lambda c, *_, on=counted: c["key"] in on)
        assert [k for k in ("one", "two") if "bloom:x" in full[k]] == [*counted], "only there bought for"
        assert [r[2] for r in got["one"]["bloom:x"][:2]] == [104, 101]
        assert [r[2] for r in got["two"]["bloom:x"][:2]] == two


@pytest.mark.parametrize("rating", [False, True])
def test_the_head_and_an_opened_row_are_final_by_the_same_plans(monkeypatch, rating):
    """A new card that is not worth more than the shared Power-Up on its first purchase still has the
    base's own team planned with it: its Connect can show only once every board is bought."""
    team = ["l", list("abcde")]
    s = object.__new__(Shortlist)
    s.job = SimpleNamespace(focus=None, settings=SimpleNamespace(threshold=0.001), rating_combine=lambda e: e)
    s.run = SimpleNamespace(account=SimpleNamespace(doc={}), representatives={}, raised=lambda _: False)
    s.rating, s.raised = rating, {}
    s.origins = {"cards": {}}
    s.first = dict(key="k", song="s", difficulty="HARD")
    s.charts = [s.first]
    s.names = ["new:card-x-5"]
    base = dict(plan_team=team, plan_best=100, plan_pu=101, plan_deal={}, plan_focus=None)
    s.bases = {"k": base}
    scr = dict(proposals=[["m", team[1], 99]], reprice=True, opened=True, checked="opening", plan_details={})
    plan = {"cards": {"k": {s.names[0]: [["m", team[1], 100.9], [*team, 101]]}}}
    s.doc = dict(
        difficulties={
            "HARD": dict(bases={"k": base}, variants={s.names[0]: dict(objectives={"k": scr})}, plan=plan)
        }
    )
    action = dict(after_points=101, checked="opening")
    monkeypatch.setattr(
        report, "evaluate", lambda *_: {"objectives": {"k": {"actions": {s.names[0]: dict(action)}}}}
    )
    head = s._head()
    asked = {}
    monkeypatch.setattr(s, "_price", lambda asks, opening: asked.update(asks))
    monkeypatch.setattr(detail, "placement_ids", lambda *_: None)
    s.confirm({"raw": s.doc}, s.names[0])
    assert asked == head
    ((_, rows, first),) = head[s.names[0]]
    assert not first and [r[:2] for r in rows] == [["m", team[1]], team]
    # planned whole already, it is not planned again and it is the row that stays
    plan["cards"]["k"][s.names[0]][:] = [["m", team[1], 100.9], [*team, 101]]
    s._save(s.names[0], s.first, {("k", "l", tuple(team[1])): (103, {}, None)}, True)
    ((_, rows, _),) = s._questions(s.names[0])
    assert team not in [r[:2] for r in rows]
    s._confirm({s.names[0]: []})
    assert plan["cards"]["k"][s.names[0]] == [[*team, 103]]


def test_a_whole_plan_is_asked_for_the_purchases_close_to_the_best():
    assert within([["a", [], 99.3], ["b", [], 99.1]], 100) == [["a", [], 99.3]]


def test_head_also_covers_open_banners_and_five_star_blooms():
    ranked = [f"new:card-{i}-5" for i in range(12)]
    ranked += ["bloom:card-a-4", "bloom:card-b-5", "new:card-c-5", "bloom:card-d-5"]
    banner = [dict(featured=False, standard=False, p_10=0.1)]
    origins = {"cards": {"card-11-5": banner, "card-c-5": banner}}
    assert priorities(ranked, origins) == ranked[:10] + [ranked[11], ranked[13], ranked[14]]


def test_tied_plans_keep_search_order_and_the_shared_control(monkeypatch):
    s = object.__new__(Shortlist)
    s.bases = {"k": dict(plan_team=["b", []], plan_pu=105, plan_deal={})}
    s.run = SimpleNamespace(representatives={})
    rows = [["b", [], 105]]
    scr = dict(proposals=[["x", [], 111], ["y", [], 110]], plan_details={})
    monkeypatch.setattr(s, "_rows", lambda *_: rows)
    monkeypatch.setattr(s, "_scr", lambda *_: scr)
    monkeypatch.setattr("upgrades.shortlist.detail.placement_ids", lambda *_: None)
    for leader, value in [("y", 109), ("b", 103), ("x", 109)]:
        s._save("new:x", {"key": "k"}, {("k", leader, ()): (value, {}, None)}, False)
    assert rows == [["x", [], 109], ["y", [], 109], ["b", [], 105]]


def test_one_plan_of_the_base_team_estimates_every_card_with_its_connect_effect(monkeypatch):
    """The others take its score and its socket with their own card; their own plan stays to be asked."""
    s = object.__new__(Shortlist)
    team = ["card-1", ["card-2"]]
    s.names = ["new:a", "new:b", "new:c"]
    s.effects = {"new:a": "wide", "new:b": "wide", "new:c": "tall"}
    s.rating, s.counts, s.original = False, {}, None
    s.books = [_purchases({("k", ("card-1", ("card-2",))): 1.0})]
    s.first = dict(key="k", song="s", difficulty="HARD")
    s.charts = [s.first]
    s.bases = {"k": dict(plan_team=team, plan_best=100, plan_pu=100, plan_deal={}, plan_focus=None)}
    scr = {n: dict(proposals=[], reprice=True, plan_details={}) for n in s.names}
    s.doc = dict(
        difficulties={
            "HARD": dict(
                variants={n: dict(objectives={"k": scr[n]}) for n in s.names},
                plan={"cards": {"k": {n: [[*team, 100]] for n in s.names}}},
            )
        }
    )
    planned, sent = [], []
    values = {"new:a": 107, "new:c": 103}

    def dispatch(batches, _):
        planned.extend(batches)
        for i, n in enumerate(batches):
            yield i, {("k", "card-1", ("card-2",)): (values[n], {"chr-9": {"S-002": n[4:]}}, None)}

    s.run = SimpleNamespace(
        representatives={"chr-9": "face"}, _dispatch_plans=dispatch, raised=lambda _: False
    )
    s.raised = {}
    monkeypatch.setattr(s, "_request", lambda n, obj, rows, opening: _Batch(n))
    monkeypatch.setattr(s, "_publish", lambda n, *_: sent.append((n, s._rows(s.first, n)[-1][2])))
    s._openings()
    assert planned == ["new:a", "new:c"]
    assert sorted(sent) == [("new:a", 107), ("new:b", 107), ("new:c", 103)]
    assert scr["new:b"]["plan_details"]["card-1/card-2"]["connect"]["node"] == "S-002"
    assert scr["new:a"]["control"] == 107 and "control" not in scr["new:b"]
    assert [r for _, rows, _ in s._questions("new:b") for r in rows] == [[*team, 107]]


class _Batch(str):
    asks = (None,)


def test_confirming_a_focused_rating_keeps_all_charts_until_aggregation(monkeypatch):
    s = object.__new__(Shortlist)
    s.job = SimpleNamespace(focus=None)
    s.run = SimpleNamespace()
    s.rating = True
    s.charts = [{"key": k} for k in ("one", "two")]
    bases = {k: dict(plan_team=["l", []], plan_best=100) for k in ("one", "two")}
    saved = {"raw": dict(focus="tech", difficulties={"HARD": dict(bases=bases)})}
    asked = {}
    monkeypatch.setattr(s, "_scr", lambda *_: dict(proposals=[], opened=True, reprice=True))
    monkeypatch.setattr(s, "_rows", lambda *_: [["l", [], 100]])
    monkeypatch.setattr(s, "_confirm", asked.update)
    result = s.confirm(saved, "new:x")
    assert result["focus"] is None
    assert [c for c, *_ in asked["new:x"]] == s.charts


def test_opening_is_an_estimate_even_in_the_saved_result():
    _, data, _ = _planned_result(include_leader=True)
    obj = parse_objectives("m0342")[0]
    key = obj["key"]
    data["bases"][key]["wallet"] = True
    scr = data["variants"]["new:x"]["objectives"][key]
    raw = {"difficulties": {"EXPERT": data}}
    for checked, status in [("opening", "provisional"), ("plan", "confirmed")]:
        scr["checked"] = checked
        action = report.evaluate(raw, [obj], 0.001, {})["objectives"][key]["actions"]["new:x"]
        assert (action["status"], action["checked"]) == (status, checked)
        if checked == "opening":
            assert not action["plan"]["confirmed"]


@pytest.mark.parametrize(
    ("key", "name", "code"),
    [("stale", "new:x", 409), ("valid", "new:y", 409), ("valid", "new:x", 200), ("valid", [], 400)],
)
def test_confirmation_is_scoped_to_the_saved_action(monkeypatch, key, name, code):
    replies = []
    asked = []
    body = dict(objectives="m0342:EXPERT", key=key, confirm=name)
    saved = {
        "key": "valid",
        "raw": {"shortlist": True},
        "evaluation": {
            "objectives": {"o": {"actions": {"new:x": {"checked": "opening"}, "new:y": {"checked": "plan"}}}}
        },
    }
    monkeypatch.setattr(route, "_RUNNING", {})
    monkeypatch.setattr(route.cache, "key", lambda *a: "valid")
    monkeypatch.setattr(route.cache, "read", lambda *a: saved)
    monkeypatch.setattr(
        route.jobs, "launch", lambda fn, opts, name: asked.append(opts) or SimpleNamespace(job_id="id")
    )
    route.start(SimpleNamespace(body_or_empty=lambda: body, reply_json=lambda *args: replies.append(args)))
    assert replies[0][0] == code
    if code == 200:
        assert asked[0]["confirm"] == name
        assert route._RUNNING["confirm"] == name
        cmd = route.command(asked[0]["objectives"], "valid", confirm=name)
        assert cmd[cmd.index("--confirm") + 1] == name
    else:
        assert not asked
