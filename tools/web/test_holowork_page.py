"""The Holowork page's script (`static/hw-app.js`) run in Node with a stand-in document: an older
answer arriving after a newer one is dropped, the page asks again at the next offer change or end
of a work, and again when it is shown again; a running work counts down to its end and then shows
as finished; a free slot says whether to start or wait. Without Node the script cannot be run and
the test says so."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"

# The page is an ES module that imports the game's rank badge from hb-grade.js; the harness runs
# it as a script, without its import, with a stand-in badge that names the grade it was given.
MODULE = r"""
const asScript = src => src.replace(/\r\n/g, '\n').replace(/^import .*$/gm, '');
const BADGE = (g, o = {}) => `<svg class="hb-grade" data-grade="${g}" width="${o.size}"></svg>`;
// hb-refresh.js stand-ins: no refresh is running and none is asked for
const REFRESH_IDLE = { refreshRunning: async () => false, isRefreshing: () => false,
  runRefresh: async () => ({ ran: false, ok: false, text: '' }), waitRefresh: async () => ({ ran: true, ok: true, text: '' }) };
"""

RUN = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const NOW = 1797382800000;
const els = new Map(), docListeners = {}, timers = [], fetched = [];
const el = sel => {
  if (!els.has(sel)) {
    const listeners = {};
    els.set(sel, { sel, innerHTML: '', textContent: '', hidden: false, value: '', dataset: {}, listeners,
      addEventListener(type, fn) { listeners[type] = fn; }, setAttribute() {}, querySelectorAll: () => [] });
  }
  return els.get(sel);
};
const document = {
  visibilityState: 'visible',
  querySelector: el, querySelectorAll: () => [],
  addEventListener(type, fn) { docListeners[type] = fn; },
};
const page = {
  document, console, URLSearchParams, Number, Math, JSON, String, Object, Infinity,
  Date: class extends Date { constructor(...a) { super(...(a.length ? a : [NOW])); } static now() { return NOW; } },
  localStorage: { getItem: () => null, setItem() {} },
  window: { HBFmt: { time: d => 'T', dur: s => 'D', num: n => String(n), toDate: s => new Date(NOW), ago: () => 'now' } },
  fetch: url => new Promise(ok => fetched.push({ url, ok })),
  setTimeout: (fn, ms) => { timers.push(ms); return timers.length; },
  clearTimeout() {}, setInterval() {},
};
const answer = (name, extra = {}) => ({ json: async () => ({ available: true, now_ms: NOW, last_change_ms: NOW - 3600000,
  next_change_ms: NOW + 3600000, offers_logged: 1, missing: [], milestones: [], assumptions: [],
  slots: [{ slot: 1, name, status: 'free', team: [], offer: {} }], ...extra }) });
const tick = () => new Promise(r => setImmediate(r));
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
(async () => {
  // the first request, then Green switched off before it answered: the second answers first
  el('#prio').listeners.click({ target: { closest: () => ({ dataset: { col: 'green' } }) } });
  fetched[1].ok(answer('newer', { slots: [{ slot: 2, name: 'newer', status: 'working', end_ms: NOW + 600000, team: [], offer: {} }] }));
  await tick();
  fetched[0].ok(answer('older')); await tick();
  const shown = el('#slots').innerHTML;
  const delays = [...timers];
  document.visibilityState = 'hidden'; docListeners.visibilitychange?.();
  const whileHidden = fetched.length;
  document.visibilityState = 'visible'; docListeners.visibilitychange?.();
  console.log(JSON.stringify({ newer: shown.includes('newer'), older: shown.includes('older'), urls: fetched.map(f => f.url),
    delays, whileHidden, afterShown: fetched.length }));
})();
"""
)


