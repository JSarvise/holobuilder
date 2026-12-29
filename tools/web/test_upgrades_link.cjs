// The Optimizer page opened from Upgrades ("View in Optimizer"), without a browser or a server: the
// search it makes, the stored options it leaves alone and the new card it tries as owned.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const tick = () => new Promise(resolve => setImmediate(resolve));
// the page's arrays come from another context: compared as JSON
const eq = (a, b, m) => assert.equal(JSON.stringify(a), JSON.stringify(b), m);

const TEAM = ["card-l", "card-a", "card-b", "card-c", "card-d", "card-e"];
const NEW = "card-n";
const owned = id => ({ id, member: id, owned: true, trial: false, level: 80, bloom: 2, limit_break: 4 });

async function page(search, { stored = {}, file = true, entry = null, trial = false } = {}) {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {
        id, style: { setProperty() {} }, setAttribute() {}, scrollIntoView() {}, notes: [],
        insertAdjacentHTML(_, html) { this.notes.push(html); },
        classList: { add: c => classes.add(c), remove: c => classes.delete(c), toggle() {}, contains: c => classes.has(c) },
        querySelectorAll: () => [], querySelector: key => element(id + key), closest: () => element(id),
        addEventListener(type, fn) { this["on" + type] = fn; },
      });
    }
    return elements.get(id);
  }
  const noop = () => {};
  const songs = [{ music_id: "m0342", difficulty: "EXPERT", difficulty_level: 24, notes: 800 }];
  const card = { id: NEW, member: NEW, owned: false, trial, level: entry ? entry.level : 80, bloom: entry ? entry.bloom : 5,
    limit_break: entry ? entry.limit_break : 4 };
  const document = { schema_version: "collection-1", card_default: "max", cards: entry ? { [NEW]: entry } : {},
    ...(trial ? { trial: [NEW] } : {}) };
  const collection = { cards: [...TEAM.map(owned), card], document, document_on_disk: file };
  const seen = { searches: 0, posts: [], toasts: [], replaced: null };
  let saved = stored;
  const context = vm.createContext({
    window: {},
    byId: element, document: Object.assign(element("document"), { documentElement: element("html") }),
    URLSearchParams, location: { search, replace: url => { seen.replaced = url; } },
    history: { replaceState() {} },
    localStorage: { getItem: () => JSON.stringify(stored), setItem: (_, data) => { saved = JSON.parse(data); } },
    performance, matchMedia: () => ({}), esc: String, fmt: String, dec: String, when: String,
    thumb: String, score: String, cardTitle: () => "", normCard: c => c,
    AC: Array(10).fill(1), effective: s => s, levelOptions: () => [30], songCount: S => S.rsongs, leaderOpts: () => ({}),
    pickers: { outfits() {}, pins() {} },
    openSongPicker: noop, progressCard: () => ({ update: noop, stop: noop }),
    getJSON: async url => url.startsWith("/api/songs") ? { songs } : url === "/api/collection" ? collection : {},
    postJSON: async (url, body) => {
      if (url === "/api/search/filters") return { issues: [] };
      seen.posts.push([url, body]); return { saved: true };
    },
    toast: msg => seen.toasts.push(msg),
    runScore: () => { seen.searches += 1; },
  });
  element("out").replaceChildren = noop;
  for (const name of ["loadRanks", "loadGradeRanks", "wirePopovers", "wireCardDialog", "showMaxPoints",
    "initTargets", "loadRatingList", "stopScoreCheck", "scoreJob", "ratingJob", "setPowerUpNote",
    "unstash", "showScoreIdle", "forgetDetails", "redrawDetails", "cancelScore"]) context[name] = noop;
  context.scoreOptionsMoved = () => 0;
  function load(file, expose) {
    const js = fs.readFileSync(path.join(staticDir, file), "utf8")
      .replace(/^import .*?;\r?$/gm, "").replace(/^export /gm, "");
    Object.assign(context, vm.runInContext(`(() => { ${js}\nreturn { ${expose} }; })()`, context));
  }
  load("opt-util.js", "NO_POWER_UPS, cleanPowerUps, RESET_GAIN, storedOptions, powerUpOf, powerUpBody, powerUpText, POWER_UP_CAP, assumedBonuses, forgetAssumed");
  load("opt-options.js", "bindOptions, setPressed, closeOnBackdrop");
  load("hb-rank.js", "rankList: list");
  load("opt-event.js", "HL, hlPct, isHighlight, highlightTile, highlightPool, showEventIdle, runEvent, eventJob, stopEventCheck, optsKey, listHTML");
  load("hb-refresh.js", "REFRESH_START, runRefresh, waitRefresh, isRefreshing");
  load("opt-app.js", "CTX");
  for (let i = 0; i < 5; i++) await tick();
  return {
    S: context.CTX.S, seen, saved: () => saved,
    note: () => element("out").notes.join(""), dimmed: () => element("out").classList.contains("o-linkwait"),
    async tryIt() { await element("lktry").onclick(); for (let i = 0; i < 3; i++) await tick(); },
  };
}

