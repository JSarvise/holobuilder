"""Contract checks for Upgrades scenarios and selected teams."""

from __future__ import annotations

import pickle
import sys
from types import SimpleNamespace as NS

import pytest

from hbuilder import paths
from upgrades import cache, report, workers
from upgrades.run import parse_objectives

for _folder in (paths.WEB_DIR, paths.REFRESH_DIR):
    if str(_folder) not in sys.path:
        sys.path.append(str(_folder))

engine = pytest.importorskip("upgrades.engine")
route = pytest.importorskip("hbweb.upgrades")
ranks = engine.ranks
detail = engine.detail


def test_every_alias_is_api_only_and_level_reaches_the_child(monkeypatch):
    monkeypatch.setattr(route.songs, "chart_levels", lambda: {"a": {"EXPERT": 27, "HARD": 20}})
    objs = route.objectives_of("every:EXPERT:max,general:HARD:max,m0131:HARD")
    assert objs == parse_objectives("every:EXPERT:max,m0131:HARD")
    assert objs[0] == dict(song="", difficulty="EXPERT", objective="max", key="every/EXPERT/max")
    assert parse_objectives("general:HARD:max")[0]["key"] == "general/HARD/max"
    assert route.options_of({}, "account") == dict(rank="mine", focus=None, max_level=None)
    vals = dict(rank="reachable", focus="sense", max_level="40")
    opts = route.options_of(vals, "account")
    assert opts == dict(rank="reachable", focus="sense", max_level=40)
    assert route.options_of(vals, "maxed")["rank"] == "all50"
    argv = route.command("every:EXPERT:max", "key", **opts)
    for k, v in vals.items():
        assert argv[argv.index("--" + k.replace("_", "-")) + 1] == v
    for invalid in [dict(rank="max"), dict(focus="cute"), dict(max_level=0), dict(max_level=1.5)]:
        with pytest.raises(route.BadRequest):
            route.options_of(invalid, "account")


def test_get_and_post_share_the_optimizer_request(monkeypatch):
    payload = dict(
        objectives="m0342:EXPERT:expected,every:EXPERT:expected",
        rank="reachable",
        focus="sense",
        max_level=25,
    )
    replies = []
    job = {}

    def launch(function, opts, name):
        job.update(opts)
        return NS(job_id="1")

    monkeypatch.setattr(route, "_RUNNING", {})
    monkeypatch.setattr(route.jobs, "launch", launch)
    monkeypatch.setattr(route.songs, "chart_levels", lambda: {"a": {"EXPERT": 27, "HARD": 20}})
    monkeypatch.setattr(route.songs, "song_titles", lambda: {})
    monkeypatch.setattr(
        cache, "key", lambda objectives, settings, repo: cache.request_key(objectives, settings)
    )
    monkeypatch.setattr(cache, "latest", lambda *args, **kw: None)
    monkeypatch.setattr(cache, "read", lambda *args: None)
    for name in ("_card_rows", "obtaining", "event_bonus"):
        monkeypatch.setattr(route, name, lambda *args: {})
    handler = NS(
        path="/api/upgrades?objectives=m0342:EXPERT,general:EXPERT&rank=reachable&focus=sense&max_level=25",
        body_or_empty=lambda: payload,
        reply_json=lambda status, result: replies.append((status, result)),
    )
    route.serve(handler)
    route.start(handler)
    assert [code for code, _ in replies] == [200, 200]
    assert replies[0][1]["key"] == replies[1][1]["key"] == job["key"]
    assert job["objectives"] == payload["objectives"]
    for field in ("rank", "focus", "max_level"):
        assert job["options"][field] == replies[0][1][field] == payload[field]


def test_scenario_keys():
    objs = parse_objectives("every")

    def key(**kw):
        return cache.request_key(objs, cache.request_settings(**kw))

    assert key() == key(rank="mine", focus=None, max_level=None)
    assert len({key(), key(rank="reachable"), key(rank="all50"), key(focus="tech"), key(max_level=25)}) == 5
    assert key(base="maxed") == key(base="maxed", rank="reachable")


