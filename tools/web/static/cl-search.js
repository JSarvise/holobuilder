// Challenge Live page: what is searched on the chosen stage and what came back. The bar holds the
// three choices that matter here (which songs, the hardest chart the player clears, the chance they
// accept); the rest is the Optimizer's own options sheet. One search at a time; an answer belongs to
// its stage and stays there while the page is open.
import { byId, esc, fmt, getJSON, toast, normCard, wirePopovers, withState, loadStates, failedHTML, filterMiss, effective } from "/opt-util.js";
import { wakeFigure } from "/opt-detail.js";
import { assumptionsOf, leaderOpts } from "/opt-score.js";
import { progressCard, countLine } from "/opt-progress.js";
import { wireCardDialog } from "/opt-carddlg.js";
import { bindOptions, closeOnBackdrop, sheetFrom } from "/opt-options.js";
import { chartKey, rowsOf as inOrder } from "/cl-math.js";
import { detailHTML, wireDetail } from "/cl-detail.js";
import { startRun } from "/cl-run.js";
import { chartsHTML, leftOut, listHTML, teamHTML } from "/cl-teams.js";

const CHANCES = [80, 90, 95, 99];
// the orders of the list, each with what it puts first (`c`: the chance the player accepts, `some`: a team has it).
// Until the player picks one: the cheapest team that is safe enough or, with none, the safest
const SORTS = [
  ["cheapest", "Cheapest", (c, some) => `Fewest resets first, then fewest materials.${some ? ` Teams with ${c}% or more go ahead.` : ""}`], ["safest", "Safest", (c, some) => `${some ? "" : `No team reaches ${c}%. `}Highest chance first.`],
  ["expected", "Expected", () => "Highest Expected score first."], ["max", "Max", () => "Highest Max score first."],
];
const ROWS = 50;                 // rows asked for: enough to sort again without a new search
const ANY = 0;                   // the level of a player who states none
// the choices of the sheet, by the Optimizer's own names (opt-options.js), and this page's three
const DEFAULTS = {
  cards: "asis", boards: "develop", pool: "all", platform: "mobile", auto: false,
  lmember: "", loutfit: "", nooverlap: false, require: [], exclude: [],
  alevel: "account", abloom: "account", aspt: "account", keephigher: false,
  maxpoints: false, infmats: false, allinvited: false, norefund: false, maxresets: "-1", resetgain: "0.01", branches: "GBRY", targets: [],
  level: ANY, chance: 90, sort: "",
};
// what a first visit takes from the Optimizer: how the player's account is read, never its filters
const SHARED = ["cards", "boards", "platform", "auto", "alevel", "abloom", "aspt", "keephigher", "maxpoints", "infmats", "allinvited", "norefund", "maxresets", "resetgain"];

/** `D`: the page's data (`songs` by id). `at()`: `{tower, stage, song}` on screen. `climb(number)`
 *  and `view(name)` move the page: "songs" or "teams". `plan`: the route's side of the same bar
 *  (cl-route.js): `bar()` is its button while the route is on screen, else null, `go()` what the
 *  button does then, `busy()` whether it works, `moved()` the options or the cards changed. */
