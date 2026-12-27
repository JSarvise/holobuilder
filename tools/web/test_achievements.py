"""The Achievements page: Holomem Rank from EXP, every tier's state, the Lives to the next
rank, the units' rank totals, the old snapshot format, and `GET /api/achievements`.

Synthetic master rows and a synthetic snapshot (two made-up holomems), served through
monkeypatched readers: no account data and no file written.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pytest
from hbweb import achievements as ach
from hbweb import config

ACH = ach.ACHIEVEMENT_CATEGORY


def _mission(mid, chr_id, kind, *, t1=None, t2=None, order=0):
    d = {
        "id": mid,
        "categoryType": ACH,
        "type": ach.TYPE_PREFIX + kind.upper(),
        "descriptionLangId": f"la-{mid}",
        "order": order,
    }
    if chr_id:
        d["characterId"] = chr_id
    if t1:
        d["targetIds1"] = [t1]
    if t2:
        d["targetIds2"] = [t2]
    return {"id": mid, "data": d}


def _tiers(mid, rows):
    out = []
    for th, e, *stones in rows:
        d = {"missionId": mid, "threshold": str(th)}
        if e:
            d["rewardCharacterExpQuantity"] = str(e)
        if stones:
            d["rewards"] = [{"resourceType": ach.STONE, "quantity": str(stones[0])}]
        out.append({"mission_id": mid, "threshold": th, "data": d})
    return out


A, B = "chr-90001", "chr-90002"
PLAY, SONG, CLEAR20, CLEAR30 = (f"m-{A}-play", f"m-{A}-song", f"m-{A}-clear20", f"m-{A}-clear30")
CARDS, BOARD, UNIT = f"m-{A}-cards", f"m-{A}-board", "m-unit-grp-x"
B_PLAY = f"m-{B}-play"


def tables():
    missions = [
        _mission(PLAY, A, "increment_live_play_count", order=1),
        _mission(SONG, A, "increment_live_play_count", t1="s001", order=2),
        _mission(CLEAR20, A, "increment_live_clear_count", t2="20", order=3),
        _mission(CLEAR30, A, "increment_live_clear_count", t2="30", order=4),
        _mission(CARDS, A, "absolute_card_get_unique_count", order=5),
        _mission(BOARD, A, "absolute_skill_tree_release_count", order=6),
        _mission(B_PLAY, B, "increment_live_play_count", order=1),
        _mission(UNIT, None, "absolute_character_level_sum", t1="grp-x"),
        # not an achievement: ignored
        {"id": "m-daily", "data": {"id": "m-daily", "categoryType": "x", "characterId": A}},
    ]
    progress = (
        _tiers(PLAY, [(1, 1), (5, 1), (10, 1)])
        + _tiers(SONG, [(1, 1), (3, 1)])
        + _tiers(CLEAR20, [(1, 1)])
        + _tiers(CLEAR30, [(1, 1)])
        + _tiers(CARDS, [(1, 1), (2, 1), (3, 1)])
        + _tiers(BOARD, [(1, 1), (3, 1), (5, 1)])
        + _tiers(B_PLAY, [(1, 1), (2, 1)])
        + _tiers(UNIT, [(3, 0, 20), (6, 0, 50)])
    )
    # cumulative EXP 0/2/4/7, board points granted 0/1/2/3 -> 1, 3, 6 in total
    levels = [
        {"data": {"groupId": "g", "level": lv, "exp": e, "skillTreePointQuantity": p}}
        for lv, e, p in ((1, 0, 0), (2, 2, 1), (3, 4, 2), (4, 7, 3))
    ]
    chars = [
        {
            "id": A,
            "data": {
                "id": A,
                "shortNameEng": "Alpha",
                "characterLevelGroupId": "g",
                "color1": "112233",
                "order": 2,
            },
        },
        {"id": B, "data": {"id": B, "shortNameEng": "Beta", "characterLevelGroupId": "g", "order": 1}},
    ]
    return {
        "Mission": missions,
        "MissionProgress": progress,
        "CharacterLevel": levels,
        "Character": chars,
        "LangMission_Eng": [{"id": f"la-{PLAY}", "data": {"text": "As the Leader, play {0} Live"}}],
        "CharacterGrouping": [
            {"id": "grp-x", "data": {"nameLangId": "la-grp-x", "characterIds": [A, B, "chr-unowned"]}}
        ],
        "LangCharacterGrouping_Eng": [{"id": "la-grp-x", "data": {"text": "Unit X"}}],
        "Music": [{"id": "s001", "data": {"titleLangId": "la-s001"}}],
        "LangMusic_Eng": [{"id": "la-s001", "data": {"text": "Song One"}}],
        "MusicDifficulty": [{"data": {"musicId": "s001", "difficultyLevel": lv}} for lv in (10, 25)],
        # Alpha has two cards in the game: the third unique-card tier is blocked
        "Card": [{"data": {"characterId": A}}, {"data": {"characterId": A}}],
        # four nodes costing 0, 1, 1, 5 points
        "SkillTreeNode": [
            {"data": {"groupId": g, "consumptionSkillTreePointQuantity": c}}
            for g, c in (("S", 0), ("N1", 1), ("N2", 1), ("N3", 5))
        ],
    }


def snapshot():
    return {
        "characters": [{"character_id": A, "exp": 5}, {"character_id": B, "exp": 2}],
        "missions": [
            # plays 1 and 5 reached; 5 not yet claimed
            {"mission_id": PLAY, "progress": 5, "reward_received_thresholds": [1]},
            {"mission_id": SONG, "progress": 1, "reward_received_thresholds": [1]},
            {"mission_id": CARDS, "progress": 2, "reward_received_thresholds": [1, 2]},
            # the old format: packed varints kept as text (1 and 2)
            {"mission_id": B_PLAY, "progress": 2, "reward_received_thresholds": "\x01\x02"},
        ],
    }


def holo(out, chr_id):
    return next(h for h in out["holomems"] if h["id"] == chr_id)


def states(h, mid):
    a = next(a for a in h["achievements"] if a["id"] == mid)
    return [t["state"] for t in a["tiers"]]


def test_rank_and_exp_follow_character_level():
    lv = ach.Levels(r["data"] for r in tables()["CharacterLevel"])
    assert [lv.rank(e) for e in (0, 1, 2, 3, 4, 6, 7, 99)] == [1, 1, 2, 2, 3, 3, 4, 4]
    assert lv.exp_at(3) == 4 and lv.exp_at(5) is None
    assert lv.points == {1: 0, 2: 1, 3: 3, 4: 6}

    out = ach.build(snapshot(), tables())
    a = holo(out, A)
    assert (a["rank"], a["exp"], a["rank_exp"], a["next_exp"], a["points_next"]) == (3, 5, 4, 7, 3)
    assert holo(out, B)["rank"] == 2
    assert [h["id"] for h in out["holomems"]] == [B, A]  # the game's order
    assert out["rank_total"] == 5


def test_tier_states_done_claim_open_blocked():
    a = holo(ach.build(snapshot(), tables()), A)
    assert states(a, PLAY) == ["done", "claim", "open"]
    assert states(a, SONG) == ["done", "open"]
    assert states(a, CARDS) == ["done", "done", "blocked"]  # only two cards exist
    assert states(a, CLEAR20) == ["open"]
    assert a["claim"] == 1
    assert a["blocked_exp"] >= 2
    texts = {x["id"]: x["text"] for x in a["achievements"]}
    assert texts[PLAY] == "As the Leader, play {0} Live"


def test_board_tiers_need_the_points_of_a_reachable_rank():
    # Everything else reachable gives EXP 1+1+1 (plays) + 1+1 (song) + 1+1 (clears) + 1+1
    # (cards) = 9 -> rank 4 = 6 points -> nodes 0+1+1 = 3 fit, the 5-point one does not.
    a = holo(ach.build(snapshot(), tables()), A)
    assert states(a, BOARD) == ["open", "open", "blocked"]
    assert a["ceiling_rank"] == 4


def test_lives_to_the_next_rank_with_and_without_the_clear():
    a = holo(ach.build(snapshot(), tables()), A)
    # needs 2 EXP, one of them the fifth play's reward, to claim. Cleared at Lv 25 the first
    # Live completes the Lv 20 clear (never the Lv 30); plays alone wait for the song's third.
    assert a["song"] == "Song One" and a["song_lv"] == 25
    assert a["lives"] == 1 and a["lives_need_clear"] is True
    assert a["claim_exp"] == 1
    snap = snapshot()
    snap["missions"].append({"mission_id": CLEAR20, "progress": 1, "reward_received_thresholds": [1]})
    b = holo(ach.build(snap, tables()), A)
    assert b["lives"] == 2 and b["lives_need_clear"] is False
    # nothing to claim: the second EXP takes the plays to the song's third
    snap["missions"][0]["reward_received_thresholds"] = [1, 5]
    c = holo(ach.build(snap, tables()), A)
    assert c["claim_exp"] == 0 and c["lives"] == 5


def test_claiming_alone_can_reach_the_next_rank():
    """6 EXP, the next rank at 7, a +1 tier to claim: claim, no Live."""
    snap = snapshot()
    snap["characters"][0]["exp"] = 6
    a = holo(ach.build(snap, tables()), A)
    assert a["lives"] == 0 and a["lives_need_clear"] is False
    assert (a["exp"], a["next_exp"], a["claim_exp"]) == (6, 7, 1)


def test_a_snapshot_without_achievement_progress_shows_only_what_characters_say():
    """A snapshot written before the refresh read achievements has no `missions`: rank, EXP and
    units are known, which tiers are done or to claim and the Lives are not."""
    snap = snapshot()
    del snap["missions"]
    out = ach.build(snap, tables())
    assert out["done"] is None and out["claim"] is None
    assert out["progress_known"] is False
    assert out["rank_total"] == 5 and out["units"][0]["sum"] == 5
    a = holo(out, A)
    assert (a["rank"], a["exp"], a["done"], a["claim"], a["lives"]) == (3, 5, None, None, None)
    assert {t["state"] for x in a["achievements"] for t in x["tiers"]} <= {"unknown", "blocked"}
    assert states(a, CARDS) == ["unknown", "unknown", "blocked"]
    # an empty list is a read: nothing done
    snap["missions"] = []
    out = ach.build(snap, tables())
    assert out["progress_known"] is True and out["done"] == 0 and out["claim"] == 0


def test_old_thresholds_in_several_segments():
    """A packed field may come in several segments: bytes 2a 01 01 2a 01 05 are two segments
    of field 5, which the old refresh kept as two strings."""
    assert ach.received_thresholds(["\x01", "\x05"]) == [1, 5]
    assert ach.received_thresholds(["\x01", "\n\x14�"]) is None
    assert ach.received_thresholds([1, "\x05"]) == [1, 5]
    snap = snapshot()
    snap["missions"][0]["reward_received_thresholds"] = ["\x01", "\x05"]
    a = holo(ach.build(snap, tables()), A)
    assert states(a, PLAY) == ["done", "done", "open"]


def test_a_reached_tier_whose_claim_is_unknown_is_not_counted_as_done():
    snap = snapshot()
    snap["missions"][0]["reward_received_thresholds"] = "\x01�"
    out = ach.build(snap, tables())
    a = holo(out, A)
    assert states(a, PLAY) == ["unknown", "unknown", "open"]
    assert (a["done"], a["claim"], a["unknown"]) == (3, 0, 2)
    # another row has one to claim: the page knows the minimum, not the total
    snap["missions"][1]["reward_received_thresholds"] = []
    out = ach.build(snap, tables())
    assert out["claim"] == 1 and out["claims_unknown"] == 1 and out["unknown"] == 2


def test_units_sum_owned_ranks_and_name_the_next_reward():
    out = ach.build(snapshot(), tables())
    (u,) = out["units"]
    assert (u["name"], u["sum"], u["next"], u["gap"], u["gems"]) == ("Unit X", 5, 6, 1, 50)
    assert u["members"] == [A, B]


def test_received_thresholds_reads_both_snapshot_formats():
    assert ach.received_thresholds([1, 300, 2000000]) == [1, 300, 2000000]
    assert ach.received_thresholds(None) == []
    assert ach.received_thresholds("\x01\x02\x03") == [1, 2, 3]
    # 300 = 0xAC 0x02 was replaced by the old decoder; 1000 = 0xE8 0x07 too; 127 survived
    assert ach.received_thresholds("\x7f") == [127]
    # bytes C2 80 01 happened to be valid UTF-8 (U+0080, 0x01): one varint, 16450
    assert ach.received_thresholds("\u0080\x01") == [16450]
    # a byte the old decoder replaced is lost: the list is unknown
    assert ach.received_thresholds("\n\x14�\x01") is None
    # the old format in a snapshot: reached tiers whose claim is lost are unknown, and counted
    snap = snapshot()
    snap["missions"][0]["reward_received_thresholds"] = "\x01�"
    out = ach.build(snap, tables())
    a = holo(out, A)
    assert states(a, PLAY) == ["unknown", "unknown", "open"]
    assert a["claims_unknown"] == 1 and out["claims_unknown"] == 1
    assert states(holo(out, B), B_PLAY) == ["done", "done"]


@pytest.fixture
def patched(monkeypatch):
    t = tables()
    monkeypatch.setattr(ach, "table", lambda name: t.get(name))
    real = config.read_json

    def read(path):
        return snapshot() if path == config.SNAPSHOT_PATH else real(path)

    monkeypatch.setattr(config, "read_json", read)


def test_api_serves_the_page_payload(patched, serve_web):
    with serve_web() as base, urllib.request.urlopen(f"{base}/api/achievements", timeout=30) as r:
        body = json.loads(r.read())
    assert body["available"] is True
    assert {h["name"] for h in body["holomems"]} == {"Alpha", "Beta"}
    assert body["claim"] == 1 and body["total"] == 15


def test_api_names_what_is_missing(monkeypatch, serve_web):
    monkeypatch.setattr(ach, "table", lambda name: None)
    monkeypatch.setattr(
        config, "read_json", lambda path: snapshot() if path == config.SNAPSHOT_PATH else None
    )
    with serve_web() as base, urllib.request.urlopen(f"{base}/api/achievements", timeout=30) as r:
        body = json.loads(r.read())
    assert body["available"] is False and "main_Mission.json" in body["reason"]
    monkeypatch.setattr(config, "read_json", lambda path: None)
    with serve_web() as base, urllib.request.urlopen(f"{base}/api/achievements", timeout=30) as r:
        body = json.loads(r.read())
    assert body["available"] is False and "Refresh" in body["reason"]


def test_an_install_from_before_the_page_says_one_line_then_works_on_its_old_snapshot(monkeypatch):
    """An older install: its snapshot keeps the thresholds as text and its exports lack the
    achievement tables (it has what other pages read: Character, CharacterLevel, Card, Music...).
    The page says in one line which files are missing and how to get them; once a refresh or the
    app's sync brings the tables, it works on that same old snapshot, and with only the
    required tables it still works, without the bounds the optional ones give."""
    old = snapshot()
    for m in old["missions"]:
        got = m.get("reward_received_thresholds")
        m["reward_received_thresholds"] = "".join(map(chr, got)) if isinstance(got, list) else got
    full = tables()
    had = {
        k: v
        for k, v in full.items()
        if k in ("Character", "CharacterLevel", "Card", "Music", "SkillTreeNode")
    }
    monkeypatch.setattr(config, "read_json", lambda path: old if path == config.SNAPSHOT_PATH else None)

    monkeypatch.setattr(ach, "table", lambda name: had.get(name))
    body = ach.payload()
    assert body["available"] is False
    assert body["reason"].endswith(f"): run {config.FULL_REFRESH}.")  # a clone's full refresh writes them
    monkeypatch.setenv("HB_APP_MODE", "1")
    body = ach.payload()
    assert "\n" not in body["reason"]
    assert body["reason"].endswith("): press Refresh, or restart the app to download it.")
    assert "main_Mission.json" in body["reason"] and "main_MissionProgress.json" in body["reason"]
    assert "main_Character.json" not in body["reason"]

    monkeypatch.setattr(ach, "table", lambda name: full.get(name))
    body = ach.payload()
    assert body["available"] is True and body["claim"] == 1 and body["claims_unknown"] == 0

    required = {k: full[k] for k in ach.REQUIRED_TABLES}
    monkeypatch.setattr(ach, "table", lambda name: required.get(name))
    body = ach.payload()
    assert body["available"] is True and body["units"] == []
    assert all(
        t["state"] != "blocked" for h in body["holomems"] for a in h["achievements"] for t in a["tiers"]
    )


def test_page_is_served_and_in_the_rail(serve_web):
    with serve_web() as base:
        with urllib.request.urlopen(f"{base}/achievements", timeout=30) as r:
            assert b"/ach-app.js" in r.read()
        with urllib.request.urlopen(f"{base}/hb-shell.js", timeout=30) as r:
            assert b'href: "/achievements"' in r.read()


def test_the_rail_label_stays_whole_on_one_line_and_the_rail_has_one_way_to_each_page():
    shell = (Path(__file__).resolve().parent / "static" / "hb-shell.js").read_text("utf8")
    # one word wider than the 70 px entry: it is tightened to one line, never hyphenated
    assert 'label: "Achievements"' in shell and "fit: true" in shell
    assert "\\u00AD" not in shell
    # no separate mark above the sections: the Optimizer has its own entry
    assert 'class="mark"' not in shell


def test_the_ceiling_is_the_same_with_no_progress_read_and_with_none_made():
    """The board tiers the content cannot pay for are blocked whether the snapshot read no
    achievement progress (`missions` absent) or an account that made none (`missions` empty).
    With a rank 5 at 12 EXP, Alpha's 9 EXP elsewhere and its first two board tiers reach 11
    (rank 4, 6 points, 3 nodes): the third tier, beyond them, would make it 12 and rank 5."""
    t = tables()
    t["CharacterLevel"].append({"data": {"groupId": "g", "level": 5, "exp": 12, "skillTreePointQuantity": 4}})
    snap = snapshot()
    snap["missions"] = []
    read = ach.build(snap, t)
    del snap["missions"]
    unread = ach.build(snap, t)
    assert holo(read, A)["ceiling_rank"] == 4
    assert [h["ceiling_rank"] for h in unread["holomems"]] == [h["ceiling_rank"] for h in read["holomems"]]
    assert states(holo(unread, A), BOARD) == ["unknown", "unknown", "blocked"]


def test_the_lives_are_a_bound_when_a_reached_reward_may_be_unclaimed():
    """6 EXP, the next rank at 7, the +1 tier reached: claimed or not is unknown when the
    received thresholds cannot be read, so the Lives are between 0 and 1."""
    snap = snapshot()
    snap["characters"][0]["exp"] = 6
    snap["missions"][0]["reward_received_thresholds"] = "\x01�"
    a = holo(ach.build(snap, tables()), A)
    assert (a["lives_low"], a["lives"]) == (0, 1)
    # read: no bound
    snap["missions"][0]["reward_received_thresholds"] = [1]
    a = holo(ach.build(snap, tables()), A)
    assert (a["lives_low"], a["lives"]) == (0, 0)


ACH_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const doc = JSON.parse(process.argv[2]);
const els = new Map();
const el = sel => {
  if (!els.has(sel)) els.set(sel, { innerHTML: '', hidden: false, children: [], addEventListener() {} });
  return els.get(sel);
};
const page = {
  document: { querySelector: el }, console, JSON, String, Object, Math, Number, Date, encodeURIComponent,
  window: { HBFmt: { num: n => String(n), date: () => 'D', ago: () => 'A' } },
  fetch: async () => ({ json: async () => doc }),
};
vm.runInNewContext(src.replace(/\r\n/g, '\n'), page);
setTimeout(() => console.log(JSON.stringify({ stats: el('#achstats').innerHTML, next: el('#next').innerHTML })), 50);
"""


def _painted(holomems: list[dict]) -> dict:
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's script cannot be run here")
    base = {"order": 1, "rank": 3, "rank_exp": 4, "next_exp": 7, "exp": 5, "points_next": 3, "claim_exp": 0}
    doc = {
        "available": True,
        "progress_known": True,
        "rank_total": 3,
        "done": 1,
        "claim": 0,
        "unknown": 1,
        "total": 3,
        "claims_unknown": 1,
        "units": [],
        "holomems": [{**base, **h, "achievements": [], "pending": {}, "blocked_exp": 0} for h in holomems],
    }
    script = Path(__file__).resolve().parent / "static" / "ach-app.js"
    out = subprocess.run(
        [node, "-e", ACH_RUN, str(script), json.dumps(doc)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_the_page_shows_a_bound_as_a_bound():
    got = _painted([{"id": A, "name": "Alpha", "lives": 3, "lives_low": 1}])
    assert "≤ </span>3 Lives" in got["next"]
    assert "≥ 0" in got["stats"]
    exact = _painted([{"id": A, "name": "Alpha", "lives": 1, "lives_low": 1}])
    assert "≤" not in exact["next"] and "1 Live<" in exact["next"]
    assert "≥" not in exact["stats"].split("Rank up in")[1]
