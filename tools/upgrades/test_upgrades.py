"""The Upgrades engine's light parts on synthetic data: the objectives a request names, the gains
and where they come from (`report`), the odds of pulling a card (`obtain`), and the key a result is
kept under (`cache`)."""

from __future__ import annotations

import json
import os
import time

import pytest

from upgrades import cache, obtain, report
from upgrades.run import parse_objectives

# ------------------------------------------------------------------ objectives


def test_objectives_default_difficulty_and_order():
    got = parse_objectives("m0001,general:HARD:max")
    assert got == [
        {"song": "m0001", "difficulty": "EXPERT", "objective": "expected", "key": "m0001/EXPERT/expected"},
        {"song": "", "difficulty": "HARD", "objective": "max", "key": "general/HARD/max"},
    ]


def test_objectives_once_each():
    assert len(parse_objectives("m0001:EXPERT,m0001:expert:EXPECTED")) == 1


@pytest.mark.parametrize("spec", ["", "m0001:NORMAL", "m0001:EXPERT:best"])
def test_objectives_refused(spec):
    with pytest.raises(SystemExit):
        parse_objectives(spec)


# ------------------------------------------------------------------ report

SONG = {"song": "m0001", "difficulty": "EXPERT", "objective": "expected", "key": "m0001/EXPERT/expected"}
GEN = {"song": "", "difficulty": "EXPERT", "objective": "expected", "key": "general/EXPERT/expected"}
FIRST = ["lead", ["a", "b", "c", "d", "e"]]


def _raw() -> dict:
    """One song (base 100, the common Power-Up worth 1) and In general (base 100, no Power-Up):
    a new card that plays as a member, a bloom of a card the base #1 plays, a new leader the
    board plan confirms."""
    sk, gk = SONG["key"], GEN["key"]
    variants = {
        "new:x": {
            "seed_changed": False,
            "power_up": 2,
            "objectives": {
                sk: {
                    "unchanged": [[0, 102.0], [1, 99.0]],
                    "best_swaps": [[105.0, 0, "M2", "lead", ["a", "x"]]],
                },
                gk: {
                    "unchanged": [[0, 100.5]],
                    "best_swaps": [],
                    "common_unchanged": [[0, 100.5]],
                    "common_swaps": [],
                },
            },
        },
        "bloom:a": {
            "seed_changed": False,
            "power_up": 1,
            "objectives": {
                sk: {"unchanged": [[0, 103.0]], "best_swaps": []},
                gk: {
                    "unchanged": [[0, 100.0]],
                    "best_swaps": [],
                    "common_unchanged": [[0, 100.0]],
                    "common_swaps": [],
                },
            },
        },
        "new:y": {
            "seed_changed": False,
            "power_up": 2,
            "objectives": {
                sk: {"unchanged": [[0, 101.0]], "best_swaps": [[108.0, 0, "L", "y", FIRST[1]]]},
                gk: {
                    "unchanged": [[0, 100.0]],
                    "best_swaps": [],
                    "common_unchanged": [[0, 100.0]],
                    "common_swaps": [],
                },
            },
        },
    }
    return {
        "difficulties": {
            "EXPERT": {
                "bases": {
                    sk: {"rows": [[*FIRST, 100.0]], "screen_values": [100.0, 98.0]},
                    gk: {
                        "rows": [[*FIRST, 100.0]],
                        "screen_values": [100.0],
                        "common_values": [100.0],
                        "common_head": [0],
                    },
                },
                "pu_control": {sk: 101.0, gk: 100.0},
                "power_up": 1,
                "power_up_with_one": 2,
                "variants": variants,
                "confirm": {sk: {"new:y": True}},
                "plan": {
                    "base": {sk: [["lead", FIRST[1], 110.0]]},
                    "cards": {sk: {"new:y": [["y", FIRST[1], 115.0], ["lead", FIRST[1], 111.0]]}},
                },
            }
        }
    }


def _evaluated() -> dict:
    collection = {"cards": {"a": {"level": 80, "bloom": 1}}}
    return report.evaluate(_raw(), [SONG, GEN], 0.001, collection)


