"""An answer on screen after the account was read again.

The page keeps what the answer served (its teams, their figures and the board plan), says the account
changed, and asks for nothing more about that answer: the server's files are of another account by
then. The same modules the page loads run here in Node on a stand-in for the page and the server."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from hbweb import about, config

HERE = Path(__file__).resolve().parent

PAGE = r"""
const node = (id = '') => ({ id, dataset: {}, style: { setProperty() {} }, hidden: false, open: false, innerHTML: '', textContent: '', isConnected: true, children: new Map(),
  classList: { add() {}, remove() {}, toggle() {}, contains: () => false }, setAttribute() {}, getAttribute: () => null, addEventListener() {}, appendChild() {}, remove() {},
  prepend() {}, replaceChildren() {}, insertAdjacentHTML() {}, contains: () => true, closest: () => null, focus() {}, scrollIntoView() {}, getBoundingClientRect: () => ({ top: 0, width: 0 }),
  querySelector(k) { return sub(this, k); }, querySelectorAll: () => [] });
const team = node('team0'), ids = new Map(), said = [];
// the selected team's place, whichever row it shows; what the page redraws in it is its `innerHTML`
const sub = (el, k) => k.includes('.o-team') ? team : k.includes('o-split') ? (el.children.get(k) || el.children.set(k, node()).get(k)) : null;
globalThis.window = { hbExportButton: null, addEventListener() {}, matchMedia: () => ({ matches: false }), HBCard: { face: c => `<i data-face="${c.id}" data-lv="${c.level}"></i>` } };
globalThis.matchMedia = window.matchMedia;
globalThis.CSS = { escape: String };
globalThis.IntersectionObserver = class { observe() {} unobserve() {} disconnect() {} };
globalThis.requestAnimationFrame = f => setImmediate(f);
globalThis.document = Object.assign(node(), { documentElement: node(), body: node(), createElement: () => node(), hidden: false,
  getElementById: id => /^team\d+$/.test(id) ? (id === team.id ? team : null) : id === 'toast' ? { set textContent(t) { said.push(t); }, classList: node().classList } : (ids.get(id) || ids.set(id, node(id)).get(id)) });