const link = (extra = "") => `?goal=score&song=m0342&level=24&sort=max&leader=${TEAM[0]}&members=${TEAM.slice(1).join(",")}${extra}`;
// the player's own stored options, none of them Upgrades'
const MINE = { platform: "pc", auto: true, maxresets: "0", resetgain: "0.5", norefund: true, branches: "GR",
  rlevel: 33, sort: "avg", pool: "5star", nooverlap: true, maxpoints: false, puasis: 1234 };

(async () => {
  // a team of owned cards: searched at once with Upgrades' scoring, the stored options untouched
  let p = await page(link(), { stored: MINE });
  assert.equal(p.seen.searches, 1);
  for (const [k, v] of Object.entries({ platform: "mobile", auto: false, maxresets: "-1", resetgain: "0", norefund: false,
    branches: "GBRY", rlevel: 24, sort: "max", pool: "all", nooverlap: false, cards: "asis", maxpoints: false, puasis: null })) eq(p.S[k], v, k);
  eq(p.S.require, TEAM.slice(1));
  assert.ok("songs" in p.saved(), "the page stored its options");
  for (const [k, v] of Object.entries(MINE)) eq(p.saved()[k], v, `stored ${k}`);
  // All 50: Max Holomem Board Pt within the account's materials
  p = await page(link("&rank=all50"), { stored: MINE });
  assert.equal(p.S.maxpoints, true); assert.equal(p.S.infmats, false); assert.equal(p.saved().maxpoints, false);

  // a new card the account does not own: nothing searched until it is tried, the old answer dimmed
  p = await page(link(`&trial=${NEW}`));
  assert.equal(p.seen.searches, 0); assert.ok(p.dimmed()); assert.match(p.note(), /not owned/);
  await p.tryIt();
  assert.equal(p.seen.posts.length, 1);
  const [url, doc] = p.seen.posts[0];
  assert.equal(url, "/api/collection");
  eq(doc.trial, [NEW]); eq(doc.cards[NEW], { level: 80, bloom: 0, limit_break: 4 });
  assert.ok(p.seen.replaced);
  // on Maxed too: the new card is tried, never pinned while the account lacks it
  p = await page(link(`&cards=maxed&trial=${NEW}`));
  assert.equal(p.seen.searches, 0); assert.match(p.note(), /not owned/); assert.equal(p.S.cards, "whatif");
  // without a collection file the server stands an empty document in: nothing is written
  p = await page(link(`&trial=${NEW}`), { file: false });
  await p.tryIt();
  assert.equal(p.seen.posts.length, 0); assert.ok(p.seen.toasts.some(t => /no collection file/.test(t)));
  // the player's own entry of the card, other than Upgrades' new card: said before the try, kept by it
  const entry = { level: 40, bloom: 3, limit_break: 0 };
  p = await page(link(`&trial=${NEW}`), { entry });
  assert.match(p.note(), /Lv 40 · LB 0 · ✿3/);
  await p.tryIt();
  eq(p.seen.posts[0][1].cards[NEW], entry);
  // already tried at other values: pinned, but not searched before the note is read
  p = await page(link(`&trial=${NEW}`), { entry, trial: true });
  assert.equal(p.seen.searches, 0); assert.match(p.note(), /Lv 40 · LB 0 · ✿3/); eq(p.S.require, TEAM.slice(1));
  // a bloom: scored at the present bloom, and said so
  p = await page(link(`&bloom=${TEAM[2]}`));
  assert.match(p.note(), /bloom not applied/);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