def test_member_gain_split_into_power_up_connect_and_team():
    o = _evaluated()["objectives"][SONG["key"]]
    assert o["power_up_common_pct"] == pytest.approx(1.0)
    x = o["actions"]["new:x"]
    assert x["power_up_pct"] == pytest.approx(1.0)
    assert x["rest_pct"] == pytest.approx(1.0)  # 102 - 100 less the Power-Up
    assert x["team_pct"] == pytest.approx(3.0)  # 105 over the best unchanged 102
    assert (x["where"], x["slot"]) == (report.MEMBER, 3)
    assert x["team"] == ["lead", ["a", "x"]]
    assert x["gain_pct"] == pytest.approx(4.0)
    assert x["gain_with_power_up_pct"] == pytest.approx(5.0)
    assert x["connect_pct"] == pytest.approx(1.0)  # a new card's account part rests on Connect


def test_bloom_of_a_card_in_the_first_team_is_its_own_gain():
    o = _evaluated()["objectives"][SONG["key"]]
    a = o["actions"]["bloom:a"]
    assert a["where"] == report.FIRST_TEAM
    assert a["gain_pct"] == pytest.approx(3.0)
    assert a["power_up_pct"] == 0
    assert a["connect_pct"] == 0
    assert _evaluated()["actions"]["bloom:a"]["bloom"] == [1, 2]


def test_song_leader_gain_counts_through_the_board_plan():
    y = _evaluated()["objectives"][SONG["key"]]["actions"]["new:y"]
    assert y["where"] == report.LEADER
    assert y["leader"] == report.CONFIRMED
    assert y["plan"]["team_pct"] == pytest.approx(100 * 4 / 110)  # 115 over max(110, 111)
    assert y["gain_pct"] == pytest.approx(y["rest_pct"] + 100 * 4 / 110)
    assert y["leader_no_plan_pct"] == pytest.approx(7.0)


def test_in_general_gain_and_order():
    o = _evaluated()["objectives"][GEN["key"]]
    x = o["actions"]["new:x"]
    assert o["power_up_common_pct"] == 0
    assert x["where"] == report.CONNECT
    assert x["gain_pct"] == pytest.approx(0.5)
    assert [n for n, _ in report.ranked(o)][0] == "new:x"
    assert o["actions"]["bloom:a"]["where"] == report.NONE


def _row_overtaken(unchanged: list, swaps: list, leads: bool = False) -> dict:
    """One song, base 100: row 0 is FIRST, row 1 already plays the bloomed card `z` (as leader
    when `leads`). The bloom leaves row 0 at 100."""
    raw = _raw()
    d = raw["difficulties"]["EXPERT"]
    row1 = ["z", ["a", "b", "c", "d", "e"]] if leads else ["lead", ["a", "b", "c", "d", "z"]]
    d["bases"][SONG["key"]] = {"rows": [[*FIRST, 100.0], [*row1, 98.0]], "screen_values": [100.0, 98.0]}
    d["variants"] = {
        "bloom:z": {"power_up": 1, "objectives": {SONG["key"]: {"unchanged": unchanged, "best_swaps": swaps}}}
    }
    d["confirm"] = {}
    d["plan"] = {"base": {}, "cards": {}}
    return report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["bloom:z"]


def test_a_bloom_that_makes_another_base_row_the_best_gains_that_rise():
    """Row 1 plays the bloomed card and, re-scored with it, overtakes row 0 (100 -> 101): the bloom
    gains 1 %, whether that team is also among the swaps or only on the unchanged side."""
    swap = [101.0, 0, "M4", "lead", ["a", "b", "c", "d", "z"]]
    both = _row_overtaken([[0, 100.0], [1, 101.0]], [swap])
    swaps_only = _row_overtaken([[0, 100.0]], [swap])
    row_only = _row_overtaken([[0, 100.0], [1, 101.0]], [])
    for z in (both, swaps_only, row_only):
        assert z["gain_pct"] == pytest.approx(1.0)
        assert z["account_pct"] + z["team_pct"] == pytest.approx(1.0)  # once, not twice
        assert (z["where"], z["slot"], z["team"]) == (report.MEMBER, 5, ["lead", ["a", "b", "c", "d", "z"]])
    assert (both["from_base_row"], row_only["from_base_row"]) == (1, 2)