def test_the_page_paints_only_its_last_answer_and_asks_again_when_it_may_be_stale():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's script cannot be run here")
    out = subprocess.run(
        [node, "-e", RUN, str(STATIC / "hw-app.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    # each place of the cube priority counts twice the next; a colour switched off counts nothing
    assert got["urls"][:2] == [
        "/api/holowork?objective=green%3A8%2Cyellow%3A4%2Cred%3A2%2Cblue%3A1",
        "/api/holowork?objective=yellow%3A8%2Cred%3A4%2Cblue%3A2",
    ]
    assert got["newer"] is True and got["older"] is False
    # the work in slot 2 ends in 10 minutes, before the next offer change: asked again then
    assert got["delays"] == [601_000]
    assert got["whileHidden"] == 2 and got["afterShown"] == 3


PARTIAL = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const els = new Map();
const el = sel => {
  if (!els.has(sel)) els.set(sel, { innerHTML: '', textContent: '', hidden: false, value: '', dataset: {},
    addEventListener() {}, setAttribute() {}, querySelectorAll: () => [] });
  return els.get(sel);
};
const slot = { slot: 2, name: 'Gaming', status: 'working', end_ms: 1797382800000 + 600000, offer: {},
  team: [{ chr: 'chr-00061', name: 'M61', power: null, prime: false, cube_permil: null }], missing: 'Card power missing.' };
const page = {
  document: { visibilityState: 'visible', querySelector: el, querySelectorAll: () => [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity, Date,
  localStorage: { getItem: () => null, setItem() {} },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => `#${n}`, toDate: () => new Date(), ago: () => 'now' } },
  fetch: async () => ({ json: async () => ({ available: true, next_change_ms: 0, offers_logged: 1, missing: [],
    milestones: [], assumptions: [], slots: [slot] }) }),
  setTimeout: () => 0, clearTimeout() {}, setInterval() {},
};
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
setTimeout(() => console.log(JSON.stringify({ html: el('#slots').innerHTML })), 50);
"""
)


def test_a_member_of_unknown_power_shows_a_dash_and_the_missing_datum():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's script cannot be run here")
    out = subprocess.run(
        [node, "-e", PARTIAL, str(STATIC / "hw-app.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    html = json.loads(out.stdout)["html"]
    assert "M61" in html and "Card power missing." in html
    assert '<span class="hw-pw">—</span>' in html and "#null" not in html and "hw-rk" not in html


def _node(script: str, *args: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's script cannot be run here")
    out = subprocess.run(
        [node, "-e", script, str(STATIC / "hw-app.js"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


LIVE = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const NOW = 1797382800000, END = NOW + 2 * 3600000 + 5 * 60000 + 9000;
let clock = NOW, ticker = null;
const els = new Map();
const el = sel => {
  if (!els.has(sel)) els.set(sel, { innerHTML: '', textContent: '', hidden: false, value: '', dataset: {},
    addEventListener() {}, setAttribute() {}, querySelectorAll: () => [] });
  return els.get(sel);
};
// the status chip as the browser would hold it after the page painted it
const left = { textContent: '' };
const chip = { className: 'hw-st working', textContent: 'Working', dataset: { end: String(END) },
  querySelector: () => left, removeAttribute(k) { delete this.dataset.end; } };
const slots = [
  { slot: 2, name: 'Gaming', status: 'working', end_ms: END, offer: { stars: 3, hours: 8 }, team: [] },
  { slot: 4, name: 'Chat', status: 'finished', end_ms: NOW - 1000, offer: {}, team: [] },
  { slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red' }, team: [], choice: { advice: 'start' },
    rank: 'S', power: 126408, next_rank: null },
  { slot: 3, name: 'Recording', status: 'free', offer: { colour: 'yellow', group: 'gen_1', group_name: 'Gen 1',
    bonus_permil: 100 }, team: [], rank: 'B', power: 90000, next_rank: { rank: 'A', power: 100000 },
    choice: { advice: 'wait', until_ms: NOW, next_change_ms: NOW, hours: 10, other_colour: 'green', chance: 0.5,
      other: 700, here: 0, start: 1, wait: 2 } },
];
const page = {
  document: { visibilityState: 'visible', querySelector: el,
    querySelectorAll: sel => sel === '[data-end]' && chip.dataset.end ? [chip] : [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity,
  Date: class extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } },
  localStorage: { getItem: () => null, setItem() {} },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => String(n), toDate: () => new Date(), ago: () => 'now' } },
  fetch: async () => ({ json: async () => ({ available: true, next_change_ms: NOW + 3600000, offers_logged: 1,
    missing: [], milestones: [], slots }) }),
  setTimeout: () => 0, clearTimeout() {}, setInterval: fn => { ticker = fn; },
};
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
setImmediate(() => setImmediate(() => {
  const html = el('#slots').innerHTML;
  clock = NOW + 1000; ticker();
  const ticking = left.textContent;
  clock = END + 1; ticker();
  console.log(JSON.stringify({ html, now: el('#hwnow').innerHTML, meta: el('#hwmeta').innerHTML, ticking,
    after: chip.textContent, cls: chip.className }));
}));
"""
)


def test_a_running_work_counts_down_and_then_waits_to_be_collected():
    got = _node(LIVE)
    html = got["html"]
    assert 'data-end="' in html and "2:05:09" in html and "8 h" in html
    assert got["ticking"] == "2:05:08"
    assert got["after"] == "Finished" and got["cls"] == "hw-st finished"
    assert "Collect it in the game" in html


def test_each_free_slot_says_start_or_wait_for_which_colour_and_keeps_how_far_it_looked_in_a_tooltip():
    html = _node(LIVE)["html"]
    singing, recording = html.split("Singing", 1)[1].split("Recording", 1)
    assert "Start now" in singing and "Weighed" not in singing
    assert (
        '<div class="hw-choice wait" title="Weighed to T: the next offers at T, then 10 h of work.">'
        in recording
    )
    assert "Wait for Green</b>" in recording and "New offers at T" in recording
    # what the objective's units say is not the player's business: no "pays 700", no "1 starting now"
    assert "700" not in recording and "starting now" not in recording and "waiting" not in recording


def test_the_page_sets_no_chance_and_no_return_time():
    html = (STATIC / "holowork.html").read_text("utf8")
    for gone in ('id="pg"', 'id="visit"', "Back in", "chance", "Assumptions", "assumed"):
        assert gone not in html, gone


def test_the_summary_shows_the_slots_in_the_games_order_with_what_to_do_and_until_when():
    got = _node(LIVE)
    now = got["now"]
    assert '<div class="hw-clock"><span>Next offers</span><b>T</b>' in now
    assert '<span>in <b id="hwnext">D</b></span>' in now
    tiles = now.split('<a class="hw-link')[1:]
    assert [t.split("<strong>", 1)[1].split("<", 1)[0] for t in tiles] == [
        "Singing",
        "Gaming",
        "Recording",
        "Chat",
    ]
    singing, gaming, recording, chat = tiles
    assert singing.startswith(' start" href="#hw-slot-1"') and "<b>Start now</b>" in singing
    assert gaming.startswith(' work"') and "<b>Working</b><span>ends T</span>" in gaming
    # waiting: the colour to wait for, its cube, and when the next offers come
    assert recording.startswith(' wait"') and "<b>Wait for Green</b><span>New offers at T</span>" in recording
    assert 'src="/itemicon/item-skill_tree_allmember-1"' in recording
    assert chat.startswith(' done"') and "<b>Collect</b>" in chat
    # the chance of a colour and the objective's units are the page's own: never shown
    assert "%" not in now and "700" not in now and "Going for" not in now
    assert "Next change" not in got["meta"]


def test_a_slot_starting_now_says_when_it_would_end_and_everything_it_pays():
    script = LIVE.replace(
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red' },",
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red', hours: 4 },"
        " rewards: [{ item: 'item-coin', quantity: 9 }, { item: 'item-skill_tree_card-1', quantity: 2 },"
        " { item: 'item-skill_tree_leader-1', quantity: 7 }],",
        1,
    )
    singing = _node(script)["now"].split("<strong>Singing</strong>", 1)[1].split("</a>", 1)[0]
    assert '<span>ends <time data-hours="4">T</time></span>' in singing
    # every reward with its quantity, the offer's own colour first, whatever pays more of another
    paid = [
        (i.split('src="/itemicon/', 1)[1].split('"', 1)[0], i.split('data-miss="1">', 1)[1].split("<", 1)[0])
        for i in singing.split("<em>", 1)[1].split("</em>", 1)[0].split("<i ")[1:]
    ]
    assert paid == [("item-skill_tree_leader-1", "7"), ("item-coin", "9"), ("item-skill_tree_card-1", "2")]


def test_ranks_are_the_games_badges_and_the_offer_names_its_prime_members():
    html = _node(LIVE)["html"]
    singing, recording = html.split("Singing", 1)[1].split("Recording", 1)
    assert '<svg class="hb-grade" data-grade="S" width="44">' in singing and "hw-rk" not in html
    assert '<span class="hw-pwi" title="Total power"></span><span class="hw-v">126408</span>' in singing
    assert '<svg class="hb-grade" data-grade="A" width="22"></svg> at 100000' in recording
    assert '<i class="hw-tag p">Prime Members</i>Gen 1 · +10 % power' in recording
    assert "Prime Members" not in singing


def test_a_power_estimated_without_the_boards_file_is_marked_and_an_exact_one_is_not():
    card = "{ chr: 'chr-00060', name: 'M60', card_id: 'card-00060-4-uniq-0000-00', power: 40000, estimated: true }"
    script = LIVE.replace(
        "bonus_permil: 100 }, team: [], rank: 'B', power: 90000,",
        "bonus_permil: 100 }, team: [" + card + "], rank: 'B', power: 90000, power_estimated: true,",
        1,
    )
    html = _node(script)["html"]
    singing, recording = html.split("Singing", 1)[1].split("Recording", 1)
    assert (
        '<span class="hw-pwi" title="Estimated total power"></span><span class="hw-v">≈90000</span>'
        in recording
    )
    assert '<span class="hw-pw">≈40000</span>' in recording
    assert '<span class="hw-pwi" title="Total power"></span><span class="hw-v">126408</span>' in singing
    assert "≈" not in singing


def test_the_page_takes_its_badge_from_the_games_rank_icon_module():
    src = (STATIC / "hw-app.js").read_text("utf8")
    assert 'import { badge } from "/hb-grade.js";' in src
    assert "export function badge(" in (STATIC / "hb-grade.js").read_text("utf8")
    assert '<script type="module" src="/hw-app.js">' in (STATIC / "holowork.html").read_text("utf8")


def test_the_power_icon_shows_only_once_the_games_picture_loads():
    src = (STATIC / "hw-app.js").read_text("utf8")
    css = (STATIC / "holowork.css").read_text("utf8")
    assert "probe.onload = () => document.body.classList.add(cls)" in src
    assert 'whenLoaded("/ui/nav/ui_999_ico_work.png", "hw-icon")' in src
    assert ".hw-sum .hw-pwi{display:none;" in css and ".hw-icon .hw-sum .hw-pwi{display:block}" in css


PROTECT = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const NOW = 1797382800000;
const els = new Map(), store = new Map(), winL = {};
const el = sel => {
  if (!els.has(sel)) {
    const listeners = {};
    els.set(sel, { innerHTML: '', textContent: '', hidden: false, disabled: false, open: false, dataset: {}, listeners,
      addEventListener(type, fn) { listeners[type] = fn; }, setAttribute() {}, querySelectorAll: () => [],
      showModal() { this.open = true; }, close() { this.open = false; } });
  }
  return els.get(sel);
};
// the Optimizer's stored state: its own options and a target it already had
store.set('hb.optimizer', JSON.stringify({ goal: 'score', targets: [{ chr: 'chr-9', node: 'B-001', mode: 'buy' }] }));
const board_nodes = { max: { cube: 200, lesson: 300 },
  nodes: { 'Y-010': { category: 'cube', permil: 40 }, 'Y-013': { category: 'cube', permil: 80 },
    'Y-008': { category: 'lesson', permil: 60 } },
  holomems: [
    { chr: 'chr-1', name: 'One', bonus: { cube: 120 }, nodes: ['Y-010', 'Y-013'], missing: ['Y-008'] },
    { chr: 'chr-2', name: 'Two', bonus: { lesson: 60 }, nodes: ['Y-008'], missing: ['Y-010', 'Y-013'] },
    { chr: 'chr-3', name: 'Three', bonus: {}, nodes: [], missing: ['Y-008', 'Y-010', 'Y-013'] },
  ] };
const slots = [{ slot: 3, name: 'Recording', status: 'free', offer: { rewards: [{ item: 'item-skill_tree_allmember-1' }] },
  team: [{ chr: 'chr-1', name: 'One', power: 1 }, { chr: 'chr-2', name: 'Two', power: 1 }, { chr: 'chr-3', name: 'Three', power: 1 }] }];
const page = {
  document: { visibilityState: 'visible', querySelector: el, querySelectorAll: () => [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity, Set, Map, Date,
  localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, v),
    removeItem: k => store.delete(k) },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => String(n), toDate: () => new Date(), ago: () => 'now' },
    addEventListener(type, fn) { winL[type] = fn; } },
  fetch: async () => ({ json: async () => ({ available: true, next_change_ms: NOW + 3600000, offers_logged: 1,
    missing: [], milestones: [], slots, board_nodes }) }),
  setTimeout: () => 0, clearTimeout() {}, setInterval() {},
};
const targets = () => JSON.parse(store.get('hb.optimizer')).targets;
const MINE_JS = { chr: 'chr-9', node: 'B-001', mode: 'buy' };
const setTargets = t => store.set('hb.optimizer', JSON.stringify({ goal: 'score', targets: t }));
const press = (sel, dataset) => el(sel).listeners.click({ target: { closest: s => s.includes(Object.keys(dataset)[0] === 'protect' ? 'data-protect]' : 'data-protect-slot') ? { dataset } : null } });
const pick = (sel, dataset) => el(sel).listeners.click({ target: { closest: () => ({ dataset }) } });
const go = () => el('#hwpsave').listeners.click();
const dialog = () => ({ open: el('#hwprot').open, title: el('#hwpt').textContent, table: el('#hwpprev').innerHTML,
  button: el('#hwpsave').textContent, disabled: el('#hwpsave').disabled, msg: el('#hwpmsg').textContent,
  options: !el('#hwpopts').hidden });
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
setImmediate(() => setImmediate(() => {
  const out = { section: el('#ns').innerHTML, slot: el('#slots').innerHTML, hidden: el('#nsec').hidden };
  // One, Cube: the table first, nothing written until Save
  press('#ns', { protect: 'chr-1' });
  out.preview = dialog(); out.untouched = targets();
  go();
  out.saved = dialog(); out.one = targets(); out.row = el('#ns').innerHTML;
  out.goal = JSON.parse(store.get('hb.optimizer')).goal;
  go();
  out.undone = targets(); out.closed = !el('#hwprot').open;
  // a target set by hand: Protect turns it to Keep only and says so; Undo brings it back as it was
  const hand = [{ chr: 'chr-9', node: 'B-001', mode: 'buy' }, { chr: 'chr-1', node: 'Y-010', mode: 'buy' },
    { chr: 'chr-1', node: 'Y-008', mode: 'keep' }];
  setTargets(hand);
  press('#ns', { protect: 'chr-1' });
  out.change = dialog().table;
  go(); out.changed = targets(); go(); out.handBack = targets();
  // Remove, Cube: every Cube target of One goes, its Lesson Pt one stays; Undo restores it all
  press('#ns', { protect: 'chr-1' });
  pick('#pact', { act: 'remove' });
  out.remove = dialog();
  go(); out.removed = targets(); go(); out.removeBack = targets();
  // Undo is refused once something else changed the targets
  press('#ns', { protect: 'chr-1' });
  pick('#pact', { act: 'remove' });
  go();
  setTargets([]);
  go();
  out.late = dialog(); out.lateTargets = targets();
  el('#hwpcancel').listeners.click();
  setTargets([{ chr: 'chr-9', node: 'B-001', mode: 'buy' }]);
  // Two: Lesson Pt too (remembered for the rows), then Buy if possible
  press('#ns', { protect: 'chr-2' });
  pick('#pscope', { cat: 'lesson' });
  out.scope = JSON.parse(store.get('hb.holowork')).scope;
  out.keepOnly = dialog().table;
  pick('#pmode', { buy: '1' });
  out.buy = dialog().table; out.buySaved = JSON.parse(store.get('hb.holowork')).buy;
  pick('#pscope', { cat: 'lesson' }); pick('#pscope', { cat: 'cube' });
  out.lastScope = JSON.parse(store.get('hb.holowork')).scope;
  el('#hwpcancel').listeners.click();
  out.cancelled = targets();
  // a free slot's team: what the slot pays, whatever the rows' choice
  press('#slots', { protectSlot: '3' });
  out.teamDialog = dialog();
  go(); out.team = targets(); out.teamSlot = el('#slots').innerHTML;
  // Remove announces One's Y-010; the Optimizer adds Y-013 before Save: Save removes nothing,
  // draws the table again, and the next Save removes what it now lists
  const y010 = { chr: 'chr-1', node: 'Y-010', mode: 'keep' }, y013 = { chr: 'chr-1', node: 'Y-013', mode: 'buy' };
  setTargets([MINE_JS, y010]);
  press('#ns', { protect: 'chr-1' });
  pick('#pact', { act: 'remove' });
  out.announced = dialog().table;
  setTargets([MINE_JS, y010, y013]);
  go();
  out.stale = dialog(); out.staleTargets = targets();
  go(); out.restated = targets();
  el('#hwpcancel').listeners.click();
  // the same from another tab: the storage event draws the open table again
  setTargets([MINE_JS, y010]);
  press('#ns', { protect: 'chr-1' });
  pick('#pact', { act: 'remove' });
  setTargets([MINE_JS, y010, y013]);
  winL.storage({ key: 'hb.optimizer' });
  out.otherTab = dialog();
  el('#hwpcancel').listeners.click();
  // Undo puts back the stored bytes: no key at all, or a document written by hand
  store.delete('hb.optimizer');
  press('#ns', { protect: 'chr-1' }); go(); go();
  out.noKey = store.has('hb.optimizer');
  const raw = '{ "goal": "score" }';
  store.set('hb.optimizer', raw);
  press('#ns', { protect: 'chr-1' }); go(); out.rawSaved = targets(); go();
  out.rawBack = store.get('hb.optimizer');
  // settings that do not read as JSON: Save writes nothing and says why
  store.set('hb.optimizer', '{broken');
  press('#ns', { protect: 'chr-1' }); go();
  out.broken = store.get('hb.optimizer'); out.brokenDialog = dialog();
  el('#hwpcancel').listeners.click();
  console.log(JSON.stringify(out));
}));
"""
)


MINE = {"chr": "chr-9", "node": "B-001", "mode": "buy"}


def test_protect_shows_which_nodes_it_writes_and_how_before_saving_and_undo_restores_them():
    got = _node(PROTECT)
    assert got["hidden"] is False
    # who holds a bonus, one dot per node; Three holds none
    assert "One" in got["section"] and "Two" in got["section"] and "Three" not in got["section"]
    assert "+12 %" in got["section"] and "1 holomems hold no Holowork node." in got["section"]
    one = got["section"].split("One", 2)[2].split("hw-ns-row", 1)[0]
    assert '<i class="o" title="Y-010 +4 % · owned"></i>' in one
    assert '<i class="m" title="Y-008 +6 % · missing"></i>' in one
    assert 'data-protect="chr-1" aria-haspopup="dialog">Protect</button>' in one
    # the dialog names the holomem, lists each node under its mode, and writes nothing yet
    pre = got["preview"]
    assert pre["open"] and pre["title"] == "One" and pre["options"] and pre["button"] == "Save"
    assert "Adds to Secondary targets · 2" in pre["table"]
    assert "<th>Keep only</th><th>Buy if possible</th>" in pre["table"]
    assert (
        '<tr><th scope="row">One</th><td><span>Y-010</span><span>Y-013</span></td><td>—</td></tr>'
        in pre["table"]
    )
    assert got["untouched"] == [MINE]
    keep = [
        {"chr": "chr-1", "node": "Y-010", "mode": "keep"},
        {"chr": "chr-1", "node": "Y-013", "mode": "keep"},
    ]
    assert got["one"] == [MINE, *keep] and got["goal"] == "score"
    saved = got["saved"]
    assert (
        saved["button"] == "Undo"
        and not saved["options"]
        and "Saved to Secondary targets · 2" in saved["table"]
    )
    row = got["row"].split("One", 2)[2].split("hw-ns-row", 1)[0]
    assert (
        ">Targets · 2</button>" in row
        and '<i class="o t keep" title="Y-010 +4 % · owned · Keep only"></i>' in row
    )
    assert got["undone"] == [MINE] and got["closed"]


# The same panel with a Connect over One's Y-010 (+2200 permil: 40 x 3.2 + 80 = 208) and Four,
# who holds Y-010 alone under the same Connect: 128, past the nodes' own +12 % with Y-013 missing.
CONNECTED = PROTECT.replace("max: { cube: 200, lesson: 300 }", "max: { cube: 120, lesson: 60 }").replace(
    "{ chr: 'chr-1', name: 'One', bonus: { cube: 120 }, nodes: ['Y-010', 'Y-013'], missing: ['Y-008'] },",
    "{ chr: 'chr-1', name: 'One', bonus: { cube: 208 }, nodes: ['Y-010', 'Y-013'], missing: ['Y-008'],"
    " connect: { 'Y-010': 2200 } },"
    " { chr: 'chr-4', name: 'Four', bonus: { cube: 128 }, nodes: ['Y-010'], missing: ['Y-008', 'Y-013'],"
    " connect: { 'Y-010': 2200 } },",
)


def test_the_node_bonus_counts_the_connect_and_full_means_every_node_owned():
    assert CONNECTED != PROTECT
    section = _node(CONNECTED)["section"]
    one = section.split("One", 2)[2].split("hw-ns-row", 1)[0]
    assert '<span class="hw-mt full" title="Cube: +20.8 % with Connect · nodes up to +12 %">' in one
    assert '<i class="o" title="Y-010 +4 % · Connect +220 % · owned"></i>' in one
    assert '<i class="o" title="Y-013 +8 % · owned"></i>' in one
    four = section.split("Four", 2)[2].split("hw-ns-row", 1)[0]
    assert '<span class="hw-mt" title="Cube: +12.8 % with Connect · nodes up to +12 %">' in four


# The same panel where One's S-004 holds a Connect over its Y-010 (a cube node) and Two's S-003
# one over its Y-008 (Lesson Pt); the hand-set targets already keep One's S-004.
SOCKETED = (
    PROTECT.replace(
        "nodes: ['Y-010', 'Y-013'], missing: ['Y-008'] },",
        "nodes: ['Y-010', 'Y-013'], missing: ['Y-008'], sockets: { 'S-004': ['Y-010'] } },",
    )
    .replace(
        "nodes: ['Y-008'], missing: ['Y-010', 'Y-013'] },",
        "nodes: ['Y-008'], missing: ['Y-010', 'Y-013'], sockets: { 'S-003': ['Y-008'] } },",
    )
    .replace(
        "{ chr: 'chr-1', node: 'Y-008', mode: 'keep' }];",
        "{ chr: 'chr-1', node: 'Y-008', mode: 'keep' }, { chr: 'chr-1', socket: 'S-004', mode: 'keep' }];",
    )
    # Five's S-002 raises a cube node and a Lesson Pt node it holds
    .replace(
        "    { chr: 'chr-3', name: 'Three',",
        "    { chr: 'chr-5', name: 'Five', bonus: { cube: 40, lesson: 60 }, nodes: ['Y-008', 'Y-010'],"
        " missing: ['Y-013'], sockets: { 'S-002': ['Y-008', 'Y-010'] } },\n    { chr: 'chr-3', name: 'Three',",
    )
    .replace(
        "  el('#hwpcancel').listeners.click();\n  console.log(JSON.stringify(out));",
        "  el('#hwpcancel').listeners.click();\n"
        "  setTargets([MINE_JS, { chr: 'chr-5', node: 'Y-008', mode: 'keep' }, { chr: 'chr-5', node: 'Y-010', mode: 'keep' },"
        " { chr: 'chr-5', socket: 'S-002', mode: 'keep' }]);\n"
        "  press('#ns', { protect: 'chr-5' }); pick('#pact', { act: 'remove' }); out.fiveScope = JSON.parse(store.get('hb.holowork')).scope;"
        " go(); out.fiveRemoved = targets();\n"
        "  console.log(JSON.stringify(out));",
    )
)


def test_protect_keeps_the_sockets_whose_card_raises_the_protected_nodes():
    assert SOCKETED.count("sockets:") == 3 and "fiveRemoved" in SOCKETED
    got = _node(SOCKETED)
    s004 = {"chr": "chr-1", "socket": "S-004", "mode": "keep"}
    # One, Cube: the socket over Y-010 is listed and kept with its nodes; Undo takes it back
    pre = got["preview"]["table"]
    assert "Adds to Secondary targets · 3" in pre
    assert "<td><span>Y-010</span><span>Y-013</span><span>S-004</span></td><td>—</td>" in pre
    keep = [{"chr": "chr-1", "node": n, "mode": "keep"} for n in ("Y-010", "Y-013")]
    assert got["one"] == [MINE, *keep, s004]
    assert ">Targets · 3</button>" in got["row"].split("One", 2)[2].split("hw-ns-row", 1)[0]
    assert got["undone"] == [MINE]
    # a socket already kept by hand is not written again
    assert "S-004" not in got["change"]
    # Remove, Cube: the socket goes with the cube nodes, and Undo brings it back
    assert "Removes from Secondary targets · 2" in got["remove"]["table"]
    assert "<td><span>S-004</span></td><td><span>Y-010</span></td>" in got["remove"]["table"]
    assert got["removed"] == [MINE, {"chr": "chr-1", "node": "Y-008", "mode": "keep"}]
    assert s004 in got["removeBack"]
    # Two's socket raises a Lesson Pt node: kept only once Lesson Pt is protected
    assert "<td><span>Y-008</span><span>S-003</span></td><td>—</td>" in got["keepOnly"]
    # the team's slot pays cubes: One's S-004, not Two's S-003
    places = {(t["chr"], t.get("socket") or t["node"]) for t in got["team"]}
    assert ("chr-1", "S-004") in places and ("chr-2", "S-003") not in places
    # Remove, Cube, on Five: Y-010 goes; S-002 stays, it still raises the kept Lesson Pt Y-008
    assert got["fiveScope"] == ["cube"]
    assert got["fiveRemoved"] == [
        MINE,
        {"chr": "chr-5", "node": "Y-008", "mode": "keep"},
        {"chr": "chr-5", "socket": "S-002", "mode": "keep"},
    ]


def test_undo_restores_the_targets_set_by_hand_and_remove_takes_only_the_chosen_kinds():
    got = _node(PROTECT)
    hand = [
        MINE,
        {"chr": "chr-1", "node": "Y-010", "mode": "buy"},
        {"chr": "chr-1", "node": "Y-008", "mode": "keep"},
    ]
    # a hand-set Buy if possible becomes Keep only, and the table says what it was
    assert "<span>Y-010<small>was Buy if possible</small></span><span>Y-013</span>" in got["change"]
    assert got["changed"] == [
        MINE,
        {"chr": "chr-1", "node": "Y-008", "mode": "keep"},
        {"chr": "chr-1", "node": "Y-010", "mode": "keep"},
        {"chr": "chr-1", "node": "Y-013", "mode": "keep"},
    ]
    assert got["handBack"] == hand
    # Remove, Cube: the hand-set cube target goes, the Lesson Pt one and others' stay
    rm = got["remove"]
    assert rm["button"] == "Remove" and "Removes from Secondary targets · 1" in rm["table"]
    assert "<td>—</td><td><span>Y-010</span></td>" in rm["table"]
    assert got["removed"] == [MINE, {"chr": "chr-1", "node": "Y-008", "mode": "keep"}]
    assert got["removeBack"] == hand
    # targets changed elsewhere after Save: Undo writes nothing and says why
    assert (
        got["lateTargets"] == [] and got["late"]["disabled"] and "Undo is not possible" in got["late"]["msg"]
    )


def test_protect_writes_the_chosen_kinds_and_mode_and_a_team_what_its_slot_pays():
    got = _node(PROTECT)
    assert got["scope"] == ["cube", "lesson"]
    # Two owns only Y-008 (Lesson Pt); with Leave, its missing cube nodes are not written
    assert "<td><span>Y-008</span></td><td>—</td>" in got["keepOnly"]
    assert "<td><span>Y-008</span></td><td><span>Y-010</span><span>Y-013</span></td>" in got["buy"]
    assert got["buySaved"] is True
    # the last kind cannot be switched off; Cancel writes nothing
    assert got["lastScope"] == ["cube"] and got["cancelled"] == [MINE]
    assert 'data-protect-slot="3"' in got["slot"] and ">Protect team</button>" in got["slot"]
    team = got["teamDialog"]
    assert team["title"] == "Recording team" and "Adds to Secondary targets · 6" in team["table"]
    assert {(t["chr"], t["node"], t["mode"]) for t in got["team"]} == {
        ("chr-9", "B-001", "buy"),
        ("chr-1", "Y-010", "keep"),
        ("chr-1", "Y-013", "keep"),
        ("chr-2", "Y-010", "buy"),
        ("chr-2", "Y-013", "buy"),
        ("chr-3", "Y-010", "buy"),
        ("chr-3", "Y-013", "buy"),
    }
    assert ">Team targets · 6</button>" in got["teamSlot"]


def test_an_offer_the_master_lacks_still_shows_its_stars_team_and_why_there_is_no_forecast():
    fishing = (
        "{ slot: 5, name: 'Fishing', status: 'finished', end_ms: NOW - 1000, offer: { id: 'w5', stars: 4 },"
        " team: [{ chr: 'chr-00060', name: 'M60', card_id: 'card-00060-4-uniq-0000-00', power: 40000 }],"
        " missing: 'Not in the local master data: no forecast.' },"
        "\n  { slot: 6, name: 'Slot 6', status: 'unknown', offer: { id: 'w6', stars: 2 }, team: [] },"
    )
    html = _node(LIVE.replace("const slots = [\n", "const slots = [\n  " + fishing + "\n", 1))["html"]
    fish, other = html.split("Fishing", 1)[1].split("Slot 6", 1)
    assert "★4" in fish and "M60" in fish and "no forecast" in fish and "Collect it in the game" in fish
    assert "★2" in other and "Not in the local master data: no forecast." in other


def test_a_member_is_drawn_as_its_card_with_power_prime_and_node_bonus_and_its_name_in_the_tooltip():
    card = (
        "{ chr: 'chr-00060', name: 'M60', card_id: 'card-00060-4-uniq-0000-00', title: 'Night Deck', type: 'Cute',"
        " rarity: '4★', level: 80, bloom: 3, power: 40000, prime: true, node_permil: 120 }"
    )
    script = LIVE.replace(
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red' }, team: [],",
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red' }, team: [" + card + "],",
        1,
    ).replace(
        "window: { HBFmt:",
        'window: { HBCard: { face: (c, o) => `<div class="gc gc-sq" data-card="${c.id}|${c.type}|${c.rarity}|${c.level}|'
        '${c.bloom}|${o.square}|${o.role}"></div>` }, HBFmt:',
        1,
    )
    html = _node(script)["html"]
    singing = html.split("Singing", 1)[1].split("Recording", 1)[0]
    assert 'data-card="card-00060-4-uniq-0000-00|Cute|4★|80|3|true|false"' in singing
    assert 'title="Night Deck · M60"' in singing and "/chricon/" not in singing.split("hw-team", 1)[1]
    assert '<span class="hw-pw">40000</span>' in singing
    assert "Prime</i>" in singing and "+12 %</i>" in singing
    assert html.count('class="hw-mem hw-vacant"><span class="hw-slotbox">') >= 4


def test_the_prime_members_line_shows_the_groups_faces():
    script = LIVE.replace(
        "bonus_permil: 100 }, team: []",
        "bonus_permil: 100, prime: [{ chr: 'chr-00035', name: 'Laplus' }, { chr: 'chr-00036', name: 'Lui' }] }, team: []",
        1,
    )
    html = _node(script)["html"]
    group = html.split('class="hw-group"', 1)[1].split("</p>", 1)[0]
    assert group.count('class="hw-pf"') == 2 and 'title="Laplus"' in group and "/chricon/chr-00036" in group


def test_the_page_loads_the_card_face_and_unit_labels():
    html = (STATIC / "holowork.html").read_text("utf8")
    for asset in ("/hb-card.css", "/hb-gens.js", "/hb-card.js"):
        assert asset in html, asset


SQUARE = r"""
const fs = require('node:fs'), vm = require('node:vm');
const window = {};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), { window, String, parseInt });
const card = { id: 'card-00060-4-uniq-0000-00', member: 'M60', type: 'Cute', rarity: '4★', level: 80, bloom: 3 };
console.log(JSON.stringify({ sq: window.HBCard.face(card, { square: true, role: false, w: 200 }),
  port: window.HBCard.face(card, { role: false }) }));
