// The Upgrades page opened from the Optimizer (its team detail's Upgrades link), without a browser
// or a server: the link the Optimizer makes (`opt-score.js` `upgradesLink`), the request the page
// then makes, the options it stores, its note on how the Optimizer's figures differ, and the #1
// button with only another selection's result kept. Then an open estimate that waits for another
// run: it is still open, and asked for, when that run is cancelled.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const staticDir = process.argv[2];
const tick = () => new Promise(resolve => setImmediate(resolve));
// the page's objects come from another context: compared as JSON
const eq = (a, b, m) => assert.equal(JSON.stringify(a), JSON.stringify(b), m);

// the Optimizer's link, from its own functions
function optimizerFns() {
  const src = fs.readFileSync(path.join(staticDir, "opt-score.js"), "utf8");
  const take = name => {
    const m = src.match(new RegExp("^(?:export )?(?:function " + name + "\\([\\s\\S]*?^\\}|const " + name + " = [^\\n]*;$)", "m"));
    if (!m) throw new Error(name + " is not in opt-score.js");
    return m[0].replace(/^export /, "");
  };
  const code = ["multiOn", "fromLevel", "upgradesBase", "upgradesLink"].map(take).join("\n");
  return new Function(code + "\nreturn { upgradesLink };")();
}
// the Optimizer on its own #1: m0342 Expert, Expected, My cards on the player's own points and
// materials, every branch with refunds, as many resets as gain anything, level 30
const OPT = { goal: "score", song: "m0342", difficulty: "EXPERT", sort: "avg", rlevel: 30, cards: "asis",
  maxpoints: false, infmats: false, boards: "develop", allinvited: false, branches: "GBRY", targets: [],
  maxresets: "-1", norefund: false, resetgain: "0", platform: "mobile", auto: false, multi: false, lvmode: "expert" };
const TEAM = { leader: "card-l", members: ["card-a", "card-b", "card-c", "card-d", "card-e"], difficulty: "EXPERT" };
const owned = () => ({ owned: true });

async function page(search, stored, answers = {}) {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) {
      elements.set(id, {
        id, hidden: false, innerHTML: "", textContent: "", value: "", dataset: {}, style: { setProperty() {} },
        setAttribute() {}, replaceChildren() {}, append() {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        querySelectorAll: () => [], querySelector: key => element(id + key),
        addEventListener(type, fn) { this["on" + type] = fn; },
      });
    }
    return elements.get(id);
  }
  const store = { "hb.upgrades": JSON.stringify(stored), "hb.optimizer": JSON.stringify({ rlevel: 30 }) };
  const seen = { gets: [], posts: [], streams: [], cards: [] };
  const reply = body => ({ ok: true, status: 200, json: async () => body });
  const context = vm.createContext({
    window: { HBFmt: { SP: " ", date: String }, HBCard: { face: () => "" } },
    document: { getElementById: element },
    localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; } },
    location: { search }, history: { replaceState() {} },
    URLSearchParams, setTimeout, clearTimeout, console, performance,
    EventSource: function (url) { this.url = url; this.close = () => {}; seen.streams.push(this); },
    fetch: async (url, init) => {
      if (init && init.method === "POST") { seen.posts.push(JSON.parse(init.body)); return reply(answers.run || {}); }
      seen.gets.push(url);
      if (url.startsWith("/api/songs")) return reply({ songs: [{ music_id: "m0342", difficulty_level: 24 }] });
      if (url.startsWith("/api/upgrades?")) return reply(answers.upgrades || { key: "k" });
      return reply({});
    },
    openSongPicker() {}, progressCard: (kind, steps, opts) => seen.cards.push(opts) && ({ el: element("run"), update() {}, stop() {} }),
    M: await import(pathToFileURL(path.join(staticDir, "up-model.js")).href),
    statMark: (await import(pathToFileURL(path.join(staticDir, "hb-cardfilter.js")).href)).statMark,
  });
  const js = fs.readFileSync(path.join(staticDir, "up-app.js"), "utf8").replace(/^import .*?;\r?$/gm, "").replace(/(POLL_MS = )\d+/, "$120");
  const page = vm.runInContext(`(() => { ${js}\nreturn { S, D }; })()`, context);
  for (let i = 0; i < 6; i++) await tick();
  // the page's own request: its first one (the next ones ask what its other objectives have kept)
  const request = () => new URLSearchParams(seen.gets.find(u => u.startsWith("/api/upgrades?")).split("?")[1]);
  return { ...page, seen, element, request, stored: () => JSON.parse(store["hb.upgrades"]) };
}

