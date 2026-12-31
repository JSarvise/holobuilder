// Challenge Live page: what is searched on the chosen stage and what came back. The bar holds the
// three choices that matter here (which songs, the hardest chart the player clears, the chance they
// accept); the rest is the Optimizer's own options sheet. One search at a time; an answer belongs to
// its stage and stays there while the page is open.
import { byId, esc, fmt, getJSON, toast, normCard, wirePopovers, withState, loadStates, failedHTML, filterMiss, effective, NO_POWER_UPS, cleanPowerUps, RESET_GAIN, storedOptions, powerUpOf, powerUpBody, powerUpText, forgetAssumed, partialNote, accountIs, accountMoved, accountNote, ACCOUNT_MOVED } from "/opt-util.js";
import { wakeFigure } from "/opt-detail.js";
import { assumptionsOf, leaderOpts } from "/opt-score.js";
import { progressCard, countLine } from "/opt-progress.js";
import { wireCardDialog } from "/opt-carddlg.js";
import { bindOptions, closeOnBackdrop, sheetFrom } from "/opt-options.js";
import { forgetTargetBoards } from "/opt-targets.js";
import { allRows, chartKey, rowsOf as inOrder, unplanned, visibleOf, withChart } from "/cl-math.js";
import { detailHTML, wireDetail } from "/cl-detail.js";
import { startRun } from "/cl-run.js";
import { chartsHTML, leftOut, listHTML, teamHTML } from "/cl-teams.js";

const CHANCES = [80, 90, 95, 99];
// the orders of the list, each with what it puts first (`c`: the chance the player accepts, `some`: a team has it).
// Until the player picks one: the cheapest team that is safe enough or, with none or with unlimited materials, the safest
const SORTS = [
  ["cheapest", "Cheapest", (c, some) => `Fewest resets first, then fewest materials.${some ? ` Teams with ${c}% or more go ahead.` : ""}`], ["safest", "Safest", (c, some) => `${some ? "" : `No team reaches ${c}%. `}Highest chance first.`],
  ["expected", "Expected", () => "Highest Expected score first."], ["max", "Max", () => "Highest Max score first."],
];
const ROWS = 50;                 // rows asked for: enough to sort again without a new search
const ANY = 0;                   // the level of a player who states none
const DIFFS = ["EASY", "NORMAL", "HARD", "EXPERT"];
const DIFF = d => d.charAt(0) + d.slice(1).toLowerCase();
// the choices of the sheet, by the Optimizer's own names (opt-options.js), and this page's three
const DEFAULTS = {
  cards: "asis", boards: "develop", pool: "all", platform: "mobile", auto: false,
  lmember: "", loutfit: "", nooverlap: false, require: [], exclude: [],
  alevel: "account", abloom: "account", aspt: "account", keephigher: false, ...NO_POWER_UPS,
  maxpoints: false, infmats: false, allinvited: false, norefund: false, maxresets: "-1", ...RESET_GAIN, branches: "GBRY", targets: [],
  level: ANY, diffs: DIFFS, chance: 90, sort: "",
};
// what a first visit takes from the Optimizer: how the player's account is read, never its filters
const SHARED = ["cards", "boards", "platform", "auto", "alevel", "abloom", "aspt", "keephigher", ...Object.keys(NO_POWER_UPS), "maxpoints", "infmats", "allinvited", "norefund", "maxresets", "resetgain"];

/** `D`: the page's data (`songs` by id). `at()`: `{tower, stage, song}` on screen. `climb(number)`
 *  and `view(name)` move the page: "songs" or "teams". `plan`: the route's side of the same bar
 *  (cl-route.js): `bar()` is its button while the route is on screen, else null, `go()` what the
 *  button does then, `busy()` whether it works, `moved()` the options or the cards changed. */