"""


def test_the_card_face_has_the_games_square_card_for_a_lineup():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the card face cannot be run here")
    out = subprocess.run(
        [node, "-e", SQUARE, str(STATIC / "hb-card.js")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = json.loads(out.stdout)
    assert "gc-sq" in got["sq"] and "/cardart/thumb/card-00060-4-uniq-0000-00?w=200" in got["sq"]
    assert "<em>3</em>" in got["sq"] and "<b>80</b>" in got["sq"]
    # the portrait other pages draw is unchanged
    assert "gc-sq" not in got["port"] and "/cardart/vert/card-00060-4-uniq-0000-00?w=400" in got["port"]
    css = (STATIC / "hb-card.css").read_text("utf8")
    assert (
        ".gc.gc-sq .gc-face { aspect-ratio:1;" in css
        and ".gc.gc-sq .gc-stars, .gc.gc-sq .gc-clip { display:none; }" in css
    )


def test_the_offer_card_carries_the_works_cover_icon_and_bait_picture():
    script = LIVE.replace(
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red' },",
        "{ slot: 1, name: 'Singing', status: 'free', offer: { colour: 'red', asset: 'work-001', stars: 3, hours: 8 },"
        " rewards: [{ item: 'park_fishing_bait-008', name: 'Seaweed', quantity: 4 },"
        " { item: 'item-skill_tree_leader-1', name: 'Red Cube', quantity: 21 }],",
        1,
    )
    sections = _node(script)["html"].split("<section ")[1:]
    singing = next(s for s in sections if "Singing" in s)
    recording = next(s for s in sections if "Recording" in s)
    assert '<div class="hw-cover"><img src="/workart/work-001.webp" alt=""' in singing
    cover = singing.split('<div class="hw-cover">', 1)[1].split("</div>", 1)[0]
    assert "★3" in cover and "8 h" in cover
    assert 'onerror="this.parentNode.remove()"' in cover and "classList.add('has-cover')" in cover
    assert '<img class="hw-wi" src="/workart/work-001_icon.webp?w=64"' in singing
    assert 'src="/workart/bait-008.webp"' in singing and 'src="/itemicon/item-skill_tree_leader-1"' in singing
    # an offer without pictures keeps its plain header
    assert "hw-cover" not in recording and "hw-wi" not in recording


def test_the_cover_hides_the_headers_stars_and_duration_once_it_loads():
    css = (STATIC / "holowork.css").read_text("utf8")
    assert ".hw-cover{display:none;" in css and ".has-cover .hw-cover{display:block}" in css
    assert ".has-cover .dlg-h > .hw-stars,.has-cover .dlg-h > .hw-hrs{display:none}" in css


def test_the_cover_is_shown_whole_never_cropped():
    css = (STATIC / "holowork.css").read_text("utf8")
    rule = css.split(".hw-cover img{", 1)[1].split("}", 1)[0]
    assert "aspect-ratio:2/1" in rule and "width:100%" in rule
    assert "max-height" not in rule and "object-fit:cover" not in rule


def test_the_offers_keep_two_columns_on_the_narrowest_page():
    # body's min-width (1280 px) leaves 1139 px of content: two 540 px columns and the gap fit
    css = (STATIC / "holowork.css").read_text("utf8")
    assert ".hw-slots{display:grid;grid-template-columns:repeat(auto-fill,minmax(540px,1fr));gap:24px" in css
    assert 2 * 540 + 24 <= 1139


def test_the_offer_board_shows_behind_the_page_once_its_pictures_load():
    # a stand-in Image: the header strip loads, the background is missing (a 404)
    script = (
        LIVE.replace(
            "const page = {\n  document: { visibilityState: 'visible', querySelector: el,",
            "const BODY = { cls: [], vars: {}, classList: { add: c => BODY.cls.push(c) },"
            " style: { setProperty: (k, v) => { BODY.vars[k] = v; } } };\n"
            "class Image { set src(u) { this.u = u; setImmediate(() => u.includes('head_') ? this.onload?.() : this.onerror?.()); } }\n"
            "const page = {\n  Image,\n  document: { body: BODY, visibilityState: 'visible', querySelector: el,",
            1,
        )
        .replace(
            "missing: [], milestones: [], slots })",
            "missing: [], milestones: [], slots, board_art: { head: 'head_area-a01.webp', bg: 'bg_area-a01.webp' } })",
            1,
        )
        .replace(
            "console.log(JSON.stringify({ html,",
            "setImmediate(() => console.log(JSON.stringify({ body: BODY.cls, vars: BODY.vars, html,",
            1,
        )
        .replace(
            "after: chip.textContent, cls: chip.className }));",
            "after: chip.textContent, cls: chip.className })));",
            1,
        )
    )
    got = _node(script)
    assert got["body"] == ["hw-head"]
    assert got["vars"] == {"--hw-head": 'url("/workart/head_area-a01.webp")'}
    css = (STATIC / "holowork.css").read_text("utf8")
    assert ".hw-head header.pg{background:linear-gradient(90deg,rgb(14 13 32 / .86) 0 80%" in css
    assert (
        ".hw-bg main{background:linear-gradient(rgb(14 13 32 / .84),rgb(14 13 32 / .84)),var(--hw-bg)" in css
    )


# The cube priority, from what the page had stored: `STORED` is the localStorage value.
PRIO = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const els = new Map(), store = new Map(), fetched = [];
const el = sel => {
  if (!els.has(sel)) {
    const listeners = {};
    els.set(sel, { innerHTML: '', textContent: '', hidden: false, value: '', dataset: {}, listeners,
      addEventListener(type, fn) { listeners[type] = fn; }, setAttribute() {}, querySelectorAll: () => [] });
  }
  return els.get(sel);
};
if (STORED !== null) store.set('hb.holowork', STORED);
const page = {
  document: { visibilityState: 'visible', querySelector: el, querySelectorAll: () => [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity, Set, Date,
  localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, v) },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => String(n), toDate: () => new Date(), ago: () => 'now' } },
  fetch: url => { fetched.push(decodeURIComponent(url.split('objective=')[1])); return new Promise(() => {}); },
  setTimeout: () => 0, clearTimeout() {}, setInterval() {},
};
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
const chip = col => ({ target: { closest: () => ({ dataset: { col } }) } });
const out = { first: fetched[0], chips: el('#prio').innerHTML };
const prio = el('#prio').listeners;
prio.keydown({ key: 'ArrowLeft', preventDefault() {}, ...chip('red') });
out.left = fetched.at(-1);
prio.click(chip('blue'));
out.blueOff = fetched.at(-1);
prio.click(chip('blue'));
out.blueOn = fetched.at(-1);
prio.drop({ preventDefault() {}, dataTransfer: { getData: () => 'blue' }, ...chip('green') });
out.dropped = fetched.at(-1);
const asked = fetched.length;
for (const c of ['green', 'yellow', 'red']) prio.click(chip(c));
out.alone = fetched.at(-1);
prio.click(chip('blue'));
out.refused = fetched.length - asked;
out.saved = JSON.parse(store.get('hb.holowork'));
console.log(JSON.stringify(out));
"""
)


