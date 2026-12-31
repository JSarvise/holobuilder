// Exercise the optimizer page and its event request without a browser or a server.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const requests = [];
const tick = () => new Promise(resolve => setImmediate(resolve));

async function page(search, stored) {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      style: { setProperty() {} }, setAttribute() {}, insertAdjacentHTML() {}, scrollIntoView() {},
      classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      querySelectorAll: () => [], querySelector: key => element(id + key), closest: () => element(id),
      addEventListener(type, fn) { this["on" + type] = fn; },
    });
    return elements.get(id);
  }
  const noop = () => {};
  const songs = [{ music_id: "m0342", difficulty: "EXPERT", difficulty_level: 27, notes: 800 }];
  let picker, url;
  const context = vm.createContext({
    window: {},
    byId: element, document: Object.assign(element("document"), { documentElement: element("html") }),
    URLSearchParams, location: { search }, history: { replaceState: (_, __, target) => { url = target; } },
    localStorage: { getItem: () => JSON.stringify(stored), setItem: (_, data) => { stored = JSON.parse(data); } },
    performance, matchMedia: () => ({}), esc: String, fmt: String, dec: String, when: String,
    thumb: String, score: String,
    AC: Array(10).fill(1), effective: s => s, levelOptions: () => [30], leaderOpts: () => ({}),
    pickers: { outfits() {}, pins() {} },
    openSongPicker: (_, options) => { picker = options; }, progressCard: () => ({ update: noop, stop: noop }),
    getJSON: async url => url.startsWith("/api/songs") ? { songs } : {},
    postJSON: async (url, body) => {
      assert.equal(url, "/api/event/run"); requests.push(body);
      throw new Error("request recorded");
    },
  });
  element("out").replaceChildren = noop;
  for (const name of ["loadRanks", "loadGradeRanks", "wirePopovers", "wireCardDialog", "showMaxPoints",
    "initTargets", "loadRatingList", "stopScoreCheck", "scoreJob", "ratingJob", "setPowerUpNote",
    "unstash", "accountIs", "accountNote", "toast", "showScoreIdle"]) context[name] = noop;
  // Give each page module its own scope, as in the browser. The three real modules share
  // the checkbox binding, goal/song selectors and POST. Other pages and rendering use stubs.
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
  load("opt-app.js", "CTX, chapterLabel");
  await tick();
  return {
    clickGoal: value => element("evgoal").onclick({ target: { closest: () => ({ dataset: { v: value } }) } }),
    fever(on) { const el = element("multi"); el.checked = on; el.onchange({ target: el }); },
    pick(song) { element("change").onclick(); picker.onPick(song); },
    async run() { await tick(); await element("play").onclick(); await tick(); },
    saved: () => stored, url: () => new URL(url, "http://localhost").search,
    heading: () => element("out").innerHTML, cacheKey: () => context.optsKey(context.CTX.S),
    list: row => context.listHTML({ S: context.CTX.S, rows: [row] }),
    chapterLabel: context.chapterLabel,
  };
}

(async () => {
  // Sort by: on a Highlight pool too, Avg asks the expectation and Max a search by Max (a new search)
  const avg = await page("?goal=event_song&song=highlight", { cards: "maxed", multi: false, evsort: "avg" });
  const byAvg = avg.cacheKey(); await avg.run();
  const max = await page("?goal=event_song&song=highlight", { cards: "maxed", multi: false, evsort: "max" });
  assert.notEqual(max.cacheKey(), byAvg);
  let p = await page("?goal=event_song&song=highlight", { cards: "maxed", multi: true, evsort: "max" });
  // a chapter is named once: its holomem after its number, or the number alone
  assert.equal(p.chapterLabel({ number: 2, title: "Whistling Wind Walk (Pekora)" }), "Chapter 2 · Pekora");
  assert.equal(p.chapterLabel({ number: 2, title: "Nakiri Ayame" }), "Chapter 2 · Nakiri Ayame");
  assert.equal(p.chapterLabel({ number: 1, title: "Chapter 1" }), "Chapter 1");
  assert.equal(p.chapterLabel({ number: 1 }), "Chapter 1");
  const ids = ["00002", "00011", "00019", "00031", "00034"];
  const order = [ids[0], ids[4], ids[1], ids[3], ids[2]];
  const row = { leader: {id: ids[0]}, members: ids.map(id => ({id})), event_song_score: 3788024 };
  const thumbs = r => Array.from(p.list(r).matchAll(/<img src="([^"]+)"/g), m => m[1]);
  assert.deepEqual(thumbs({...row, member_order: order, common_board: {order}}), [row.leader.id, ...order]);
  assert.deepEqual(thumbs(row), [row.leader.id, ...ids]);
  await p.run();
  const withFever = p.cacheKey();
  p.fever(false); await tick();
  assert.notEqual(p.cacheKey(), withFever);
  assert.match(p.heading(), /Best Event Song Score on Highlight/);
  await p.run();
  assert.equal(p.saved().evgoal, "event_song");
  const link = p.url();
  // A reload from storage, then the saved URL over a conflicting local FEVER setting.
  p = await page("", p.saved()); await p.run();
  p = await page(link, { ...p.saved(), multi: true }); await p.run();
  p.clickGoal("event_points"); await p.run();
  p.clickGoal("event_song"); await p.run();
  p.pick("m0342"); await p.run();
  p.pick("highlight"); await p.run();
  p.fever(true); await p.run();
  p.clickGoal("event_points"); await p.run();
  console.log(JSON.stringify(requests));
})().catch(err => { console.error(err); process.exitCode = 1; });
