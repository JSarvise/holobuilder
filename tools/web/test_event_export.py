"""The Event page's Export (`opt-event.js`, `exportTeam`) and every song's detail
(`opt-score.js`, `perSongDetail`), run in Node on the pages' own code: the figure a .hbteam file
is named by is the one the row is ranked by (Event Pt, the MULTI SCORE contribution, Event Song
Score, their Max), and an answer that is no longer a row's last one changes nothing. Without
Node the pages' code cannot be run and the tests say so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"

EXPORT_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const event = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const figure = event.match(/^function poolFigure\([\s\S]*?^\}/m)[0];
const exporter = event.match(/^function exportTeam\([\s\S]*?^\}/m)[0];
const rows = JSON.parse(process.argv[2]);
const keyOf = r => r.leader.id + '|' + r.members.map(m => m.id).sort().join(',');
// the page's own map of details, by row key: each test row's `detail`
const details = new Map(rows.filter(r => r.detail).map(r => [keyOf(r), r.detail]));
const files = [], toasts = [];
const page = {
  details, keyOf, accountMoved: () => false, toast(text) { toasts.push(text); },
  isHighlight: song => song === 'highlight', isEP: S => S.goal === 'event_points', multiOn: S => !!S.multi, chartName: (_ctx, res) => res.chart,
  pointIndex: S => S.boosts,
  exportFile: (body, shown) => { files.push([shown.mode, shown.headline, shown.score]); },
};
page.headline = vm.runInNewContext('(' + event.match(/^function headline\([^\n]+/m)[0] + ')', page);
const save = vm.runInNewContext(figure + '; (' + exporter + ')', page);
for (const [i, row] of rows.entries()) {
  const c = { ctx: { song: () => ({ title: 'A Song' }), D: { cards: new Map() } }, S: { song: row.highlight ? 'highlight' : 'm0001', boosts: 1, goal: row.contribution || row.event_song_score ? 'event_song' : 'event_points', multi: !!row.contribution }, res: { chart: 'Hard 18' }, rows, byMax: !!row.byMax };
  if (row.detail && row.detail.fig) { details.get(keyOf(row)).body = row.detail.body || {}; save(c, i); } else { save(c, i); files.push(null); }
}
console.log(JSON.stringify([files, toasts]));
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    return node


def _event_row(ids: str = "m", **over) -> dict:
    card = {
        "id": "card-00028-5-uniq-0121-00",
        "member": "Himemori Luna",
        "costume_name": "Regal Fluff Pastel",
    }
    members = [
        {"id": f"{ids}{k}", "member": f"Member {k}", "costume_name": f"Outfit {k}"} for k in range(1, 6)
    ]
    return {
        "leader": card,
        "members": members,
        "score": 2640479,
        "event_points": 2640479,
        "member_order": None,
        **over,
    }


def test_an_event_export_is_named_by_the_figure_the_row_is_ranked_by():
    """Event Pt, the MULTI SCORE contribution and Event Song Score, each by its expectation or its
    Max: the file carries the figure the row is ranked by and, beside it, the expected score."""
    boards = {"chr-00028": {"nodes": ["S-001", "B-002"], "slots": {"S-001": "card-00001-5-uniq-0000-00"}}}
    fig = {
        "member_order": ["m3", "m1", "m2", "m5", "m4"],
        "board_state": boards,
        "bench_slots": {"chr-00001": {"S-002": "card-A"}},
    }
    # the whole pool on one setup: its own mean, not the list's (2640479), and its Event Pt
    pooled = {
        "pool": {"song_est": 2600000.4, "song_est_solo": 2500000.4, "multi_score": 2610000.4},
        "pointOptions": [{"points": [1]}, {"points": [777]}],
    }
    X, Y, Z = ([f"{c}{k}" for k in (3, 1, 2, 5, 4)] for c in "xyz")
    rows = [
        _event_row(member_order=["m5", "m4", "m3", "m2", "m1"], detail={"fig": fig}),
        _event_row("n", member_order=["n5", "n4", "n3", "n2", "n1"], board_state=boards, bench_slots={}),
        _event_row(member_order=["m2", "m1", "m3", "m4", "m5"], detail={"fig": fig}, highlight=True),
        _event_row(
            "w",
            detail={"fig": {**fig, "member_order": ["w3", "w1", "w2", "w5", "w4"], **pooled}},
            highlight=True,
        ),
        # the same row ranked by the MULTI SCORE contribution, and before its Event Pt are read
        _event_row("x", detail={"fig": {**fig, "member_order": X, **pooled}}, highlight=True, contribution=1),
        _event_row(
            "y", detail={"fig": {**fig, "member_order": Y, **pooled, "pointOptions": None}}, highlight=True
        ),
        # a row with its own setup for the pool is listed on it: the list's figure is the setup's
        _event_row(
            "z",
            detail={"fig": {**fig, "member_order": Z, **pooled}},
            highlight=True,
            common_board={"team": boards},
        ),
        # a row served without its detail (below the rows the search details), before it arrives
        _event_row("p"),
        _event_row("q", detail={"err": "no detail"}),
        _event_row(
            "s",
            highlight=True,
            event_song_score=2640479,
            event_points=777,
            member_order=[f"s{k}" for k in range(1, 6)],
            common_board={"team": boards},
            detail={"song": "m0342", "fig": {"value": 2700000.1}},
        ),
        # ranked by Max: the whole pool's Max on its one setup, the row's own Max, a pool song's Max
        _event_row(
            "u",
            detail={
                "fig": {
                    **fig,
                    "member_order": [f"u{k}" for k in range(1, 6)],
                    "pool": {**pooled["pool"], "song_max": 2650000.4},
                }
            },
            highlight=True,
            contribution=1,
            byMax=True,
        ),
        _event_row(
            "v",
            highlight=True,
            event_song_score=2640479,
            event_song_score_max=2690001,
            member_order=[f"v{k}" for k in range(1, 6)],
            common_board={"team": boards},
            detail={"song": "m0342", "fig": {"value": 2700000.1, "song_max": 2800000.2}},
            byMax=True,
        ),
    ]
    out = subprocess.run(
        [_node(), "-e", EXPORT_RUN, str(STATIC / "opt-event.js"), json.dumps(rows)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    files, toasts = json.loads(out.stdout)
    assert files[9] == ["Event Song Score", 2700000, 2700000]
    # ranked by Max: the Max is filed, the expectation stays the file's score
    assert files[10] == ["MULTI SCORE contribution (Max)", 2650000, 2600000]
    assert files[11] == ["Event Song Score (Max)", 2800000, 2700000]
    assert files[3] == ["Event Pt", 777, 2600000]
    assert files[4] == ["MULTI SCORE contribution", 2610000, 2600000]
    assert files[5] == ["Mean score", 2500000, 2600000]
    assert files[6] == ["Event Pt", 2640479, 2640479]
    # a row without its detail exports nothing
    assert files[1] is None and files[7] is None and files[8] is None
    assert toasts == ["Wait for the team's details to load, then export"] * 3


SONGS_RUN = r"""
const fs = require('node:fs'), vm = require('node:vm');
const score = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
const code = [/^export function fromRowDetail\([\s\S]*?^\}/m, /^async function perSongDetail\([\s\S]*?^\}/m, /^const SONG_FIELDS = .*$/m,
  /^async function finishSong\([\s\S]*?^\}/m, /^const songsOf = [\s\S]*?\}\;$/m, /^const ONE_SETUP = .*$/m].map(re => score.match(re)[0].replace(/^export /, '')).join('\n');
