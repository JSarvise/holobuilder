"""What the player has in hand when the account is read again elsewhere (`hb:data`, hb-shell.js)
stays: the Collection's draft, a board test, the event's chapter, what is typed. In Node, on the
pages' own code with stand-in requests. Without Node the code cannot be run and the tests say so."""

from __future__ import annotations

from pathlib import Path

from test_reread_after_refresh import LOAD, RATING, _node

STATIC = Path(__file__).resolve().parent / "static"

# one function (or listener) of a page, from its first line to the closing line at column 0
CUT = r"""
const cut = (file, first) => { const t = source(file), i = t.indexOf(first); if (i < 0) return ''; return t.slice(i, t.indexOf('\n}', i) + 2) + (first.startsWith('document') ? ');' : ''); };
"""

SHELL = (
    LOAD
    + r"""
let clock = 100000, answers = [], seen = 0, reloads = 0, asks = 0, onAsk = () => {}; const on = {};
const add = (t, fn) => { (on[t] = on[t] || []).push(fn); };
const ctx = { performance: { now: () => clock }, Promise, Infinity, setTimeout: (fn, ms) => { if (ms === 2000) { clock += 2000; setImmediate(fn); } return 0; }, clearTimeout() {}, Image: function () {}, Event: function (type) { this.type = type; },
  location: { reload: () => { reloads++; } }, fetch: async url => ({ ok: true, json: async () => { if (url !== '/api/app') return {}; asks++; onAsk(); return answers.length > 1 ? answers.shift() : answers[0]; } }),
  document: { hidden: false, documentElement: { toggleAttribute() {} }, addEventListener: add, dispatchEvent: () => { seen++; return false; },
    querySelectorAll: () => [{ dataset: { page: 'x' }, setAttribute() {}, querySelector: () => null, appendChild() {}, insertBefore() {} }] } };
ctx.window = { addEventListener: add };
const fire = t => { for (const fn of on[t] || []) fn({}); };
(async () => {
  const settle = async () => { for (let i = 0; i < 60; i++) await tick(); };
  answers = [{ data: '1' }]; vm.runInNewContext(source('hb-shell.js'), ctx); await settle();
  const got = {}, shown = async () => { seen = asks = 0; fire('focus'); fire('visibilitychange'); await settle(); return { seen, asks }; };
  // a key every 2 s for the first four asks, then none
  let keys = 4; onAsk = () => { if (keys-- > 0) fire('keydown'); };
  answers = [{ data: '2' }]; got.typing = await shown(); onAsk = () => {};
  got.quiet = await shown();
  if (ctx.window.HBShell.again) ctx.window.HBShell.again();
  got.again = await shown(); got.after = await shown();
  // the server does not answer: what the page knows is not forgotten
  answers = [{}]; await ctx.window.HBShell.current(); answers = [{ data: '3' }]; got.back = (await shown()).seen;
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)


def test_the_news_waits_for_the_typing_to_stop_and_a_failed_reading_is_told_again():
    got = _node(SHELL)
    # asked at 0, 2, 4 and 6 s with a key each: told once 5 s went by without one
    assert got["typing"] == {"seen": 1, "asks": 7}
    # the window shown again with nothing new: one question, whichever event says so
    assert got["quiet"] == {"seen": 0, "asks": 1}
    assert got["again"]["seen"] == 1 and got["after"]["seen"] == 0 and got["back"] == 1


DOC = (
    LOAD
    + r"""
const store = new Map(); let keepsStorage = true;
const ctx = { JSON, Object, Date, fetch: async () => ({}), localStorage: { getItem: k => store.get(k) ?? null, removeItem: k => store.delete(k),
  setItem: (k, v) => { if (!keepsStorage) throw new Error('private'); store.set(k, v); } } };
vm.runInNewContext(source('cards-doc.js') + '\nthis.api = { doc, adopt, setCard, again: typeof readAgain === "function" ? readAgain : adopt };', ctx);
const { doc, adopt, setCard, again } = ctx.api;
const file = level => ({ document: { cards: { a: { level } } }, cards: [] });
const now = () => ({ dirty: doc.dirty, stale: doc.staleDraft, cards: JSON.parse(JSON.stringify(doc.work.cards)) });
const got = {};
adopt(file(10)); setCard('b', { level: 5 });
again(file(20)); got.moved = now();
setCard('c', { level: 6 }); again(file(20)); got.twice = now();
store.clear(); adopt(file(20)); got.reloaded = now();
setCard('b', { level: 5 }); store.clear(); again(file(30)); got.otherTab = now();
setCard('d', { level: 7 }); store.clear(); keepsStorage = false; again(file(30)); got.noStorage = now(); keepsStorage = true;
const mine = JSON.parse(JSON.stringify(doc.work)); again({ document: mine, cards: [] }); got.sameAsFile = now();
again(file(40)); got.clean = now();
console.log(JSON.stringify(got));
"""
)


def test_a_draft_outlives_the_account_read_again_and_still_says_it_is_older():
    got = _node(DOC)
    assert got["moved"] == {"dirty": True, "stale": True, "cards": {"a": {"level": 10}, "b": {"level": 5}}}
    # edited after the news and read again: Save would still put the older values back
    assert got["twice"]["stale"] is True and got["twice"]["cards"]["c"] == {"level": 6}
    assert got["reloaded"] == {"dirty": False, "stale": False, "cards": {"a": {"level": 20}}}


def test_a_draft_stays_when_the_browser_no_longer_holds_its_copy():
    got = _node(DOC)
    # the storage is every tab's: another tab's Save drops the copy, not this page's draft
    assert got["otherTab"] == {"dirty": True, "stale": True, "cards": {"a": {"level": 20}, "b": {"level": 5}}}
    assert got["noStorage"]["dirty"] and got["noStorage"]["cards"]["d"] == {"level": 7}
    assert not got["sameAsFile"]["dirty"] and not got["sameAsFile"]["stale"]
    assert got["clean"] == {"dirty": False, "stale": False, "cards": {"a": {"level": 40}}}


FORM = (
    LOAD
    + CUT
    + r"""
const field = (id, value, options) => ({ id, value, defaultValue: options ? undefined : value, options, sent: [], dispatchEvent(e) { this.sent.push(e.type); } });
const draw = (level, bloom) => ({ drlvl: field('drlvl', level), drbloom: field('drbloom', bloom, ['', '1', '2'].map(v => ({ value: v, defaultSelected: v === bloom }))), drlb: null });
let form = draw('', '1');
const ctx = { S: { open: 'a' }, Event: function (type) { this.type = type; }, byId: id => form[id] || null };
vm.runInNewContext(cut('cards-app.js', 'function heldForm') + '\nthis.held = heldForm;', ctx);
const got = {};
form.drlvl.value = '55'; let back = ctx.held(); form = draw('70', '2'); back();
got.typed = [form.drlvl.value, form.drlvl.sent, form.drbloom.value];   // the bloom was not touched: the account's new one shows
back = ctx.held(); ctx.S.open = 'b'; form = draw('9', '1'); back(); got.other = form.drlvl.value;
console.log(JSON.stringify(got));
"""
)


def test_what_is_typed_on_a_card_and_not_applied_is_put_back():
    assert _node(FORM) == {"typed": ["55", ["input"], "2"], "other": "9"}


BOARD = (
    LOAD
    + CUT
    + r"""
const chars = new Map();
const real = (owned, slots) => chars.set('x', { nodes: ['S-001', 'R-1', 'R-2', 'R-3', 'B-1', 'B-2'].map(id => ({ id, state: owned.includes(id) ? 'owned' : 'open' })), sockets: Object.entries(slots).map(([socket, placed_card]) => ({ socket, placed_card })) });
const ctx = { D: { chars }, Set, Object };
vm.runInNewContext(cut('hbd-app.js', 'function realBoard') + '\n' + cut('hbd-app.js', 'function rebase') + '\nthis.api = { realBoard, rebase };', ctx);
real(['S-001', 'R-1', 'B-1'], { 'S-001': 'c1', 'S-002': 'c2' });
const was = ctx.api.realBoard('x'), test = ctx.api.realBoard('x');
test.nodes.add('R-2'); test.nodes.delete('R-1'); test.slots['S-001'] = 'c9'; test.levels.c9 = 2;
real(['S-001', 'R-1', 'R-3', 'B-2'], { 'S-001': 'c3', 'S-002': 'c4', 'S-003': 'c5' });   // R-3 and B-2 unlocked, B-1 reset
ctx.api.rebase(test, was);
console.log(JSON.stringify({ nodes: [...test.nodes].sort(), slots: test.slots, levels: test.levels }));
"""
)


def test_a_board_test_keeps_its_own_changes_and_follows_the_board_for_the_rest():
    got = _node(BOARD)
    assert got["nodes"] == ["B-2", "R-2", "R-3", "S-001"] and got["levels"] == {"c9": 2}
    assert got["slots"] == {"S-001": "c9", "S-002": "c4", "S-003": "c5"}
    # and it is scored against the board as it is now
    assert "if (again && T.on) scheduleScore();" in (STATIC / "hbd-app.js").read_text("utf-8")


EVENT = (
    LOAD
    + CUT
    + r"""
let asked = [], taken, again = 0, current = 'e-1', chapters = ['e-1', 'e-2'], fail = false; const on = {}, calls = [];
const note = n => async () => { calls.push(n); };
const ctx = { encodeURIComponent, Promise, S: { ev: null, chapter: null, past: null, region: 'jp', kind: 'total', songs: [] }, window: { HBShell: { again: () => { again++; } } }, document: { addEventListener: (t, fn) => { on[t] = fn; } },
  pastURL: (e, c) => `/api/event/past?event=${e}&chapter=${c}`, renderHead: note('head'), renderRules: note('rules'), renderMine: note('mine'), loadCutoffs: note('cutoffs'), loadTop: note('top'), toast() {}, history: { replaceState() {} },
  getJSON: async url => { asked.push(url); if (fail) throw new Error('busy'); const own = /[?&]event=(e-\d|n-\d)/.exec(url); return url.includes('/songs') ? { songs: [{ music_id: 'm', length_permil: 1 }] } : { event: { key: own ? own[1] : current }, chapters: chapters.map(key => ({ key })) }; } };
vm.runInNewContext(cut('ev-app.js', 'async function selectChapter') + '\n' + cut('ev-app.js', 'document.addEventListener("hb:data"') + '\n' + cut('ev-app.js', 'async function reread') + '\nthis.pick = selectChapter;', ctx);
const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
const news = async () => { taken = false; calls.length = asked.length = 0; if (on['hb:data']) on['hb:data']({ preventDefault() { taken = true; } }); await settle(); return { taken, chapter: ctx.S.chapter, region: ctx.S.region, kind: ctx.S.kind, calls: [...calls] }; };
(async () => {
  const got = { empty: (await news()).taken };
  ctx.S.ev = {}; ctx.S.chapter = 'e-1';
  await ctx.pick('e-2'); await settle(); got.chosen = await news();
  await ctx.pick('e-1'); ctx.S.chosen = false; current = 'e-2'; got.running = (await news()).chapter;
  await ctx.pick('e-1'); current = 'n-1'; chapters = ['n-1', 'n-2']; got.next = (await news()).chapter;
  fail = true; got.failed = (await news()).chapter; got.again = again;
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)


def test_the_event_page_stays_on_the_chapter_chosen():
    got = _node(EVENT)
    assert got["empty"] is False  # nothing shown yet: the page loads again
    assert got["chosen"] == {
        "taken": True,
        "chapter": "e-2",
        "region": "jp",
        "kind": "total",
        "calls": ["head", "rules", "mine", "cutoffs", "top"],
    }
    # none chosen: the running one; a chapter of an event that is over: the event now open
    assert got["running"] == "e-2" and got["next"] == "n-1"
    assert got["failed"] == "n-1" and got["again"] == 1


# the page of test_reread_after_refresh.py, its own scenario replaced
LATE = (
    RATING.split("(async () => {")[0].replace(
        "syncPlay() {} };", "syncPlay() {}, rerenderIdle: () => { drawn++; } };"
    )
    + r"""
let drawn = 0;
(async () => {
  const got = {};
  await loadRatingList(); await showRatingIdle(page); await tick();
  // Find best teams, and another goal chosen before her songs answered: that goal's view was held
  // back by the wait, and is drawn when it ends
  const run = runRating(page); S.goal = 'score'; await run; await tick();
  got.goal = { drawn, sent, busy: busy[busy.length - 1] };
  // a song of the answer the list has since left out: its record and what is known of it stay
  S.goal = 'rating'; serve = fresh; await showRatingIdle(page); await runRating(page); await tick();
  await finish({ mode: 'each', objective: 'max', songs: ['m1', 'm0380'].map(id => ({ ...answer(id), owned: null, current: null })), predicted: {} });
  serve = { ...old, skipped: [{ ...NEW, owned: false, why: 'not owned at your last Refresh', current: { rating: 88, score: 440000, difficulty: 'HARD' } }] };
  await rereadRating(page); await tick();
  const row = out.innerHTML.split('class="o-rt-row').find(r => r.includes('<b>Dancing Reed</b>')) || '';
  got.row = { tag: row.includes('New song'), record: row.includes('440000') };
  console.log(JSON.stringify(got));
})().catch(e => { console.error(e); process.exit(1); });
"""
)


def test_a_goal_chosen_while_find_waits_is_drawn_and_a_row_left_out_keeps_its_record():
    got = _node(LATE)
    assert got["goal"] == {"drawn": 1, "sent": None, "busy": False}
    assert got["row"] == {"tag": False, "record": True}


PINS = (
    LOAD
    + CUT
    + r"""
const boxes = { 'pin-require': { value: 'sor' }, 'pin-exclude': { value: '' } }; let focused = null;
const document = { get activeElement() { return focused; } }; focused = boxes['pin-require'];
const make = () => ({ value: '', focus() { focused = this; } });
const ctx = { D: { cards: new Map() }, document, byId: id => ({ querySelector: () => boxes[id] }), targetHolomems() {}, prunePins() {}, paintPowerUp() {}, fillLeaders() { for (const k in boxes) boxes[k] = make(); } };
const t = source('opt-options.js'), i = t.indexOf('function cardsMoved'), line = t.slice(i, t.indexOf('\n', i));
vm.runInNewContext((line.endsWith('}') ? line : t.slice(i, t.indexOf('\n  }', i) + 4)) + '\ncardsMoved();', ctx);
console.log(JSON.stringify({ text: boxes['pin-require'].value, on: focused === boxes['pin-require'] }));
"""
)


def test_the_card_being_looked_for_in_more_options_stays_typed():
    assert _node(PINS) == {"text": "sor", "on": True}
