"""«My team» on stand-ins (no search runs): the request's team in its one form, the locks every
swap keeps, the base search's filters, the team on the engine's pool, the screen of a given team,
the team before and after each action, and the keys of a request without a team, which stay those
of a request that never knew of teams."""

from __future__ import annotations

import sys
from types import SimpleNamespace as NS

import pytest

from hbuilder import paths

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

from upgrades import cache, report  # noqa: E402
from upgrades import team as myteam  # noqa: E402

L = "card-00006-4-cmmn-0000-00"
M = [
    "card-00002-5-uniq-0104-00",
    "card-00019-5-uniq-0108-00",
    "card-00031-5-uniq-0105-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
]
NEW = "card-00017-5-uniq-0015-00"


# ------------------------------------------------------------------ the request's team


def test_a_team_has_one_form_whatever_the_order_of_its_members():
    a = myteam.canonical({"leader": L, "members": [M[3], M[0], None, M[4], M[1]], "locked": [0, 2]})
    b = myteam.canonical({"leader": L, "members": [M[1], None, M[0], M[3], M[4]], "locked": [3, 0]})
    assert a == b
    assert a == {"leader": L, "members": [M[0], M[1], M[3], M[4], None], "locked": [0, 1]}
    # the lock follows its card, not its place: slot 2 held M[0] in the first request
    assert myteam.locked_cards(a) == (L, {M[0]})


def test_a_team_given_as_json_text_reads_the_same():
    raw = '{"leader": null, "members": [null, null, "%s", null, null], "locked": [3]}' % M[2]
    assert myteam.canonical(raw) == {"leader": None, "members": [M[2], None, None, None, None], "locked": [1]}


@pytest.mark.parametrize("raw", [None, "null", {"leader": None, "members": [None] * 5, "locked": []}, {}])
def test_a_team_with_no_card_is_no_team(raw):
    assert myteam.canonical(raw) is None


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ([L], "an object"),
        ({"leader": L, "members": M[:4]}, "list of 5"),
        ({"leader": L, "members": [*M[:4], M[0]]}, "twice"),
        ({"leader": L, "members": [*M[:4], "card-00002-5-uniq-0050-00"]}, "one holomem"),
        ({"leader": "fubuki", "members": M}, "not a card id"),
        ({"leader": None, "members": M, "locked": [0]}, "empty"),
        ({"leader": L, "members": M, "locked": [6]}, "no slot 6"),
        ({"leader": L, "members": M, "locked": [True]}, "slot numbers"),
        ({"leader": L, "members": M, "pinned": [1]}, "unknown fields"),
        ("{", "not JSON"),
    ],
)
def test_a_team_no_request_can_hold_is_refused(raw, says):
    with pytest.raises(myteam.TeamError, match=says):
        myteam.canonical(raw)


def test_the_leader_may_be_a_member_too():
    t = myteam.canonical({"leader": M[0], "members": M, "locked": []})
    assert t is not None and myteam.full(t)


def test_the_base_search_holds_the_given_cards_in_their_roles():
    t = myteam.canonical({"leader": L, "members": [M[1], None, None, M[0], None], "locked": []})
    assert myteam.filters(t) == {"leader_card": L, "require": [M[0], M[1]]}
    assert myteam.filters(None) == {}
    assert myteam.filters(myteam.canonical({"leader": None, "members": [M[2], *[None] * 4]})) == {
        "require": [M[2]]
    }


def test_a_swap_never_moves_a_locked_card():
    t = myteam.canonical({"leader": L, "members": M, "locked": [0, 3]})
    assert t is not None
    assert myteam.allows(t, L, [NEW, *M[1:]])  # M[0] is not locked
    assert not myteam.allows(t, NEW, M)  # the leader is
    assert not myteam.allows(t, L, [M[0], M[1], NEW, M[3], M[4]])  # slot 3 holds M[2]
    free = myteam.canonical({"leader": L, "members": M, "locked": []})
    assert myteam.allows(free, NEW, [NEW, *M[1:]]) and myteam.allows(None, "x", ["y"])


