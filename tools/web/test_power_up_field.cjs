// The options sheet's Member Power-Up field, without a browser or a server: the derived rate it
// shows, a rate typed for one Cards choice and kept out of the others, what it refuses, Reset, and the
// requests and keys that follow from it.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const read = file => fs.readFileSync(path.join(staticDir, file), "utf8").replace(/\r\n/g, "\n")
  .replace(/^import .*$/gm, "").replace(/^export /gm, "");
const eq = (a, b, m) => assert.equal(JSON.stringify(a), JSON.stringify(b), m);
const tick = () => new Promise(resolve => setImmediate(resolve));

const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, { id, value: "", textContent: "", hidden: false, placeholder: "", dataset: {}, on: new Set(),
    classList: { toggle(name, on) { this.has = this.has || new Set(); if (on) this.has.add(name); else this.has.delete(name); }, contains(name) { return !!this.has && this.has.has(name); } },
    setAttribute() {}, addEventListener() {}, insertAdjacentHTML() {}, closest: () => element(id + "^"), querySelectorAll: () => [], querySelector: k => element(id + k) });
  return elements.get(id);
};
const asked = [], toasts = [];
const rates = { "basis=maxed": 5000 };
const context = vm.createContext({
  window: {}, URLSearchParams, console,
  document: { getElementById: element, activeElement: null, querySelectorAll: () => [] },
  fetch: async url => { asked.push(url); const q = url.split("?")[1]; return { ok: true, status: 200, text: async () => JSON.stringify({ assumed: { power_up_permyriad: rates[q] ?? 977 } }) }; },
  initTargets() {}, targetHolomems() {}, paintTargets() {}, leaderOpts: () => ({}), pickers: { outfits() {}, pins() {} },
});
const load = (code, expose) => Object.assign(context, vm.runInContext(`(() => { ${code}\nreturn { ${expose} }; })()`, context));
load(read("opt-util.js"), "byId, esc, dec, effective, cardTitle, NO_POWER_UPS, RESET_GAIN, POWER_UP_CAP, cleanPowerUps, powerUpOf, powerUpBody, powerUpText, assumedBonuses, forgetAssumed");
context.toast = m => toasts.push(m);
load(read("opt-options.js"), "bindOptions");

// the functions that build a request or a key, as they are in each page
const take = (file, name) => {
  const lines = read(file).split("\n"), at = lines.findIndex(l => l.startsWith(`function ${name}(`) || l.startsWith(`const ${name} = `));
  if (at < 0) throw new Error(`${name} is not in ${file}`);
  // to the last line before the next one of the first column
  let end = at + 1;
  while (/^(\s|\})/.test(lines[end])) end++;
  return lines.slice(at, end).join("\n");
};