def test_a_base_row_the_bloomed_card_leads_still_needs_the_plan():
    z = _row_overtaken([[0, 100.0], [1, 103.0]], [], leads=True)
    assert z["leader"] == report.UNCHECKED
    assert z["gain_pct"] == 0
    assert z["leader_team"] == ["z", ["a", "b", "c", "d", "e"]]


@pytest.mark.parametrize("leader_first", [True, False])
def test_a_leader_the_plan_does_not_confirm_gives_way_to_the_best_member(leader_first):
    """Two swaps of 105 from row 0, the card as leader and as member 3: the unconfirmed leader does
    not hide the member, whichever the screen ranked first (account 102, Power-Up control 101)."""
    raw = _raw()
    leader = [105.0, 0, "L", "x", FIRST[1]]
    member = [105.0, 0, "M2", "lead", ["a", "b", "d", "e", "x"]]
    obj = raw["difficulties"]["EXPERT"]["variants"]["new:x"]["objectives"][SONG["key"]]
    obj["best_swaps"] = [leader, member] if leader_first else [member, leader]
    x = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:x"]
    assert x["gain_pct"] == pytest.approx(4.0)  # 1 of Connect and 3 of team (105 over 102)
    assert (x["where"], x["slot"], x["team"]) == (report.MEMBER, 3, member[3:])


def test_with_unlimited_materials_a_leader_counts_as_screened():
    """On the maxed base the screen scores every team on its best boards and the plan has nothing
    to confirm (`leader_plan` false): the leader of 108 counts, 1 of Connect and 7 of team over
    the 101 of row 0, with no plan asked."""
    raw = _raw()
    raw["leader_plan"] = False
    raw["difficulties"]["EXPERT"].pop("confirm", None)
    raw["difficulties"]["EXPERT"].pop("plan", None)
    y = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:y"]
    assert y["leader"] == report.UNLIMITED
    assert (y["where"], y["team"]) == (report.LEADER, ["y", FIRST[1]])
    assert y["gain_pct"] == pytest.approx(y["rest_pct"] + 7.0)
    raw["leader_plan"] = True  # the account's base: the same leader, unasked, does not count
    y = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:y"]
    assert y["leader"] == report.UNCHECKED and y["gain_pct"] == pytest.approx(y["rest_pct"])


def test_only_the_accounts_base_plans_its_leaders():
    engine = pytest.importorskip("upgrades.engine")
    assert engine.plan_assumptions("account").replan
    assert not engine.plan_assumptions("maxed").replan


def test_the_total_is_the_selected_teams_and_the_leaders_is_kept_apart():
    """A leader of 108 the plan does not confirm gives way to a member of 105: the total is the
    member team's (account 2 + team 3), the leader's own total kept apart."""
    raw = _raw()
    obj = raw["difficulties"]["EXPERT"]["variants"]["new:x"]["objectives"][SONG["key"]]
    obj["best_swaps"] = [[108.0, 0, "L", "x", FIRST[1]], [105.0, 0, "M2", "lead", ["a", "b", "d", "e", "x"]]]
    x = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:x"]
    assert x["where"] == report.MEMBER
    assert x["total_pct"] == pytest.approx(5.0)
    assert x["leader_total_pct"] == pytest.approx(8.0)


@pytest.mark.parametrize("fall", [[[0, 98.0], [1, 97.0]], [[0, 99.0]]])
def test_the_parts_never_add_up_to_more_than_the_score_reached(fall):
    """Every team without the card falls under the base (100) and a member team reaches 105: the
    gain is the 5 reached, not 105 over the fallen teams; the fall is the account part's, clipped."""
    raw = _raw()
    obj = raw["difficulties"]["EXPERT"]["variants"]["new:x"]["objectives"][SONG["key"]]
    obj["unchanged"] = fall
    obj["best_swaps"] = [[105.0, 0, "M2", "lead", ["a", "x"]]]
    x = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:x"]
    assert x["account_pct"] == 0.0 and x["power_up_pct"] == 0.0
    assert x["gain_with_power_up_pct"] == pytest.approx(5.0)
    assert x["total_pct"] == pytest.approx(5.0)