def _prio(stored: object) -> dict:
    value = json.dumps(None if stored is None else json.dumps(stored))
    return _node(PRIO.replace("const fs = ", f"const STORED = {value};\nconst fs = ", 1))


def test_the_cube_priority_weighs_each_place_twice_the_next_and_reorders_and_switches_colours():
    got = _prio(None)
    assert got["first"] == "green:8,yellow:4,red:2,blue:1"
    chips = got["chips"]
    assert chips.index('data-col="green"') < chips.index('data-col="blue"')
    assert '<em>1</em><img class="hw-cube" src="/itemicon/item-skill_tree_allmember-1"' in chips
    # Red one place left, Blue off then back on at the end, then dropped on Green: first
    assert got["left"] == "green:8,red:4,yellow:2,blue:1"
    assert got["blueOff"] == "green:8,red:4,yellow:2"
    assert got["blueOn"] == "green:8,red:4,yellow:2,blue:1"
    assert got["dropped"] == "blue:8,green:4,red:2,yellow:1"
    # the last colour on cannot be switched off
    assert got["alone"] == "blue:8" and got["refused"] == 3
    assert got["saved"]["order"] == ["blue", "green", "yellow", "red"]
    assert got["saved"]["off"] == ["green", "yellow", "red"] and "obj" not in got["saved"]