def test_a_card_the_pool_folds_into_an_equal_one_is_replaced_and_keeps_its_lock():
    twin = "card-00031-5-uniq-0999-00"
    t = myteam.canonical({"leader": L, "members": [twin, M[0], M[1], M[3], M[4]], "locked": [1]})
    assert t is not None and myteam.locked_cards(t)[1] == {twin}  # slot 1 is the first member given
    t = myteam.canonical({"leader": L, "members": [M[0], M[1], twin, M[3], M[4]], "locked": [0, 3]})
    on, swapped = myteam.on_reps(t, [(twin, M[2]), ("card-x", "card-y")])
    assert swapped == {twin: M[2]}
    assert on == {"leader": L, "members": sorted(M), "locked": [0, 3]}
    assert myteam.locked_cards(on) == (L, {M[2]})
    assert myteam.on_reps(t, []) == (t, {})


# ------------------------------------------------------------------ the screen of a given team


def _song_screen(
    monkeypatch, locks: dict | None, card: str = NEW, *, formations: bool = False, new: bool = True
) -> dict:
    """One song variant on stand-ins: the base is the given team alone (one row), the card scores
    101 in a slot of its own and 100 + 0.1 per slot number as leader and member, the team as it is
    100."""
    from upgrades import engine

    rows = [[L, sorted(M), 100.0]]
    key = lambda t: (t.leader.id, tuple(sorted(m.id for m in t.members)))  # noqa: E731

    def team_of(_e, leader, members):
        return NS(leader=NS(id=leader), members=tuple(NS(id=m) for m in members))

    def exact(_e, _song, _objective, teams):
        out = []
        for t in teams:
            lead, ms = key(t)
            out.append(100.0 if (lead, ms) == (L, tuple(sorted(M))) else 101.0 + (lead == card) * 0.5)
        return out

    monkeypatch.setattr(engine, "team_of", team_of)
    screen = engine.Screen(None, engine.Settings(), exact, locks)
    screen.ratios = lambda _obj, _base: [1.0] * len(rows)
    screen.cheap = lambda _e, _obj, teams: [1.0] * len(teams)
    obj = {"song": "m0342", "difficulty": "EXPERT", "objective": "expected", "key": "s"}
    base = {"rows": rows, "screen_values": [100.0], "first": 0}
    if formations:
        base.update(starting=[L, sorted(M)], locks=locks)
    return screen.run(None, obj, card, base, new=new)


def test_wallet_screens_all_legal_rearrangements_without_repeating_the_free_side(monkeypatch):
    free = myteam.canonical({"leader": L, "members": M, "locked": []})
    screen = _song_screen(monkeypatch, free, formations=True)
    assert screen["exact_n"] == screen["distinct_n"] == 147 - 36
    nominees = report.contenders("new:" + NEW, {"rows": [[L, M, 100]]}, screen, True)
    assert sorted(report.role(NEW, *row[3:5]) for row in nominees) == ["L", "LM", "LM", "M", "M"]
    # A bloom on a different objective's partial-team completion cannot
    # expand this team's starting pool.
    assert _song_screen(monkeypatch, free, formations=True, new=False)["distinct_n"] == 0
    bloom = _song_screen(monkeypatch, free, card=M[1], formations=True, new=False)
    assert bloom["distinct_n"] == 31
    locked = dict(free, locked=[0, 1, 2, 3, 4, 5])
    assert _song_screen(monkeypatch, locked, formations=True)["distinct_n"] == 0


def test_parallel_base_preserves_order_budget_and_board_when_batches_finish_backwards(monkeypatch):
    from upgrades import engine

    run = engine.Run.__new__(engine.Run)
    run.job = NS(rank="reachable")
    run.ranks = NS(base={"chr-00019": {"points_before": 50, "points_after": 52}})
    monkeypatch.setattr(engine.basis, "web_workers", lambda: 2)
    asks = [(lead, M, {"key": "every/EXPERT/expected"}) for lead in (L, *M)]

    def dispatch(batches, original):
        assert original == b"base"
        assert len(batches) == 2
        for i in (1, 0):
            batch = batches[i]
            assert batch.capture and batch.clears == 30 and batch.grants == {"chr-00019": 50}
            assert batch.document == original and len(batch.asks) == 3
            yield i, {key: (100, {}, "sense", lead) for key, (lead, _, _) in batch.asks.items()}

    monkeypatch.setattr(run, "_dispatch_plans", dispatch)
    answers = run._team_base("EXPERT", None, asks, b"base", 30)
    assert [row[-1] for row in answers] == [L, *M]