const asked = [];
const page = {
  accountMoved: () => false, askOn: (_account, url, body) => new Promise((ok, bad) => asked.push({ song: body.song, ok, bad })),
  basisOf: () => 'account', tsBasis: () => 'account', playOf: () => ({}), assumptionsOf: () => null, refineOf: r => r,
  boardDoc: async (c, T, i, det) => { det.doc = det.acct = {}; }, withDistribution: async det => { det.fig.distribution = {}; }, repaint() {},
};
const { perSongDetail, songsOf } = vm.runInNewContext(`${code}; ({ perSongDetail, songsOf })`, page);
(async () => {
  const songs = ['m1', 'm2', 'm3'].map(music_id => ({ music_id, difficulty: 'EXPERT' }));
  const ctx = { S: {}, D: { songs } }, T = { leader: 'L', members: [], chartKeys: ['m1/EXPERT', 'm2/HARD'], setup: 'song', plansSong: true };
  const det = {}, tick = () => new Promise(r => setImmediate(r));
  const open = song => { det.song = song; perSongDetail({ ctx }, T, 0, det); };
  // m1 left for m2 and opened again: two requests of m1, and the first fails after the second answered
  open('m1'); open('m2'); open('m1');
  asked[2].ok({ song_est: 20, song_max: 30, timeline: {} }); await tick();
  asked[0].bad(new Error('too late')); asked[1].ok({ song_est: 1, song_max: 1, timeline: {} }); await tick();
  const first = { err: det.err, value: det.fig && det.fig.value, asked: asked.map(a => a.song) };
  // another song and back: the first is there as it was, nothing asked again
  open('m2'); asked[3].ok({ song_est: 40, song_max: 50, timeline: {} }); await tick(); open('m1'); await tick();
  console.log(JSON.stringify({ first, again: det.fig.value, asked: asked.length, opened: [...det.opened.entries()], songs: songsOf(ctx, T).map(s => s.music_id), all: songsOf(ctx, {}).length }));
})();
"""


def test_a_song_opened_twice_keeps_the_last_answer_and_only_the_averages_songs_open():
    """Every song's detail (`perSongDetail`): an answer or a failure of a request that is no longer the
    row's last one changes nothing, though its song is on screen again; a song already open is not asked
    for again; and the songs offered are those of the row's average."""
    out = subprocess.run(
        [_node(), "-e", SONGS_RUN, str(STATIC / "opt-score.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    assert got["first"] == {"err": None, "value": 20, "asked": ["m1", "m2", "m1"]}
    assert got["again"] == 20 and got["asked"] == 4
    assert got["opened"] == [
        ["m1/EXPERT", {"expected": 20, "max": 30}],
        ["m2/HARD", {"expected": 40, "max": 50}],
    ]
    assert got["songs"] == ["m1", "m2"] and got["all"] == 3
