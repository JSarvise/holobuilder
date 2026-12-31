"""The optimizer page's own code around a finished answer (`opt-app.js`, `opt-rating.js`,
`opt-score.js`), run in Node: which options take a Holomem Rating answer off the page, how its search
ends when the stream is cut, and which team the list keeps chosen. Without Node the tests skip."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent / "static"
# `page(name, expression, context)`: a page module without its imports, `expression` its value
PRELUDE = r"""
const fs = require('node:fs'), vm = require('node:vm');
const read = name => fs.readFileSync(process.argv[1] + '/' + name + '.js', 'utf8').split(String.fromCharCode(13)).join('');
const page = (name, expression, context = {}) => vm.runInNewContext(
  read(name).replace(/^import .*$/gm, '').replace(/^export /gm, '') + '\n' + expression,
  { NOTES: {}, effective: s => s, setTimeout, ...context });
const say = value => console.log(JSON.stringify(value));
"""


def _run(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    out = subprocess.run(
        [node, "-e", PRELUDE + script, str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


CHANGED = r"""
const noop = () => {}, seen = [];
const S = { goal: 'rating', require: [], exclude: [], auto: false, sort: 'avg' };
let drawn = 0;
const changed = vm.runInNewContext(read('opt-app').match(/async function changed\(key\) \{[\s\S]*?\n\}/)[0] + '\nchanged', {
  S, save: noop, runningJob: noop, applyGoal: noop, O: { check: noop, prunePins: noop }, syncDifficulty: noop,
  isRating: () => S.goal === 'rating', isEvent: () => false, renderFresh: noop, setProv: noop, showSong: noop,
  scoreOptionsMoved: noop, showIdle: () => { drawn++; } });