# ------------------------------------------------------------------ obtain


def test_odds_of_ten_pulls():
    p, mean = obtain.odds([(10, 100_000)])  # 1 % a pull
    assert p == pytest.approx(1 - 0.99**10)
    assert mean == pytest.approx(0.1)
    assert obtain.odds([(9, 0), (1, obtain.SCALE)]) == (1.0, 1.0)
    with pytest.raises(ValueError):
        obtain.odds([(1, obtain.SCALE + 1)])


def test_origin_prefers_a_featured_banner():
    orig = {
        "cards": {
            "c": [
                {"standard": True, "featured": False, "p_10": 0.01},
                {"standard": False, "featured": True, "p_10": 0.2},
            ],
            "s": [{"standard": True, "featured": False, "p_10": 0.01}],
        }
    }
    assert obtain.origin_of("c", orig)[0] == obtain.EVENT
    assert obtain.origin_of("s", orig)[0] == obtain.STANDARD_POOL
    assert obtain.origin_of("z", orig) == (obtain.CATALOGUE, None)


CHOSEN, OTHER, POOL, FOUR = (
    "card-1-5-uniq-1",
    "card-2-5-uniq-2",
    "card-3-5-uniq-3",
    "card-4-4-cmmn-0",
)


def _pick_banner(folder, chosen, *, table=True, snapshot=True):
    """A gacha sync at 100 s with one "Take your pick!" banner open: CHOSEN and OTHER to choose,
    `chosen` the player's choice or None."""
    select = {"selectable_card_ids": [CHOSEN, OTHER], "selectable_card_quantity": 1}
    if chosen:
        select["selected_card_ids"] = [chosen]
    listed = {"gacha_id": "g", "name": "Take your pick!", "type": 2, "card_select": select}
    window = {"gacha_id": "g", "name": "Take your pick!", "type": 2, "start_time": 1, "end_time": 900_000}
    (folder / "banners.jsonl").write_text(json.dumps({**window, "raw": listed}), encoding="utf-8")
    cards = [{"card_id": POOL, "ppm": 100_000}, {"card_id": OTHER, "ppm": 100_000}]
    if chosen:
        cards.append({"card_id": chosen, "ppm": 100_000, "is_rate_up": True})
    rest = (obtain.SCALE if chosen else 9_900_000) - 100_000 * len(cards)
    group = [
        {"ppm": 100_000 * len(cards), "cards": cards},
        {"ppm": rest, "cards": [{"card_id": FOUR, "ppm": rest}]},
    ]
    row = {"gacha_id": "g", "synced_at": 100, "card_select": {"normal": group, "fixed": group}}
    if not table:
        row = {"gacha_id": "another", "synced_at": 100, "normal": {"error": "x"}}
    (folder / "rates.jsonl").write_text(json.dumps(row), encoding="utf-8")
    if snapshot:
        (folder / "snapshots").mkdir()
        doc = {"list": {"gacha_groups": [{"gachas": [listed]}]}}
        (folder / "snapshots" / "100.json").write_text(json.dumps(doc), encoding="utf-8")
    return obtain.origins(folder, None)


@pytest.mark.parametrize(("table", "snapshot"), [(True, True), (False, True), (True, False)])
def test_a_pick_banner_with_no_choice_offers_its_cards_without_a_chance(tmp_path, table, snapshot):
    orig = _pick_banner(tmp_path, None, table=table, snapshot=snapshot)
    assert orig["banners"][0]["pickable"] == [CHOSEN, OTHER]
    for card in (CHOSEN, OTHER):
        origin, way = obtain.origin_of(card, orig)
        assert origin == obtain.PICK
        assert way["pick"] and not way["featured"] and way["p_10"] is None and way["end"] == 900
        assert len(orig["cards"][card]) == 1
    assert obtain.origin_of(POOL, orig) == (obtain.CATALOGUE, None)


