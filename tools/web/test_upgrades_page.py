"""The Upgrades page's model (`static/up-model.js`), run in node: the request it makes (the same for
the GET and the Run, the defaults left out so an older request reads the same), the Optimizer's
deep link in and out, and how a result reads: the parts of each gain, the listing and its order,
the teams before and after, the Holomem Rank under each card. A result from an older engine (no
`before`, `after`, `connect`, `rank`, `focus`) reads as it did."""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
MODEL = (STATIC / "up-model.js").resolve().as_uri()


def _run(script: str) -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    body = f'import * as M from "{MODEL}";\n' + textwrap.dedent(script)
    out = subprocess.run(  # noqa: S603
        [node, "--input-type=module", "-e", body], capture_output=True, encoding="utf-8", check=True
    ).stdout
    return json.loads(out)


S0 = {
    "active": "song:m0342",
    "difficulty": "EXPERT",
    "order": "expected",
    "base": "account",
    "rank": "mine",
    "focus": None,
    "start": "best",
    "team": None,
    "maxLevel": 30,
}
TEAM = ["card-l", "card-a", "card-b", "card-c", "card-d", "card-e"]


def _sel(**over: object) -> object:
    return _run(f"console.log(JSON.stringify(M.selection({json.dumps({**S0, **over})})));")


# ------------------------------------------------------------------ the request


def test_the_default_request_names_only_the_objective_the_base_and_the_level():
    """Mine, no focus and the best team are the request an older page made: no field of theirs."""
    assert _sel() == {"objectives": "m0342:EXPERT:expected", "base": "account", "max_level": 30}
    q = _run(f"console.log(JSON.stringify(M.query(M.selection({json.dumps(S0)}))));")
    assert q == "objectives=m0342%3AEXPERT%3Aexpected&base=account&max_level=30"


def test_one_objective_is_asked_the_active_one():
    """A song at the page's chart; In general at each song's best chart, whatever the page's; a
    holomem's Holomem Rating alone, by Max and from the best team."""
    got = _sel(active="song:m0342", difficulty="HARD", order="max", maxLevel=40)
    assert got["objectives"] == "m0342:HARD:max" and got["max_level"] == 40
    assert _sel(active="every", difficulty="HARD", order="max")["objectives"] == "every:EXPERT:max"
    team = {"leader": TEAM[0], "members": TEAM[1:], "locked": []}
    got = _sel(active="rating:chr-00023", start="team", team=team, order="expected")
    assert got["objectives"] == "rating:chr-00023:max" and "team" not in got
    # the page's objectives: In general always, no repeats, the active one among them
    tiles = _run(
        """
        const many = ["song:a", "song:b", "song:c", "song:d", "song:e", "song:f", "song:g"];
        console.log(JSON.stringify([
          M.tilesOf(["song:a", "song:a", "rating:chr-1"], "song:b"), M.tilesOf(null, "every"),
          M.tilesOf(many, "song:a"), M.targetOf("rating:chr-1"), M.targetOf("nonsense").spec,
        ]));
        """
    )
    assert tiles[0] == ["every", "song:a", "rating:chr-1", "song:b"] and tiles[1] == ["every"]
    assert len(tiles[2]) == 6 and tiles[2][:2] == ["every", "song:a"] and tiles[2][-1] == "song:g"
    assert tiles[3] == {"kind": "rating", "id": "chr-1", "spec": "rating:chr-1"} and tiles[4] == "every"


def test_rank_focus_and_team_are_asked_when_chosen():
    got = _sel(
        rank="reachable",
        focus="sense",
        start="team",
        team={"leader": TEAM[0], "members": TEAM[1:], "locked": [3, 0]},
    )
    assert got["rank"] == "reachable" and got["focus"] == "sense"
    assert got["team"] == {"leader": "card-l", "members": TEAM[1:], "locked": [0, 3]}
    q = _run(
        f"console.log(JSON.stringify(Object.fromEntries(new URLSearchParams(M.query({json.dumps(got)})))));"
    )
    assert json.loads(q["team"]) == got["team"] and q["rank"] == "reachable" and q["focus"] == "sense"


def test_every_team_focus_has_the_games_icon_of_its_stat():
    """The card filters draw nothing for a name they do not know: the engine's `tech` is Technique."""
    cards = (STATIC / "hb-cardfilter.js").resolve().as_uri()
    marks = _run(
        f'const c = await import("{cards}");'
        "console.log(JSON.stringify(M.FOCI.map(f => [M.statOf(f), c.statMark(M.statOf(f))])));"
    )
    assert [stat for stat, _mark in marks] == ["performance", "sense", "technique"]
    assert all(f"/ui/stat/ui_999_ico_{stat}.png" in mark for stat, mark in marks)


def test_the_maxed_base_takes_no_rank_and_the_best_team_no_team():
    """On the maxed base every holomem is at rank 50: the rank is not asked. A team kept from an
    earlier My team is not sent while Best team is chosen."""
    got = _sel(base="maxed", rank="all50", team={"leader": TEAM[0], "members": TEAM[1:], "locked": []})
    assert "rank" not in got and "team" not in got and got["base"] == "maxed"


def test_the_optimizers_link_opens_the_page_on_its_team_and_objective():
    got = _run(
        """
        console.log(JSON.stringify([
          M.deepLink("?leader=card-l&members=card-a,card-b,card-c,card-d,card-e&song=m0342&difficulty=hard&sort=max&level=27&cards=maxed&locked=0,2"),
          M.deepLink("?leader=card-l&members=card-a,card-b,card-c,card-d,card-e&song=&sort=avg"),
          M.deepLink("?song=m0342"),
          M.deepLink("?leader=card-l&members=card-a,card-b"),
        ]));
        """
    )
    assert got[0] == {
        "team": {"leader": "card-l", "members": TEAM[1:], "locked": [0, 2]},
        "active": "song:m0342",
        "difficulty": "HARD",
        "order": "max",
        "maxLevel": 27,
        "base": "maxed",
        "rank": "mine",
        "focus": None,
    }
    assert got[1]["active"] == "every" and got[1]["order"] == "expected"
    assert got[1]["rank"] == "mine" and got[1]["focus"] is None and "from" not in got[1]
    assert got[2] is None and got[3] is None


def test_view_in_optimizer_opens_the_objectives_song_chart_and_order():
    """The song at its chart of the difficulty, Expected (`avg`) or Max; Every song at the page's
    Up to level; an older result's In general at Expert with no cap, and none on Hard. A kept
    result of the other difficulty than the page's song list has no link. With a team, the
    Optimizer shows it; a card the account does not own is played as owned (`trial`)."""
    got = _run(
        """
        const songs = [{ music_id: "m0342", difficulty_level: 24 }];
        const c = { songs, songsOf: "EXPERT", maxLevel: 30, base: "account" };
        console.log(JSON.stringify([
          M.optimizerLink({ song: "m0342", difficulty: "HARD", objective: "max" }, { ...c, songsOf: "HARD" }),
          M.optimizerLink({ song: "m0342", difficulty: "EXPERT", objective: "expected" }, c),
          M.optimizerLink({ song: "", key: "every/EXPERT/max", difficulty: "EXPERT", objective: "max" }, c),
          M.optimizerLink({ song: "", key: "general/EXPERT/expected", difficulty: "EXPERT", objective: "expected" }, c),
          M.optimizerLink({ song: "", key: "general/HARD/expected", difficulty: "HARD", objective: "expected" }, c),
          M.optimizerLink({ song: "m9999", difficulty: "EXPERT", objective: "expected" }, c),
          M.optimizerLink({ song: "m0342", difficulty: "EXPERT", objective: "expected" }, { ...c, songsOf: "HARD" }),
          M.optimizerLink({ song: "", key: "every/EXPERT/expected", objective: "expected" }, { ...c, base: "maxed" }, ["l", "a", "b", "c", "d", "e"], null),
          M.optimizerLink({ song: "m0342", difficulty: "EXPERT", objective: "expected" }, c, ["x", "a", "b", "c", "d", "e"], "x"),
          M.optimizerLink({ song: "m0342", difficulty: "EXPERT", objective: "expected" }, c, ["l", "a", "b", "c", "d", "e"], null, "b"),
        ]));
        """
    )
    assert got == [
        "/optimizer?goal=score&song=m0342&level=24&sort=max",
        "/optimizer?goal=score&song=m0342&level=24&sort=avg",
        "/optimizer?goal=score&song=&level=30&sort=max",
        "/optimizer?goal=score&song=&level=40&sort=avg",
        None,
        None,
        None,
        "/optimizer?goal=score&song=&level=30&sort=avg&cards=maxed&leader=l&members=a,b,c,d,e",
        "/optimizer?goal=score&song=m0342&level=24&sort=avg&leader=x&members=a,b,c,d,e&trial=x",
        # a bloom: the Optimizer scores the team at the present bloom and says it is not applied
        "/optimizer?goal=score&song=m0342&level=24&sort=avg&leader=l&members=a,b,c,d,e&bloom=b",
    ]