export function mountSearch(D, { saved, save, at, climb, view, plan }) {
  const S = { ...DEFAULTS, ...optimizer(), ...saved, goal: "score", multi: false };
  if (!SORTS.some(([k]) => k === S.sort)) S.sort = DEFAULTS.sort;
  for (const k of ["require", "exclude", "targets"]) if (!Array.isArray(S[k])) S[k] = [];
  const C = { cards: new Map(), coll: {}, meta: null, event: null }, items = new Map();
  const answers = new Map();     // "tower stage" -> {payload, partial, key, sel, req, pick, chart}
  let O = null, only = false, run = null, shown = "", note = null;
  const ctx = { S, D: C, out: () => byId("teams") };
  const cardOf = id => withState(C.cards.get(id) || null), songOf = id => D.songs[id] || null;
  const place = () => { const w = at(); return `${w.tower.id} ${w.stage.number}`; };
  const min = () => S.chance / 100;

  function optimizer() {
    try {
      const o = JSON.parse(localStorage.getItem("hb.optimizer") || "{}") || {};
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
      platform: P.platform, auto: !!P.auto, ...leaderOpts(P),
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
    byId("scope").innerHTML = `<button type="button" data-scope="all" aria-pressed="${!only}">All ${n}</button><button type="button" data-scope="one" aria-pressed="${only}">This one</button>`;
    const find = byId("find"), box = other ? other.where : byId("bar");
    // one button: beside the stretch while a route is planned, at the end of the bar for a stage
    if (find.parentElement !== box) box.append(find);
    find.disabled = !O || O.blocked() || (other ? !!run || other.off : !!here || plan.busy() || !!tooHard());
    find.title = other ? "" : tooHard();
    find.firstElementChild.textContent = run ? (here ? "Searching…" : `Searching ${run.stage}…`) : other ? other.text : plan.busy() ? "Planning…" : "Find teams";
    const count = O ? O.count() : 0;
    byId("optcount").hidden = !count; byId("optcount").textContent = count ? `+${count}` : "";
    byId("moreopts").title = [{ asis: "My cards", whatif: "My cards, upgraded", maxed: "Maxed account" }[S.cards], S.cards === "maxed" ? "" : S.boards === "develop" ? "boards planned" : "boards as they are"].filter(Boolean).join(", ");
  }
  const searched = () => { const { stage, song } = at(); return (only ? [song] : stage.songs).map(songOf).filter(Boolean); };
  // no chart of these songs within the level: there is nothing to search
  const tooHard = () => (S.level === ANY || searched().some(s => s.charts.some(c => c.level <= S.level)) ? "" : `No chart up to level ${S.level}`);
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
    const b = body(), where = place(), kept = answers.get(where);
    const job = run = { place: where, stage: at().stage.number, key: keyOf(b) };
    const req = JSON.parse(JSON.stringify(S));
    let card = null, step = 0, rounds = 0;
    const box = byId("progress"), twice = req.boards === "develop" && req.cards !== "maxed";
    const make = labels => {
      if (card) card.stop();
      card = job.card = progressCard("tower", labels, { best: false });
      job.el = card.el; job.said = document.createElement("p"); job.said.className = "cl-said"; card.el.append(job.said);
      if (shown === where) box.replaceChildren(card.el);
    };
    make(["Starting"]);
    // with the boards to plan too, the teams on the boards as they are come first
    const say = () => { if (twice) job.said.textContent = rounds < 2 ? "First, teams on your boards as they are." : "Teams without spending: ready below. Now the slow part, planning boards with your materials."; };
    const got = (payload, partial) => {
      const was = answers.get(where), same = was && was.key === job.key;
      answers.set(where, { payload, partial, key: job.key, req, sel: same ? was.sel : 0, pick: same ? was.pick : null, chart: same ? was.chart : null });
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
      at: i => { step = i; rounds += i > 0; card.update({ active: i, detail: "" }); say(); },
      progress: ev => {
        const w = ev.tower || {}, title = w.chart ? (songOf(String(w.chart).split("/")[0]) || {}).title : "";
        card.update({ active: step, done: ev.done, total: ev.total,
          detail: [w.songs > 1 && w.song ? `${w.song} of ${w.songs}` : "", title, countLine(ev)].filter(Boolean).join(" · ") });
      },
      partial: p => got(p, true),
      done: p => { over(true); got(p, false); },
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
    const job = run, a = answers.get(job.place), part = a && a.partial && a.key === job.key;
    job.run.stop(); job.drop();
    toast(part ? "Search cancelled: these are the teams found so far." : "Search cancelled.");
    if (shown === job.place) { if (a) paintAnswer(); else view("songs"); }
  }

  /* -------------------------------------------------------------- the answer */
  // the cards as the search of those options (`req`) scored them
  const states = (ids, req) => loadStates(ids, req.cards === "maxed" ? { level: "max", bloom: 5, sp_training: 4 } : assumptionsOf(req));
  const reached = rows => rows.some(r => r.tower.class !== "ineligible" && r.tower.chance >= min());
  const sortOf = a => S.sort || (reached(["ranking", "other_charts", "other_orders"].flatMap(k => a.payload[k] || [])) ? "cheapest" : "safest");
  const rowsOf = a => inOrder(a.payload, sortOf(a), min());
  // the rows of the chosen chart; of every chart while that one has none
  const listed = (a, all = rowsOf(a)) => { const some = a.chart ? all.filter(r => chartKey(r) === a.chart) : all; return some.length ? some : all; };
  const rowKey = r => [r.song, r.difficulty, r.leader, ...r.members].join(" ");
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
      el.innerHTML = said || (a.partial && run ? "" : `<section class="cl-say"><h2>No team found</h2><p>Try another level, more songs or fewer filters.</p></section>`);
      return;
    }
    // the chosen team stays chosen while the search goes on and the order moves; until one is
    // chosen by hand, the first is shown
    const at0 = a.pick ? rows.findIndex(r => rowKey(r) === a.pick) : 0;
    a.sel = Math.max(0, at0);
    const opts = { stage: at().stage, min: min(), cardOf, songOf, items };
    const out = leftOut(a.payload, all);
    el.innerHTML = `${said}
      ${out ? `<p class="cl-warn">${out}</p>` : ""}
      <p class="cl-warn" id="stale" hidden></p>
      ${chartsHTML(inOrder(a.payload, "safest", min()), { ...opts, on: a.chart })}
      <div class="cl-res"><div id="team">${teamHTML(rows[a.sel], { ...opts, rank: a.sel + 1 })}${detailHTML()}</div>
      <div class="cl-others"><header><h3>${fmt(rows.length)} team${rows.length === 1 ? "" : "s"}${a.partial ? ` <small>${run && run.place === where ? "so far" : "found before the search stopped"}</small>` : ""}</h3>
        <div class="cl-by"><span id="sortlbl">Sort by</span><div class="seg" role="group" aria-labelledby="sortlbl">${SORTS.map(([k, label]) => `<button type="button" data-sort="${k}" aria-pressed="${k === sort}">${label}</button>`).join("")}</div></div>
        <p>${SORTS.find(([k]) => k === sort)[2](S.chance, reached(rows))}</p></header>
        <div class="cl-rows${["expected", "max"].includes(sort) ? " score" : ""}">${listHTML(rows, { ...opts, sel: a.sel, sort, priced: a.req.cards !== "maxed" })}</div>
        <p class="cl-fine">${a.req.auto ? "AUTO play." : "Every note PERFECT."} Scores with the stage’s bonus.</p></div></div>`;
    if (!byId("teams").hidden) wakeFigure(byId("team"));
    wireDetail(byId("team"), rowKey(rows[a.sel]), rows[a.sel], { answer: a, stage: at().stage, rank: a.sel + 1, cardOf, songOf });
    paintNote();
    states(rows.flatMap(r => [r.leader, ...r.members]), a.req).then(moved => { if (moved && shown === where && answers.get(where) === a) paintAnswer(true); });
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

  /* -------------------------------------------------------------- wiring */
  byId("bar").addEventListener("submit", e => { e.preventDefault(); if (!byId("find").disabled) { if (plan.bar()) plan.go(); else find(); } });
  byId("scope").addEventListener("click", e => { const b = e.target.closest("[data-scope]"); if (b) { only = b.dataset.scope === "one"; paintBar(); paintNote(); } });
  byId("level").addEventListener("change", e => { S.level = +e.target.value || ANY; changed(); });
  const setChance = c => { S.chance = Math.min(100, Math.max(0, c)); keep(); paintRisk(); if (answers.get(shown)) paintAnswer(true); plan.moved(); };
  byId("risk").addEventListener("click", e => { const b = e.target.closest("[data-chance]"); if (b) setChance(+b.dataset.chance); });
  byId("risk").addEventListener("change", e => { if (e.target.value !== "") setChance(+e.target.value); else paintRisk(); });
  byId("teams").addEventListener("click", e => {
    let b;
    if (e.target.closest("[data-cancel]")) cancel();
    else if ((b = e.target.closest("[data-sort]"))) { S.sort = b.dataset.sort; const a = answers.get(shown); if (a) a.pick = null; keep(); paintAnswer(true); }
    else if ((b = e.target.closest("[data-chart]"))) {
      const a = answers.get(shown), k = b.dataset.chart;
      a.chart = a.chart === k ? null : k; a.pick = null; paintAnswer(true);
    } else if ((b = e.target.closest("[data-row]"))) {
      const a = answers.get(shown), r = listed(a)[+b.dataset.row];
      a.pick = rowKey(r); paintAnswer(true);
      if (byId("team").getBoundingClientRect().top < 0) byId("team").scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
  });
  byId("moreopts").addEventListener("click", () => byId("more").showModal());
  document.addEventListener("click", e => { const c = e.target.closest("dialog [data-close]"); if (c) c.closest("dialog").close(); });

  async function load() {
    paintRisk(); paintLevel();
    // the rewards name the cubes and hexas a plan spends
    for (const t of D.towers) for (const s of t.stages) for (const r of s.rewards) if (r.id) items.set(r.id, r.name);
    const [coll, meta] = await Promise.all([getJSON("/api/collection").catch(() => ({ cards: [] })), getJSON("/api/meta").catch(() => null),
      // the board groups stay (the same boards are planned); what another goal asks goes
      sheetFrom('[data-goal="event"],[data-goal="rating"],#lvgroup,.o-sel[data-goal="score"]:has(#sort),.o-sel[data-goal="score"]:has(#top),.o-sel[data-goal="event_song"],.o-toggle:has(#multi),.o-group:has(#acct)')]);
    const upgradeNote = document.createElement("p");
    upgradeNote.className = "o-muted";
    upgradeNote.textContent = "Raising cards is not counted in the cost.";
    byId("assumerow").prepend(upgradeNote);
    C.meta = meta;
    for (const c of coll.cards || []) C.cards.set(c.id, normCard(c));
    C.coll = { gen_labels: coll.gen_labels || {}, skill_bloom_step: coll.skill_bloom_step || {} };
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

  return { paint, bar: paintBar, choose: change => { Object.assign(S, change); changed(); }, song: () => { paintBar(); paintNote(); }, player: over => player({ ...S, ...over }), min, cardOf, songOf, items, states,
    /** A copy of the options as they are, to keep beside an answer. */
    options: () => JSON.parse(JSON.stringify(S)) };
}
