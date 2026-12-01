"""POST /api/sandbox (sandbox_view.py) and GET /api/decks: one team's figures at a chosen
or best slot order, across songs, its proc ranking, and the account's saved decks.

Uses the `maxed` basis and SKIPS on the endpoint's own 503 when the gitignored dumps are
absent, as test_compare_route.py does. Writes nothing (tools/web/test_no_writes.py walks
this file too).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

_MEMBERS = [
    "card-04001-5-uniq-0042-00",
    "card-00032-5-uniq-0026-00",
    "card-04003-5-uniq-0044-00",
    "card-00007-5-uniq-0008-00",
    "card-00006-5-uniq-0007-00",
]
_TEAM = ["card-04001-5-uniq-0042-00", *_MEMBERS]
_SONG = "m0334"
# two songs (levels 30..30 within a cap of 30): enough to choose one order across songs
_FEW_SONGS = {"max_level": 30, "min_level": 30}


def _post(url: str, obj: dict) -> tuple[int, dict]:
    data = json.dumps(obj).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _get(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _sandbox(web_base, mode="song", **kw) -> dict:
    body = {
        "mode": mode,
        "team": _TEAM,
        "song": _SONG,
        "basis": "maxed",
        "platform": "mobile",
        "uptime_model": "finite",
    }
    body.update(kw)
    status, doc = _post(web_base + "/api/sandbox", body)
    if status == 503:
        pytest.skip(f"dumps absent: {doc.get('error')}")
    assert status == 200, doc
    return doc


def _status(web_base, **kw) -> tuple[int, dict]:
    body = {"mode": "song", "team": _TEAM, "song": _SONG, "basis": "maxed", **kw}
    return _post(web_base + "/api/sandbox", body)


@pytest.fixture(scope="module")
def followed(web_base):
    return _sandbox(web_base, follow="song")


def _every_window(doc: dict, state: str) -> list[dict]:
    return [
        {"card": lane["card_id"], "window": n, "state": state}
        for lane in doc["timeline"]["lanes"]
        for n in range(1, len(lane["active"]) + 1)
    ]


# -- song mode ----------------------------------------------------------------
def test_following_this_songs_best_matches_compare(web_base, followed):
    status, cmp = _post(
        web_base + "/api/compare",
        {
            "teams": [_TEAM, _TEAM],
            "song": _SONG,
            "basis": "maxed",
            "board": "captured",
            "platform": "mobile",
            "uptime_model": "finite",
        },
    )
    assert status == 200, cmp
    score = cmp["teams"][0]["score"]
    assert followed["order"] == score["member_order"] == followed["best"]["order"]
    assert followed["expected"] == score["song_est"] == followed["best"]["expected"]
    assert followed["max"] == score["song_max"]
    assert followed["unit_score"]["panel"]["unit_score"] == cmp["teams"][0]["panel"]["unit_score"]


def test_the_best_order_given_explicitly_scores_as_following_it(web_base, followed):
    doc = _sandbox(web_base, order=followed["best"]["order"])
    assert doc["expected"] == followed["expected"]
    assert doc["order"] == followed["best"]["order"]


def test_a_worse_order_scores_lower_and_as_its_ladder_entry(web_base, followed):
    worst = followed["ladder"][-1]
    doc = _sandbox(web_base, order=worst["order"])
    assert doc["expected"] < followed["expected"]
    assert doc["expected"] == worst["total"]
    assert doc["rank"] == worst["rank"] and doc["gap"] == worst["gap"] > 0


def test_the_ladder_has_every_order_ranked(followed):
    ladder = followed["ladder"]
    assert len(ladder) == 120
    assert [e["rank"] for e in ladder] == list(range(1, 121))
    totals = [e["total"] for e in ladder]
    assert totals == sorted(totals, reverse=True)
    assert all(e["gap"] == totals[0] - e["total"] for e in ladder)
    mine = next(e for e in ladder if e["order"] == followed["order"])
    assert (followed["rank"], followed["gap"]) == (mine["rank"], mine["gap"]) == (1, 0)
    # a group holds orders within 0.1 % of its top
    for e in ladder:
        top = next(x for x in ladder if x["group"] == e["group"])
        assert e["total"] >= top["total"] * 0.999


def test_floor_expected_max_are_in_order(followed):
    assert followed["floor"] < followed["expected"] < followed["max"]
    assert followed["unit_score"]["panel"]["overall_power"] > 0
    assert "pins" not in followed


def test_every_window_pinned_to_fire_is_max_and_to_miss_is_floor(web_base, followed):
    fire = _sandbox(web_base, follow="song", pins=_every_window(followed, "fire"))
    assert fire["pins"]["mean"] == fire["max"] == followed["max"]
    assert fire["pins"]["percentile"] == 100
    miss = _sandbox(web_base, follow="song", pins=_every_window(followed, "miss"))
    assert miss["pins"]["mean"] == miss["floor"] == followed["floor"]
    assert miss["pins"]["dropped"] == []
    assert miss["pins"]["distribution"]["mean"] == miss["pins"]["mean"]
    assert miss["pins"]["normal"]["expected_total"] == followed["expected"]


def test_a_pin_past_the_cards_windows_is_dropped_and_the_others_apply(web_base, followed):
    lane = followed["timeline"]["lanes"][0]
    count = len(lane["active"])
    pins = [
        {"card": lane["card_id"], "window": count + 2, "state": "fire"},
        {"card": "card-00001-5-uniq-0001-00", "window": 1, "state": "fire"},
        {"card": lane["card_id"], "window": 1, "state": "miss"},
    ]
    doc = _sandbox(web_base, follow="song", pins=pins)
    dropped = {(p["card"], p["window"]) for p in doc["pins"]["dropped"]}
    assert dropped == {(lane["card_id"], count + 2), ("card-00001-5-uniq-0001-00", 1)}
    applied = doc["pins"]["applied"]
    assert [(p["card"], p["window"], p["start"]) for p in applied] == [
        (lane["card_id"], 1, lane["active"][0]["start"])
    ]
    assert doc["pins"]["mean"] < doc["expected"]


def test_an_unowned_card_at_level_one_scores_below_the_same_card_maxed(web_base, followed):
    weak = [None, {"level": 1, "bloom": 0, "sp": 0}, None, None, None, None]
    doc = _sandbox(web_base, follow="song", overrides=weak)
    assert doc["best"]["expected"] < followed["best"]["expected"]


# -- across mode --------------------------------------------------------------
def test_across_ignores_pins(web_base, followed):
    plain = _sandbox(web_base, "across", follow="song", **_FEW_SONGS)
    pinned = _sandbox(web_base, "across", follow="song", pins=_every_window(followed, "miss"), **_FEW_SONGS)
    assert plain["mean"] == pinned["mean"]
    assert plain["order"] == followed["order"]
    assert len(plain["songs"]) == 2
    assert plain["mean"] == sum(s["expected"] for s in plain["songs"]) / 2


def test_across_following_all_songs_plays_the_best_common_order(web_base, followed):
    doc = _sandbox(web_base, "across", follow="all", **_FEW_SONGS)
    best = doc["best_order"]
    assert doc["order"] == best["order"]
    assert doc["mean"] == best["mean"]
    assert all(s["cost"] >= 0 for s in best["songs"])
    # no other order beats it: the followed song's best order, played on every song
    other = _sandbox(web_base, "across", order=followed["order"], **_FEW_SONGS)
    assert other["mean"] <= doc["mean"]
    assert other["best_order"] == best


# -- rank mode ----------------------------------------------------------------
def test_rank_lists_every_active_window_by_its_cost(web_base, followed):
    doc = _sandbox(web_base, "rank", follow="song")
    windows = sum(len(lane["active"]) for lane in followed["timeline"]["lanes"])
    rows = doc["rows"]
    assert len(rows) == windows
    costs = [r["cost"] for r in rows]
    assert costs == sorted(costs, reverse=True)
    assert costs[0] > 0
    assert {"card", "window", "start", "chance", "fire", "miss", "cost"} <= set(rows[0])


# -- refusals -----------------------------------------------------------------
def test_a_bad_order_is_refused(web_base):
    status, doc = _status(web_base, order=_MEMBERS[:4])
    if status == 503:
        pytest.skip(doc.get("error"))
    assert status == 400 and "order" in doc["error"]
    status, doc = _status(web_base, order=[*_MEMBERS[:4], "card-00001-5-uniq-0001-00"])
    assert status == 400 and "order" in doc["error"]


def test_an_unknown_card_and_a_malformed_pin_are_refused(web_base):
    status, doc = _status(web_base, team=[*_TEAM[:5], "card-99999-5-uniq-9999-00"])
    if status == 503:
        pytest.skip(doc.get("error"))
    assert status == 400 and "unknown card" in doc["error"]
    status, doc = _status(web_base, pins=[{"card": _MEMBERS[0], "window": 1, "state": "maybe"}])
    assert status == 400 and "pin" in doc["error"]
    status, doc = _status(web_base, pins=[{"card": _MEMBERS[0], "window": 1.5, "state": "fire"}])
    assert status == 400 and "pin" in doc["error"]


# -- the saved decks ----------------------------------------------------------
def test_decks_carry_five_members_and_a_leader_or_the_marker(web_base):
    status, doc = _get(web_base + "/api/decks")
    assert status == 200
    if not doc.get("available"):
        pytest.skip(doc.get("reason"))
    decks = doc["decks"]
    assert decks
    keys = [(d["holomem"], d["number"]) for d in decks]
    assert keys == sorted(keys)
    for d in decks:
        assert len(d["members"]) == 5
        assert d["leader"] or d["leader_note"] == "Outfit not found"