def test_no_optimizer_link_where_it_would_score_something_else():
    """Reachable ranks are not the Optimizer's: no link. All 50 on My cards is Max Holomem Board Pt
    (`rank=all50`); on Maxed the cards say it all, and the new card is tried there too. A Hard song
    whose Expert chart the level would also reach, or a chart Upgrades does not run, has no link;
    nor does a link back from another chart than Expert or Hard open the page."""
    got = _run(
        """
        const songs = [{ music_id: "m0342", difficulty_level: 24 }];
        const c = { songs, songsOf: "EXPERT", maxLevel: 30, base: "account" };
        const team = ["l", "a", "b", "c", "d", "e"];
        const song = { song: "m0342", difficulty: "EXPERT", objective: "expected" };
        const hard = { song: "m0342", difficulty: "HARD", objective: "expected" };
        console.log(JSON.stringify([
          M.optimizerLink(song, { ...c, rank: "reachable" }, team),
          M.optimizerLink(song, { ...c, rank: "all50" }, team),
          M.optimizerLink(song, { ...c, base: "maxed", rank: "all50" }, ["x", ...team.slice(1)], "x"),
          M.optimizerLink(hard, { ...c, songsOf: "HARD", above: { m0342: 24 } }),
          M.optimizerLink(hard, { ...c, songsOf: "HARD", above: { m0342: 27 } }),
          M.optimizerLink({ ...song, difficulty: "NORMAL" }, { ...c, songsOf: null }),
          M.deepLink("?leader=l&members=a,b,c,d,e&song=m0321&difficulty=NORMAL"),
          M.deepLink("?leader=l&members=a,b,c,d,e&song=m0342&difficulty=HARD").difficulty,
        ]));
        """
    )
    assert got == [
        None,
        "/optimizer?goal=score&song=m0342&level=24&sort=avg&rank=all50&leader=l&members=a,b,c,d,e",
        "/optimizer?goal=score&song=m0342&level=24&sort=avg&cards=maxed&leader=x&members=a,b,c,d,e&trial=x",
        None,
        "/optimizer?goal=score&song=m0342&level=24&sort=avg",
        None,
        None,
        "HARD",
    ]


def test_a_runs_rows_and_a_kept_result_are_read_under_their_own_request():
    """A run's confirmed rows are drawn only under the request that run answers (its whole key:
    team, rank, focus, base, level, objectives); a kept result's rank reads from its own settings,
    not from the page's choice now."""
    every = {"every/EXPERT/expected": {"base": 2_700_000, "actions": {"new:x": _cell(gain_pct=4.2)}}}
    gathered = {"objectives": every, "actions": {"new:x": {"card": "card-x", "kind": "new"}}}
    kept = {
        "key": "k-all50",
        "settings": {"base": "account", "rank": "all50", "max_level": 25},
        "evaluation": {},
    }
    objs = [{"song": "", "key": "every/EXPERT/expected", "difficulty": "EXPERT", "objective": "expected"}]
    got = _run(
        f"""
        const g = {json.dumps(gathered)}, kept = {json.dumps(kept)}, objs = {json.dumps(objs)};
        const run = {{ key: "k-all50-best", gathered: g }};
        // the run (All 50, best team) and the page now on Mine, My team: the page's own kept result
        const other = M.shownOf({{ key: "k-mine-team", objectives: objs, result: kept, stale: null }}, run);
        const own = M.shownOf({{ key: "k-all50-best", objectives: objs, result: null, stale: null }}, run);
        // Every song up to 25 running, the page on up to 30: the same objective key, another request
        const level = M.shownOf({{ key: "k-30", objectives: objs, result: null, stale: kept }}, {{ key: "k-25", gathered: g }});
        const doc = {{ key: "k-mine", base: "account", rank: "mine", max_level: 30, team: null }};
        const row = {{ act: {{ card: "card-00014-5-uniq-0075-00" }}, per: [{{ rank: {{ "chr-00014": {{ mine: 21, reachable: 23, after: 50 }} }} }}] }};
        const b = M.basisOf(kept, doc);
        console.log(JSON.stringify([other === kept, !!own.live, level === kept, b.rank, b.max_level,
          M.basisOf(own, doc).rank, M.ownRank(row, b.rank, b.base), M.basisOf({{ settings: {{ base: "maxed" }} }}, doc).rank,
          M.basisOf({{ evaluation: {{}} }}, doc).rank]));
        """
    )
    assert got == [
        True,
        True,
        True,
        "all50",
        25,
        "mine",
        {"from": 50, "to": 50, "estimate": False},
        "all50",
        "mine",
    ]


def test_my_team_says_what_its_own_cards_gain_reordered():
    """`free_pct`: the given team's best formation of its own cards over the team as given, shown
    per objective when it shows at two decimals, with that formation (`base_team`) to open."""
    r = _result({}, {"every/EXPERT/expected": {}, "m0342/EXPERT/expected": {}})
    recs = r["evaluation"]["objectives"]
    recs["every/EXPERT/expected"].update(free_pct=7.235625, given_team=["card-x", TEAM[1:]])
    recs["m0342/EXPERT/expected"].update(free_pct=0.001)
    got = _run(f"console.log(JSON.stringify(M.freeOf({json.dumps(r)})));")
    assert [(x["i"], round(x["pct"], 6), x["team"]) for x in got] == [(0, 7.235625, ["card-l", *TEAM[1:]])]