def test_an_objective_stored_before_the_priority_list_keeps_its_first_colour():
    # one colour goes first, the others after it, all on
    alone = _prio({"obj": "yellow", "mix": {"green": 2, "yellow": 1}, "buy": True})
    assert alone["first"] == "yellow:8,green:4,red:2,blue:1"
    assert "<em>Off</em>" not in alone["chips"]
    # a mix is its colours by weight, a weight of 0 off
    mix = _prio({"obj": "mix", "mix": {"green": 1, "yellow": 0, "red": 3, "blue": 0.5}})
    assert mix["first"] == "red:8,green:4,blue:2"


ACHIEVEMENTS = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const els = new Map(), store = new Map();
const el = sel => {
  if (!els.has(sel)) {
    const listeners = {};
    els.set(sel, { innerHTML: '', textContent: '', hidden: false, value: '', dataset: {}, listeners,
      addEventListener(type, fn) { listeners[type] = fn; }, setAttribute(k, v) { this[k] = v; }, querySelectorAll: () => [] });
  }
  return els.get(sel);
};
const step = (n, progress, threshold, q, extra = {}) => ({ chr: `chr-${n}`, name: `M${n}`, progress, threshold,
  remaining: threshold - progress, rewards: [{ item: 'item-skill_tree_allmember-1', name: 'Green Cube', quantity: q }],
  slot: null, ...extra });