const rating = page('opt-rating', '({ runKey })', { assumptionsOf: () => null, powerUpBody: () => ({}) });
(async () => {
  for (const [key, value] of [['require', ['a']], ['exclude', ['b']], ['auto', true], ['platform', 'pc'], ['pool', '5star'], ['nooverlap', true], ['loutfit', 'c']]) {
    const before = rating.runKey(S);
    S[key] = value; drawn = 0;
    await changed(key);
    seen.push([key, rating.runKey(S) !== before, drawn]);
  }
  S.goal = 'score'; drawn = 0; S.auto = false;
  await changed('auto');
  say({ seen, score: drawn });
})();
"""


def test_a_rating_answer_leaves_the_page_when_any_option_of_its_search_changes():
    """Pinning or banning a card, Auto, the platform, the pool: each is another Rating search, so the
    page is drawn again and the answer to the old one is not shown as the new one's. A Score answer
    stays, with its own line saying it is for the previous options."""
    got = _run(CHANGED)
    assert [k for k, moved, drawn in got["seen"] if moved and drawn != 1] == []
    assert all(moved for _k, moved, _drawn in got["seen"])
    assert got["score"] == 0


CUT = r"""
const ends = (events, cut) => new Promise(done => {
  let stream, busy = null; const said = [], cards = [];
  const rating = page('opt-rating', 'render = () => {}; remember = () => {}; ({ runRating, ratingJob, answer: () => result })', {
    assumptionsOf: () => null, powerUpBody: () => ({}), forgetDetails() {}, filterMiss: () => '',
    progressCard: () => ({ stop() { cards.push('stop'); }, done() { cards.push('done'); }, update() {} }), toast: m => said.push(m),
    accountIs() {}, postJSON: async () => ({ job_id: 'test' }), getJSON: async () => ({ holomem: 'chr-00031', songs: [{ music_id: 'm1' }] }),
    EventSource: class { constructor() { stream = this; } close() {} },
  });
  rating.runRating({ S: { goal: 'rating', rholomem: 'chr-00031', rmode: 'each', require: [], exclude: [] },
    D: { cards: new Map() }, setBusy: v => { busy = v; }, rerenderIdle() {} }).then(() => {
    for (const ev of events) stream.onmessage({ data: JSON.stringify(ev) });
    if (cut) stream.onerror();
    const answer = rating.answer();
    done({ busy, running: !!rating.ratingJob(), answer: answer ? answer.doc : null, said, cards });
  });
});
const doc = { type: 'result', payload: { songs: [] } }, end = { type: 'end' };
(async () => say([await ends([doc, end], false), await ends([doc], true), await ends([doc, end], true), await ends([], true)]))();
"""


def test_a_rating_answer_received_before_the_stream_is_cut_is_shown_and_the_search_is_over():
    whole, cut, late, lost = _run(CUT)
    assert whole == {"busy": False, "running": False, "answer": {"songs": []}, "said": [], "cards": ["done"]}
    assert cut == whole and late == whole
    assert lost["busy"] is False and lost["running"] is False and lost["answer"] is None
    assert lost["said"] == ["Lost the search's event stream."] and lost["cards"] == ["stop"]


NOTE = r"""
const { partialNote } = page('opt-util', '({ partialNote })', { window: {}, document: { addEventListener() {} } });
const shown = ['opt-score', 'opt-event', 'opt-rating', 'cl-search'].map(name => /\$\{partialNote\((res\.doc|res|doc|a\.payload)\)\}/.test(read(name)));
say([partialNote({ partial: 2 }), partialNote({ materials_failed: ['no materials'] }), partialNote(null), shown, partialNote({ unscored: 1 }), partialNote({ partial: 1, unscored: 1 })]);
"""


def test_an_answer_that_lost_teams_to_a_failure_says_so_in_one_line_on_every_page():
    note, unpaid, none, shown, never, both = _run(NOTE)
    assert note == "Incomplete: some teams could not be scored. Search again to retry them."
    assert unpaid == none == "" and shown == [True] * 4
    # searching again is offered only for teams it may recover
    assert never == "Some teams could not be scored." and both == note


UNIQUE = r"""
const { shownRows } = page('hb-rank', '({ shownRows })');
const drawn = [], told = [], list = {}, detail = { innerHTML: '', getBoundingClientRect: () => ({ top: 0 }) };
const out = { innerHTML: '', querySelector: q => (q === '.o-sel > .o-team' ? detail : q === ':scope > .o-split' ? { isConnected: true, contains: () => true, querySelector: () => null } : null), querySelectorAll: () => [] };
const row = (leader, k, best) => ({ leader, members: ['1', '2', '3', '4', String(k)], best, song_max: best });
const score = page('opt-score', `
  setProv = () => {}; after = (_c, _T, i) => drawn.push(i); block = (_c, T, i) => String(i); assumptionsOf = () => null;
  loadStates = async () => false;
  ({ render, rowsOf, at: () => sel, choose: i => { sel = i; } })`, {
  drawn, shownRows, byId: () => list, chartChips: () => '', wakeFigure() {}, powerUpBody: () => ({}), accountIs() {}, accountMoved: () => false, accountNote: () => '', partialNote: () => '', esc: String, toast() {},
  withState: c => c, loadStates: async () => false, rankList: (rows, opts) => shownRows(rows, opts).map(([, i]) => i).join(), window: {}, NOTES: {},
});
const ctx = { S: { goal: 'score', song: 'm1', sort: 'avg', top: 5, cards: 'asis', require: [], exclude: [] }, D: { cards: new Map(), songs: [] }, out: () => out };
const rows = score.rowsOf(ctx, { scope: 'song', difficulty: 'HARD', ranking: [row('A', 5, 9), row('B', 6, 8), row('A', 7, 7), row('B', 8, 6), row('C', 9, 5)] });
const press = () => out.onclick({ target: { closest: q => (q === '[data-oneper]' ? {} : null) } });
const state = () => ({ sel: score.at(), detail: detail.innerHTML, list: list.innerHTML });
const res = { url: 'x', doc: {}, rows, cards: new Map(), cached: true };
score.choose(3); score.render(ctx, res); press();
const unique = state();                       // B's second team: its best one is the row that stays
press(); score.choose(4); score.render({ ...ctx, S: { ...ctx.S, top: 2 } }, res);
const fewer = score.at();                     // fewer teams listed: the first
score.choose(3); score.render(ctx, { ...res, onSelect: i => told.push(i) }); press();
say({ unique, fewer, told });
"""


def test_the_team_shown_is_always_one_of_the_rows_the_list_shows():
    """Unique leaders, or fewer teams listed, can take the chosen row off the list: its leader's best
    row takes its place, else the first, and Holomem Rating's own copy of the choice follows."""
    got = _run(UNIQUE)
    assert got["unique"] == {"sel": 1, "detail": "1", "list": "0,1,4"}
    assert got["fewer"] == 0 and got["told"] == [1]


