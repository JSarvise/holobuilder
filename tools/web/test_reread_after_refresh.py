"""A Refresh is enough: once the account or the game's data was read again, the open page asks for
everything it kept and draws it, with no reload. In Node, on the pages' own code with stand-in
requests: the Optimizer (`opt-app.js`), its Holomem Rating goal (`opt-rating.js`: the songs' order,
the prediction, a search on the account as it is now) and the shell's watch (`hb-shell.js`).
Without Node the code cannot be run and the tests say so."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"


def _node(script: str, *args: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the pages' code cannot be run here")
    out = subprocess.run(
        [node, "-e", script, str(STATIC), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


LOAD = r"""
const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const tick = () => new Promise(ok => setImmediate(ok));
const source = file => fs.readFileSync(path.join(process.argv[1], file), 'utf8').replace(/\r\n/g, '\n')
  .replace(/^import .*$/gm, '').replace(/^export /gm, '');
"""

RATING = (
    LOAD
    + r"""
const song = (music_id, title, score, extra) => ({ music_id, title, difficulty: 'EXPERT', level: 25, singer_type: 'solo', owned: true, current: null, ...extra });
const NEW = song('m0380', 'Dancing Reed');
const old = { holomem: 'chr-1', name: 'Sora', have_records: true, rating: 171, top: [{ music_id: 'm2', rating: 171 }], ownership: 'known',
  songs: [song('m1', 'Six Trillion'), song('m4', 'Setsunatick'), song('m2', 'Dream', 0, { current: { rating: 171, score: 852977, difficulty: 'EXPERT' } }), song('m3', 'Star')],
  skipped: [{ ...NEW, owned: false, why: 'not owned at your last Refresh' }] };
const fresh = { ...old, rating: 519, top: [{ music_id: 'm2', rating: 519 }], skipped: [],
  songs: [old.songs[0], NEW, old.songs[1], { ...old.songs[2], current: { rating: 519, score: 2594100, difficulty: 'EXPERT' } }, old.songs[3]] };