def test_wallet_prices_the_free_side_once_then_only_nominees_and_the_best_control(tmp_path, monkeypatch):
    from upgrades.test_engine_rules import _plan_run

    run, obj, _ = _plan_run(tmp_path, monkeypatch, lambda *args: 100)
    run.job.team = myteam.canonical({"leader": L, "members": M, "locked": []})
    start = [L, M]
    winner = [M[1], M]
    rec = run.doc["difficulties"]["EXPERT"]
    base = rec["bases"]["k"]
    base.update(
        starting=start,
        locks=run.job.team,
        formations=myteam.formations(start, run.job.team),
        wallet=True,
        plan_pu=121,
        plan_pu_deal={},
    )
    rec["confirm"]["k"] = {"new:" + card: [[card, M], start] for card in (NEW, "card-00014-5-uniq-0075-00")}
    bloom = "bloom:" + M[1]
    rec["confirm"]["k"][bloom] = [[M[0], M], start]
    calls = []

    def dispatch(batches, original):
        for i, batch in enumerate(batches):
            calls.append((batch.capture, len(batch.asks)))
            if batch.capture:
                yield (
                    i,
                    {
                        key: (120 if [lead, members] == winner else 100, {}, "sense", {})
                        for key, (lead, members, _) in batch.asks.items()
                    },
                )
            else:
                yield i, {key: (123, None, None) for key in batch.asks}

    monkeypatch.setattr(run, "_dispatch_plans", dispatch)
    run.confirm_plan("EXPERT", [obj])
    assert calls == [(True, 36), (False, 2), (False, 2), (False, 3)]
    assert base["given_score"] == 100 and base["plan_best"] == 120
    for name, result in rec["plan"]["cards"]["k"].items():
        if name == bloom:
            assert result == [[M[0], M, 123], [*start, 123], [*winner, 123]]
        else:
            assert result == [[name.split(":")[1], M, 123], [*winner, 123]]


def test_a_new_card_on_a_given_team_tries_every_unlocked_slot(monkeypatch):
    free = myteam.canonical({"leader": L, "members": M, "locked": []})
    got = _song_screen(monkeypatch, free)
    assert got["distinct_n"] == 11  # leader, five members, five as leader and member
    assert {w[1] for _v, *w in got["best_swaps"]} >= {"L", "M0", "LM0"}
    plain = _song_screen(monkeypatch, None)  # no lock: the same as no team
    assert {k: v for k, v in got.items() if k != "seconds"} == {
        k: v for k, v in plain.items() if k != "seconds"
    }


def test_a_locked_leader_leaves_the_card_only_the_member_slots(monkeypatch):
    t = myteam.canonical({"leader": L, "members": M, "locked": [0]})
    got = _song_screen(monkeypatch, t)
    assert got["distinct_n"] == 5 and {w[1] for _v, *w in got["best_swaps"]} == {f"M{s}" for s in range(5)}


def test_a_locked_member_is_never_swapped_out(monkeypatch):
    t = myteam.canonical({"leader": L, "members": M, "locked": [1, 2]})  # M[0], M[1]
    got = _song_screen(monkeypatch, t)
    assert got["distinct_n"] == 1 + 3 + 3
    for _v, _row, _slot, _leader, members in got["best_swaps"]:
        assert {M[0], M[1]} <= set(members)


def test_six_locked_cards_leave_no_swap(monkeypatch):
    t = myteam.canonical({"leader": L, "members": M, "locked": [0, 1, 2, 3, 4, 5]})
    got = _song_screen(monkeypatch, t)
    assert got["distinct_n"] == 0 and got["best_swaps"] == [] and got["unchanged"] == [[0, 100.0]]


# ------------------------------------------------------------------ before / after


def test_the_card_takes_the_place_of_the_one_it_replaces():
    base = [L, sorted(M)]
    team = [L, sorted([NEW, *M[1:]])]
    got = myteam.contract(base, {"card": NEW, "team": team, "where": "member"})
    assert got["before"] == {"leader": L, "members": sorted(M)}
    assert got["after"] == {"leader": L, "members": [NEW, *sorted(M)[1:]], "slot": "member:0"}


def test_a_card_that_leads_and_plays_is_a_member_with_the_card_leading():
    base = [L, sorted(M)]
    ms = sorted(M)
    ms[2] = NEW
    got = myteam.contract(base, {"card": NEW, "team": [NEW, sorted(ms)], "where": "leader_member"})
    assert got["after"] == {"leader": NEW, "members": ms, "slot": "member:2"}
    got = myteam.contract(base, {"card": NEW, "team": [NEW, sorted(M)], "where": "leader"})
    assert got["after"] == {"leader": NEW, "members": sorted(M), "slot": "leader"}