def test_rank_rewards_close_without_repeating_earned_tiers():
    levels = ranks.achievements.Levels([dict(level=i + 1, exp=i, skillTreePointQuantity=5) for i in range(5)])
    h = dict(
        rank=1,
        exp=0,
        achievements=[
            dict(kind=ranks.LEVELS, progress=50, tiers=[dict(t=50, exp=8), dict(t=100, exp=1)]),
            dict(kind=ranks.RANK, progress=1, tiers=[dict(t=2, exp=1), dict(t=3, exp=1)]),
        ],
    )
    assert ranks.project(h, levels, {ranks.LEVELS: 99}) == 1
    assert ranks.project(h, levels, {ranks.LEVELS: 100}) == 4


def test_acquisition_training_and_bloom_are_independent():
    cid = "chr-00001"
    new, owned = "card-00001-5-new", "card-00001-5-have"
    r = ranks.Ranks.__new__(ranks.Ranks)
    r.mode = "reachable"
    r.cards = {new: {"rewardCostumeId": "outfit"}}
    r.costumes = {"outfit"}
    r.base = {cid: dict(mine=1, reachable=2, after=2, points_before=10, points_after=10, estimate=True)}
    r.training = {cid: {ranks.LEVELS: 80, ranks.TRAIN: 4, ranks.BEST_TRAIN: 4}}
    r.levels = {
        cid: ranks.achievements.Levels(
            [dict(level=i + 1, exp=i, skillTreePointQuantity=5) for i in range(12)]
        )
    }
    r.people = {
        cid: dict(
            rank=1,
            exp=0,
            achievements=[
                dict(kind=k, progress=0, tiers=[dict(t=t, exp=1)])
                for k, t in [
                    (ranks.LEVELS, 160),
                    (ranks.TRAIN, 8),
                    (ranks.BEST_TRAIN, 4),
                    (ranks.COSTUME, 1),
                    (ranks.UNIQUE, 1),
                    (ranks.GET, 1),
                    (ranks.BLOOMS, 1),
                    (ranks.BEST_BLOOM, 5),
                ]
            ],
        )
    }
    assert r.for_action(("new", new), {})[cid]["after"] == 6
    r.costumes.clear()
    assert r.for_action(("new", new), {})[cid]["after"] == 7
    assert r.grants({cid: 5}, None, {}) == {cid: 10}
    assert r.grants({cid: 5, "other": 3}, ("bloom", owned), {owned: NS(bloom=4)}) == {cid: 20, "other": 3}
    assert r.base[cid]["points_after"] == 10


def test_projected_options_survive_worker_transport_and_preserve_wallet(monkeypatch):
    import board_plan_solver as solver

    def original(plan, level):
        plan.points = {"a": 10, "b": 12}
        plan.wallet = {"stone": 1}

    monkeypatch.setattr(solver, "_set_budgets", original)
    workers.install_budgets()
    plan = NS()
    option = workers.ProjectedLevel("current")
    option.grants = {"a": 30}
    solver._set_budgets(plan, pickle.loads(pickle.dumps(option)))
    assert plan.points == {"a": 30, "b": 12} and plan.wallet == {"stone": 1}
    solver._set_budgets(plan, "current")
    assert plan.points == {"a": 10, "b": 12}


def test_focus_respects_resolved_gates_and_only_stat_effects(monkeypatch):
    def effect(slot, stat, fired=True):
        return NS(
            slot_kind=slot,
            family="stat_up",
            skill=NS(effect_type=stat, condition=None, magnitude=1),
            gate=NS(fired=fired),
        )

    skills = [
        effect("costume", "sense", False),
        effect("ACTIVE", "technique"),
        effect("PASSIVE", "performance"),
        effect("PASSIVE", "all_stats"),
        effect("SPECIAL", "sense"),
    ]
    monkeypatch.setattr(detail, "resolve_team_gates", lambda team, state: skills)
    assert detail.focus(None, None) == "mixed"
    skills.append(effect("PASSIVE", "technique"))
    assert detail.focus(None, None) == "tech"
    skills[0].gate.fired = True
    assert detail.focus(None, None) == "sense"