EVERY = r"""
const util = page('opt-util', '({ chartGain, fmt, esc, diffBadge, gap })', { window: {}, document: { addEventListener() {} } });
const { songTable } = page('opt-score', '({ songTable })', { ...util, chartChips: () => '', window: {} });
const row = { kind: 'across', objective: 'max', setup: 'song', plansSong: true, max: 105, chartKeys: ['m1/HARD', 'm2/EXPERT'], ownKeys: ['m1/EXPERT', 'm2/EXPERT'],
  movedOn: { 0: { own: [85, 100] } }, perChart: { expected: [90, 80], max: [110, 100] } };
const ctx = { S: { sort: 'max', cards: 'asis', boards: 'develop', targets: [], resetgain: '0' }, D: { songs: [] } };
const text = opened => [...songTable(ctx, row, { opened }).match(/<tbody>(.*)<\/tbody>/)[1].matchAll(/<tr.*?<\/tr>/g)]
  .map(([r]) => r.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim());
say([text(new Map()), text(new Map([['m2/EXPERT', { expected: 80, max: 120 }]])), text(new Map([['m1/HARD', { expected: 94, max: 120 }]]))]);
"""


def test_a_song_opened_on_its_own_plan_keeps_the_figures_the_row_was_ranked_by():
    """The averages and "vs Expert" are of the row's own figures: a song planned on its own when it is
    opened adds its figures beside them, named, and moves no song of the table."""
    before, second, first = _run(EVERY)
    assert before[0].endswith("+10.0% vs Expert 90 110") and before[1].endswith("80 100")
    assert second[0] == before[0] and second[1].endswith("80 100 own plan 120")
    assert first[0].endswith("+10.0% vs Expert 90 own plan 94 110 own plan 120") and first[1] == before[1]


OPENED = r"""
(async () => {
  const S = { goal: 'rating', rmode: 'each', rsort: 'max', cards: 'mine', platform: 'mobile', require: [], exclude: [] };
  const box = { set innerHTML(html) {}, outerHTML: '' }, laid = [], asked = [];
  // a Rating's answer laid out as the Score goal's rows
  const rating = page('opt-rating', 'chosenEntry = doc => ({ e: doc.songs[0] }); ({ showDetail, keep: r => { result = r; } })', {
    document: { getElementById: () => box }, renderTeams: (ctx, doc, ranking) => laid.push(ranking) });
  const row = { leader: 'l', leader_name: 'L', members: ['a', 'b', 'c', 'd', 'e'], expected: 1, max: 2 };
  rating.keep({ account: 'x', cards: new Map() });
  rating.showDetail({ S }, { mode: 'each', songs: [{ music_id: 'm1', difficulty: 'EXPERT', rows: [{ ...row, planner: 'tables' }, row] }] });
  // and each opened there: what its detail asks the server for
  const score = page('opt-score', 'assumptionsOf = () => ({}); render = (ctx, res) => { drawn = res; }; repaint = () => {}; let drawn; ({ renderTeams, after, drawn: () => drawn })', {
    byId: () => null, reveal() {}, accountMoved: () => false, powerUpBody: () => ({}), toast() {},
    askOn: async (account, route, body) => { asked.push([route, body]); throw new Error('no answer'); } });
  const ctx = { S: { ...S, goal: 'score', song: 'm1', difficulty: 'EXPERT' }, D: { cards: new Map() } };
  score.renderTeams(ctx, { scope: 'song', on_demand: true }, laid[0], { account: 'x' });
  const res = score.drawn();
  for (const [i, T] of res.rows.entries()) await score.after({ ctx, res, rows: res.rows, cardOf: () => null }, T, i);
  say(asked.filter(([route]) => route === '/api/row-detail').map(([, body]) => [body.song, body.planner ?? null]));
})();
"""


def test_a_rating_s_row_is_opened_with_who_bought_its_plan():
    """A row bought from tables opens on that plan; one that says nothing, on the joint planner's."""
    assert _run(OPENED) == [["m1", "tables"], ["m1", None]]