@pytest.mark.parametrize(
    ("rec", "slot"),
    [
        ({"card": NEW, "team": None, "where": "connect"}, "connect"),
        ({"card": NEW, "team": None, "where": "power_up"}, None),
        ({"card": NEW, "team": None, "where": "none"}, None),
        ({"card": sorted(M)[3], "team": None, "where": "first_team"}, "member:3"),
        ({"card": L, "team": None, "where": "first_team"}, "leader"),
    ],
)
def test_an_action_that_keeps_the_team_names_where_its_gain_falls(rec, slot):
    got = myteam.contract([L, sorted(M)], rec)
    assert got["after"] == {"leader": L, "members": sorted(M), "slot": slot}


def test_an_other_base_row_is_written_in_the_base_teams_places():
    other = [M[0], M[1], "card-00022-5-uniq-0063-00", M[3], "card-00014-5-uniq-0075-00"]
    got = myteam.contract([L, sorted(M)], {"card": M[0], "team": [M[0], sorted(other)], "where": "leader"})
    after = got["after"]["members"]
    assert [c for c in after if c in M] == [c for c in sorted(M) if c in other]
    assert {i for i, c in enumerate(after) if c in M} == {i for i, c in enumerate(sorted(M)) if c in other}
    assert got["after"]["slot"] == f"member:{after.index(M[0])}"


def test_every_action_of_an_evaluation_has_its_before_and_after():
    raw = {
        "difficulties": {
            "EXPERT": {
                "bases": {
                    "s": {"rows": [[L, sorted(M), 100.0]], "screen_values": [100.0], "first": 0},
                },
                "pu_control": {"s": 100.0},
                "variants": {
                    "new:" + NEW: {
                        "power_up": 499,
                        "objectives": {
                            "s": {
                                "unchanged": [[0, 100.0]],
                                "best_swaps": [[103.0, 0, "M0", L, sorted([NEW, *sorted(M)[1:]])]],
                            }
                        },
                    },
                },
            }
        },
        "leader_plan": False,
    }
    o = {"song": "m0342", "difficulty": "EXPERT", "objective": "expected", "key": "s"}
    rec = report.evaluate(raw, [o], 0.001, {})["objectives"]["s"]["actions"]["new:" + NEW]
    assert rec["before"] == {"leader": L, "members": sorted(M)}
    assert rec["after"]["slot"] == "member:0" and rec["after"]["members"][0] == NEW


# ------------------------------------------------------------------ keys


def test_a_request_without_a_team_keeps_the_settings_and_keys_it_had():
    plain = cache.request_settings(base="account")
    assert "team" not in plain
    assert plain == {
        "plan": True,
        "cards": None,
        "blooms": None,
        "limit": None,
        "base": "account",
        "rank": "mine",
        "focus": None,
        "max_level": None,
    }
    assert cache.request_settings(base="maxed", team=None) == {**plain, "base": "maxed", "rank": "all50"}
    objs = [{"song": "", "difficulty": "EXPERT", "objective": "expected", "key": "general/EXPERT/expected"}]
    read_ = ("inputs", "code")
    t = myteam.canonical({"leader": L, "members": M})
    with_team = cache.request_settings(base="account", team=t)
    assert with_team["team"] == t
    assert cache.key_of(read_, objs, plain) != cache.key_of(read_, objs, with_team)
    other = myteam.canonical({"leader": L, "members": M, "locked": [0]})
    assert cache.key_of(read_, objs, with_team) != cache.key_of(
        read_, objs, cache.request_settings(base="account", team=other)
    )


def test_a_team_result_is_never_the_stale_answer_for_another_team(tmp_path):
    import json

    t = myteam.canonical({"leader": L, "members": M})
    folder = cache.folder(tmp_path)
    folder.mkdir(parents=True)
    for k, settings in (("best", {"base": "account"}), ("mine", {"base": "account", "team": t})):
        (folder / f"{k}.json").write_text(json.dumps({"key": k, "settings": settings}))
    newest = folder / "mine.json"
    import os

    os.utime(newest, (newest.stat().st_atime, newest.stat().st_mtime + 10))
    assert cache.latest(tmp_path, base="account")["key"] == "best"
    assert cache.latest(tmp_path, base="account", team=t)["key"] == "mine"
    assert cache.latest(tmp_path, base="account", team=cache.ANY)["key"] == "mine"
    other = myteam.canonical({"leader": L, "members": M, "locked": [0]})
    assert cache.latest(tmp_path, base="account", team=other) is None