def test_deal_records_actual_socket_and_does_not_infer_displacement():
    leader = "card-00001-5-first"
    team = NS(leader=NS(id=leader), members=())
    deal = {"chr-00001": {"S-002": "donor"}}
    before = {"chr-00001": {"S-002": "other"}}
    assert detail.placement("missing", team, deal, before, {}) is None
    assert detail.placement("donor", team, deal, before, {}) == dict(
        holomem="chr-00001", board_card=leader, node="S-002", socket=2, displaced="other"
    )
    assert detail.placement("donor", team, deal, deal, {})["displaced"] is None


def test_points_are_not_connect_and_focus_is_applied_after_selection():
    obj = parse_objectives("m0131")[0]
    key = obj["key"]
    first = ["x", ["a", "b", "c", "d", "e"], 100.0]
    after = ["a", "b", "c", "d", "new"]
    scr = {
        "unchanged": [[0, 105]],
        "best_swaps": [[110, 0, "M4", "x", after]],
        "points_control": 104,
        "details": {detail.key("x", after): {"focus": "sense", "connect": None}},
    }
    raw = {
        "focus": "sense",
        "difficulties": {
            "EXPERT": {
                "bases": {key: {"rows": [first], "screen_values": [100]}},
                "pu_control": {key: 101},
                "variants": {"new:new": {"power_up": 300, "objectives": {key: scr}}},
            }
        },
    }

    def evaluate():
        return report.evaluate(raw, [obj], 0.001, {})["objectives"][key]["actions"]

    act = evaluate()["new:new"]
    assert act["before"] == {"leader": "x", "members": first[1]}
    assert act["after"] == {"leader": "x", "members": after, "slot": "member:4"}
    assert (act["power_up_pct"], act["rank_pct"], act["connect_pct"], act["team_pct"]) == (1, 3, 1, 5)
    assert act["gain_with_power_up_pct"] == 10
    raw["focus"] = "performance"
    assert evaluate() == {}


@pytest.mark.parametrize(("objective", "expected"), [("expected", 110), ("max", 145)])
def test_every_song_uses_the_better_chart_once_on_the_same_board(objective, expected):
    board = engine.common_board.CommonBoard.of({}, {("chr-00001", "S-002"): "donor"})
    e = engine.UpgradeEngine.__new__(engine.UpgradeEngine)
    e.deals = {}
    e.clears, e.assumptions = 26, None
    e._common_sample = lambda: (0,)
    e.pool = NS(batch_common=lambda *args: [(100, board, ())])
    e._song_figures = lambda *args: [[(100, 130), (100, 140)]]

    def contenders(rows, tables, goal, clears, cancel):
        assert goal == objective and clears == 26
        assert rows[0]["common_board"]["bench_slots"] == board.slots()
        alternative = NS(music_id="m0001", difficulty="HARD", difficulty_level=21)
        pool = NS(ctx=NS(charts=[alternative, alternative]))
        return {0: (0,), 1: (1,)}, [{0: (120, 125), 1: (90, 160)}], pool

    e._others_on = contenders
    team = NS(leader=NS(id="leader", member="L"), members=[NS(id="m")])
    assert engine.common(e, objective, [team]) == [expected]
    assert e.deals["leader/m"] == board.slots()


def test_plan_displaced_card_and_slot_are_of_the_selected_team():
    rec = dict(
        leader=report.CONFIRMED,
        where=report.LEADER_MEMBER,
        team=["new", ["a", "b", "new", "d", "e"]],
        card="new",
    )
    base = {
        "rows": [["screen", ["a", "b", "c", "d", "e"], 10]],
        "plan_team": ["wallet", ["a", "b", "c", "d", "e"]],
    }
    scr = {
        "details": {detail.key(*rec["team"]): dict(focus="tech", connect=None)},
        "plan_connect": {"holomem": "chr-00001", "displaced": "old"},
    }
    report.describe(rec, base, scr, {})
    assert rec["before"]["leader"] == "wallet"
    assert rec["after"]["slot"] == "leader" and "new" in rec["after"]["members"]
    assert rec["connect"]["displaced"] == "old"
    assert rec["focus"] == "tech"