// 20 greens in 1 work, 20 in 4, 30 in 2, 40 in 100 ...; one placed in slot 3, one at work
const achievements = [step(1, 0, 1, 20), step(2, 1, 5, 20, { slot: 3 }), step(3, 28, 30, 30, { working: true }),
  step(4, 100, 200, 40), ...Array.from({ length: 8 }, (_, i) => step(10 + i, 0, 10, 20))];
const page = {
  document: { visibilityState: 'visible', querySelector: el, querySelectorAll: () => [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity, Set, Date,
  localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, v) },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => String(n), toDate: () => new Date(), ago: () => 'now' } },
  fetch: async () => ({ json: async () => ({ available: true, next_change_ms: 0, offers_logged: 1, missing: [],
    milestones: [], achievements, slots: [{ slot: 3, name: 'Recording', status: 'free', offer: {}, team: [] }] }) }),
  setTimeout: () => 0, clearTimeout() {}, setInterval() {},
};
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
const page1 = () => ({ html: el('#ms').innerHTML });
setImmediate(() => setImmediate(() => {
  const out = { first: page1() };
  el('#mssort').listeners.click({ target: { closest: () => ({ dataset: { sort: 'prize' } }) } });
  out.prize = page1(); out.saved = JSON.parse(store.get('hb.holowork')).sort;
  el('#mssort').listeners.click({ target: { closest: () => ({ dataset: { sort: 'near' } }) } });
  out.near = page1();
  console.log(JSON.stringify(out));
}));
"""
)


def _names(html: str) -> list[str]:
    return [
        r.split("<b title=", 1)[1].split(">", 1)[1].split("<", 1)[0]
        for r in html.split('class="hw-ms-row"')[1:]
    ]


def test_achievement_steps_are_all_shown_in_the_order_chosen():
    got = _node(ACHIEVEMENTS)
    first = got["first"]
    # 20 in 1 work, then 30 in 2, then 20 in 4, then the 20-in-10 ones by name, then 40 in 100
    order = ["M1", "M3", "M2", "M10", "M11", "M12", "M13", "M14", "M15", "M16", "M17", "M4"]
    assert _names(first["html"]) == order
    m2 = first["html"].split(">M2<", 1)[1].split("hw-ms-row", 1)[0]
    assert '<a class="hw-tag in" href="#hw-slot-3">In Recording</a>' in m2 and "1 / 5 · 4 to go" in m2
    assert '<i class="hw-tag">Working</i>' in first["html"].split(">M3<", 1)[1].split("hw-ms-row", 1)[0]
    assert 'src="/itemicon/item-skill_tree_allmember-1"' in m2 and ">20</span>" in m2
    # a new order is remembered
    assert _names(got["prize"]["html"])[:2] == ["M4", "M3"] and len(_names(got["prize"]["html"])) == 12
    assert got["saved"] == "prize"
    assert _names(got["near"]["html"])[:3] == ["M1", "M3", "M2"]


def test_save_writes_only_the_list_it_showed_and_undo_puts_back_the_stored_bytes():
    got = _node(PROTECT)
    y010 = {"chr": "chr-1", "node": "Y-010", "mode": "keep"}
    y013 = {"chr": "chr-1", "node": "Y-013", "mode": "buy"}
    assert "Removes from Secondary targets · 1" in got["announced"]
    # Y-013 appeared after the table was drawn: Save writes nothing and shows the new list
    stale = got["stale"]
    assert got["staleTargets"] == [MINE, y010, y013]
    assert stale["button"] == "Remove" and "Removes from Secondary targets · 2" in stale["table"]
    assert "check the list and save again" in stale["msg"]
    assert got["restated"] == [MINE]
    other = got["otherTab"]
    assert "Removes from Secondary targets · 2" in other["table"] and "another tab" in other["msg"]
    assert got["noKey"] is False
    assert {t["node"] for t in got["rawSaved"]} == {"Y-010", "Y-013"}
    assert got["rawBack"] == '{ "goal": "score" }'


def test_save_never_replaces_optimizer_settings_it_cannot_read():
    got = _node(PROTECT)
    assert got["broken"] == "{broken"
    dialog = got["brokenDialog"]
    assert dialog["button"] == "Save" and "unreadable: nothing was saved" in dialog["msg"]


REFRESH = (
    MODULE
    + r"""