globalThis.sessionStorage = { getItem: () => null, setItem() {} };
globalThis.EventSource = class { constructor(url) { streams.push(this); this.url = url; } close() {} };
const streams = [], asked = [];
// the server: what it answers is of the account its files hold (`files`); each account's plan of the
// bench holomem chr-9 is another
let files = 'A';
const NODES = [{ id: 'R-001', branch: 'R', cost: { points: 5, 'item-skill_tree_red-1': 3 } }];
const PLAN = { A: { to_buy: [], to_sell: ['R-001'] }, B: { to_buy: ['R-001'], to_sell: [] } };
const board = () => ({ characters: [{ chr: 'chr-9', name: 'Bench', owned_count: 1, nodes: NODES, plan: { ...PLAN[files], slots: {}, point_cost: 5, point_budget: 50 } }] });
const row = (leader, best) => ({ leader, leader_name: leader, members: ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'], best, song_max: best + 100, refined: true });
const event = (leader, points) => ({ leader: { id: leader, member: leader }, members: ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'].map(id => ({ id, member: id })), score: 1000, event_points: points, event_song_score: 1100, live_permil: 100, song_permil: 0, refined: true,
  common_board: { team: {}, bench_nodes: { 'chr-9': [] } } });
const detail = () => ({ song_est: files === 'A' ? 111111 : 222222, song_max: 333333, member_order: null, board_state: { 'chr-9': { nodes: [], slots: {} } }, bench_nodes: { 'chr-9': [] }, plan_optimal: true, bench_slots: {},
  distribution: null, per_song: [{ music_id: 's1', score: 100 }, { music_id: 's2', score: 200 }], panel: { overall_power: files === 'A' ? 4444 : 5555, unit_score: 6666 } });
let serve = url => url === '/api/search' || url === '/api/event/run' ? { job_id: 'j', account: files, opts: {} }
  : url === '/api/row-detail' ? detail() : url.startsWith('/api/board-') ? board()
  : url === '/api/compare' ? { teams: [{ score: { song_est: 99 }, panel: {} }] }
  : url === '/api/resources' ? { board_materials: [], currencies: [] } : url === '/api/card-states' ? { states: {} } : {};
globalThis.fetch = async (url, opts = {}) => {
  const of = (opts.headers || {})['X-HB-Account'] || null;
  asked.push([url, of]);
  const moved = of && of !== files, doc = moved ? { error: 'Your account changed since this search. Search again.' } : serve(url);
  return { ok: !moved, status: moved ? 409 : 200, json: async () => doc, text: async () => JSON.stringify(doc) };
};
const settle = async () => { for (let i = 0; i < 60; i++) await new Promise(r => setImmediate(r)); };
const util = await import('./opt-util.js'), score = await import('./opt-score.js'), ev = await import('./opt-event.js');
const card = (id, level) => [id, { id, member: id, title: id, level, owned: true, rarity: 5 }];
const cards = level => new Map(['l-1', 'l-2', 'm-1', 'm-2', 'm-3', 'm-4', 'm-5'].map(id => card(id, level)));
const goal = process.argv[2], own = goal === 'score';
const S = { goal: own ? 'score' : 'event_points', song: own ? 's1' : 'highlight', difficulty: 'EXPERT', rlevel: 30, cards: 'asis', boards: 'develop', branches: 'GBRY', targets: [], maxresets: '-1', resetgain: '0', sort: 'avg', evsort: 'avg',
  platform: 'mobile', require: [], exclude: [], top: 10, evtop: 10, boosts: 1, lvmode: 'expert' };
const out = node('out');
const ctx = { S, D: { cards: cards(10), songs: [{ music_id: 's1', title: 'One' }, { music_id: 's2', title: 'Two' }], meta: {}, view: null, event: { event: { key: 'e' }, live: { holomems: [] } } }, out: () => out, song: () => (own ? { music_id: 's1', title: 'One' } : null), setBusy() {} };
const answer = () => own ? { scope: 'song', on_demand: true, state: 'fresh', difficulty: 'EXPERT', ranking: [row('l-1', 1000), row('l-2', 900)] }
  : { difficulty: 'EXPERT', rows: [event('l-1', 500), event('l-2', 400)], length_permil: 1500, highlight: { pool: [{ music_id: 's1', title: 'One', difficulty: 'EXPERT' }, { music_id: 's2', title: 'Two', difficulty: 'EXPERT' }] } };
const page = own ? { run: score.runScore, read: () => score.scoreAccountRead(S) } : { run: ev.runEvent, read: () => ev.eventAccountRead() };
const send = async doc => { const es = streams.at(-1); for (const e of [{ type: 'result', payload: doc }, { type: 'end' }]) await es.onmessage({ data: JSON.stringify(e) }); await settle(); };
const press = (kind, value) => out.onclick({ target: { closest: k => k.includes(kind) ? { dataset: value, disabled: false } : null } });
const list = () => (out.innerHTML.split('class="o-sel"')[0]);
const refresh = async to => { files = to; ctx.D.cards = cards(60); util.accountIs(to); page.read(); await settle(); };
const got = {};
const shot = () => ({ team: team.innerHTML || out.innerHTML.split('class="o-sel"')[1], list: list(), asked: asked.splice(0), said: said.splice(0) });
"""

# the progress card draws nothing here
PROGRESS = """export const countLine = () => "";
export const progressCard = () => ({ el: { isConnected: true }, update() {}, done() {}, stop() {} });
"""

SCRIPTS = {
    # searched, one team opened, the account read again
    "stay": r"""
await page.run(ctx); await settle(); asked.length = 0; await send(answer());
got.served = shot();
await refresh('A'); got.same = shot();
await refresh('B'); got.moved = shot();
team.id = 'team0'; press('.rk-row', { i: '1' }); await settle(); got.unopened = shot();
press('.rk-row', { i: '0' }); await settle(); got.back = shot();
press('[data-export]', { export: '0' }); await settle(); got.file = shot();
await page.run(ctx); await settle(); asked.length = 0; await send(answer()); got.again = shot();
""",
    # the account read again while the search runs, and while a team's figures are on their way
    "late": r"""
await page.run(ctx); await settle();
await refresh('B'); asked.length = 0; await send(answer());
got.late = shot();
""",
    "between": r"""
await page.run(ctx); await settle(); asked.length = 0;
const held = send(answer()); files = 'B'; await held;
got.cut = shot(); await refresh('B'); got.told = shot();
""",
    # the other chart's check ends after the refresh, on the new account's files
    "check": r"""
const other = { ...answer(), difficulty: 'HARD' };
got.checked = ['A', 'B'].map(account => score.checkedOn({ type: 'chart', account, check: { other: 'HARD', wins: true }, payload: other }, 'A'));
""",
    # Holomem Rating: its teams are drawn by the Score goal's code
    "rating": r"""
const { runRating } = await import('./opt-rating.js');
Object.assign(S, { goal: 'rating', song: '', rholomem: 'chr-1', rmode: 'each', rboard: 'one', rsort: 'max', rteams: 3, rowned: true });
const song = { music_id: 's1', title: 'One', difficulty: 'EXPERT', level: 25, singer_type: 'solo', owned: true, current: null };
const inner = ids.set('o-rt-detail', node('o-rt-detail')).get('o-rt-detail');
const status = { holomem: 'chr-1', name: 'One', have_records: true, rating: 1, top: [], ownership: 'known', songs: [song], skipped: [] }, plain = serve;
serve = url => url.startsWith('/api/rating/status') ? status : url === '/api/rating/songs' ? { songs: 1, searched: 1 } : url === '/api/rating/run' ? { job_id: 'j', account: files, opts: {} } : plain(url);
ctx.card = id => ctx.D.cards.get(id) || null;
const rated = (leader, max) => ({ leader, leader_name: leader, members: ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'], member_order: null, expected: max - 100, max, rating: 9, refined: true });
await runRating(ctx); await settle(); asked.length = 0;
await send({ mode: 'each', objective: 'max', songs: [{ ...song, rating: 9, max: 1000, expected: 900, rows: [rated('l-1', 1000), rated('l-2', 900)] }], skipped: [] });
got.served = { ...shot(), page: out.innerHTML };
await refresh('B'); got.moved = shot();
out.onclick({ target: { closest: k => k === '[data-rtsong]' ? { dataset: { rtsong: 's1' } } : null } }); await settle();
got.drawn = { ...shot(), page: out.innerHTML, setlist: inner.innerHTML };
inner.onclick({ target: { closest: k => k.includes('.rk-row') ? { dataset: { i: '1' } } : null } }); await settle(); got.unopened = shot();
""",
    # Challenge Live: the section under a team, opened before the refresh and after it
    "challenge": r"""
const { wireDetail } = await import('./cl-detail.js');
const found = { song: 's1', difficulty: 'EXPERT', leader: 'l-1', members: ['m-1', 'm-2', 'm-3', 'm-4', 'm-5'], refined: true, assumptions: { boards: 'plan' }, tower: { score: { expected: 1, max: 2 } } };
const place = () => { const box = node(), el = Object.assign(node(), { isConnected: true }), on = {}; el.querySelector = () => box; el.addEventListener = (t, f) => { on[t] = f; };
  return { box, root: { querySelector: () => el }, open: async () => { el.open = true; on.toggle(); await settle(); } }; };
const asIf = of => ({ key: 'k', account: of, req: S, payload: {} });
const open = async (key, of) => { const at = place(); wireDetail(at.root, key, found, { answer: asIf(of), stage: { number: 1, bonus_permil: 0, bonus_members: [] }, rank: 1, cardOf: id => ctx.D.cards.get(id), songOf: () => null }); await at.open(); return { team: at.box.innerHTML, asked: asked.splice(0) }; };
util.accountIs('A');
got.served = await open('one', 'A');
files = 'B'; util.accountIs('B');
got.back = await open('one', 'A'); got.unopened = await open('two', 'A'); got.again = await open('one', 'B');
""",
}


@pytest.fixture(scope="module")
def modules(tmp_path_factory):
    """The page's modules, importing each other by relative path."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    at = tmp_path_factory.mktemp("page")
    for path in (HERE / "static").glob("*.js"):
        text = PROGRESS if path.name == "opt-progress.js" else path.read_text(encoding="utf-8")
        (at / path.name).write_text(text.replace('from "/', 'from "./'), encoding="utf-8")
    (at / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    return at


def _run(modules: Path, goal: str, script: str) -> dict:
    # the page's timers keep Node alive, and a pipe takes 64 KiB at a time: it ends once all of it is written
    code = PAGE + SCRIPTS[script] + "\nprocess.stdout.write(JSON.stringify(got), () => process.exit(0));"
    (modules / f"{script}.js").write_text(code, encoding="utf-8")
    out = subprocess.run(
        ["node", str(modules / f"{script}.js"), goal],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )  # fmt: skip
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


NOTE = "Your account changed since this search. Press <b>Find best team</b> to search again."
HIDDEN = f'data-account="A" hidden>{NOTE}'
SHOWN = f'data-account="A">{NOTE}'
PLAN = "<h3>Holomem Board plan</h3>"


@pytest.mark.parametrize("goal", ["score", "event"])
def test_a_refresh_leaves_the_answer_as_it_was_served_and_says_so(modules, goal):
    got = _run(modules, goal, "stay")
    served = got["served"]
    # every request about the answer names its account, and its plan resets the bench holomem's red node
    assert PLAN in served["team"] and "4,444" in served["team"]
    about_it = [(u, of) for u, of in served["asked"] if u != "/api/event/points"]
    assert about_it and all(of == "A" for _, of in about_it), about_it
    # the same account read again: nothing is said and nothing asked
    assert got["same"]["asked"] == [] and got["same"]["team"] == served["team"]
    # another one: nothing is asked or drawn again, so no plan buys the red node back
    assert got["moved"]["asked"] == [] and got["moved"]["team"] == served["team"]
    # a team not opened before shows the note in place of its figures and its plan
    new = got["unopened"]
    assert new["asked"] == [] and SHOWN in new["team"] and PLAN not in new["team"]
    assert "o-sk" not in new["team"] and "5,555" not in new["team"]
    # the first one again: as it was served, its plan under the note, its cards at their levels
    back = got["back"]
    assert back["asked"] == [] and back["team"].replace(SHOWN, HIDDEN) == served["team"].replace(
        SHOWN, HIDDEN
    )
    assert SHOWN in back["team"] and back["team"].index(PLAN) < back["team"].index(SHOWN)
    assert 'data-lv="60"' not in back["team"]
    # no file of two accounts
    assert got["file"] == {**got["file"], "asked": [], "said": [about.ACCOUNT_MOVED]}
    # a new search is of the new account: its plan, and no note
    again = got["again"]
    assert {of for u, of in again["asked"] if u != "/api/event/points"} == {"B"}
    assert "5,555" in again["team"] and f'data-account="B" hidden>{NOTE}' in again["list"]


@pytest.mark.parametrize("goal", ["score", "event"])
def test_an_answer_that_comes_after_the_refresh_is_of_the_account_before_it(modules, goal):
    late = _run(modules, goal, "late")["late"]
    assert SHOWN in late["list"] and SHOWN in late["team"]
    assert late["asked"] == [] and PLAN not in late["team"]


@pytest.mark.parametrize("goal", ["score", "event"])
def test_figures_cut_by_a_refresh_are_not_the_new_account_s(modules, goal):
    got = _run(modules, goal, "between")
    assert "5,555" not in got["cut"]["team"] and PLAN not in got["cut"]["team"]
    assert SHOWN in got["told"]["team"] and got["told"]["asked"] == []


def test_the_other_chart_s_check_made_on_another_account_is_no_comparison(modules):
    same, moved = _run(modules, "score", "check")["checked"]
    assert same["payload"] and same["check"]["wins"]
    assert moved == {"check": {"other": "HARD", "error": True}}
    pages = [
        (HERE / "static" / f"{name}.js").read_text(encoding="utf-8") for name in ("opt-score", "opt-event")
    ]
    assert "ev = checkedOn(ev, cache.account)" in pages[0] and "ev = checkedOn(ev, live.account)" in pages[1]


def test_a_rating_answer_stays_as_it_was_served_too(modules):
    got = _run(modules, "score", "rating")
    note = NOTE.replace("best team<", "best teams<")
    assert "4,444" in got["served"]["team"] and f'data-account="A" hidden>{note}' in got["served"]["page"]
    assert got["moved"]["asked"] == [] and got["moved"]["team"] == got["served"]["team"]
    # the page drawn again says so once, over her songs, and its teams keep their figures
    drawn = got["drawn"]
    assert drawn["asked"] == [] and f'data-account="A">{note}' in drawn["page"]
    assert note not in drawn["setlist"].split('class="o-sel"')[0]
    assert "4,444" in drawn["team"] and "5,555" not in drawn["team"]
    assert got["unopened"]["asked"] == [] and f'data-account="A">{note}' in got["unopened"]["team"]


def test_a_challenge_team_s_boards_are_of_the_account_it_was_searched_on(modules):
    got = _run(modules, "score", "challenge")
    note = NOTE.replace("Find best team", "Find teams")
    assert PLAN in got["served"]["team"] and {of for _, of in got["served"]["asked"]} == {"A"}
    assert PLAN in got["back"]["team"] and f'data-account="A">{note}' in got["back"]["team"]
    assert got["back"]["asked"] == [] == got["unopened"]["asked"]
    assert note in got["unopened"]["team"] and PLAN not in got["unopened"]["team"]
    # the same request searched again: details of its own
    assert {of for _, of in got["again"]["asked"]} == {"B"} and "5,555" not in got["back"]["team"]


# ------------------------------------------------------------------ the server's side


@pytest.fixture
def account(monkeypatch, tmp_path):
    """An account of its own: every file `account_stamp` reads, and what each holds."""
    docs = {
        "OWNED_PATH": {"owned": {"card-1": {"level": 60}}},
        "COLLECTION_PATH": {"_read_at": 1, "cards": {"card-1": {"bloom": 1}}},
        "BOARD_STATE_PATH": {"chr-1": {"nodes": ["R-001"]}, "chr-2": {"nodes": []}},
        "INVENTORY_PATH": {"items": {"item-skill_tree_red-1": 5, "item-stamina": 9}},
        "SNAPSHOT_PATH": {
            "board_points": [{"point_id": "point-chr-1", "quantity": 3}, {"point_id": "point-chr-2"}],
            "captured_at": 1,
        },
    }

    def write(name: str) -> None:
        path = tmp_path / name
        path.write_text(json.dumps(docs[name]), encoding="utf-8")
        monkeypatch.setattr(config, name, path)

    for name in docs:
        write(name)
    return SimpleNamespace(docs=docs, write=write)


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("OWNED_PATH", lambda d: d["owned"].update({"card-2": {}})),
        ("COLLECTION_PATH", lambda d: d["cards"]["card-1"].update(bloom=2)),
        ("BOARD_STATE_PATH", lambda d: (d["chr-1"]["nodes"].clear(), d["chr-2"]["nodes"].append("R-001"))),
        ("INVENTORY_PATH", lambda d: d["items"].update({"item-skill_tree_red-1": 4})),
        ("SNAPSHOT_PATH", lambda d: d["board_points"][0].update(quantity=2)),
    ],
)
def test_the_account_stamp_moves_with_cards_boards_and_materials(account, name, change):
    before = about.account_stamp()
    change(account.docs[name])
    account.write(name)
    assert about.account_stamp() != before


def test_the_account_stamp_stays_when_a_refresh_reads_the_same_account(account):
    before = about.account_stamp()
    account.docs["COLLECTION_PATH"]["_read_at"] = 2
    account.docs["SNAPSHOT_PATH"]["captured_at"] = 2
    account.docs["SNAPSHOT_PATH"]["board_points"].reverse()
    account.docs["INVENTORY_PATH"]["items"]["item-stamina"] = 1
    for name in account.docs:
        account.write(name)
    assert about.account_stamp() == before


def _handler(asked: str | None) -> SimpleNamespace:
    h = SimpleNamespace(headers={about.ACCOUNT_HEADER: asked} if asked else {}, sent=[], read=0)

    class Handler:
        headers = h.headers

        def body_or_empty(self):
            h.read += 1

        def reply_json(self, code, obj):
            h.sent.append((code, obj))

    h.it = Handler()
    return h


def test_a_request_about_an_answer_is_served_on_its_account_or_not_at_all(monkeypatch):
    now = ["A"]
    monkeypatch.setattr(about, "account_stamp", lambda: now[0])
    ran = []

    def route(h):
        ran.append(1)
        h.reply_json(200, {"ok": 1})

    def refreshed(h):
        now[0] = "B"
        h.reply_json(200, {"ok": 1})

    refused = (409, {"error": about.ACCOUNT_MOVED})
    for asked, sent in (("A", (200, {"ok": 1})), (None, (200, {"ok": 1})), ("B", refused)):
        h = _handler(asked)
        about.on_its_account(h.it, route)
        assert h.sent == [sent] and h.read == (1 if sent is refused else 0)
    assert len(ran) == 2
    # the account written while the route ran: its answer may be of both
    h = _handler("A")
    about.on_its_account(h.it, refreshed)
    assert h.sent == [refused] and "reply_json" not in vars(h.it)