def _planned_result(*, kind="new", include_leader=False, member=111, control=103, base=100):
    obj = parse_objectives("m0342")[0]
    key = obj["key"]
    name = kind + ":x"
    first = ["lead", ["a", "b", "c", "d", "x" if kind == "bloom" else "e"]]
    after = ["lead", ["a", "b", "c", "d", "x"]]
    swaps, planned = [], []
    if include_leader:
        swaps.append([122, 0, "LM4", "x", after[1]])
        planned.append(["x", after[1], 106])
    if kind == "new":
        swaps.append([119, 0, "M4", *after])
        planned.append([*after, member])
    planned.append([*first, control])
    scr = {
        "unchanged": [[0, 105]],
        "best_swaps": swaps,
        "details": {detail.key(*after): {"focus": "tech"}},
        "plan_details": {detail.key(*after): {"focus": "sense"}},
    }
    b = {
        "wallet": True,
        "plan_best": base,
        "plan_team": first,
        "plan_pu": base + 1,
        "screen_values": [98],
        "rows": [[*first, 98]],
    }
    d = {
        "bases": {key: b},
        "variants": {name: {"power_up": 499, "objectives": {key: scr}}},
        "plan": {"cards": {key: {name: planned}}},
    }

    def evaluate():
        raw = {"difficulties": {"EXPERT": d}}
        return report.evaluate(raw, [obj], 0.001, {})["objectives"][key]

    return evaluate, d, scr


def test_losing_member_has_no_swap_gain_even_with_a_positive_screen():
    evaluate, _, _ = _planned_result(member=95, control=101)
    o = evaluate()
    a = o["actions"]["new:x"]
    assert a["raw"]["best_swap_pct"] > 0
    assert a["plan"]["candidate_pct"] == -5
    assert a["plan"]["vs_unchanged_pct"] < -5
    assert not a["plan"]["confirmed"] and not a["team_gain"]
    assert a["team"] is None and a["where"] == "power_up"
    assert a["gain_with_power_up_pct"] == 1 and a["gain_pct"] == 0
    assert a["before"]["members"] == a["after"]["members"]


def test_full_search_can_replace_multiple_slots_without_losing_a_better_swap():
    evaluate, _, scr = _planned_result()
    initial = evaluate()["actions"]["new:x"]
    assert initial["checked"] == "swap"
    scr["full"] = ["other", ["a", "c", "d", "x", "z"], 109]
    assert evaluate()["actions"]["new:x"] == {**initial, "checked": "full"}
    scr["full"][2] = 125
    upgraded = evaluate()["actions"]["new:x"]
    assert upgraded["checked"] == "full"
    assert upgraded["team"] == scr["full"][:2]
    assert upgraded["after_points"] == 125
    assert upgraded["before_points"] == 100
    assert upgraded["role"] == "member"


def test_full_search_does_not_count_an_improved_original_team_as_a_swap():
    evaluate, _, scr = _planned_result()
    scr["full"] = ["lead", ["a", "b", "c", "d", "e"], 120]
    row = evaluate()["actions"]["new:x"]
    assert row["checked"] == "full"
    assert row["after_points"] == 120
    assert row["team_pct"] == 0
    assert row["after"]["members"] == row["before"]["members"]


def test_member_can_beat_the_leader_on_the_wallet_and_carries_its_own_deal():
    evaluate, _, scr = _planned_result(include_leader=True)
    scr["plan_points"] = 102
    deal = {"holomem": "chr-00001", "socket": 1}
    scr["plan_details"]["lead/a/b/c/d/x"]["connect"] = deal
    o = evaluate()
    a = o["actions"]["new:x"]
    assert o["base"] == o["base_served"] == 100
    assert a["focus"] == "sense" and a["connect"] == deal
    assert a["where"] == "member" and a["after"]["slot"] == "member:4"
    assert (a["power_up_pct"], a["rank_pct"], a["connect_pct"], a["team_pct"]) == (1, 1, 1, 8)
    assert a["gain_with_power_up_pct"] == a["plan"]["total_pct"] == 11