def test_a_pick_banners_chance_is_its_present_choices(tmp_path):
    orig = _pick_banner(tmp_path, CHOSEN)
    origin, way = obtain.origin_of(CHOSEN, orig)
    assert origin == obtain.EVENT and way["p_10"] > 0 and not way["pick"]
    origin, way = obtain.origin_of(OTHER, orig)  # the table's chance is not the one once chosen
    assert origin == obtain.PICK and way["p_10"] is None
    assert obtain.origin_of(POOL, orig)[0] == obtain.OPEN_POOL


def test_a_card_to_choose_comes_before_the_standard_banner():
    std = {"standard": True, "featured": False, "pick": False, "p_10": 0.01}
    pick = {"standard": False, "featured": False, "pick": True, "p_10": None}
    orig = {"cards": {CHOSEN: [std, pick], OTHER: [std]}}
    assert obtain.origin_of(CHOSEN, orig) == (obtain.PICK, pick)
    catalogue = [{"id": c, "member": "m"} for c in (OTHER, POOL, CHOSEN)]
    assert obtain.new_cards(catalogue, set(), orig) == [CHOSEN, OTHER, POOL]


def test_a_bloom_takes_another_copy_or_a_bloom_stone():
    way = {"standard": True, "featured": False, "pick": False, "p_10": 0.01}
    orig = {"cards": {CHOSEN: [way]}}
    assert obtain.bloom_of(CHOSEN, orig) == {"copy": way, "stone": True}
    assert obtain.bloom_of(OTHER, orig) == {"copy": None, "stone": True}  # on no open banner
    assert obtain.bloom_of(FOUR, orig) == {"copy": None, "stone": False}


# ------------------------------------------------------------------ cache


def test_collection_document_drops_trial_and_unowned():
    raw = {"cards": {"a": {"level": 1}, "z": {"level": 1}}, "trial": ["z"], "player": {"level": 3}}
    doc = cache.collection_document(raw, {"a"})
    assert doc == {"cards": {"a": {"level": 1}}, "trial": [], "player": {"level": 3}}
    assert raw["trial"] == ["z"]  # the input is not changed


def _repo(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "data" / "owned.json").write_text(json.dumps({"owned": ["a"]}))
    (tmp_path / "state" / "collection.json").write_text(
        json.dumps({"cards": {"a": {"level": 1}}, "trial": []})
    )
    (tmp_path / "config.json").write_text("{}")
    return tmp_path


def test_key_follows_inputs_not_trial_cards(tmp_path):
    repo = _repo(tmp_path)
    objs = parse_objectives("general")
    settings = cache.request_settings()
    k = cache.key(objs, settings, repo)
    assert cache.key(objs, settings, repo) == k
    # a trial card ("Try as owned") is not the account
    (repo / "state" / "collection.json").write_text(
        json.dumps({"cards": {"a": {"level": 1}, "t": {"level": 9}}, "trial": ["t"]})
    )
    assert cache.key(objs, settings, repo) == k
    (repo / "config.json").write_text('{"x": 1}')
    k2 = cache.key(objs, settings, repo)
    assert k2 != k
    assert cache.key(parse_objectives("general:HARD"), settings, repo) != k2
    assert cache.key(objs, cache.request_settings(plan=False), repo) != k2


def test_results_kept_newest_first_and_bounded(tmp_path):
    repo = _repo(tmp_path)
    past = time.time() - 1000  # each one older than the next, all older than a new write
    for i in range(cache.KEEP + 2):
        path = cache.write(f"k{i}", {"key": f"k{i}"}, repo)
        os.utime(path, (past + i, past + i))
    held = sorted(p.stem for p in cache.folder(repo).glob("*.json"))
    assert len(held) == cache.KEEP
    assert cache.read("k0", repo) is None
    assert cache.read(f"k{cache.KEEP + 1}", repo) == {"key": f"k{cache.KEEP + 1}"}
    assert cache.latest(repo) == {"key": f"k{cache.KEEP + 1}"}
    assert not list(cache.folder(repo).glob(".*.tmp"))