const MAX = { m1: 3718474, m0380: 3562111, m3: 3529397, m2: 3520858, m4: 3528000 };
const rated = (id, max = MAX[id]) => ({ expected: Math.round(max * .9), max, rating: Math.ceil(max / 5000) });
let serve = old, asked = [], sent = null, es = null, toasts = [], busy = [];
const out = { innerHTML: '', querySelector: () => null };
const ctx = {
  console, JSON, Math, Set, Map, setTimeout, encodeURIComponent, window: {}, document: { getElementById: () => null },
  NOTES: {}, esc: String, fmt: v => String(v), gap: String, toast: t => toasts.push(t), when: String, info: () => '', thumb: String, score: String,
  diffBadge: d => d, cardTitle: () => '', cardHook: () => '', stash() {}, unstash: () => null, effective: s => s, filterMiss: () => null, powerUpBody: () => ({}), partialNote: () => '',
  progressCard: () => ({ update() {}, stop() {}, done() {}, el: {} }), assumptionsOf: () => null, renderTeams() {}, forgetDetails() {}, estimate: () => '', titleCase: String,
  getJSON: async url => { asked.push(url.split('?')[0]); return url.startsWith('/api/rating/status') ? serve : { holomems: [{ chr: 'chr-1', name: 'Sora', rating: serve.rating, rank: 1 }] }; },
  postJSON: async (url, body) => { sent = body; return { job_id: 'j' }; },
  EventSource: function () { es = this; this.close = () => {}; }, fetch: async () => {},
};
vm.runInNewContext(source('opt-rating.js') + '\nthis.api = { showRatingIdle, runRating, rereadRating, loadRatingList, ratingHolomem };', ctx);
const { showRatingIdle, runRating, rereadRating, loadRatingList, ratingHolomem } = ctx.api;
const S = { goal: 'rating', rholomem: 'chr-1', rlevel: 30, rowned: true, rmode: 'each', rboard: 'one', rsort: 'max', rsongs: '5', rteams: 3, cards: 'asis', require: [], exclude: [], targets: [] };
const page = { S, D: { cards: new Map() }, out: () => out, card: () => null, setBusy: on => busy.push(on), onStatus() {}, syncPlay() {} };
const view = () => ({
  rows: [...out.innerHTML.matchAll(/o-rt-title"><b>(.*?)<\/b>/g)].map(m => m[1]),
  ticked: [...out.innerHTML.matchAll(/data-pick="(.*?)" checked/g)].map(m => m[1]),
  top: [...out.innerHTML.matchAll(/<li class="(?:new)?">.*?<span>(.*?)<\/span><span class="num">(.*?)<\/span>/g)].map(m => m[1] + ' ' + m[2]),
  sum: (/<span class="n">(\d+)<\/span>.*?<span class="n hi">(\d+)</.exec(out.innerHTML) || []).slice(1).map(Number),
  skipped: [...((/o-rt-skip[\s\S]*/.exec(out.innerHTML) || [''])[0]).matchAll(/<li>.*?<span>(.*?)<\/span>/g)].map(m => m[1]),
});
const say = ev => es.onmessage({ data: JSON.stringify(ev) });
const finish = async payload => { say({ type: 'result', payload }); say({ type: 'end' }); await tick(); };
const answer = id => ({ ...fresh.songs.find(s => s.music_id === id), rating: rated(id).rating, rows: [{ leader: 'c', members: [], ...rated(id) }] });
(async () => {
  const got = {};
  await loadRatingList(); await showRatingIdle(page); await tick();
  got.open = view();
  // a search under way when the account is read again: it goes on, with the songs it searches
  await runRating(page); await tick();
  got.sent = sent.songs; got.count = sent.song_count === undefined;
  say({ type: 'song', song: answer('m4') }); say({ type: 'song', song: answer('m1') });
  got.running = view();
  serve = fresh; asked = [];
  await rereadRating(page); await tick();
  got.asked = [...asked]; got.whileRunning = view(); got.rating = ratingHolomem('chr-1').rating;
  await finish({ mode: 'each', objective: 'max', songs: ['m1', 'm4', 'm2', 'm3'].map(answer), predicted: {} });
  got.oldAnswer = view();
  // the account read again by somebody else: the page still lists the old songs, the search asks first
  serve = old; await rereadRating(page); serve = fresh; asked = [];
  await runRating(page); await tick();
  got.askedToRun = [...asked]; got.sentFresh = sent.songs;
  await finish({ mode: 'each', objective: 'max', songs: ['m1', 'm0380', 'm4', 'm2', 'm3'].map(answer), predicted: {} });
  got.done = view();
  // an answer with a song the list leaves out: it has its row and its name
  serve = old; await rereadRating(page); got.unlisted = view();
  serve = fresh; S.rmode = 'one'; await showRatingIdle(page); await runRating(page); await tick();
  await finish({ mode: 'one', ranked_by: 'max', one_board: true, songs: fresh.songs,
    rows: [{ leader: 'c', members: [], charts: ['m4', 'm2', 'm1', 'm3', 'm0380'].map(id => ({ ...fresh.songs.find(s => s.music_id === id), ...rated(id) })), predicted: {} }] });
  got.one = view();
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)

BEST = ["Six Trillion", "Dancing Reed", "Star", "Setsunatick", "Dream"]


@pytest.fixture(scope="module")
def rating_page() -> dict:
    return _node(RATING)


def test_the_rows_stay_put_while_searching_and_end_by_rating_then_score(rating_page):
    estimated = ["Six Trillion", "Setsunatick", "Dream", "Star"]
    assert rating_page["open"]["rows"] == estimated
    assert rating_page["running"]["rows"] == estimated
    # Star and Setsunatick rate 706 both: the higher Max goes first
    assert rating_page["done"]["rows"] == BEST
    assert rating_page["one"]["rows"] == BEST


def test_the_prediction_names_its_songs_and_each_has_its_row(rating_page):
    for name in ("done", "unlisted", "one"):
        got = rating_page[name]
        assert got["top"] == ["Six Trillion 744", "Dancing Reed 713", "Star 706"], name
        assert "Dancing Reed" in got["rows"] and got["skipped"] == [], name
    assert rating_page["done"]["sum"] == [519, 744 + 713 + 706]


def test_a_refresh_reads_her_songs_and_rating_again_and_keeps_the_search(rating_page):
    got = rating_page
    assert sorted(got["asked"]) == ["/api/rating", "/api/rating/status"] and got["rating"] == 519
    assert "Dancing Reed" in got["whileRunning"]["rows"] and got["whileRunning"]["skipped"] == []
    # the search running keeps its own songs ticked, and its answer is shown when it ends
    assert got["whileRunning"]["ticked"] == ["m1", "m4", "m2", "m3"]
    assert got["oldAnswer"]["sum"] == [519, 744 + 706 + 706]
    assert got["oldAnswer"]["rows"] == ["Six Trillion", "Star", "Setsunatick", "Dream", "Dancing Reed"]


def test_a_search_asks_for_her_songs_first_and_names_them(rating_page):
    assert rating_page["sent"] == ["m1", "m4", "m2", "m3"] and rating_page["count"]
    assert rating_page["askedToRun"] == ["/api/rating/status"]
    assert rating_page["sentFresh"] == ["m1", "m0380", "m4", "m2", "m3"]


APP = (
    LOAD
    + r"""
const els = new Map(), listeners = {};
const element = id => { if (!els.has(id)) els.set(id, { id, style: { setProperty() {} }, dataset: {}, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, querySelector: k => k.includes('.o-sel >') ? null : element(id + k),
  querySelectorAll: () => [], insertAdjacentHTML() {}, addEventListener() {}, closest: () => element('x'), scrollIntoView() {} }); return els.get(id); };
let asked = [], calls = [], songs = [{ music_id: 'm1', title: 'One', difficulty: 'EXPERT', difficulty_level: 25, notes: 9 }], cards = [{ id: 'c1', owned: false }], picker = null, owned = 1;
const note = name => (...a) => { calls.push(name); };
const base = {
  console, JSON, Math, Date, URLSearchParams, Promise, location: { search: process.argv[2] }, history: { replaceState() {} }, matchMedia: () => ({}), window: {}, setTimeout: fn => setImmediate(fn),
  document: Object.assign(element('document'), { documentElement: element('html'), addEventListener: (t, fn) => { listeners[t] = fn; } }), localStorage: { getItem: () => '{}', setItem() {} },
  byId: element, esc: String, fmt: String, dec: String, gap: String, mmss: String, when: String, toast: t => calls.push('toast ' + t), AC: Array(10).fill(1), normCard: c => c, NO_POWER_UPS: {}, cleanPowerUps() {}, RESET_GAIN: { resetgain: '0', resetsfree: true }, storedOptions: o => o || {}, powerUpOf: () => null, forgetAssumed() {}, HL: 'highlight', isHighlight: s => s === 'highlight', highlightPool: () => ({ pool: [] }), highlightTile: () => '', hlPct: () => 0,
  getJSON: async url => { asked.push(url.split('?')[0]); return url.startsWith('/api/songs') ? { songs } : url.startsWith('/api/collection') ? { cards } : url.startsWith('/api/meta') ? { owned } : {}; },
  postJSON: async () => ({ returncode: 0 }), loadRanks: async () => note('ranks')(), loadGradeRanks: async () => note('grades')(), rereadRating: async () => note('rating')(), loadRatingList: async () => note('list')(), ratingHolomem: () => null, ratingHeader: () => '', levelOptions: () => [30], songCount: S => S.rsongs,
  scoreJob: () => null, eventJob: () => null, ratingJob: () => null, ratingEmpty: () => false, openSongPicker: (_, o) => { picker = o; }, openHolomemPicker() {}, bindOptions: () => new Proxy({}, { get: (_, k) => k === 'count' ? () => 0 : k === 'blocked' ? () => false : note('options.' + k) }),
};
for (const n of ['wirePopovers', 'wireCardDialog', 'showScoreIdle', 'runScore', 'cancelScore', 'forgetDetails', 'redrawDetails', 'stopScoreCheck', 'scoreOptionsMoved', 'showEventIdle', 'runEvent', 'cancelEvent', 'stopEventCheck', 'forgetEventDetails', 'redrawEventDetails',
  'forgetTargetBoards', 'forgetGlyphs', 'paintTargets', 'closeOnBackdrop', 'setPressed', 'setPowerUpNote', 'showRatingIdle', 'runRating', 'cancelRating', 'forgetPicked', 'fitPicked', 'showMaxPoints']) base[n] = note(n);
const ctx = vm.createContext(base);
vm.runInContext(source('hb-refresh.js') + '\n' + source('opt-app.js') + '\nthis.CTX = CTX;', ctx);
const settle = async () => { for (let i = 0; i < 40; i++) await tick(); };
(async () => {
  await settle();
  const got = { opened: [...asked] };
  songs = [...songs, { music_id: 'm2', title: 'Two', difficulty: 'EXPERT', difficulty_level: 25, notes: 9 }]; cards = [{ id: 'c1', owned: true }]; owned = 2;
  asked = []; calls = [];
  await element('refresh').onclick(); await settle();
  got.asked = asked; got.calls = calls; got.songs = ctx.CTX.D.songs.map(s => s.title); got.owned = ctx.CTX.D.cards.get('c1').owned; got.song = ctx.CTX.S.song;
  asked = []; let taken = false;
  if (listeners['hb:data']) await listeners['hb:data']({ preventDefault() { taken = true; } });
  await settle(); got.elsewhere = asked; got.taken = taken;
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)


@pytest.mark.parametrize("goal", ["score", "event_points", "rating"])
def test_the_optimizer_reads_everything_it_kept_again(goal):
    got = _node(APP, f"?goal={goal}&song=m1&holomem=chr-1")
    kept = {"/api/songs", "/api/collection", "/api/event"} | (
        {"/api/event/songs"} if goal == "event_points" else set()
    )
    assert kept <= set(got["opened"]) and kept <= set(got["asked"]) and kept <= set(got["elsewhere"])
    assert got["songs"] == ["One", "Two"] and got["owned"] is True and got["song"] == "m1"
    assert {"rating", "ranks", "grades", "options.cardsMoved", "options.check"} <= set(got["calls"])
    # nothing is searched, and what is on screen is not dropped
    assert not {"runScore", "runEvent", "runRating", "cancelScore", "cancelEvent", "cancelRating"} & set(
        got["calls"]
    )
    assert not [c for c in got["calls"] if "failed" in c] and got["taken"]


SHELL = (
    LOAD
    + r"""
let queue = [], reloads = 0, seen = 0, take = false; const on = {};
const ctx = { console, performance, Promise, setTimeout: (fn, ms) => ms === 2000 ? setImmediate(fn) : 0, clearTimeout() {}, Image: function () {}, location: { reload: () => { reloads++; } }, Event: function (type) { this.type = type; },
  fetch: async url => ({ ok: true, json: async () => url === '/api/app' ? (queue.length > 1 ? queue.shift() : queue[0]) : {} }),
  document: { hidden: false, documentElement: { toggleAttribute() {} }, addEventListener: (t, fn) => { (on[t] = on[t] || []).push(fn); }, dispatchEvent: () => { seen++; return !take; },
    querySelectorAll: () => [{ dataset: { page: 'x' }, setAttribute() {}, querySelector: () => null, appendChild() {}, insertBefore() {} }] } };
ctx.window = { addEventListener: (t, fn) => { (on[t] = on[t] || []).push(fn); } };
const app = (data, refreshing = false) => ({ data, refreshing });
(async () => {
  queue = [app('1')];
  vm.runInNewContext(source('hb-shell.js'), ctx);
  const settle = async () => { for (let i = 0; i < 40; i++) await tick(); }; await settle();
  const show = async (...answers) => { queue = answers; seen = reloads = 0; for (const fn of on.focus) await fn(); await settle(); return { seen, reloads, left: queue.length }; };
  const got = {};
  got.same = await show(app('1'));
  got.moved = await show(app('2', true), app('3', true), app('4'), app('4'));
  got.after = await show(app('4'));
  take = true; got.taken = await show(app('5'), app('5'));
  queue = [app('6')]; await ctx.window.HBShell.current(); got.own = await show(app('6'));
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)


def test_a_page_shown_again_after_a_refresh_elsewhere_reads_again_once_it_is_whole():
    got = _node(SHELL)
    assert got["same"] == {"seen": 0, "reloads": 0, "left": 1}
    # not while the refresh writes: once two stamps agree and it ended
    assert got["moved"] == {"seen": 1, "reloads": 1, "left": 1} and got["after"]["seen"] == 0
    # a page that reads again in place is not loaded again; its own Refresh is no news
    assert got["taken"] == {"seen": 1, "reloads": 0, "left": 1} and got["own"]["seen"] == 0


def test_every_page_with_work_on_screen_takes_the_news_itself():
    keeps = {
        "opt-app.js",
        "ach-app.js",
        "ev-app.js",
        "cards-app.js",
        "cl-app.js",
        "hbd-app.js",
        "hw-app.js",
        "pulls-app.js",
        "pk-app.js",
    }
    took = {p.name for p in STATIC.glob("*-app.js") if re.search(r'"hb:data"', p.read_text("utf-8"))}
    assert took == keeps


def test_the_stamp_moves_with_each_file_a_page_is_drawn_from(monkeypatch, tmp_path):
    from hbweb import about, config

    names = ["CARDS_PATH", "OWNED_PATH", "COLLECTION_PATH", "SNAPSHOT_PATH", "BOARD_STATE_PATH"]
    names += ["INVENTORY_PATH", "HOLOMEM_RATING_PATH", "MUSIC_PATH", "SONG_TITLES_PATH", "CHARTS_PATH"]
    names += ["CHARTS_ALL_PATH", "EVENT_BONUS_PATH", "EVENT_META_PATH"]
    for name in names:
        monkeypatch.setattr(config, name, tmp_path / name)
    stamps = [about.data_stamp()]
    for n, name in enumerate(names):
        (tmp_path / name).write_text("{}", "utf-8")
        os.utime(tmp_path / name, (1_000 + n, 1_000 + n))
        stamps.append(about.data_stamp())
    assert stamps[0] == "0" and len(set(stamps)) == len(names) + 1


def test_a_new_generations_colour_shows_without_a_restart(monkeypatch, tmp_path):
    from hbweb import collection, config

    path = tmp_path / "gen_groups.json"
    monkeypatch.setattr(config, "GEN_GROUPS_PATH", path)
    assert collection.gen_palette() == {}
    path.write_text(json.dumps({"groups": {"g1": {"name": "New", "color": "#111111"}}}), "utf-8")
    assert collection.gen_palette()["New"] == {"c": "#111111", "c2": "#111111"}