def test_double_role_wins_on_its_own_plan():
    evaluate, _, _ = _planned_result(include_leader=True, member=104)
    a = evaluate()["actions"]["new:x"]
    assert a["where"] == "leader_member" and a["leader"] == "confirmed"
    assert a["gain_with_power_up_pct"] == 6 and a["team_pct"] == 3


@pytest.mark.parametrize("value", [97, 100, 109])
def test_bloom_replans_the_first_team_even_without_a_swap(value):
    evaluate, _, _ = _planned_result(kind="bloom", control=value)
    a = evaluate()["actions"]["bloom:x"]
    assert a["plan"]["with_card"] == value
    assert a["gain_pct"] == a["gain_with_power_up_pct"] == max(0, value - 100)
    assert a["power_up_pct"] == a["connect_pct"] == 0
    assert a["where"] == ("first_team" if value > 100 else "none")


def test_a_failed_plan_cannot_publish_the_screen_gain():
    evaluate, d, _ = _planned_result()
    d["plan"]["cards"] = {"errors": {"new:x": "wallet failed"}}
    a = evaluate()["actions"]["new:x"]
    assert a["error"] == "wallet failed" and "gain_pct" not in a


def test_wallet_pass_has_no_three_leader_cut_and_checks_the_unchanged_side():
    first = ["leader", ["a", "b", "c", "d", "e"]]
    r = {}
    for i in range(5):
        row = dict(unchanged=[[0, 101]], best_swaps=[[110 + i, 0, "L", str(i), first[1]]])
        r["new:" + str(i)] = {"objectives": {"k": row}}
    r["bloom:a"] = {"objectives": {"k": dict(unchanged=[[0, 104]], best_swaps=[])}}
    bases = {"k": {"rows": [[*first, 100]], "screen_values": [100]}}
    picks = engine.leader_picks(r, bases, [{"key": "k", "song": "m0342"}], engine.Settings())["k"]
    assert picks.keys() == r.keys()
    assert picks["bloom:a"] == [first]
    assert all(teams[-1] == first for teams in picks.values())


def test_partial_plan_failure_does_not_leave_a_reusable_price():
    _, d, _ = _planned_result()
    key = "m0342/EXPERT/expected"
    d["plan"]["cards"]["errors"] = {"new:x": "failed to retrieve the physical deal"}
    held = engine.slice_of({"difficulties": {"EXPERT": d}}, "EXPERT", key)
    assert "new:x" in held["variants"]
    assert held["plan_cards"] == {}


def test_wallet_uses_the_winning_plan_as_the_reference_even_if_the_screen_disagrees():
    evaluate, d, _ = _planned_result()
    key = "m0342/EXPERT/expected"
    before = ["other", ["a", "b", "c", "d", "e"]]
    d["bases"][key]["plan_team"] = before
    d["plan"]["cards"][key]["new:x"][-1] = [*before, 103]
    o = evaluate()
    a = o["actions"]["new:x"]
    assert o["base_team"] == before
    assert a["before"]["leader"] == "other"
    assert a["after"]["leader"] == "lead"


def test_every_uses_its_common_setup_contenders_and_fixed_difficulty_stays_historical():
    every, general = parse_objectives("every:EXPERT:max,general:EXPERT:max")
    first = ["lead", ["a", "b", "c", "d", "e"]]
    swap = ["lead", ["a", "b", "c", "d", "x"]]
    base = {"rows": [[*first, 100]], "common_values": [100]}
    screen = dict(common_unchanged=[[0, 102]], common_swaps=[[107, 0, "M4", *swap]])
    keys = [every["key"], general["key"]]
    variants = {"new:x": {"objectives": dict.fromkeys(keys, screen)}}
    picks = engine.leader_picks(variants, dict.fromkeys(keys, base), [every, general], engine.Settings())
    assert picks == {every["key"]: {"new:x": [swap, first]}}