(async () => {
  const S = { goal: "score", song: "m0342", difficulty: "EXPERT", rlevel: 30, sort: "avg", cards: "asis", boards: "develop", pool: "all",
    platform: "mobile", auto: false, multi: false, lvmode: "expert", lmember: "", loutfit: "", nooverlap: false, require: [], exclude: [], targets: [],
    alevel: "account", abloom: "account", aspt: "account", keephigher: false, maxpoints: false, infmats: false, allinvited: false, norefund: false,
    maxresets: "-1", ...context.RESET_GAIN, branches: "GBRY", ...context.NO_POWER_UPS };
  const changes = [];
  const O = context.bindOptions(S, { cards: new Map(), meta: { power_up_permyriad: 963 } }, { changed: k => changes.push(k) });
  O.wire(); O.show();
  const field = element("powerup"), note = element("powernote"), reset = element("powerreset"), row = element("powerrow");
  const type = v => { field.value = v; field.onchange({ target: field }); };
  const on = async cards => { S.cards = cards; O.show(); for (let i = 0; i < 10; i++) await tick(); };

  // the derived rate, and nothing sent for it
  assert.equal(field.value, "9.63"); assert.equal(note.textContent, "Automatic");
  assert.ok(reset.hidden); assert.ok(!row.classList.contains("set")); assert.equal(O.count(), 0);
  eq(context.powerUpBody(S), {});

  // typed: marked, counted, sent in permyriad (exactly, whatever the decimals)
  type("12.34");
  assert.equal(S.puasis, 1234); assert.equal(note.textContent, "Set by hand · automatic 9.63%");
  assert.ok(!reset.hidden); assert.ok(row.classList.contains("set")); assert.equal(O.count(), 1);
  eq(context.powerUpBody(S), { power_up: 1234 }); eq(changes, ["powerup"]);
  for (const [text, value] of [["9.77", 977], ["0.29", 29], ["1.15", 115], ["50", 5000], ["0", 0]]) { type(text); assert.equal(S.puasis, value, text); }
  eq(context.powerUpBody(S), { power_up: 0 }, "0 % is a value");

  // out of range or not a number: said, and the field goes back to what it was
  type("12.34");
  for (const bad of ["50.01", "-1", "abc"]) { const n = toasts.length; type(bad); assert.equal(S.puasis, 1234, bad); assert.equal(field.value, "12.34"); assert.equal(toasts.length, n + 1); }

  // another Cards choice: its own derived rate, its own value; the rate is read late, and shown though
  // the field still has the focus, unless something is being typed there
  context.document.activeElement = field;
  S.abloom = "5"; S.cards = "whatif"; O.show(); field.value = "3";
  for (let i = 0; i < 10; i++) await tick();
  assert.equal(field.value, "3"); S.abloom = "account";
  await on("whatif");
  assert.equal(field.value, "9.77"); eq(context.powerUpBody(S), {});
  await on("maxed");
  assert.equal(field.value, "50.00"); type("45");
  eq([S.puasis, S.puwhatif, S.pumaxed], [1234, null, 4500]);
  await on("asis");
  assert.equal(field.value, "12.34"); eq(context.powerUpBody(S), { power_up: 1234 });

  // Reset, and an emptied field, bring this choice's derived rate back and leave the others
  reset.onclick();
  eq([S.puasis, S.pumaxed], [null, 4500]); assert.equal(field.value, "9.63"); assert.ok(reset.hidden);
  type("20"); type(""); assert.equal(S.puasis, null); assert.equal(field.value, "9.63");
  // a stored value no search accepts is dropped
  const stored = { ...S, puasis: 9999, puwhatif: "977", pumaxed: 12.5 };
  context.cleanPowerUps(stored); eq([stored.puasis, stored.puwhatif, stored.pumaxed], [null, null, null]);

  // each page's request and key name the value, and only then
  const score = ["lvRange", "multiOn", "basisOf", "maxPt", "tsBasis", "fromLevel", "songSetups", "optsKey", "assumptionsOf", "odBody", "playOf", "baseOf"]
    .map(n => take("opt-score.js", n)).join("\n");
  load(score, "optsKey, odBody, playOf, baseOf, assumptionsOf");
  const hand = { ...S, puasis: 1234 }, other = { ...S, puasis: 1235 }, elsewhere = { ...S, puasis: null, pumaxed: 1234 };
  for (const make of [context.odBody, context.playOf, context.baseOf]) {
    assert.ok(!("power_up" in make(S))); assert.ok(!("power_up" in make(elsewhere))); assert.equal(make(hand).power_up, 1234);
  }
  const keys = [S, hand, other].map(context.optsKey);
  assert.equal(new Set(keys).size, 3); assert.equal(context.optsKey(elsewhere), keys[0]);
  // a Holomem Rating's run and a Challenge Live stage's: the same
  load(`let picked = null; ${take("opt-rating.js", "runKey")}\n${take("opt-rating.js", "body")}`, "runKey, ratingBody: body");
  const stage = read("cl-search.js").match(/^  function player\([\s\S]*?^  \}/m)[0];
  Object.assign(context, { S, ANY: 0, songCount: s => s.rsongs, min: () => 0.9, at: () => ({ tower: { id: "t" } }) });
  load(stage, "player");
  for (const make of [s => context.ratingBody(s, ["m0342"]), context.player]) {
    assert.ok(!("power_up" in make(S))); assert.equal(make(hand).power_up, 1234);
  }
  assert.equal(new Set([S, hand, other].map(context.runKey)).size, 3); assert.equal(context.runKey(elsewhere), context.runKey(S));
  // an event's answers: a key of its own
  load(["isMaxed", "eventAssumptions", "eventFilters", "multiOn", "EVENT_TEAMS", "optsKey", "maxRank"].map(n => take("opt-event.js", n)).join("\n"), "eventKey: optsKey");
  assert.equal(new Set([S, hand, other].map(s => context.eventKey({ ...s, goal: "event_points" }))).size, 3);
})().catch(e => { console.error(e); process.exit(1); });