def test_the_optimizer_opened_from_upgrades_scores_as_upgrades_and_keeps_the_players_options():
    """`test_upgrades_link.cjs` runs the Optimizer page on a link from Upgrades: the team searched at
    once on Upgrades' scoring (manual, mobile, unlimited resets, minimum 0, the link's level and
    order; All 50 on Max Holomem Board Pt) while the stored options stay the player's; a new card
    (My cards or Maxed) tried as owned only on the click, only into a collection file that exists,
    keeping the player's own entry and saying when it differs; a bloom said not applied."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    web = Path(__file__).resolve().parent
    out = subprocess.run(  # noqa: S603
        [node, str(web / "test_upgrades_link.cjs"), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


def test_upgrades_opened_from_the_optimizer_asks_for_its_team_on_mine_and_any():
    """`test_upgrades_return.cjs` runs this page on the Optimizer's real link (`upgradesLink`) with
    All 50 and Tech stored: the request is the linked team on the account's own ranks and any
    focus, the stored options stay the player's, a minimum gain per reset or Every song planned per
    song is said in one line, and #1 never takes another selection's kept result. An open estimate
    that waits for another run stays open, and is asked for, when that run is cancelled."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    web = Path(__file__).resolve().parent
    out = subprocess.run(  # noqa: S603
        [node, str(web / "test_upgrades_return.cjs"), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr


# ------------------------------------------------------------------ a result


def _cell(**kw: object) -> dict:
    return {"gain_pct": 0.0, "connect_pct": 0.0, "power_up_pct": 0.08, **kw}


def _result(actions: dict, cells: dict) -> dict:
    """One objective (In general) per key of `cells`: {objective key: {action: cell}}."""
    objectives = [{"song": "", "key": k, "difficulty": "EXPERT", "objective": "expected"} for k in cells]
    base = ["card-l", ["card-a", "card-b", "card-c", "card-d", "card-e"]]
    return {
        "objectives": objectives,
        "evaluation": {
            "actions": actions,
            "objectives": {k: {"base": 2_700_000, "base_team": base, "actions": v} for k, v in cells.items()},
        },
    }


def test_a_gain_is_drawn_as_team_connect_and_power_up_summing_to_its_total():
    got = _run(
        """
        console.log(JSON.stringify([
          M.parts({ gain_pct: 1.5, connect_pct: 0.2, power_up_pct: 0.08, gain_with_power_up_pct: 1.58, where: "leader" }, "new"),
          M.parts({ gain_pct: 1.38, connect_pct: 0, power_up_pct: 0.08, gain_with_power_up_pct: 1.38, where: "first_team" }, "bloom"),
          M.parts({ gain_pct: 0.3, connect_pct: 0.1, power_up_pct: 0.07 }, "new"),
          M.parts({ error: "x" }, "new"),
          M.parts({ gain_pct: 6.06, connect_pct: 0, rank_pct: 1.95, power_up_pct: 0.07, gain_with_power_up_pct: 6.14, where: "member" }, "new"),
        ]));
        """
    )
    lead, bloom, old, failed, ranked = got
    want = {
        "gain": 1.5,
        "total": 1.58,
        "team": 1.3,
        "connect": 0.2,
        "rank": 0,
        "power_up": 0.08,
        "lead": True,
    }
    assert lead == want
    # a bloom adds no card: no Power-Up part
    assert bloom["power_up"] == 0 and bloom["total"] == 1.38 and not bloom["lead"]
    # an older cell without the total: the gain and the Power-Up
    assert old["total"] == pytest.approx(0.37) and old["team"] == pytest.approx(0.2)
    assert failed is None
    # the points of a higher Holomem Rank are their own part, out of the team's
    assert ranked["rank"] == 1.95 and ranked["team"] == pytest.approx(4.11)


def test_the_rows_are_ordered_by_what_they_gain_and_grouped_by_how_the_card_is_obtained():
    """The rows that gain 0.1 % or more without the common Power-Up, the largest first (a card
    that only gives a Connect among them); one under it is listed only for the event's bonus. A
    row is grouped by how its card is obtained, a bloom by the way to another copy."""
    r = _result(
        {
            "new:p": {"card": "card-00001-5-p", "kind": "new"},
            "new:std": {"card": "card-00002-5-s", "kind": "new"},
            "new:old": {"card": "card-00003-5-o", "kind": "new"},
            "bloom:k": {"card": "card-00004-5-k", "kind": "bloom", "bloom": [1, 2]},
            "bloom:f": {"card": "card-00005-5-f", "kind": "bloom", "bloom": [0, 1]},
            "new:con": {"card": "card-00006-5-c", "kind": "new"},
            "new:pu": {"card": "card-00007-5-u", "kind": "new"},
            "new:ev": {"card": "card-00008-5-e", "kind": "new"},
            "new:zero": {"card": "card-00009-5-z", "kind": "new"},
        },
        {
            "every/EXPERT/expected": {
                "new:p": _cell(gain_pct=3.67, power_up_pct=0.22, gain_with_power_up_pct=3.89, where="member"),
                "new:std": _cell(gain_pct=5.0, gain_with_power_up_pct=5.08, where="leader"),
                "new:old": _cell(gain_pct=6.0, gain_with_power_up_pct=6.08, where="leader"),
                "bloom:k": _cell(gain_pct=3.87, gain_with_power_up_pct=3.87, where="first_team"),
                "bloom:f": _cell(gain_pct=1.0, gain_with_power_up_pct=1.0, where="member"),
                "new:con": _cell(gain_pct=0.5, connect_pct=0.5, gain_with_power_up_pct=0.58, where="connect"),
                "new:pu": _cell(gain_pct=0.0, gain_with_power_up_pct=0.08, where="power_up"),
                "new:ev": _cell(gain_pct=0.0, power_up_pct=0.0, gain_with_power_up_pct=0.0, where="none"),
                "new:zero": _cell(gain_pct=0.0, power_up_pct=0.0, gain_with_power_up_pct=0.0, where="none"),
            }
        },
    )
    got = _run(
        f"""
        const r = {json.dumps(r)};
        const ways = {{ "card-00001-5-p": {{ best: {{ banner: "Pickup", standard: false, featured: true, p_10: 0.07 }} }},
          "card-00002-5-s": {{ best: {{ banner: "Standard", standard: true, p_10: 0.001 }} }},
          "card-00003-5-o": {{ best: null, last: {{ banner: "Old Gacha", end: 1 }} }},
          "card-00005-5-f": {{ best: {{ banner: "Pickup", standard: false, featured: true, p_10: 0.07 }} }} }};
        const ctx = {{ bonus: id => id === "card-00008-5-e" ? 300 : 0, obtain: id => ways[id] || null, base: "account" }};
        const rows = M.rowsOf(r, ctx);
        const lay = M.layoutOf(rows);
        const maxed = M.rowsOf(r, {{ ...ctx, base: "maxed" }}).map(x => x.name);
        const later = M.layoutOf(rows.filter(x => x.group === "later"));
        const noluck = M.layoutOf(rows.filter(x => x.group !== "lucky"));
        const group = name => M.rowsOf(r, ctx).find(x => x.name === name).group;
        // in an open banner's pool, not featured by it: a pull on luck
        ways["card-00001-5-p"].best.featured = false;
        const pool = group("new:p");
        // one of the cards to choose on an open banner: on a banner, with no chance to say
        ways["card-00001-5-p"].best = {{ banner: "Take your pick!", standard: false, featured: false, pick: true, p_10: null }};
        const pick = group("new:p");
        // a bloom goes by the way to another copy: none open, the card's own banner does not count
        ways["card-00005-5-f"].bloom = {{ copy: null, stone: true }};
        const stone = group("bloom:f");
        ways["card-00004-5-k"] = {{ best: null, bloom: {{ copy: {{ banner: "Standard", standard: true, p_10: 0.001 }}, stone: true }} }};
        const copy = group("bloom:k");
        const rec = r.evaluation.objectives["every/EXPERT/expected"];
        console.log(JSON.stringify([
          rows.map(x => [x.name, x.group, Math.round(x.x.points)]),
          lay.hero.name, M.HERO_LABEL[lay.hero.group], lay.top.name,
          lay.groups.map(g => [g.group, g.rows.map(x => x.name)]), maxed,
          [later.hero, later.top], [noluck.hero.name, M.HERO_LABEL[noluck.hero.group], noluck.top.name],
          [pool, pick, stone, copy,
           M.groupOf({{ card: "card-00001-4-cmmn-0000-00", kind: "bloom" }}, {{ obtain: () => ({{ bloom: {{ copy: {{ banner: "S", standard: true }}, stone: false }} }}) }}),
           M.groupOf({{ card: "card-00001-4-cmmn-0000-00", kind: "bloom" }}, {{ obtain: () => null }})], M.leftOut(r, rows),
          [M.powerUpOf({{ ...rec, power_up_common_pct: 0.0758 }}), M.powerUpOf(rec)],
          [M.boardsOf({{ base: {{ today_points: 2438351 }} }}, {{ base: 2956744 }}), M.boardsOf({{}}, {{ base: 2956744 }}),
           M.boardsOf({{ base: {{ today_points: 2956744 }} }}, {{ base: 2956744 }})],
        ]));
        """
    )
    rows, hero, label, top, groups, maxed, later, noluck, ways, left, power_up, boards = got
    # under 0.1 % without the Power-Up a row is left out, the event's bonus card aside
    assert rows == [
        ["new:old", "later", 164160],
        ["new:std", "lucky", 137160],
        ["new:p", "banner", 105030],
        ["bloom:k", "blooms", 104490],
        ["bloom:f", "banner", 27000],
        ["new:con", "later", 15660],
        ["new:ev", "later", 0],
    ]
    assert left == 2
    # the answer is the largest the player can get today; the largest of all is named when no
    # open banner has it
    assert hero == "new:std" and label == "Best lucky pull" and top == "new:old"
    assert groups == [
        ["banner", ["new:p", "bloom:f"]],
        ["blooms", ["bloom:k"]],
        ["later", ["new:old", "new:con", "new:ev"]],
    ]
    # on the maxed base no bloom is an action
    assert "bloom:k" not in maxed and "bloom:f" not in maxed and "new:p" in maxed
    # a card no open banner has is never the answer
    assert later == [None, None]
    assert noluck == ["new:p", "Best on a banner", "new:old"]
    # a 5-star's bloom that a copy on an open banner or a Bloom Stone gives is among the blooms;
    # below 5 stars only a copy serves
    assert ways == ["lucky", "banner", "blooms", "blooms", "lucky", "later"]
    # the common Power-Up is the result's own figure; the boards' gain needs the score on the
    # boards as they are, and a gain
    assert power_up == [0.0758, 0]
    assert boards[0] == {
        "before": 2438351,
        "after": 2956744,
        "points": 518393,
        "pct": pytest.approx(21.26, abs=0.005),
    }
    assert boards[1:] == [None, None]


def test_a_row_reads_its_points_from_the_engine_and_a_rating_row_is_listed_for_one_point():
    """`gain_points` and the figures before and after are the engine's; an older row reads them
    from its share of the base. One point of Holomem Rating can move the ranking: it is listed
    whatever its share, with her songs, the featured one first."""
    got = _run(
        """
        const rec = { base: 2000000 };
        const now = M.gainOf({ gain_pct: 1, gain_with_power_up_pct: 1.1, unit: "score", status: "provisional",
          before_points: 2000000, after_points: 2022000.5, gain_points: 22000.5 }, rec, "new");
        const old = M.gainOf({ gain_pct: 1, power_up_pct: 0.1, gain_with_power_up_pct: 1.1 }, rec, "new");
        const p = { unit: "rating", gain_pct: 0.04, gain_with_power_up_pct: 0.04, before_points: 2431, after_points: 2432,
          gain_points: 1, role: "member", featured_song: "m2", songs: [
            { song: "m1", difficulty: "EXPERT", before_points: 4060000, after_points: 4060000 },
            { song: "m2", difficulty: "HARD", before_points: 4055001, after_points: 4230000 }] };
        const r = { objectives: [{ key: "rating/chr-1/max", song: "", difficulty: "RATING", holomem: "chr-1" }],
          evaluation: { actions: { "new:a": { card: "card-00001-5-a", kind: "new" } },
            objectives: { "rating/chr-1/max": { base: 2431, actions: { "new:a": p } } } } };
        const rows = M.rowsOf(r, { bonus: () => 0, obtain: () => null, base: "account" });
        const marks = (status, ...songs) => M.ratingSongs({ status, songs: songs.map(([before_points, after_points, least], i) =>
          ({ song: `m${i}`, before_points, after_points, least })) }).map(s => [s.after, s.mark, s.same]);
        console.log(JSON.stringify([now, old, rows.map(x => [x.group, x.x.unit, x.x.points]), M.ratingSongs(p), M.songRating(5001),
          marks("confirmed", [10000, 10000, true], [10000, 10000, false], [5000, 10000, true]), marks("provisional", [10000, 10000, false])]));
        """
    )
    now, old, rows, songs, two, confirmed, estimate = got
    assert now == {
        "unit": "score",
        "before": 2000000,
        "after": 2022000.5,
        "points": 22000.5,
        "pct": 1.1,
        "est": True,
    }
    assert old["points"] == pytest.approx(22000) and old["after"] == pytest.approx(2022000) and not old["est"]
    assert rows == [["later", "rating", 1]]
    assert songs == [
        {"song": "m2", "difficulty": "HARD", "before": 812, "after": 846, "mark": "", "same": False},
        {"song": "m1", "difficulty": "EXPERT", "before": 812, "after": 812, "mark": "", "same": True},
    ]
    assert two == 2
    # a figure that is only the least never reads as no change, nor does an estimate
    assert confirmed == [[2, "≥", False], [2, "≥", False], [2, "", True]]
    assert estimate == [[2, "≈", False]]


def test_the_teams_before_and_after_from_an_older_result():
    """No `before`/`after`: the base team, then the action's own team; a bloom of a card the team
    plays is that team; a leader team the plan did not confirm is proposed; a Connect or a
    Power-Up keeps the team."""
    rec = {"base_team": ["card-l", ["card-a", "card-b", "card-c", "card-d", "card-e"]]}
    got = _run(
        f"""
        const rec = {json.dumps(rec)};
        console.log(JSON.stringify([
          M.teamsOf({{ team: ["card-x", ["card-a", "card-b", "card-c", "card-d", "card-e"]], where: "leader" }}, rec),
          M.teamsOf({{ where: "first_team" }}, rec),
          M.teamsOf({{ leader_team: ["card-x", ["card-a", "card-b", "card-c", "card-d", "card-e"]], leader: "unconfirmed", where: "leader" }}, rec),
          M.teamsOf({{ where: "connect" }}, rec),
        ]));
        """
    )
    lead, bloom, proposed, connect = got
    assert lead == {"before": TEAM, "after": ["card-x", *TEAM[1:]], "slot": None, "proposed": False}
    assert bloom["after"] == TEAM and not bloom["proposed"]
    assert proposed["proposed"] and proposed["after"][0] == "card-x"
    assert connect["after"] is None and connect["before"] == TEAM


def test_the_teams_before_and_after_from_a_newer_result():
    """`before` and `after` as the engine says them; an `after` equal to `before` keeps the team."""
    before = {"leader": "card-l", "members": TEAM[1:]}
    got = _run(
        f"""
        const before = {json.dumps(before)};
        console.log(JSON.stringify([
          M.teamsOf({{ before, after: {{ leader: "card-l", members: ["card-a", "card-x", "card-c", "card-d", "card-e"], slot: "member:2" }}, where: "member" }}, null),
          M.teamsOf({{ before, after: {{ ...before, slot: "connect" }}, where: "connect" }}, null),
          M.teamsOf({{ before, after: {{ leader: "card-l", members: [...before.members].reverse(), slot: null }}, where: "rank" }}, null),
          M.teamsOf({{ before, after: {{ ...before, slot: null }}, leader_team: ["card-x", before.members], leader: "unconfirmed", where: "leader" }}, null),
          M.entering(["card-l", "card-e", "card-x", "card-c", "card-d", "card-a"], {json.dumps(TEAM)}),
          M.leaving(["card-l", "card-e", "card-x", "card-c", "card-d", "card-a"], {json.dumps(TEAM)}),
        ]));
        """
    )
    member, same, reordered, proposed, entering, leaving = got
    assert (
        member["after"] == ["card-l", "card-a", "card-x", "card-c", "card-d", "card-e"]
        and member["slot"] == "member:2"
    )
    assert same["after"] is None and reordered["after"] is None
    # the roster stays, and the leader team the plan did not confirm is shown apart
    assert proposed["proposed"] and proposed["after"][0] == "card-x"
    # the members are a set: a new order is no change
    assert entering == [False, False, True, False, False, False]
    assert leaving == [False, False, True, False, False, False]


def test_what_an_action_does_is_said_from_its_role_and_what_it_replaces():
    """The sentence comes from the row's `role`, `replaces`, `before` and `after`, never from a
    place in a list; every other card that joins is named: the figure is for the whole change."""
    before = {"leader": "card-l", "members": ["card-a", "card-b", "card-c", "card-d", "card-e"]}
    team = lambda leader, *members: {"leader": leader, "members": list(members)}  # noqa: E731
    cases = [
        # a new leader, and another card joins with it
        [
            {"card": "card-x", "kind": "new"},
            {
                "role": "leader",
                "before": before,
                "after": team("card-x", "card-a", "card-b", "card-c", "card-d", "card-y"),
                "replaces": {"leader": "card-l", "members": ["card-e"], "connect": None},
            },
        ],
        [
            {"card": "card-x", "kind": "new"},
            {
                "role": "member",
                "before": before,
                "after": team("card-l", "card-a", "card-b", "card-c", "card-d", "card-x"),
                "replaces": {"leader": None, "members": ["card-e"], "connect": None},
            },
        ],
        # a bloom of a card the team plays, of its leader, and of one that joins
        [
            {"card": "card-a", "kind": "bloom", "bloom": [1, 2]},
            {
                "role": "member",
                "before": before,
                "after": before,
                "replaces": {"leader": None, "members": [], "connect": None},
            },
        ],
        [
            {"card": "card-l", "kind": "bloom", "bloom": [0, 1]},
            {"role": "leader", "before": before, "after": before},
        ],
        [
            {"card": "card-z", "kind": "bloom", "bloom": [0, 1]},
            {
                "role": "member",
                "before": before,
                "after": team("card-l", "card-a", "card-b", "card-c", "card-z", "card-e"),
                "replaces": {"leader": None, "members": ["card-d"], "connect": None},
            },
        ],
        # out of the team: a Connect on a board, the Power-Up alone
        [
            {"card": "card-x", "kind": "new"},
            {
                "role": "connect",
                "before": before,
                "after": before,
                "connect": {"board_card": "card-b", "node": "S-001", "socket": 1, "displaced": "card-q"},
            },
        ],
        [{"card": "card-x", "kind": "new"}, {"where": "power_up", "before": before, "after": before}],
        # a holomem who leaves with one card and joins with another
        [
            {"card": "card-x", "kind": "new"},
            {
                "role": "leader",
                "before": before,
                "after": team("card-x", "card-a", "card-b", "card-c", "card-d", "CARD-E"),
                "replaces": {"leader": "card-l", "members": ["card-e"], "connect": None},
            },
        ],
        # the leader leaves its place and stays as a member
        [
            {"card": "card-x", "kind": "new"},
            {
                "role": "leader",
                "before": before,
                "after": team("card-x", "card-a", "card-b", "card-c", "card-d", "card-l"),
                "replaces": {"leader": "card-l", "members": ["card-e"], "connect": None},
            },
        ],
    ]
    got = _run(
        f"""
        const name = id => id.slice(5).toUpperCase();
        console.log(JSON.stringify({json.dumps(cases)}.map(([act, p]) => M.sentence(act, p, name))));
        """
    )
    assert got == [
        "New leader · replaces L and E · Y also joins",
        "New member · replaces E",
        "Bloom 1 → 2 · already in your team",
        "Bloom 0 → 1 · already your leader",
        "Bloom 0 → 1 · joins as member, replaces D",
        "Not in the team · Connect · B's board, center socket",
        "Not in the team · Member Power-Up",
        "New leader · replaces L · E changes card",
        "New leader · replaces E · L stays as member",
    ]


def test_how_a_card_is_obtained_and_what_a_bloom_takes():
    """A bloom takes another copy of that card, or a Bloom Stone where the card admits one; the
    banner of the copy and its odds are said when one is open, as for a new card. A card to choose
    on a banner is on that banner, with no chance to say."""
    got = _run(
        """
        const way = { banner: "Line one\\nWinter Pickup Gacha", standard: false, featured: true, p_10: 0.07, end: 99 };
        const open = { best: way, bloom: { copy: way, stone: true } };
        const std = { best: { banner: "Standard", standard: true, p_10: 0.001 } };
        const past = { best: null, last: { banner: "Old Gacha", end: 5 } };
        const pick = { best: { banner: "Take your pick! Gacha", standard: false, featured: false, pick: true, p_10: null, end: 7 } };
        const bloom5 = { card: "card-00001-5-uniq-0001-00", kind: "bloom" }, bloom4 = { card: "card-00001-4-cmmn-0000-00", kind: "bloom" };
        const fresh = { card: "card-00002-5-uniq-0002-00", kind: "new" };
        console.log(JSON.stringify([
          M.sourceOf(bloom5, null), M.sourceOf(bloom4, null).needs, M.sourceOf(bloom5, open), M.sourceOf(fresh, std),
          M.sourceOf(fresh, past), M.sourceOf(fresh, null), M.sourceOf(fresh, pick),
          M.sourceOf(bloom5, { best: way, bloom: { copy: null, stone: true } }),
          M.sourceOf(bloom4, { best: null, bloom: { copy: std.best, stone: false } }),
          M.socketOf({ board_card: "card-b", node: "S-002", socket: 2 }, id => "B"), M.socketOf({ node: "S-001" }, id => "B"), M.socketOf(null, id => "B"),
        ]));
        """
    )
    # no way to another copy: the stone alone on a 5-star, a copy below it
    assert got[0]["needs"] == "Bloom Stone" and not got[0]["open"]
    assert got[1] == "Another copy"
    assert (
        got[2]["open"]
        and got[2]["featured"]
        and got[2]["needs"] == "Another copy or Bloom Stone"
        and not got[3]["featured"]
        and got[2]["banner"] == "Winter Pickup"
        and got[2]["p10"] == 0.07
        and got[2]["end"] == 99
    )
    assert got[3]["standard"] and got[3]["banner"] == "Standard pool" and "needs" not in got[3]
    assert got[4]["last"] == {"banner": "Old", "end": 5} and not got[4]["open"]
    assert got[5]["last"] is None and not got[5]["open"]
    assert (
        got[6]["pick"]
        and got[6]["featured"]
        and got[6]["p10"] is None
        and got[6]["banner"] == "Take your pick!"
    )
    # a bloom goes by its own way to a copy, not by the card's banner
    assert got[7]["needs"] == "Bloom Stone" and not got[7]["open"]
    assert got[8]["needs"] == "Another copy" and got[8]["standard"] and got[8]["p10"] == 0.001
    assert got[9:] == ["B's board, socket 2", "center socket", ""]


def test_the_rank_under_a_card():
    """The action's own figures when the result has them (with ▲ and ≈ for an estimate), else the
    account's rank now; 50 and the top points on maxed and on All 50."""
    p = {
        "rank": {
            "chr-00006": {
                "mine": 22,
                "reachable": 24,
                "after": 26,
                "points_before": 97,
                "points_after": 127,
                "estimate": True,
            }
        }
    }
    got = _run(
        f"""
        const p = {json.dumps(p)};
        const ctx = {{ ranks: {{ "chr-00007": {{ rank: 30, points: 150 }} }}, topPoints: 361 }};
        console.log(JSON.stringify([
          M.rankFor("chr-00006", p, "mine", "account", ctx),
          M.rankFor("chr-00006", p, "reachable", "account", ctx),
          M.rankFor("chr-00007", p, "mine", "account", ctx),
          M.rankFor("chr-00007", p, "all50", "account", ctx),
          M.rankFor("chr-00006", p, "mine", "maxed", ctx),
          M.rankFor("chr-00099", null, "mine", "account", ctx),
          M.chrOf("card-00006-5-uniq-0074-00"),
        ]));
        """
    )
    assert got[0] == {"rank": 26, "points": 127, "top": 361, "up": 4, "estimate": True}
    assert got[1]["up"] == 2
    assert got[2] == {"rank": 30, "points": 150, "top": 361, "up": 0, "estimate": False}
    assert got[3]["rank"] == 50 and got[4] == {
        "rank": 50,
        "points": 361,
        "top": 361,
        "up": 0,
        "estimate": False,
    }
    assert got[5] is None and got[6] == "chr-00006"


def test_the_rows_rank_chip_is_the_engines_rank_of_the_cards_holomem():
    """As the engine gives it: Reachable 26 now, 29 with the card (an estimate). On the maxed base
    the engine reads any rank as All 50 and every holomem is at 50 already: no chip."""
    reach = {
        "mine": 24,
        "reachable": 26,
        "after": 29,
        "points_before": 127,
        "points_after": 151,
        "estimate": True,
    }
    maxed = {
        "mine": 24,
        "reachable": 24,
        "after": 50,
        "points_before": 361,
        "points_after": 361,
        "estimate": False,
    }
    got = _run(
        f"""
        const row = p => ({{ act: {{ card: "card-00006-5-uniq-0074-00", kind: "new" }}, per: [null, {{ rank: {{ "chr-00006": p }} }}] }});
        console.log(JSON.stringify([
          M.ownRank(row({json.dumps(reach)}), "reachable", "account"),
          M.ownRank(row({json.dumps(maxed)}), "mine", "maxed"),
          M.ownRank(row({{ ...{json.dumps(reach)}, after: 24, estimate: false }}), "mine", "account"),
        ]));
        """
    )
    assert got[0] == {"from": 26, "to": 29, "estimate": True}
    assert got[1] is None
    assert got[2] == {"from": 24, "to": 24, "estimate": False}


def test_a_run_shows_its_estimates_and_replaces_each_once_its_plan_confirms_it():
    """`progress.provisional` and `progress.confirmed` come in the shape of `evaluation`, limited
    to the rows of the event. A confirmed row replaces its whole row, even down to nothing; an
    estimate never replaces a confirmed row; an action a confirmed event names without a row has
    left the list."""
    key = "m0342/EXPERT/expected"
    objs = [{"song": "m0342", "difficulty": "EXPERT", "objective": "expected", "key": key}]

    def ev(rows, names=None):
        rec = {"base": 3_000_000, "base_team": ["card-l", TEAM[1:]], "actions": rows}
        acts = {n: {"card": n.split(":")[1], "kind": "new"} for n in (names or rows)}
        return {"objectives": {key: rec}, "actions": acts}

    est = ev(
        {
            "new:card-a": _cell(gain_pct=2.0, where="leader", status="provisional", extra="estimate"),
            "new:card-b": _cell(gain_pct=0.5, where="member", status="provisional"),
            "new:card-c": _cell(gain_pct=0.4, where="member", status="provisional"),
        }
    )
    got = _run(
        f"""
        const objs = {json.dumps(objs)}, ctx = {{ bonus: () => 0, obtain: () => null, base: "account" }};
        const view = g => M.rowsOf(M.live(g, objs), ctx).map(x => [x.name, x.x.est, +x.x.pct.toFixed(2)]);
        let g = null;
        const empty = M.live(g, objs);
        g = M.absorb(g, {json.dumps(est)}, true);
        const first = view(g);
        // card-b is confirmed lower, card-a higher; the estimate of card-a that follows is not taken
        g = M.absorb(g, {json.dumps(ev({"new:card-b": _cell(gain_pct=0.2, where="member", status="confirmed")}))});
        g = M.absorb(g, {json.dumps(ev({"new:card-a": _cell(gain_pct=2.5, where="leader")}))});
        g = M.absorb(g, {json.dumps(ev({"new:card-a": _cell(gain_pct=9.0, where="leader", status="provisional")}))}, true);
        const second = view(g);
        const whole = "extra" in g.objectives[{json.dumps(key)}].actions["new:card-a"];
        // card-c is confirmed out of the list (the focus left it out)
        g = M.absorb(g, {json.dumps(ev({}, ["new:card-c"]))});
        const third = view(g);
        console.log(JSON.stringify([empty, M.live(g, objs).live, first, second, whole, third, Object.keys(g.actions)]));
        """
    )
    empty, is_live, first, second, whole, third, names = got
    assert empty is None and is_live
    assert first == [["new:card-a", True, 2.08], ["new:card-b", True, 0.58], ["new:card-c", True, 0.48]]
    assert second == [["new:card-a", False, 2.58], ["new:card-c", True, 0.48], ["new:card-b", False, 0.28]]
    assert whole is False, "a confirmed row replaces the whole row"
    assert third == [["new:card-a", False, 2.58], ["new:card-b", False, 0.28]]
    assert names == ["new:card-a", "new:card-b"]
    # the list holds its order while a row is open or the pointer is over it; new rows go last
    order = _run(
        """
        const rows = ["b", "a", "c", "d"].map(name => ({ name }));
        const names = (prev, frozen) => M.ordered(rows, prev, frozen).map(x => x.name).join("");
        console.log(JSON.stringify([names(["a", "b"], true), names(["a", "b"], false), names([], true)]));
        """
    )
    assert order == ["abcd", "bacd", "bacd"]
    faces = _run(
        """
        const g = M.absorb(null, { objectives: { k: { actions: { "new:card-a": {
          after: { leader: "card-l", members: ["card-m"] }, connect: { board_card: "card-c", displaced: null },
          songs: [{ song: "m1", after: { leader: "card-s", members: [] } }] } } } },
          actions: { "new:card-a": { card: "card-a" } } });
        console.log(JSON.stringify([M.facesWanted(g, { "card-l": {} }), M.facesWanted(null, {})]));
        """
    )
    # the rows' own cards, their teams', their Connect's and their songs' teams', without a face yet
    assert faces == [["card-a", "card-c", "card-m", "card-s"], []]


def test_the_answer_is_only_the_best_so_far_while_a_row_is_still_to_check():
    """A row the screening leaves under the bar can come out of its board plan as the largest:
    while a run goes on the answer is «Best so far» with how many rows are still to check (listed
    or not), and it takes its group's name once the result is whole. A run that failed in part
    never is."""
    key = "m0150/HARD/max"
    objs = [{"song": "m0150", "difficulty": "HARD", "objective": "max", "key": key}]

    def ev(rows):
        rec = {"base": 3_000_000, "base_team": ["card-l", TEAM[1:]], "actions": rows}
        return {
            "objectives": {key: rec},
            "actions": {n: {"card": n.split(":")[1], "kind": "new"} for n in rows},
        }

    est = ev(
        {
            "new:card-a": _cell(gain_pct=2.0, where="leader", status="provisional"),
            "new:card-b": _cell(gain_pct=0.5, where="member", status="provisional"),
            "new:card-z": _cell(gain_pct=0.03, where="member", status="provisional"),
        }
    )
    got = _run(
        f"""
        const objs = {json.dumps(objs)}, ctx = {{ bonus: () => 0, obtain: () => ({{ best: {{ banner: "S", standard: true }} }}), base: "account" }};
        const see = r => {{ const rows = M.rowsOf(r, ctx), hero = M.layoutOf(rows).hero;
          return [hero.name, M.heroLabelOf(hero.group, r), rows.length, M.toCheck(r), M.settled(r)]; }};
        let g = M.absorb(null, {json.dumps(est)}, true);
        const first = see(M.live(g, objs));
        g = M.absorb(g, {json.dumps(ev({"new:card-a": _cell(gain_pct=1.0, where="leader")}))});
        g = M.absorb(g, {json.dumps(ev({"new:card-b": _cell(gain_pct=0.4, where="member")}))});
        const second = see(M.live(g, objs));
        // the one under the bar is confirmed last, over every other
        g = M.absorb(g, {json.dumps(ev({"new:card-z": _cell(gain_pct=4.0, where="leader")}))});
        const third = see(M.live(g, objs));
        const whole = see({{ objectives: objs, evaluation: g }});
        const part = see({{ objectives: objs, evaluation: g, partial: true }});
        // while the screening goes on, the cards it has not reached are still to check too
        const early = M.live(M.absorb(null, {json.dumps(est)}, true), objs);
        const unseen = [
          M.heroLabelOf("lucky", early, {{ stage: "screen", done: 3, total: 44 }}),
          M.heroLabelOf("lucky", early, {{ stage: "plan", done: 44, total: 44, plan_done: 41, plan_total: 44 }}),
        ];
        // the plans' own count and pace, for a stage that sends neither
        const half = M.absorb(M.absorb(null, {json.dumps(est)}, true), {json.dumps(ev({"new:card-b": _cell(gain_pct=0.4, where="member")}))});
        const count = [M.tally(null), M.tally(half), M.paceLeft({{ t: 10, n: 1 }}, {{ t: 40, n: 4 }}, 10),
          M.paceLeft(null, {{ t: 40, n: 4 }}, 10), M.paceLeft({{ t: 10, n: 4 }}, {{ t: 40, n: 4 }}, 10)];
        const act = {{ card: "X", kind: "new" }}, said = (after, role = "leader") => M.sentence(act,
          {{ role, before: {{ leader: "L", members: ["A", "B", "C", "D", "E"] }}, after }}, id => id);
        const words = [said({{ leader: "X", members: ["A", "B", "C", "P", "Q"] }}), said({{ leader: "X", members: ["A", "P", "Q", "R", "S"] }})];
        console.log(JSON.stringify([first, second, third, whole, part, unseen, count, words]));
        """
    )
    assert got[0] == ["new:card-a", "Best so far · 3 to check", 2, 3, False]
    assert got[1] == ["new:card-a", "Best so far · 1 to check", 2, 1, False], "the unlisted row counts"
    assert got[2] == ["new:card-z", "Best so far", 3, 0, False]
    assert got[3] == ["new:card-z", "Best lucky pull", 3, 0, True]
    assert got[4] == ["new:card-z", "Best so far", 3, 0, False]
    assert got[5] == ["Best so far · 44 to check", "Best so far · 3 to check"]
    assert got[6] == [{"confirmed": 0, "total": 0}, {"confirmed": 1, "total": 3}, 60, None, None]
    # three names or more go with commas
    assert got[7] == [
        "New leader · replaces L, D and E · P and Q also join",
        "New leader · replaces L, B, C, D and E · P, Q, R and S also join",
    ]
    page = (STATIC / "up-app.js").read_text(encoding="utf-8")
    # with an answer under it the run is one low strip, with the plans' count and pace
    css = (STATIC / "upgrades.css").read_text(encoding="utf-8")
    assert ".up-prog.low .hb-run-stage,.up-prog.low .o-steps{display:none}" in css, "no chibi in the strip"
    assert 'classList.toggle("low"' in page and "M.paceLeft(" in page
    # the Power-Up line and the count of what is not listed are said of a whole result only
    assert "M.settled(r)" in page and "M.heroLabelOf(" in page and "· estimate" not in page


def test_the_options_button_counts_what_is_not_at_its_default():
    got = _run(
        f"""
        const S = {json.dumps(S0)};
        console.log(JSON.stringify([
          M.moved(S), M.moved({{ ...S, rank: "all50", focus: "tech" }}), M.moved({{ ...S, base: "maxed", rank: "all50" }}),
          M.moved({{ ...S, difficulty: "HARD", order: "max" }}),
        ]));
        """
    )
    assert got == [0, 2, 1, 2]


# ------------------------------------------------------------------ the page


def test_an_opening_states_the_base_the_page_shows_and_the_server_gathers_alike():
    """An estimate made from the planned base (`checked` "opening") starts from the base every row
    starts from: neither the page nor the server calls it an estimate, so the head of the list shows
    the figure of its rows and not one rounded as an estimate's gain is."""
    from hbweb import upgrades as route  # noqa: PLC0415

    key = "rating/chr-00006/max"
    row = {"status": "provisional", "checked": "opening", "before_points": 2080, "after_points": 2084}
    part = {
        "objectives": {key: {"key": key, "base": 2080, "actions": {"new:a": row}}},
        "actions": {"new:a": {"card": "a", "kind": "new"}},
    }
    got = _run(f"console.log(JSON.stringify(M.absorb(null, {json.dumps(part)}, true)));")
    assert got == route.absorb(None, part, True)
    head = got["objectives"][key]
    assert (head["base"], head["base_est"]) == (head["actions"]["new:a"]["before_points"], False)
    page = (STATIC / "up-app.js").read_text(encoding="utf-8")
    assert "round(obj.rec.base" not in page


def test_an_estimate_never_moves_a_confirmed_base_and_the_server_gathers_alike():
    """The base of an objective is an estimate until a confirmed event states it; an estimate
    that comes after changes neither it nor a confirmed row. The server gathers the run's rows by
    the same rules (a page that opens mid-run draws them): the two give the same rows."""
    from hbweb import upgrades as route  # noqa: PLC0415

    key = "m0342/EXPERT/expected"

    def part(base: int, rows: dict, named: list[str] | None = None) -> dict:
        head = {"key": key, "base": base, "base_team": ["l", ["a"]], "actions": rows}
        return {
            "objectives": {key: head},
            "actions": {n: {"card": n, "kind": "new"} for n in (named or rows)},
        }

    events = [
        [part(3_300_000, {"a": {"gain_pct": 2}, "b": {"gain_pct": 1}}), True],
        [part(3_310_000, {"c": {"gain_pct": 0.4}}), True],
        [part(2_900_000, {"a": {"gain_pct": 1.5}}), False],
        [part(3_300_000, {"a": {"gain_pct": 2}, "d": {"gain_pct": 0.2}}), True],
        [part(2_900_000, {}, ["b"]), False],
    ]
    got = _run(
        f"""
        const events = {json.dumps(events)};
        let g = null;
        const bases = [];
        for (const [part, provisional] of events) {{
          g = M.absorb(g, part, provisional);
          bases.push([g.objectives[{json.dumps(key)}].base, g.objectives[{json.dumps(key)}].base_est]);
        }}
        const direct = M.absorb(null, events[2][0]).objectives[{json.dumps(key)}].base_est;
        console.log(JSON.stringify([bases, direct, g]));
        """
    )
    bases, direct, gathered = got
    assert bases == [
        [3_300_000, True],
        [3_310_000, True],
        [2_900_000, False],
        [2_900_000, False],
        [2_900_000, False],
    ]
    assert direct is False
    live = None
    for event, provisional in events:
        live = route.absorb(live, event, provisional)
    assert live == gathered
    assert sorted(gathered["objectives"][key]["actions"]) == ["a", "c", "d"]


def test_a_run_that_fails_in_part_shows_what_it_confirmed_and_counts_the_rest():
    """An `error` with `incomplete` carries the confirmed rows and, without points, the rows that
    failed (`status: "unconfirmed"`). The confirmed ones are drawn as a result that is never
    kept; a failed row is never a row of the list: its card is counted in the notice."""
    got = _run(
        """
        const key = "m0342/EXPERT/expected";
        const row = pct => ({ status: "confirmed", unit: "score", gain_pct: pct, gain_with_power_up_pct: pct,
          before_points: 1000000, after_points: 1000000 * (1 + pct / 100), gain_points: 10000 * pct, role: "member" });
        const lost = (card, kind) => ({ card, kind, status: "unconfirmed", error: "plan did not finish" });
        const payload = { key: "k1", created: 5, incomplete: true, settings: { base: "account" },
          objectives: [{ key, song: "m0342", difficulty: "EXPERT", objective: "expected" }],
          evaluation: {
            actions: { "new:a": { card: "card-00001-5-a", kind: "new" }, "new:b": { card: "card-00002-5-b", kind: "new" },
              "bloom:b": { card: "card-00002-5-b", kind: "bloom" }, "new:c": { card: "card-00003-5-c", kind: "new" },
              "new:d": { card: "card-00004-5-d", kind: "new" } },
            objectives: { [key]: { key, base: 1000000, actions: { "new:a": row(2), "new:b": lost("card-00002-5-b", "new"),
              "bloom:b": lost("card-00002-5-b", "bloom"), "new:c": row(1), "new:d": lost("card-00004-5-d", "new") } } } } };
        const part = M.partialOf(payload);
        const ctx = { bonus: () => 0, obtain: () => null, base: "account" };
        const none = JSON.parse(JSON.stringify(payload));
        for (const name of ["new:a", "new:c"]) none.evaluation.objectives[key].actions[name] = lost("card-x", "new");
        console.log(JSON.stringify([
          part.failed, part.result.partial, part.result.incomplete, Object.keys(part.result.evaluation.actions),
          M.rowsOf(part.result, ctx).map(x => [x.name, Math.round(x.x.points), x.x.est]),
          M.rowsOf(payload, ctx).map(x => x.name), M.partialOf(none), M.partialOf({ incomplete: true }),
          Object.keys(payload.evaluation.objectives[key].actions).length,
        ]));
        """
    )
    failed, partial, incomplete, actions, rows, raw, none, empty, untouched = got
    # two actions of one card count as one card
    assert failed == ["card-00002-5-b", "card-00004-5-d"]
    assert partial is True and incomplete is True
    assert actions == ["new:a", "new:c"]
    assert rows == [["new:a", 20000, False], ["new:c", 10000, False]]
    # even read as it came, a failed row is no row of the list
    assert raw == ["new:a", "new:c"]
    # nothing confirmed: nothing to show
    assert none is None and empty is None
    # the event is left as it came
    assert untouched == 5


@pytest.mark.parametrize(
    ("result", "said"),
    [
        (None, []),
        ({"warnings": [], "not_scored": {}}, []),
        (
            {"warnings": ["EXPERT new:b: not scored: no curve"], "not_scored": {"new:b": "no curve"}},
            [["1 not scored", "new:b: not scored: no curve"]],
        ),
        (
            {
                "warnings": ["catalogue: 1 cards not loaded: x", "EXPERT new:b: not scored: no curve"],
                "not_scored": {"new:b": "no curve"},
            },
            [
                ["1 not scored", "new:b: not scored: no curve"],
                ["1 warning", "catalogue: 1 cards not loaded: x"],
            ],
        ),
    ],
)
def test_the_header_counts_as_not_scored_only_the_actions_without_a_figure(result, said):
    got = _run(f"console.log(JSON.stringify(M.noticesOf({json.dumps(result)}).map(n => [n.text, n.title])));")
    assert got == said


def test_the_page_says_where_it_stands_without_sentences():
    js = (STATIC / "up-app.js").read_text("utf-8")
    for text in (
        "No result for this selection",
        "Not your selection",
        "Run failed",
        "Run cancelled",
        "Checking boards…",
        "Bigger, not now",
        "On a banner",
        "Lucky pull",
        "Not now",
        "Banner closed",
        "You can pick it",
        "could not be calculated",
        "going.partial",
        "doc.failed",
        "Not kept",
        "Boards as they are ",
        "replanned ",
        "Blooms",
        "Any new ★5 at Lv 80: ",
        "In general",
        "Holomem Rating",
        "No banner yet",
        "Banners ",
        "Every song",
        "Holomem Rank",
        "Reachable",
        "All 50",
        "Boards planned",
    ):
        assert text in js, text
    # gone: the old answers that said little, the What's New panel, the filters, a second
    # objective to compare and the materials a bloom does not take
    for gone in (
        "Same team",
        "cost not verified",
        "up-mk con",
        "r.minutes",
        "stat-tile",
        "No open banner",
        "What's New",
        "Clear filters",
        "Your materials",
        "data-also",
        "Small gains",
        "Bigger, but…",
    ):
        assert gone not in js, gone
    html = (STATIC / "upgrades.html").read_text("utf-8")
    assert 'id="pu"' not in html and "/up-app.js" in html and 'id="filt"' not in html
    model = (STATIC / "up-model.js").read_text("utf-8")
    assert (
        "Another copy or Bloom Stone" in model
        and "Best on a banner" in model
        and "Best lucky pull" in model
        and "Best bloom" in model
        and "center socket" in model
    )


def test_a_kept_estimate_is_no_answer_and_is_confirmed_where_it_is():
    """A result can end with estimates (`provisional`, `checked: "opening"`): the answer is its
    largest confirmed row, an estimate is the row a page asks to be confirmed alone, and what the
    confirmation says goes over a copy of the result. While its row is open the row stays listed
    and in its place, and does not go up to be the answer. A run counts as still to check only
    what it is to confirm itself."""
    key = "m0342/EXPERT/expected"
    objs = [{"song": "m0342", "difficulty": "EXPERT", "objective": "expected", "key": key}]

    def ev(rows):
        rec = {"base": 3_000_000, "base_team": ["card-l", TEAM[1:]], "actions": rows}
        return {
            "objectives": {key: rec},
            "actions": {n: {"card": n.split(":")[1], "kind": "new"} for n in rows},
        }

    def est(pct, **kw):
        return _cell(gain_pct=pct, where="member", status="provisional", checked="opening", **kw)

    def sure(pct):
        return _cell(gain_pct=pct, where="member", status="confirmed", checked="plan")

    kept = ev(
        {"new:card-a": est(3.0), "new:card-b": sure(2.0), "new:card-c": est(1.0), "new:card-z": est(0.5)}
    )
    got = _run(
        f"""
        const objs = {json.dumps(objs)}, ctx = {{ bonus: () => 0, obtain: () => ({{ best: {{ banner: "S", standard: true }} }}), base: "account" }};
        const r = {{ objectives: objs, evaluation: {json.dumps(kept)} }};
        const rows = M.rowsOf(r, ctx), names = x => x.map(row => row.name.slice(-1)).join("");
        const hero = (x, opts) => {{ const h = M.layoutOf(x, opts).hero; return h ? h.name.slice(-1) : null; }};
        const first = [names(rows), rows.map(row => +row.x.est).join(""), rows.some(row => row.chk),
          hero(rows, {{ whole: true }}), hero(rows), M.heroLabelOf("lucky", r),
          !!M.estimateOf(r, "new:card-a"), !!M.estimateOf(r, "new:card-b"), !!M.estimateOf(r, "new:card-q"),
          !!M.estimateOf({{ ...r, live: true }}, "new:card-a"), !!M.estimateOf({{ ...r, partial: true }}, "new:card-a")];
        // the open estimate is confirmed far lower: under the bar, yet listed and in its place
        const low = M.overlay(r, {json.dumps(ev({"new:card-a": sure(0.05)}))});
        const order = rows.map(row => row.name);
        const lowRows = M.rowsOf(low, {{ ...ctx, keep: "new:card-a" }});
        const second = [r.evaluation.objectives["{key}"].actions["new:card-a"].status,
          low.evaluation.objectives["{key}"].actions["new:card-a"].status, names(M.rowsOf(low, ctx)),
          names(M.ordered(lowRows, order, true)), !!M.estimateOf(low, "new:card-a"), low.objectives === r.objectives];
        // another one is confirmed far higher: it is the answer once its row is closed, not before
        const high = M.overlay(r, {json.dumps(ev({"new:card-c": sure(5.0)}))});
        const highRows = M.rowsOf(high, {{ ...ctx, keep: "new:card-c" }});
        const third = [names(highRows), names(M.ordered(highRows, order, true)), hero(highRows, {{ whole: true, hold: "new:card-b" }}),
          hero(highRows, {{ whole: true }}), hero(highRows, {{ whole: true, hold: null }}), hero(rows, {{ whole: true, hold: "new:card-a" }})];
        // a run: what it leaves to be opened is not being checked, nor counted
        const g = M.absorb(null, {json.dumps(ev({"new:card-a": est(3.0), "new:card-b": _cell(gain_pct=2.0, where="member", status="provisional"), "new:card-c": _cell(gain_pct=1.0, where="member", status="provisional")}))}, true);
        const run = M.live(g, objs);
        const fourth = [M.rowsOf(run, ctx).map(row => +row.chk).join(""), M.toCheck(run), M.toCheck(run, {{ stage: "screen", done: 40, total: 44 }}),
          M.toCheck(run, {{ stage: "plan", plan_done: 4, plan_total: 10 }}), M.toCheck(run, {{ stage: "plan" }}), M.tally(g),
          M.heroLabelOf("lucky", run, {{ stage: "plan", plan_done: 1, plan_total: 5, verification: true }})];
        const mine = new Set(["j1"]);
        const fifth = [M.isConfirm({{ job_id: "j1" }}, mine), M.isConfirm({{ job_id: "j2", confirm: "new:card-a" }}, mine),
          M.isConfirm({{ job_id: "j2", confirm: null }}, mine), M.isConfirm(null, mine)];
        const c = (song, difficulty, points) => ({{ song, difficulty, points }});
        const charts = M.chartsWith(M.chartsWith(M.chartsWith(null, c("m1", "EXPERT", 5)), c("m2", "HARD", 7)), c("m1", "EXPERT", 9));
        console.log(JSON.stringify([first, second, third, fourth, fifth, charts.map(x => x.song + x.difficulty[0] + x.points).join(" ")]));
        """
    )
    # the estimates are rows like the others (≈), none being checked; the answer is the confirmed one
    assert got[0] == ["abcz", "1011", False, "b", "a", "Best lucky pull", True, False, False, False, False]
    assert got[1] == ["provisional", "confirmed", "bcz", "abcz", False, True], (
        "the kept result is not written on"
    )
    assert got[2] == ["cabz", "abcz", "b", "c", None, "b"]
    assert got[3] == ["011", 2, 6, 6, 2, {"confirmed": 0, "total": 2}, "Best so far · 4 to check"]
    assert got[4] == [True, True, False, False]
    assert got[5] == "m1E9 m2H7"
    page = (STATIC / "up-app.js").read_text(encoding="utf-8")
    css = (STATIC / "upgrades.css").read_text(encoding="utf-8")
    # opening an estimate asks for that row alone, with the result's key
    assert "body: JSON.stringify({ ...M.selection(S), key, confirm: name })" in page
    assert "M.overlay(d.result, ev.confirmed)" in page and "M.isConfirm(run, D.mine)" in page
    assert ">Try again</button>" in page and "Waiting for the run…" in page and "Confirming…" in page
    # the confirmation is no run of the page: it is not read off the server's running state
    for site in ("const run = runOf(d);", "const going = runOf(D.doc);", "const run = runOf(D.doc);"):
        assert site in page
    assert "d.running ||" not in page and "(D.doc || {}).running;" not in page
    # one it does not stream is asked about again until it has ended
    assert (
        "else if ((D.doc || {}).running && !run && !D.cfJob) D.poll = setTimeout(refresh, POLL_MS);" in page
    )
    # an estimate opens in the Optimizer too, and only one a run is to confirm looks in progress
    assert "x.est || hero" not in page and 'x.est ? "" : optimizerHTML' not in page
    assert all("row.chk ?" in line for line in page.splitlines() if "Checking boards…" in line)
    assert ".up-row.chk{border:2px dashed var(--line)}" in css and ".up-row.est{border" not in css
    assert ".up-hero.chk{" in css and ".up-hero.est{" not in css
    # a Holomem Rating run's base team on each song, before any row
    assert "M.chartsWith(D.charts, ev.chart)" in page and "(runOf(d) || {}).charts" in page