(async () => {
  const { upgradesLink } = optimizerFns();
  // the player last ran Upgrades on All 50 ranks and Tech teams
  const before = { songs: ["m0131"], difficulty: "HARD", order: "max", base: "maxed", rank: "all50", focus: "tech", start: "best" };

  // that team from the Optimizer: the page asks for it on the account's own ranks, any focus
  const link = upgradesLink(OPT, TEAM, owned);
  eq(link, "/upgrades?leader=card-l&members=card-a%2Ccard-b%2Ccard-c%2Ccard-d%2Ccard-e&song=m0342&difficulty=EXPERT&sort=avg&level=30&cards=asis");
  let p = await page(link.slice(link.indexOf("?")), before);
  const q = p.request();
  eq([q.get("objectives"), q.get("base"), q.get("rank"), q.get("focus"), q.get("max_level")],
    ["m0342:EXPERT:expected", "account", null, null, "30"]);
  eq(JSON.parse(q.get("team")), { leader: "card-l", members: TEAM.members, locked: [] });
  eq([p.S.rank, p.S.focus, p.S.base, p.S.start], ["mine", null, "account", "team"]);
  assert.equal(p.element("linknote").hidden, true, "the Optimizer scored as Upgrades: no note");
  // the visit stores the player's own options; the team and the objective it opened stay, and
  // In general is asked for after it, as the page's other objective
  let s = p.stored();
  eq([s.rank, s.focus, s.base, s.difficulty, s.order], ["all50", "tech", "maxed", "HARD", "max"]);
  eq([s.active, s.tiles, s.start, s.team.leader], ["song:m0342", ["every", "song:m0342"], "team", "card-l"]);
  assert.match(p.seen.gets.filter(u => u.startsWith("/api/upgrades?")).pop(), /objectives=every%3AEXPERT%3Aexpected/);
  // an option the player then changes here is theirs again; the others stay the stored ones
  p.S.rank = "reachable";
  p.element("start").onclick({ target: { closest: () => ({ dataset: { v: "best" }, disabled: false }) } });
  s = p.stored();
  eq([s.rank, s.focus], ["reachable", "tech"]);

  // a link that names its rank and focus is taken as it is
  p = await page("?leader=card-l&members=card-a,card-b,card-c,card-d,card-e&song=m0342&cards=asis&rank=reachable&focus=sense", before);
  eq([p.request().get("rank"), p.request().get("focus")], ["reachable", "sense"]);

  // a minimum gain per reset, and Every song planned per song: the link is offered, with one line
  const every = upgradesLink({ ...OPT, song: "", resetgain: "0.2" }, { ...TEAM, setup: "song" }, owned);
  assert.match(every, /&resetgain=0\.2&setup=song$/);
  p = await page(every.slice(every.indexOf("?")), before);
  eq([p.request().get("objectives"), p.request().get("rank"), p.request().get("focus")],
    ["every:EXPERT:expected", null, null]);
  assert.equal(p.element("linknote").hidden, false);
  eq(p.element("linknote").textContent, "In the Optimizer a board reset had to gain 0.2 % of the score and each song had its own Holomem Boards; here any gain is enough and one setup serves every song.");
  // on Maxed the materials are unlimited: a minimum gain per reset never counted
  const maxed = { ...OPT, cards: "whatif", alevel: "max", abloom: "5", aspt: "account", keephigher: false,
    maxpoints: true, infmats: true, resetgain: "0.2" };
  assert.doesNotMatch(upgradesLink(maxed, TEAM, owned), /resetgain/);

  // #1 with only another selection's result kept (All 50): not taken, the page says so
  const old = { objectives: [{ key: "every", song: null }],
    evaluation: { objectives: { every: { base_team: ["card-x", ["card-1", "card-2", "card-3", "card-4", "card-5"]] } } } };
  const mine = { ...before, rank: "mine", focus: null, base: "account", start: "team",
    team: { leader: "card-l", members: TEAM.members, locked: [1] } };
  p = await page("", mine, { upgrades: { key: "k", result: null, stale: old } });
  p.element("myteam").onclick({ target: { closest: sel => (sel === "#team1" ? {} : null) } });
  for (let i = 0; i < 3; i++) await tick();
  eq([p.S.team.leader, p.S.team.locked], ["card-l", [1]]);
  assert.match(p.element("banner").innerHTML, /#1: no Best team result for this selection/);
  // nor does My team start from it
  p = await page("", { ...mine, team: null }, { upgrades: { key: "k", result: null, stale: old } });
  eq(p.S.team, null);
  // with the selection's own result, #1 is its team
  p = await page("", mine, { upgrades: { key: "k", result: old } });
  p.element("myteam").onclick({ target: { closest: sel => (sel === "#team1" ? {} : null) } });
  for (let i = 0; i < 3; i++) await tick();
  eq([p.S.team.leader, p.S.team.locked], ["card-x", []]);
  assert.equal(p.seen.posts.length, 0, "nothing is run");

  // an open estimate waits for the run of another request, which the page follows: cancelled, the
  // row is still open and is asked for
  const row = { points: 1010, gain_pct: 1, status: "provisional", checked: "opening" };
  const kept = { objectives: [{ key: "every", song: null }], evaluation: {
    objectives: { every: { ...old.evaluation.objectives.every, base: 1000, actions: { "new:card-n": row } } },
    actions: { "new:card-n": { kind: "new", card: "card-n" } } } };
  const answer = { key: "k", result: kept, running: { job: "other", job_id: "other", key: "k2", elapsed_s: 454 } };
  p = await page("", { ...before, base: "account" }, { upgrades: answer, run: { job_id: "confirm", key: "k" } });
  eq(p.seen.streams.map(es => es.url), ["/events/other"]);
  eq(p.seen.cards.map(c => c.since), [454], "its time from its start, not from when the page came");
  p.S.open = "new:card-n";
  const say = ev => p.seen.streams[0].onmessage({ data: JSON.stringify(ev) });
  say({ type: "cancelled" });
  eq(p.S.open, "new:card-n");
  answer.running = null;
  say({ type: "end" });
  for (let i = 0; i < 6; i++) await tick();
  eq([p.S.open, p.seen.posts.map(b => [b.key, b.confirm])], ["new:card-n", [["k", "new:card-n"]]]);
  eq(p.seen.streams.at(-1).url, "/events/confirm");
  assert.doesNotMatch(p.element("banner").innerHTML, /cancelled/, "the run of another request is not this one's news");

  // the request's own run cancelled is said, until a row of the kept result is confirmed
  answer.running = { job: "own", job_id: "own", key: "k", elapsed_s: 3 };
  p = await page("", { ...before, base: "account" }, { upgrades: answer, run: { job_id: "confirm", key: "k" } });
  say({ type: "cancelled" });
  assert.match(p.element("banner").innerHTML, /Run cancelled/);
  p.S.open = "new:card-n";
  answer.running = null;
  say({ type: "end" });
  for (let i = 0; i < 6; i++) await tick();
  assert.doesNotMatch(p.element("banner").innerHTML, /cancelled/);

  // loaded again while its own run goes on, the page has no stream of it: cancelled, it is said once
  // the run is gone, and not if the run had a result by then or it was of another request
  for (const [runKey, created, said] of [["k", 1, true], ["k", 2, false], ["k2", 1, false]]) {
    const reloaded = { key: "k", result: { ...kept, created: 1 }, running: { job: null, job_id: "own", key: runKey, elapsed_s: 3 } };
    p = await page("", { ...before, base: "account" }, { upgrades: reloaded });
    eq(p.seen.streams.length, 0);
    p.element("run[data-cancel]").onclick();
    eq(p.seen.posts, [{ job_id: "own" }]);
    reloaded.running = null;
    reloaded.result = { ...kept, created };
    const asked = p.seen.gets.length;
    for (let i = 0; i < 100 && p.seen.gets.length === asked; i++) await new Promise(r => setTimeout(r, 10));
    for (let i = 0; i < 6; i++) await tick();
    assert.equal(/Run cancelled/.test(p.element("banner").innerHTML), said, `${runKey} ${created}`);
  }

  // cancelled and left for another objective before the run is gone: that one does not say it, and
  // it is said on the way back, whether or not the page has the run's stream
  for (const job of [null, "own"]) {
    const left = { key: "k", result: { ...kept, created: 1 }, running: { job, job_id: "own", key: "k", elapsed_s: 3 } };
    const answers = { upgrades: left };
    p = await page("", { ...before, base: "account" }, answers);
    eq(p.seen.streams.length, job ? 1 : 0);
    const open = async tile => {
      p.element("objs").onclick({ target: { closest: sel => (sel === "[data-tile]" ? { dataset: { tile } } : null) } });
      for (let i = 0; i < 6; i++) await tick();
    };
    p.element("run[data-cancel]").onclick();
    answers.upgrades = { key: "other", result: { ...kept, created: 7 }, running: null };
    await open("song:m0131");
    if (job) for (const type of ["cancelled", "end"]) p.seen.streams[0].onmessage({ data: JSON.stringify({ type }) });
    for (let i = 0; i < 6; i++) await tick();
    assert.doesNotMatch(p.element("banner").innerHTML, /cancelled/, `${job}: another objective`);
    answers.upgrades = { ...left, running: null };
    await open("every");
    assert.match(p.element("banner").innerHTML, /Run cancelled/, `${job}: back`);
    // said once: another visit is not told again
    await open("song:m0131");
    await open("every");
    assert.doesNotMatch(p.element("banner").innerHTML, /cancelled/, `${job}: said already`);
  }
  console.log("ok");
})().catch(err => { console.error(err); process.exit(1); });