export function mountSearch(D, { saved, save, at, climb, view, plan }) {
  const S = { ...DEFAULTS, ...optimizer(), ...storedOptions(saved), goal: "score", multi: false };
  if (!SORTS.some(([k]) => k === S.sort)) S.sort = DEFAULTS.sort;
  for (const k of ["require", "exclude", "targets"]) if (!Array.isArray(S[k])) S[k] = [];
  cleanPowerUps(S);
  S.diffs = DIFFS.filter(d => (Array.isArray(S.diffs) ? S.diffs : DIFFS).includes(d));
  if (!S.diffs.length) S.diffs = [...DIFFS];
  const C = { cards: new Map(), coll: {}, meta: null, event: null }, items = new Map();
  const answers = new Map();     // "tower stage" -> {payload, partial, key, body, sel, req, pick, chart, account, cards}: the account searched and its cards
  // `charting`: the chart of an answer being searched alone, `{place, key, stop()}`
  let O = null, only = false, run = null, charting = null, shown = "", note = null;
  const ctx = { S, D: C, out: () => byId("teams") };
  const cardOf = id => withState(C.cards.get(id) || null), songOf = id => D.songs[id] || null;
  // an answer's cards, as they were when it came
  const cardsOf = a => id => withState(a.cards.get(id) || C.cards.get(id) || null);
  const place = () => { const w = at(); return `${w.tower.id} ${w.stage.number}`; };
  const min = () => S.chance / 100;

  function optimizer() {
    try {
      const o = storedOptions(JSON.parse(localStorage.getItem("hb.optimizer") || "{}"));
      const got = Object.fromEntries(SHARED.filter(k => k in o).map(k => [k, o[k]]));
      // its 40 is "Any"
      if (Number.isInteger(o.rlevel)) got.level = o.rlevel >= 40 ? ANY : o.rlevel;
      return got;
    } catch (_) { return {}; }
  }
  const keep = () => save(Object.fromEntries(Object.keys(DEFAULTS).map(k => [k, S[k]])));

  /* -------------------------------------------------------------- the request */
  // what a search of one stage and a route share: the player, the account and the filters (`S`: other
  // options than the ones chosen)
  function player(P = S) {
    const E = effective(P), a = assumptionsOf(P);
    return {
      tower: at().tower.id,
      ...(P.level !== ANY ? { max_level: P.level } : {}),
      min_chance: min(),
      basis: P.cards === "maxed" ? "maxed" : "account", ...(a ? { assumptions: a } : {}),
      platform: P.platform, auto: !!P.auto, ...powerUpBody(P), ...leaderOpts(P),
      ...(P.require.length ? { require: P.require } : {}), ...(P.exclude.length ? { exclude: P.exclude } : {}),
      ...(E.pool === "5star" ? { pool: "5star" } : {}),
    };
  }
  const body = () => ({ ...player(), stage: at().stage.number, ...(only ? { songs: [at().song] } : {}), sort: ["expected", "max"].includes(S.sort) ? S.sort : "chance", top: ROWS });
  // two requests with one answer: the order and the chance are applied here too
  const keyOf = b => JSON.stringify({ ...b, min_chance: 0, sort: "", top: 0 });

  /* -------------------------------------------------------------- the bar */
  function paintBar() {
    const { stage } = at(), n = stage.songs.length, here = run && run.place === place();
    const other = plan.bar();
    byId("scope").parentElement.hidden = n < 2 || !!other;
    // a route plays every difficulty
    byId("diffs").parentElement.hidden = !!other;
    byId("scope").innerHTML = `<button type="button" data-scope="all" aria-pressed="${!only}">All ${n}</button><button type="button" data-scope="one" aria-pressed="${only}">This one</button>`;
    const find = byId("find"), box = other ? other.where : byId("bar");
    // one button: beside the stretch while a route is planned, at the end of the bar for a stage
    if (find.parentElement !== box) box.append(find);
    find.disabled = !O || O.blocked() || (other ? !!run || other.off : !!here || plan.busy() || !!tooHard());
    find.title = other ? "" : tooHard();
    find.firstElementChild.textContent = run ? (here ? "Searching…" : `Searching ${run.stage}…`) : other ? other.text : plan.busy() ? "Planning…" : "Find teams";
    const count = O ? O.count() : 0;
    byId("optcount").hidden = !count; byId("optcount").textContent = count ? `+${count}` : "";
    byId("moreopts").title = [{ asis: "My cards", whatif: "My cards, upgraded", maxed: "Maxed account" }[S.cards], powerUpOf(S) == null ? "" : `Member Power-Up ${powerUpText(powerUpOf(S))} set by hand`, S.cards === "maxed" ? "" : S.boards === "develop" ? "boards planned" : "boards as they are"].filter(Boolean).join(", ");
  }
  const searched = () => { const { stage, song } = at(); return (only ? [song] : stage.songs).map(songOf).filter(Boolean); };
  // no chart of these songs within the level: there is nothing to search
  const tooHard = () => (S.level === ANY || searched().some(s => s.charts.some(c => c.level <= S.level)) ? "" : `No chart up to level ${S.level}`);
  function paintDiffs() {
    byId("diffs").innerHTML = DIFFS.map(d => {
      const on = S.diffs.includes(d), last = on && S.diffs.length === 1;
      return `<button type="button" data-diff="${d}" aria-pressed="${on}"${last ? " disabled" : ""}>${DIFF(d)}</button>`;
    }).join("");
  }
  function paintLevel() {
    const all = [...new Set(Object.values(D.songs).flatMap(s => s.charts.map(c => c.level)))].sort((a, b) => b - a);
    byId("level").innerHTML = `<option value="${ANY}">Any</option>` + all.map(l => `<option>${l}</option>`).join("");
    byId("level").value = String(S.level);
    if (byId("level").value !== String(S.level)) { S.level = ANY; byId("level").value = String(ANY); }
  }
  function paintRisk() {
    const own = !CHANCES.includes(S.chance);
    byId("risk").innerHTML = CHANCES.map(c => `<button type="button" data-chance="${c}" aria-pressed="${c === S.chance}">${c}%</button>`).join("")
      + `<label class="${own ? "on" : ""}" title="Another chance"><input type="number" min="0" max="100" step="any" inputmode="decimal" placeholder="…" value="${own ? S.chance : ""}" aria-label="Another chance, in percent"><span>%</span></label>`;
  }
  function changed() {
    keep();
    if (O) { O.prunePins(); O.show(); O.check(); }
    paintBar(); paintNote(); plan.moved();
  }

  /* -------------------------------------------------------------- a search */
  function find() {
    if (run) { if (run.place !== place()) climb(run.stage); return; }
    if (charting) charting.stop();
    const b = body(), where = place(), kept = answers.get(where);
    const job = run = { place: where, stage: at().stage.number, key: keyOf(b) };
    const req = JSON.parse(JSON.stringify(S));
    let card = null, step = 0;
    const box = byId("progress");
    const make = labels => {
      if (card) card.stop();
      card = job.card = progressCard("tower", labels, { best: false });
      job.el = card.el;
      if (shown === where) box.replaceChildren(card.el);
    };
    make(["Starting"]);
    const got = (payload, partial, account) => {
      const was = answers.get(where), same = was && was.key === job.key;
      answers.set(where, { payload, partial, key: job.key, body: b, req, sel: same ? was.sel : 0, pick: same ? was.pick : null, chart: same ? was.chart : null, account, cards: new Map(C.cards) });
      if (shown === where) paintAnswer();
    };
    const over = done => {
      if (card) { if (done) card.done(); else card.stop(); }
      run = null; box.replaceChildren(); paintBar(); headMoved();
    };
    job.drop = () => over(false);
    note = null;
    job.run = startRun("run", b, {
      steps: make,
      at: i => { step = i; card.update({ active: i, detail: "" }); },
      progress: ev => {
        const w = ev.tower || {}, title = w.chart ? (songOf(String(w.chart).split("/")[0]) || {}).title : "";
        card.update({ active: step, done: ev.done, total: ev.total,
          detail: [w.songs > 1 && w.song ? `${w.song} of ${w.songs}` : "", title, countLine(ev)].filter(Boolean).join(" · ") });
      },
      partial: (p, account) => got(p, true, account),
      cancelled: () => { over(false); toast("Search cancelled."); if (shown === where) paintAnswer(); },
      done: (p, account) => { over(true); got(p, false, account); },
      missing: () => { over(false); fail(where, kept, `<section class="cl-say"><h2>No stage search in this version</h2><p>The tower, its stages and their songs work. The search arrives with an update.</p></section>`); },
      failed: m => {
        over(false);
        const a = answers.get(where);
        if (a && a.partial && a.key === job.key) toast(`The search stopped: ${m}`, 6000);
        else fail(where, kept, filterMiss(m, req, id => C.cards.get(id) || null) ? failedHTML(m, req, id => C.cards.get(id) || null).replace("Find best team", "Find teams") : `<div class="error">${esc(m)}</div>`);
      },
    });
    view("teams"); paint();
  }
  // a search without an answer says so; the stage's answer from before stays under it
  function fail(where, kept, html) {
    if (kept) answers.set(where, kept);
    note = { where, html };
    if (shown === where) paintAnswer();
  }
  function cancel() {
    if (!run) return;
    run.run.cancel();
  }

  /* -------------------------------------------------------------- the answer */
  // the cards as the search of those options (`req`) scored them
  const states = (ids, req, account) => loadStates(ids, req.cards === "maxed" ? { level: "max", bloom: 5, sp_training: 4 } : assumptionsOf(req), account);
  const reached = rows => rows.some(r => r.tower.class !== "ineligible" && r.tower.chance >= min());
  // the answer as shown: the search is the one on every difficulty, the others than the ones chosen hidden
  const seen = a => visibleOf(a.payload, S.diffs, DIFFS.length);
  const sortOf = a => S.sort || (reached(allRows(seen(a))) && !a.payload.assumptions?.infinite ? "cheapest" : "safest");
  const rowsOf = a => inOrder(seen(a), sortOf(a), min());
  // the rows of the chosen chart; of every chart while that one has none
  const listed = (a, all = rowsOf(a)) => { const some = a.chart ? all.filter(r => chartKey(r) === a.chart) : all; return some.length ? some : all; };
  const rowKey = r => [r.song, r.difficulty, r.leader, ...r.members, r.objective, r.assumptions?.boards, r.plan_id].join(" ");
  // drawn again under the keyboard: what had the focus keeps it
  const FOCUS = ["row", "chart", "sort"];
  function paintAnswer(keepTop = false) {
    const had = byId("answer").contains(document.activeElement) ? document.activeElement.dataset : {}, what = FOCUS.find(k => k in had), value = what && had[what];
    drawAnswer(keepTop);
    if (what) {
      const el = [...byId("answer").querySelectorAll(`[data-${what}]`)].find(x => (what === "row" ? x.getAttribute("aria-pressed") === "true" : x.dataset[what] === value));
      if (el) el.focus({ preventScroll: true });
    }
  }
  function drawAnswer(keepTop) {
    const where = place(), a = answers.get(where), el = byId("answer");
    const said = note && note.where === where ? note.html : "";
    headMoved();
    if (!a) { el.innerHTML = said; return; }
    const all = rowsOf(a), rows = listed(a, all), sort = sortOf(a);
    if (!rows.length) {
      const strip = chartsHTML(all, { stage: at().stage, min: min(), songOf, on: a.chart, payload: seen(a) });
      el.innerHTML = said || strip || (a.partial && run ? "" : `<section class="cl-say"><h2>No team found</h2><p>Try another level, more songs or fewer filters.</p></section>`);
      return;
    }
    // the chosen team stays chosen while the search goes on and the order moves; until one is
    // chosen by hand, the first is shown
    const at0 = a.pick ? rows.findIndex(r => rowKey(r) === a.pick) : 0;
    a.sel = Math.max(0, at0);
    const cardOf = cardsOf(a), opts = { stage: at().stage, min: min(), cardOf, songOf, items };
    const view = seen(a), out = leftOut(view, all);
    el.innerHTML = `${said}
      ${out ? `<p class="cl-warn">${out}</p>` : ""}
      ${!a.partial && partialNote(a.payload) ? `<p class="cl-warn">${partialNote(a.payload)}</p>` : ""}
      ${accountNote(a.account, "Find teams", "cl-warn")}
      <p class="cl-warn" id="stale" hidden></p>
      ${chartsHTML(inOrder(view, "safest", min()), { ...opts, on: a.chart, payload: view, busy: charting && charting.place === where ? charting.key : null })}
      <div class="cl-res"><div id="team">${teamHTML(rows[a.sel], { ...opts, rank: a.sel + 1 })}${detailHTML()}</div>
      <div class="cl-others"><header><h3>${fmt(rows.length)} team${rows.length === 1 ? "" : "s"}${S.diffs.length < DIFFS.length ? ` <small>${S.diffs.map(DIFF).join(" + ")}</small>` : ""}${a.partial ? ` <small>${run && run.place === where ? "so far" : "found before the search stopped"}</small>` : ""}</h3>
        <div class="cl-by"><span id="sortlbl">Sort by</span><div class="seg" role="group" aria-labelledby="sortlbl">${SORTS.map(([k, label]) => `<button type="button" data-sort="${k}" aria-pressed="${k === sort}">${label}</button>`).join("")}</div></div>
        <p>${SORTS.find(([k]) => k === sort)[2](S.chance, reached(rows))}</p></header>
        <div class="cl-rows${["expected", "max"].includes(sort) ? " score" : ""}">${listHTML(rows, { ...opts, sel: a.sel, sort, priced: a.req.cards !== "maxed" })}</div>
        <p class="cl-fine">${a.req.auto ? "AUTO play." : "Every note PERFECT."} Scores with the stage’s bonus.</p></div></div>`;
    if (!byId("teams").hidden) wakeFigure(byId("team"));
    wireDetail(byId("team"), rowKey(rows[a.sel]), rows[a.sel], { answer: a, stage: at().stage, rank: a.sel + 1, cardOf, songOf });
    paintNote();
    states(rows.flatMap(r => [r.leader, ...r.members]), a.req, a.account).then(moved => { if (moved && shown === where && answers.get(where) === a) paintAnswer(true); });
    if (!keepTop) el.classList.remove("again");
  }
  // the options moved since the answer on screen
  function paintNote() {
    const el = byId("stale"), a = answers.get(shown);
    if (!el || !a) return;
    const old = a.key !== keyOf(body());
    el.hidden = !old || !!(run && run.place === shown);
    el.textContent = old ? "Found with other options." : "";
  }
  const headMoved = () => { const a = answers.get(place()); view(null, a || (run && run.place === place()) || (note && note.where === place()) ? { teams: a ? rowsOf(a).length : 0 } : null); };
  // the stage on screen: its bar, and its search or answer if it has one
  function paint() {
    shown = place();
    const here = run && run.place === shown;
    byId("progress").replaceChildren(...(here && run.el ? [run.el] : []));
    paintBar(); paintAnswer();
  }

  /* -------------------------------------------------------------- a chart left without a plan */
  // searched alone on the engine of the answer's search: its rows join the answer, the others stay.
  // Until they come the list stays as it was: the chart's own rows are of the boards as they are.
  // A chart is searched alone while nothing else runs: the server refuses it beside another search.
  // One already searched alone is searched again only when a failure left teams of it out
  const canChart = (a, k) => D.jobs.includes("chart") &&
    a.payload.songs.some(s => s.charts.some(c => `${s.song}/${c.difficulty}` === k && typeof c.planned === "boolean" && (!(k in (a.payload.charted || {})) || c.status === "failed")));
  const idle = () => !run && !charting && !plan.busy();
  // whether rows the search of chart `key` alone found are listed: not those that cannot start beside some that can
  const listedOf = (payload, key) => { const listed = new Set(allRows(payload)); return (payload.charted[key] || []).some(r => listed.has(r)); };
  function planChart(a, key) {
    // the chart is chosen once rows of it are listed, unless another one was chosen meanwhile
    const where = place(), job = charting = { place: where, key }, was = a.chart, before = a.payload;
    const merge = (got, done, account = a.account) => {
      if (answers.get(where) !== a) return;
      // rows of another account do not join these
      if (account !== a.account) got = null;
      // a search that brings nothing leaves the rows an earlier one of the chart found
      const next = got && withChart(before, key, got, done);
      a.payload = next && key in next.charted ? next : before;
      if (done && !unplanned(a.payload, key) && a.chart === was && listedOf(a.payload, key)) { a.chart = key; a.pick = null; }
      if (shown === where) paintAnswer(true);
    };
    const over = () => { if (charting === job) charting = null; };
    const failed = m => { over(); merge(null, false); toast(`This chart’s search stopped: ${m}`, 6000); };
    job.run = startRun("chart", { ...a.body, chart: key }, {
      partial: (p, account) => merge(p, false, account),
      done: (p, account) => {
        over(); merge(p, true, account);
        if (answers.get(where) !== a) return;
        if (account !== a.account) return toast(ACCOUNT_MOVED, 6000);
        if (p.partial && a.payload !== before) toast("This chart’s search is incomplete. Press the chart to search it again.", 6000);
        else if (a.payload === before) toast(`This chart’s search stopped: ${(p.failed || []).join("; ") || "no team found"}`, 6000);
      },
      missing: () => { over(); merge(null, false); },
      failed,
    });
    job.stop = () => { job.run.stop(); over(); merge(null, false); };
    if (shown === where) paintAnswer(true);
  }

  /* -------------------------------------------------------------- wiring */
  byId("bar").addEventListener("submit", e => { e.preventDefault(); if (!byId("find").disabled) { if (plan.bar()) plan.go(); else find(); } });
  byId("scope").addEventListener("click", e => { const b = e.target.closest("[data-scope]"); if (b) { only = b.dataset.scope === "one"; paintBar(); paintNote(); } });
  byId("level").addEventListener("change", e => { S.level = +e.target.value || ANY; changed(); });
  byId("diffs").addEventListener("click", e => {
    const b = e.target.closest("[data-diff]"), d = b && b.dataset.diff;
    if (!d || (S.diffs.length === 1 && S.diffs[0] === d)) return;
    S.diffs = DIFFS.filter(k => (k === d) !== S.diffs.includes(k));
    // the answer on screen is shown again, without another search
    keep(); paintDiffs();
    if (answers.get(shown)) paintAnswer(true);
  });
  const setChance = c => { S.chance = Math.min(100, Math.max(0, c)); keep(); paintRisk(); if (answers.get(shown)) paintAnswer(true); plan.moved(); };
  byId("risk").addEventListener("click", e => { const b = e.target.closest("[data-chance]"); if (b) setChance(+b.dataset.chance); });
  byId("risk").addEventListener("change", e => { if (e.target.value !== "") setChance(+e.target.value); else paintRisk(); });
  byId("teams").addEventListener("click", e => {
    let b;
    if (e.target.closest("[data-cancel]")) cancel();
    else if ((b = e.target.closest("[data-sort]"))) { S.sort = b.dataset.sort; const a = answers.get(shown); if (a) a.pick = null; keep(); paintAnswer(true); }
    else if ((b = e.target.closest("[data-chart]"))) {
      const a = answers.get(shown), k = b.dataset.chart;
      if (!canChart(a, k) || (run && !unplanned(a.payload, k))) { a.chart = a.chart === k ? null : k; a.pick = null; paintAnswer(true); }
      else if (accountMoved(a.account)) toast(ACCOUNT_MOVED, 6000);
      else if (idle()) planChart(a, k);
      else if (!(charting && charting.key === k)) toast("Another search is running: press this chart again once it ends.", 4000);
    } else if ((b = e.target.closest("[data-row]"))) {
      const a = answers.get(shown), r = listed(a)[+b.dataset.row];
      a.pick = rowKey(r); paintAnswer(true);
      if (byId("team").getBoundingClientRect().top < 0) byId("team").scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
  });
  byId("moreopts").addEventListener("click", () => byId("more").showModal());
  document.addEventListener("click", e => { const c = e.target.closest("dialog [data-close]"); if (c) c.closest("dialog").close(); });

  function take(coll, meta) {
    C.meta = meta;
    accountIs((meta || {}).account_stamp);
    for (const c of coll.cards || []) C.cards.set(c.id, normCard(c));
    C.coll = { gen_labels: coll.gen_labels || {}, skill_bloom_step: coll.skill_bloom_step || {} };
  }
  // the account or the game's data was read again: the cards, the levels and the filters' check; the
  // answers stay
  async function reread() {
    const [coll, meta] = await Promise.all([getJSON("/api/collection").catch(() => null), getJSON("/api/meta").catch(() => null)]);
    if (!coll) throw new Error("the cards could not be read");
    if (!O) return;
    take(coll, meta || C.meta);
    forgetTargetBoards(); forgetAssumed(); paintLevel(); O.cardsMoved(); O.check(true); paintBar();
  }
  async function load() {
    paintRisk(); paintLevel(); paintDiffs();
    // the rewards name the cubes and hexas a plan spends
    for (const t of D.towers) for (const s of t.stages) for (const r of s.rewards) if (r.id) items.set(r.id, r.name);
    const [coll, meta] = await Promise.all([getJSON("/api/collection").catch(() => ({ cards: [] })), getJSON("/api/meta").catch(() => null),
      // the board groups stay (the same boards are planned); what another goal asks goes
      sheetFrom('[data-goal="event"],[data-goal="rating"],#lvgroup,.o-sel[data-goal="score"]:has(#sort),.o-sel[data-goal="score"]:has(#top),.o-sel[data-goal="event_song"],.o-toggle:has(#multi),.o-group:has(#acct)')]);
    const upgradeNote = document.createElement("p");
    upgradeNote.className = "o-muted";
    upgradeNote.textContent = "Raising cards is not counted in the cost.";
    byId("assumerow").prepend(upgradeNote);
    take(coll, meta);
    O = bindOptions(S, C, { changed, filtered: paintBar });
    O.wire(); O.show();
    closeOnBackdrop();
    wireCardDialog(ctx);
    wirePopovers();
    byId("moreopts").disabled = false;
    O.check(); paintBar();
    if (answers.get(shown)) paintAnswer(true);
    plan.moved();
  }
  load().catch(e => toast(`Options unavailable: ${e.message}`, 6000));

  return { paint, reread, bar: paintBar, choose: change => { Object.assign(S, change); changed(); }, song: () => { paintBar(); paintNote(); }, player: over => player({ ...S, ...over }), min, cardOf, cardsOf, cards: () => new Map(C.cards), songOf, items, states,
    /** A copy of the options as they are, to keep beside an answer. */
    options: () => JSON.parse(JSON.stringify(S)),
    /** Stop the search of a chart alone, before a route's: one job at a time. */
    stopChart: () => { if (charting) charting.stop(); } };
}