def test_code_digest_is_stable():
    assert cache.code_digest() == cache.code_digest()
    assert len(cache.code_digest()) == 64


# ------------------------------------------------------------------ the cancel watcher

WATCHED_CHILD = """
import multiprocessing, sys, threading, time
sys.path.insert(0, sys.argv[1])
from upgrades.run import stdin_cancel

def double(x):
    return 2 * x

if __name__ == "__main__":
    cancel = threading.Event()
    stdin_cancel(cancel)
    time.sleep(0.5)  # the watcher is reading stdin when the workers start
    with multiprocessing.get_context("spawn").Pool(2) as pool:  # as the engine starts its own
        print("pool", pool.map_async(double, range(4)).get(timeout=30), flush=True)
    print("cancelled", cancel.wait(30), flush=True)
"""


@pytest.mark.parametrize("ending", ["cancel", "eof"])
def test_cancel_watcher_leaves_the_pool_free(tmp_path, ending):
    """The watcher reads stdin while the engine's pool starts its workers: they start (a pending
    read on the pipe would stall them), and "cancel" or the parent closing stdin sets the event."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    script = tmp_path / "child.py"
    script.write_text(WATCHED_CHILD, encoding="utf-8")
    tools = str(Path(__file__).resolve().parents[1])
    proc = subprocess.Popen(
        [sys.executable, "-u", str(script), tools],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None and proc.stdin is not None
    first = proc.stdout.readline()
    if ending == "cancel":
        proc.stdin.write("cancel\n")
        proc.stdin.flush()
    try:
        rest, _ = proc.communicate(timeout=60)  # closes stdin: the whole of the "eof" case
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    assert first.strip() == "pool [0, 2, 4, 6]"
    assert rest.strip() == "cancelled True"


# ------------------------------------------------------------------ what a run must not get wrong


def _catalogue_repo(tmp_path):
    """A checkout with the tracked catalogue, nothing owned: one 5-star moved to the extension
    (`cards_next.json`, with its ladder rows) and another base 5-star malformed (the loader
    drops it)."""
    from hbuilder import paths  # noqa: PLC0415

    src = json.loads((cache.REPO / "data" / "cards.json").read_bytes())
    fives = [c for c in src["cards"] if "-5-" in c["id"]]
    moved, bad = fives[0], fives[1]

    def rows(rec):
        return {k: {"1": v, "2": v} for k, v in rec["skills"].items() if v}

    base = [dict(c, stats=None) if c["id"] == bad["id"] else c for c in src["cards"] if c is not moved]
    (tmp_path / "data").mkdir()
    dumps = tmp_path / paths.DUMPS_REL
    dumps.mkdir(parents=True)
    (tmp_path / "data" / "cards.json").write_text(json.dumps(dict(src, cards=base)))
    (tmp_path / "data" / "cards_next.json").write_text(json.dumps(dict(src, cards=[moved])))
    (tmp_path / "data" / "owned.json").write_text(json.dumps({"owned": []}))
    ladder = {c["id"]: rows(c) for c in base}
    (dumps / "skill_ladder.json").write_text(json.dumps({"schema_version": 1, "cards": ladder}))
    nxt = {"schema_version": 1, "cards": {moved["id"]: rows(moved)}}
    (dumps / "skill_ladder_next.json").write_text(json.dumps(nxt))
    return tmp_path, moved["id"], bad["id"]


def test_new_cards_are_those_of_the_catalogue_the_engine_scores(tmp_path):
    """A 5-star the catalogue's extension adds is a new card; a base record the loader refuses
    is not (it would even be the Power-Up control as the first one)."""
    repo, moved, bad = _catalogue_repo(tmp_path)
    got = cache.new_cards(repo)
    assert moved in got
    assert bad not in got


def test_the_key_is_of_the_collection_the_engine_copied(tmp_path):
    """The collection edited right after the engine copied it: the run's key is the copy's (the
    request's), and the end check sees the checkout no longer matches it."""
    from upgrades import run  # noqa: PLC0415

    repo = _repo(tmp_path)
    objs, settings = parse_objectives("general"), cache.request_settings()
    requested = cache.key(objs, settings, repo)
    work = tmp_path / "work"
    work.mkdir()
    state, copied = run.private_state(work, repo)
    (repo / "state" / "collection.json").write_text(json.dumps({"cards": {"a": {"level": 2}}, "trial": []}))
    assert json.loads((state / "collection.json").read_bytes())["cards"]["a"] == {"level": 1}
    assert cache.key(objs, settings, repo, collection=copied) == requested
    assert cache.key(objs, settings, repo) != requested


def test_a_failed_card_keeps_its_name_and_the_other_cards_stand():
    raw = _raw()
    raw["difficulties"]["EXPERT"]["variants"]["new:y"] = {"error": "failure"}
    ev = report.evaluate(raw, [SONG, GEN], 0.001, {"cards": {}})
    o = ev["objectives"][SONG["key"]]
    assert o["actions"]["new:y"] == {"error": "failure", "kind": "new", "card": "y"}
    assert o["actions"]["new:x"]["gain_pct"] == pytest.approx(4.0)
    assert [n for n, _ in report.ranked(o)] == ["new:x", "bloom:a"]


def _leader_below_threshold() -> dict:
    """Base 100, control 101, row 0 unchanged 101.06, the card as leader
    101.12, the materials plan not asked (the team part, 0.06 %, is below the threshold)."""
    raw = _raw()
    d = raw["difficulties"]["EXPERT"]
    d["variants"] = {
        "new:z": {
            "seed_changed": False,
            "power_up": 2,
            "objectives": {
                SONG["key"]: {"unchanged": [[0, 101.06]], "best_swaps": [[101.12, 0, "L", "z", FIRST[1]]]}
            },
        }
    }
    d["confirm"] = {}
    d["plan"] = {"base": {}, "cards": {}}
    return report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:z"]


def test_a_song_leader_counts_only_through_the_plan_below_the_threshold_too():
    z = _leader_below_threshold()
    assert z["gain_pct"] == pytest.approx(0.06)  # the account part only, not 0.12
    assert z["leader"] == report.UNCHECKED
    assert z["leader_no_plan_pct"] == pytest.approx(0.12)
    # the figure is the account's: the proposed leader team is kept apart from it
    assert z["where"] == report.CONNECT
    assert z["team"] is None
    assert z["leader_team"] == ["z", FIRST[1]]


def test_a_leader_the_plan_does_not_confirm_shows_where_its_figure_comes_from():
    raw = _raw()
    plan = raw["difficulties"]["EXPERT"]["plan"]
    plan["cards"][SONG["key"]]["new:y"] = [["y", FIRST[1], 110.5], ["lead", FIRST[1], 111.0]]
    y = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:y"]
    assert y["leader"] == report.NOT_CONFIRMED
    assert y["gain_pct"] == pytest.approx(y["rest_pct"])
    assert y["where"] != report.LEADER
    assert y["team"] is None and y["leader_team"] == ["y", FIRST[1]]


def test_a_plan_without_the_unchanged_figure_confirms_nothing():
    """The plan answers the card's team but not the team without it: no comparison with the
    base alone; the leader gain is not confirmed."""
    raw = _raw()
    plan = raw["difficulties"]["EXPERT"]["plan"]
    plan["cards"][SONG["key"]]["new:y"] = [["y", FIRST[1], 115.0], ["lead", FIRST[1], None]]
    y = report.evaluate(raw, [SONG], 0.001, {"cards": {}})["objectives"][SONG["key"]]["actions"]["new:y"]
    assert "error" in y["plan"]
    assert y["leader"] == report.NOT_CONFIRMED
    assert y["gain_pct"] == pytest.approx(y["rest_pct"])


def test_every_failure_is_a_warning_the_plans_per_card_too():
    from upgrades import run  # noqa: PLC0415

    raw = _raw()
    d = raw["difficulties"]["EXPERT"]
    d["variants"]["new:x"] = {"error": "boom"}
    d["plan"]["cards"]["errors"] = {"new:y": "RuntimeError: no plan"}
    got = run.warnings_of(raw)
    assert "EXPERT new:x: boom" in got
    assert "EXPERT plan new:y: RuntimeError: no plan" in got


def test_the_key_follows_the_price_sources_and_the_code_it_runs(tmp_path):
    repo = _repo(tmp_path)
    objs, settings = parse_objectives("general"), cache.request_settings()
    k = cache.key(objs, settings, repo)
    index = repo / cache.DUMPS_REL / "master_index.json"
    index.parent.mkdir(parents=True)
    index.write_text("{}")
    assert cache.key(objs, settings, repo) != k
    files = {p.relative_to(cache.REPO).as_posix() for p in cache.code_files()}
    for rel in (
        "src/hbuilder/domain/collection.py",
        "src/hbuilder/VERSION",
        "tools/web/ondemand.py",
        "tools/refresh/tree_optimise.py",
        "tools/upgrades/engine.py",
        "tools/web/kernel/notewalk.c",
        "tools/web/joint_plan.py",
    ):
        assert rel in files, rel
    assert not any("/test_" in f for f in files)


TREE_CHILD = """
import multiprocessing, os, sys, time
sys.path.insert(0, sys.argv[1])
from upgrades import run

def busy(_):
    # a worker in the middle of a long piece of work: an idle one ends by itself on its parent's
    # closed pipe, a busy one does not
    print(os.getpid(), flush=True)
    time.sleep(120)

if __name__ == "__main__":
    run.die_with_this_process()
    pool = multiprocessing.Pool(2)
    pool.map_async(busy, range(2), chunksize=1)
    time.sleep(120)
"""


def _alive(pid: int) -> bool:
    import subprocess  # noqa: PLC0415

    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout.decode(
        "ascii", "replace"
    )
    return str(pid) in out


@pytest.mark.skipif(os.name != "nt", reason="the engine's process group is a Windows job object")
def test_the_engines_workers_end_with_it(tmp_path):
    """The engine ended from outside (the app killed, a cancel past its grace): its pool's
    workers end with it, not left running."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    script = tmp_path / "tree.py"
    script.write_text(TREE_CHILD, encoding="utf-8")
    # the interpreter itself, as the app runs it: a venv's launcher would hold the tree in a job
    # of its own and hide what the engine does
    python = getattr(sys, "_base_executable", sys.executable)
    proc = subprocess.Popen(
        [python, "-u", str(script), str(Path(__file__).resolve().parents[1])],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    workers = [int(proc.stdout.readline()) for _ in range(2)]
    assert all(_alive(p) for p in workers)
    proc.kill()
    proc.wait(30)
    deadline = time.time() + 20
    while time.time() < deadline and any(_alive(p) for p in workers):
        time.sleep(0.5)
    assert not any(_alive(p) for p in workers)


ORPHAN_CHILD = """
import sys, threading, time
sys.path.insert(0, sys.argv[1])
from upgrades import run

run.PARENT_GONE_GRACE_S = 1.0
cancel = threading.Event()
run.stdin_cancel(cancel)
print("ready", flush=True)
time.sleep(60)  # an engine that does not stop on the flag
"""


@pytest.mark.parametrize("asked", [False, True])
def test_an_engine_whose_parent_is_gone_ends_by_itself(tmp_path, asked):
    """Its stdin closed (the server ended), with or without a "cancel" line first (a Cancel and
    then the app closed, the server's own deadline gone with it), and the run not stopping: it
    ends after its grace."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    script = tmp_path / "orphan.py"
    script.write_text(ORPHAN_CHILD, encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-u", str(script), str(Path(__file__).resolve().parents[1])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None and proc.stdin is not None
    assert proc.stdout.readline().strip() == "ready"
    if asked:
        proc.stdin.write("cancel\n")
        proc.stdin.flush()
    proc.stdin.close()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise
    assert proc.returncode == 2