const fs = require('node:fs'), vm = require('node:vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const els = new Map();
const el = sel => {
  if (!els.has(sel)) {
    const listeners = {}, label = { textContent: 'Refresh' };
    els.set(sel, { innerHTML: '', textContent: '', hidden: true, value: '', dataset: {}, listeners, disabled: false,
      addEventListener(type, fn) { listeners[type] = fn; }, setAttribute() {}, querySelectorAll: () => [],
      querySelector: () => label, label });
  }
  return els.get(sel);
};
let fetches = 0, reloads = 0, answer = null;
const seen = [];
// hb-refresh.js stand-in: the state changes the page is told of, then the answer given
const runRefresh = async onChange => { onChange(true); seen.push([el('#hwrefresh').disabled, el('#hwrefresh').label.textContent]);
  onChange(false); return answer; };
let busy = false;
const page = {
  document: { visibilityState: 'visible', querySelector: el, querySelectorAll: () => [], addEventListener() {} },
  console, URLSearchParams, Number, Math, JSON, String, Object, Infinity, Set, Date,
  localStorage: { getItem: () => null, setItem() {} },
  location: { reload: () => { reloads++; } },
  window: { HBFmt: { time: () => 'T', dur: () => 'D', num: n => String(n), toDate: () => new Date(), ago: () => 'now' } },
  fetch: async () => { fetches++; return { json: async () => ({ available: true, next_change_ms: 0, offers_logged: 1,
    missing: [], milestones: [], slots: [] }) }; },
  setTimeout: () => 0, clearTimeout() {}, setInterval() {},
  refreshStubs: {
    runRefresh: async onChange => runRefresh(c => { busy = c; onChange(c); }),
    isRefreshing: () => busy,
    // a refresh already running when the page opens: the button waits for it like the Optimizer's
    refreshRunning: async () => RUNNING_AT_LOAD,
    waitRefresh: async onChange => { busy = true; onChange(true); waited.push(el('#hwrefresh').label.textContent);
      busy = false; onChange(false); return { ran: true, ok: true, text: 'Refresh finished.' }; },
  },
};
const RUNNING_AT_LOAD = process.argv[2] === 'running', waited = [];
vm.runInNewContext(asScript(src), Object.assign(page, { badge: BADGE, ...REFRESH_IDLE, ...(page.refreshStubs || {}) }));
const tick = () => new Promise(r => setImmediate(r));
(async () => {
  await tick(); await tick();
  const out = { atLoad: fetches, waited, reloadsAtLoad: reloads };
  if (RUNNING_AT_LOAD) { console.log(JSON.stringify(out)); return; }
  answer = { ran: true, ok: true, text: 'Refresh finished.' };
  await el('#hwrefresh').listeners.click(); await tick();
  out.full = { reloads, fetches, during: seen[0], after: [el('#hwrefresh').disabled, el('#hwrefresh').label.textContent] };
  answer = { ran: true, ok: false, text: 'Refresh exited 2: partial (see the server log).' };
  await el('#hwrefresh').listeners.click(); await tick();
  out.partial = { reloads, fetches, empty: el('#empty').textContent, hidden: el('#empty').hidden };
  answer = { ran: false, ok: false, text: 'Refresh failed: x' };
  await el('#hwrefresh').listeners.click(); await tick();
  out.failed = { reloads, fetches, empty: el('#empty').textContent };
  answer = { ran: true, ok: true, text: 'Refresh finished. New cards: x.', note: 'New cards: x.' };
  await el('#hwrefresh').listeners.click(); await tick();
  out.noted = { reloads, fetches, empty: el('#empty').textContent };
  console.log(JSON.stringify(out));
})();
"""
)


def test_refresh_is_the_optimizers_and_loads_the_page_again_once_it_ran_in_full():
    got = _node(REFRESH)
    n = got["atLoad"]
    # while it runs the button is off and says so; a full refresh loads the page again
    assert got["full"]["during"] == [True, "Refreshing…"]
    assert got["full"]["after"] == [False, "Refresh"]
    assert got["full"]["reloads"] == 1 and got["full"]["fetches"] == n
    # a partial one reads the slots again and says what happened; a failed one only says it
    assert got["partial"]["reloads"] == 1 and got["partial"]["fetches"] == n + 1
    assert (
        got["partial"]["empty"] == "Refresh exited 2: partial (see the server log)."
        and not got["partial"]["hidden"]
    )
    assert got["failed"]["reloads"] == 1 and got["failed"]["fetches"] == n + 1
    assert got["failed"]["empty"] == "Refresh failed: x"
    # a full one with a note reads the slots again too: loading the page would drop the note
    assert got["noted"] == {"reloads": 1, "fetches": n + 2, "empty": "Refresh finished. New cards: x."}


def test_a_refresh_running_when_the_page_opens_keeps_the_button_busy_then_loads_the_page_again():
    got = _node(REFRESH, "running")
    assert got["waited"] == ["Refreshing…"] and got["reloadsAtLoad"] == 1


def test_both_refresh_buttons_share_one_call():
    shared = (STATIC / "hb-refresh.js").read_text("utf8")
    assert '"/api/refresh"' in shared and "refresh_running" in shared
    for page in ("hw-app.js", "opt-app.js"):
        src = (STATIC / page).read_text("utf8")
        assert 'from "/hb-refresh.js"' in src, page
        assert "/api/refresh" not in src and "await new Promise(ok => setTimeout(ok, 10000))" not in src, page
    assert 'id="hwrefresh"' in (STATIC / "holowork.html").read_text("utf8")
