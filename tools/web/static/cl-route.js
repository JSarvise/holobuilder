// Challenge Live page: the way up to the goal, planned by the server (POST /api/tower/route,
// TOWER-API.md). Up to four routes beside each other, the chosen one drawn on the tower, and the team
// of each step with the same view as a search's. After a real play the player says where they are and
// plans again. Offered only where the server has the planner.
import { byId, chrOf, dec, esc, fmt, accountMoved, accountNote, askOn, thumb, toast } from "/opt-util.js";
import { wakeFigure } from "/opt-detail.js";
import { boardPlanHTML, wireBoardPlan } from "/opt-boardplan.js";
import { progressCard } from "/opt-progress.js";
import { bestOf, classOf, lights, percent, playsFor, routesOf, stepOf } from "/cl-math.js";
import { againstStep, changeCount, changeSplit, stepBoards, stepKey, teamChange } from "/cl-steps.js";
import { startRun } from "/cl-run.js";
import { detailHTML, wireDetail } from "/cl-detail.js";
import { costItems, teamHTML } from "/cl-teams.js";

const BOARDS = [["current", "As they are"], ["develop", "Improve"]];
const SKIPS = [["none", "Off"], ["by_target", "By score"]];
const arrow = `<i class="ico" style="--ico:url(/ui/nav/ui_999_ico_arrow.png)"></i>`;
// the figures the routes are compared by: label, what it is, value of a route, text, fewer is better
const FIGURES = [
  ["Reaches", "The last stage it clears", r => r.reaches, fmt, false],
  ["Lowest chance", "The least safe stage of the route", r => r.min_chance, percent, false],
  ["Resets", "Board nodes to reset on the whole route", r => r.cost.resets, fmt, true],
  ["Hologold", "", r => r.cost.hologold, v => window.HBFmt.compact(v), true],
  ["Materials", "Cubes, Hexas and Star Cubes, every kind added up", r => (Array.isArray(r.cost.materials) ? r.cost.materials.reduce((a, m) => a + Math.max(0, m.quantity), 0) : null), fmt, true],
  ["Connect", "Sockets whose card changes", r => r.cost.connect_changes, fmt, true],
  ["Team changes", "Times the team changes on the way", r => r.cost.team_changes, fmt, true],
  ["Card changes", "Leader and member cards replaced across the route", r => r.cost.card_changes, fmt, true],
];

/** `at()`: `{tower, stage}` on screen; `progress()`: `{cleared, next, from, goal}`; `active()`: whether the
 *  route is what the page shows; `search`: the page's search (cl-search.js), whose options are the
 *  route's too; `tower.route(stages)`: the tower draws them; `climb`, `reached(n)` move the player,
 *  `aim(n)` the end of the stretch (`range`, cl-range.js); `boards()`: the kinds of boards the server plans
 *  a route with. */
export function mountRoute({ range, at, progress, boards, active, search, tower, climb, reached, aim, saved, save }) {
  const S = { skips: SKIPS.some(k => k[0] === saved.skips) ? saved.skips : "none" };
  const answers = new Map();          // "tower goal" -> {payload, routes, partial, key, req, pick, account, cards}
  let run = null, note = null;
  const root = byId("route");
  const how = () => ({
    ...(search().options().cards === "maxed" ? { cards: "asis" } : {}),
    ...(boards().includes("plan") ? {} : { boards: "current" }),
  });
  const planned = o => o.boards === "develop";
  const place = () => `${at().tower.id} ${progress().goal}`;
  const body = () => ({ ...search().player(how()), cleared: progress().from - 1, to: progress().goal, skips: S.skips });
  const here = () => run && run.place === place();

  /* -------------------------------------------------------------- the job */
  function go() {
    if (run || progress().goal == null) return;
    search().stopChart();
    // the end proposed is the player's from here on: it stays while their next stage moves up
    aim(progress().goal);
    const b = body(), where = place(), req = { ...search().options(), ...how() }, kept = answers.get(where);
    const job = run = { place: where, now: null, found: new Map(), got: false };
    let step = 0, card = null;
    const make = labels => { if (card) card.stop(); card = progressCard("tower-route", labels, { best: false }); job.el = card.el; paintProgress(); };
    make(["Starting"]);
    const got = (payload, partial, account) => {
      job.got = true;
      const was = answers.get(where);
      answers.set(where, { payload, routes: routesOf(payload), partial, key: JSON.stringify(b), req, pick: was ? was.pick : "", account, cards: search().cards() });
      if (!partial || !was || was.key !== JSON.stringify(b)) first(where);
      paint(); search().bar();
    };
    const over = () => { clearTimeout(job.later); if (card) card.stop(); run = null; paintProgress(); search().bar(); };
    const fail = text => { over(); if (kept && !(answers.get(where) || {}).partial) answers.set(where, kept); note = { where, text }; paint(); };
    job.over = over;
    note = null;
    job.run = startRun("route", b, {
      steps: make,
      at: i => { step = i; card.update({ active: i, detail: "" }); },
      progress: ev => {
        const w = ev.tower || {};
        if (w.stage) job.now = w.stage;
        if (w.best != null) job.found.set(w.stage, w.best);
        card.update({ active: step, done: ev.done, total: ev.total, detail: [readyLine(), w.stage ? `trying ${w.stage}` : ""].filter(Boolean).join(" · ") });
        // the events come by the hundred: the stages are drawn a few times a second
        if (!job.later) job.later = setTimeout(() => { job.later = 0; if (run === job) paintStages(); }, 250);
      },
      partial: (p, account) => got(p, true, account),
      done: (p, account) => { over(); got(p, false, account); },
      missing: () => fail("This version does not plan routes."),
      failed: m => fail(m),
    });
    search().bar(); paint();
  }
  function cancel() {
    if (!run) return;
    const a = answers.get(run.place);
    run.run.stop(); run.over();
    toast(a && a.partial && routes(a).length ? "Cancelled: these are the routes found so far." : "Cancelled.");
    paint();
  }
  // a new answer opens on its first step
  function first(where) {
    const r = where === place() && active() && chosen(answers.get(where)), s = r && r.steps[0];
    if (s && s.stage !== at().stage.number) climb(s.stage);
  }

  /* -------------------------------------------------------------- what is shown */
  const routes = a => (a && a.routes) || [];
  const chosen = a => { const list = routes(a); return list.find(r => (r.names || []).join() === a.pick) || list[0] || null; };
  function paintProgress() { byId("rprogress").replaceChildren(...(here() && run.el ? [run.el] : [])); }

  // what a route asks of the player beside the options it shares with a stage's search
  function paintSet() {
    const seg = (name, label, list, value, tip) => `<div class="cl-f" title="${esc(tip)}"><span>${label}</span><div class="seg" role="group" aria-label="${label}">${list.map(([k, t]) =>
      `<button type="button" data-${name}="${k}" aria-pressed="${k === value}"${run ? " disabled" : ""}>${t}</button>`).join("")}</div></div>`;
    byId("rset").innerHTML = (boards().includes("plan") ? seg("boards", "Boards", BOARDS, planned(search().options()) ? "develop" : "current", "Improve: some boards are changed on the way, with your materials. It takes longer") : "")
      + seg("skips", "Skip stages", SKIPS, S.skips, "By score: a play also clears the next stages whose target it reaches")
      + (S.skips !== "none" ? `<p class="cl-guess">Hypothesis: how the game skips stages is not confirmed.</p>` : "");
  }

  // the routes as rows of one table, so each figure is compared down its column; the bars share an axis
  function tableHTML(list, sel) {
    const span = list.map(r => [playsFor(r.finish_by, .1), playsFor(r.finish_by, .9)]);
    const lo = Math.min(...list.map((r, i) => Math.min(span[i][0] ?? Infinity, r.expected_plays))), hi = Math.max(...list.map((r, i) => Math.max(span[i][1] ?? 0, r.expected_plays)), lo + 1);
    const x = v => `${((v - lo) / (hi - lo) * 92 + 4).toFixed(1)}%`;
    // what no route spends says nothing about any of them
    const goal = progress().goal, far = Math.max(...list.map(r => r.reaches ?? goal)), short = list.some(r => (r.reaches ?? goal) < goal);
    const figs = FIGURES.filter(f => (f[0] === "Reaches" ? short : list.some(r => f[2](r)))), best = figs.map(f => bestOf(list.map(f[2]), f[4]));
    // fewer plays are better only among the routes that get as far
    const plays = bestOf(list.map(r => ((r.reaches ?? goal) === far ? Math.round(r.expected_plays * 10) : null)));
    const cols = `--figs:${figs.length}`;
    return `<div class="cl-routes" style="${cols}" role="group" aria-label="Routes">
      <div class="cl-rt head"><span></span><span class="p" title="Plays expected, failures included. The bar: 8 of 10 times it takes between its two ends">Plays</span>${figs.map(f => `<span title="${esc(f[1])}">${f[0]}</span>`).join("")}</div>
      ${list.map((r, i) => `<button type="button" class="cl-rt" data-route="${i}" aria-pressed="${r === sel}">
        <span class="nm">${esc((r.names || [])[0] || `Route ${i + 1}`)}${(r.names || []).length > 1 ? `<em>${r.names.slice(1).map(esc).join(", ")}</em>` : ""}</span>
        <span class="p${plays[i] ? " best" : ""}"><b class="n">${dec(r.expected_plays, 1)}</b><i title="${span[i][0] ?? "?"} to ${span[i][1] ?? "more"} plays">${span[i][0] != null ? `<u style="left:${x(span[i][0])};right:calc(100% - ${x(span[i][1] ?? hi)})"></u>` : ""}<s style="left:${x(r.expected_plays)}"></s></i></span>
        ${figs.map((f, k) => `<span class="n${best[k][i] ? " best" : ""}"><small>${f[0]}</small>${f[2](r) == null ? "?" : f[3](f[2](r))}</span>`).join("")}</button>`).join("")}
    </div>`;
  }
  /* ------------------------------------------------------------ what a step changes */
  // a step's boards, against the step before, by `stepKey` (cl-steps.js): by what is bought up to it and
  // the boards it starts from, as a route keeps its name while it is planned and gets other boards
  const docs = new Map();
  const accounts = new Map();         // an answer's account -> its boards, asked for once (a route without `start`)
  let todo = false;                   // whether the list is open
  const teamOf = s => (s.row ? [s.row.leader, ...s.row.members].map(chrOf) : []);
  function todoHTML(s) {
    const n = changeCount(s), by = changeSplit(s, teamOf(s)), list = costItems(s.cost || {}, search().items);
    if (!n.chrs.length) return "";
    const part = (v, cls, sign, what) => (v ? `<em class="${cls}" title="${fmt(v)} ${what}">${sign}${fmt(v)}</em>` : "");
    const group = (label, g) => (g.chrs.length ? `<span class="grp"><span class="nm">${label} <b class="n">${g.chrs.length}</b></span>
        <span class="sum"><span>${part(g.buy, "b", "+", "to unlock")}</span><span>${part(g.reset, "s", "−", "to reset")}</span><span>${part(g.connect, "k", "⇄", "sockets change card")}</span></span>
        <span class="who">${g.chrs.slice(0, 10).map(c => `<img src="/chricon/${encodeURIComponent(c)}" alt="" onerror="this.remove()">`).join("")}${g.chrs.length > 10 ? "…" : ""}</span></span>` : "");
    return `<details class="cl-more cl-todo"${todo ? " open" : ""}><summary><b>Change ${n.chrs.length === 1 ? "1 board" : `${n.chrs.length} boards`} first</b>
        <svg class="i s" aria-hidden="true"><use href="#i-chev"/></svg>${group("Team", by.team)}${group("Bench", by.bench)}</summary><div class="cl-more-b"></div></details>
      ${list ? `<div class="cl-cost cl-all"><ul>${list}</ul></div>` : ""}`;
  }
  const timingKey = s => JSON.stringify([s.stage, s.row.song, s.row.difficulty, s.row.leader, s.row.member_order || s.row.members, s.row.common_board]);
  const timed = s => !!(s.row && s.row.tower && s.row.common_board);
  async function stepDoc(a, r, k) {
    if (!r.start && !accounts.has(a.account)) accounts.set(a.account, (await askOn(a.account, "/api/board")).characters || {});
    const along = stepBoards(r, k, accounts.get(a.account) || null), touched = changeCount(r.steps[k]).chrs, only = o => Object.fromEntries(touched.map(c => [c, o[c]]));
    const b = { before: only(along.before), after: only(along.after) };
    const { assumptions } = JSON.parse(a.key);
    const doc = await askOn(a.account, "/api/board-doc", { board_state: b.after, cards: [], basis: "account", ...(assumptions ? { assumptions } : {}) });
    return againstStep(doc, b, r.steps[k], id => { const c = search().cardOf(id); return c && { title: c.title || c.costume || c.name, member: c.member }; });
  }
  function wireTodo(a, r, k) {
    const el = root.querySelector(".cl-todo");
    if (!el) return;
    const box = el.querySelector(".cl-more-b"), id = `${a.account} ${stepKey(a.key, r, k)}`, s = r.steps[k];
    const draw = doc => { box.innerHTML = boardPlanHTML(id, doc); wireBoardPlan(box, id, doc, teamOf(s)); };
    const load = () => {
      if (docs.has(id)) { draw(docs.get(id)); return; }
      if (accountMoved(a.account)) { box.innerHTML = accountNote(a.account, "Plan again"); return; }
      box.innerHTML = boardPlanHTML(id, null, true);
      stepDoc(a, r, k).then(doc => { docs.set(id, doc); if (el.isConnected && el.open) draw(doc); },
        e => { if (el.isConnected) box.innerHTML = `<div class="error" role="alert">${esc(e.message)}</div>`; });
    };
    el.addEventListener("toggle", () => { todo = el.open; if (todo) load(); });
    if (todo) load();
  }
  // who comes into the team and who leaves it since the play before
  function swapHTML(was, is) {
    const t = teamChange(was, is), face = (id, cls, what) => `<li class="${cls}" title="${esc(`${(search().cardOf(id) || {}).member || id} ${what}`)}"><img src="${thumb(id)}" alt="${esc(`${(search().cardOf(id) || {}).member || id} ${what}`)}" onerror="this.style.visibility='hidden'"></li>`;
    return t ? `<ul class="cl-swap">${t.leader ? face(t.leader, "lead", "leads") : ""}${t.come.map(id => face(id, "in", "comes in")).join("")}${t.go.map(id => face(id, "out", "leaves")).join("")}</ul>` : "";
  }
  const spends = r => FIGURES.some(f => f[4] && !["Team changes", "Card changes"].includes(f[0]) && f[2](r) > 0) || !!costItems(r.cost, search().items);
  function stepHTML(r, k, a, P) {
    const s = r.steps[k], stage = at().tower.stages.find(x => x.number === s.stage), number = at().stage.number;
    if (!stage) return "";
    const prev = k ? r.steps[k - 1].stage : null, clears = (s.clears || [s.stage]).filter(n => n > (P.cleared ?? 0));
    const turn = (to, side, label) => `<button class="cl-turn ${side}" type="button" data-go="${to == null ? "" : to}" aria-label="${label}" ${to == null ? "disabled" : ""}>${arrow}</button>`;
    return `<div class="cl-step">
        <div class="cl-step-n">${turn(prev, "l", "Previous step")}<h2 class="n${stage.must_play ? " must" : ""}"><span class="cl-sr">Stage </span>${s.stage}</h2>${turn(k + 1 < r.steps.length ? r.steps[k + 1].stage : null, "r", "Next step")}<p>Play ${k + 1} of ${r.steps.length}<br><span>Target <b class="n">${fmt(stage.clear_score)}</b></span></p></div>
        <p class="cl-step-t">${number !== s.stage ? `<span>Stage ${number} is skipped by the play on <button type="button" class="cl-link" data-go="${s.stage}">${s.stage}</button></span>`
          : s.same_setup && prev != null ? `<span>Same setup as stage ${prev}</span>` : s.reorder && prev != null ? `<span>Same team as stage ${prev}, in another order</span>` : ""}</p>
        ${k && number === s.stage ? swapHTML(r.steps[k - 1].row, s.row) : ""}
        ${clears.length ? `<div class="cl-did" role="group" aria-label="After the play">${clears.length > 1 ? "<span>Played it. Cleared up to</span>" : ""}${clears.map(n => `<button class="btn small" type="button" data-reached="${n}">${clears.length > 1 ? n : `Mark ${n} cleared`}</button>`).join("")}</div>` : ""}
      </div>
      ${s.change ? todoHTML(s) : ""}
      ${s.row && s.row.tower ? teamHTML(s.row, { stage, min: search().min(), cardOf: search().cardsOf(a), songOf: search().songOf, items: search().items,
        spent: s.change || !spends(r) ? null : s.same_setup || s.reorder ? {} : s.cost, free: prev == null || !(s.same_setup || s.reorder) ? "Nothing: your boards stay as they are." : s.reorder ? "Nothing: only the order of the members changes." : `Nothing changes after stage ${prev}.` }) : ""}
      ${timed(s) ? detailHTML(true) : ""}`;
  }
  // no route reaches the goal: the stages in the way, and the goal just under the first of them
  const blockers = a => (a && a.payload.blockers) || [];
  // the stage a route stops under, when what is in its way is known
  const wall = (a, r) => { const next = at().tower.stages.find(s => s.number > (r.reaches ?? Infinity)); return (next && blockers(a).find(b => b.stage === next.number)) || null; };
  function stuckHTML(a, P) {
    const list = blockers(a), first = list.length ? Math.min(...list.map(x => x.stage)) : null;
    const under = first == null ? null : at().tower.stages.filter(s => s.number > (P.cleared ?? 0) && s.number < first).pop();
    const why = list.find(x => x.stage === first);
    return `<section class="cl-say"><h2>${here() ? "No route yet" : `No route to ${P.goal}`}</h2><p>${esc((why && why.reason) || a.payload.reason || (here() ? "" : "Accept a lower chance, or choose a nearer goal."))}</p>
      ${list.length ? `<div class="cl-did"><span>In the way</span>${list.map(x => `<button class="btn small" type="button" data-go="${x.stage}" title="${esc(x.reason)}">${x.stage}</button>`).join("")}</div>` : ""}
      ${under && !here() ? `<button class="btn cl-aim" type="button" data-aim="${under.number}">Plan to ${under.number} instead</button>` : ""}</section>`;
  }
  /* ------------------------------------------------------------ stage by stage */
  // what is known of every stage of the stretch, on the strip and on the tower: the play of the chosen
  // route, or, until there is one, whether a team that is safe enough has been found
  function marks() {
    const P = progress(), busy = here(), a = busy && !run.got ? null : answers.get(place()), r = chosen(a), out = r ? onTower(r) : new Map();
    if (r && r.reaches < P.goal && wall(a, r)) out.set(wall(a, r).stage, { play: true, text: "", cls: busy ? "look" : "stuck" });
    if (!r) {
      const inWay = new Set(blockers(a).map(x => x.stage)), least = search().min();
      for (const s of at().tower.stages) {
        if (s.number < P.from || s.number > P.goal) continue;
        const p = busy ? run.found.get(s.number) : null, bad = inWay.has(s.number);
        if (p != null) out.set(s.number, { play: true, text: p > 0 ? `${lights(p)}%` : "", cls: p >= least ? "likely" : "look" });
        else if (a) out.set(s.number, { play: true, text: "", cls: bad ? (busy ? "look" : "stuck") : "likely" });
        else if (busy) out.set(s.number, { play: true, text: "", cls: "wait" });
      }
    }
    if (busy && out.has(run.now)) out.get(run.now).now = true;
    return out;
  }
  const ready = m => [...m.values()].filter(x => !["wait", "look", "stuck"].includes(x.cls)).length;
  const readyLine = () => { const P = progress(), m = marks(), n = at().tower.stages.filter(s => s.number >= P.from && s.number <= P.goal).length; return `${ready(m)} of ${n} stages ready`; };
  function paintStages() {
    if (!active()) return;
    const P = progress(), m = marks();
    range.paint({ stages: at().tower.stages, next: P.next && P.next.number, cleared: P.cleared, from: P.from, to: P.goal, at: at().stage.number, marks: m, planned: !!answers.get(place()), locked: !!run });
    tower().route(m.size ? m : null);
  }
  // each stage of a route, played or skipped
  function onTower(r) {
    const out = new Map(), min = search().min();
    for (const s of r.steps) for (const n of s.clears && s.clears.length ? s.clears : [s.stage])
      out.set(n, n === s.stage ? { play: true, text: `${lights(s.chance)}%`, cls: s.row && s.row.tower ? classOf(s.row.tower, min) : "" } : { play: false, text: "Skip", cls: "" });
    return out;
  }
  function paint() {
    const P = progress(), on = active() && P.goal != null;
    root.hidden = !on;
    const a = on ? answers.get(place()) : null, r = chosen(a);
    byId("main").classList.toggle("routed", !!(r || here()));
    byId("rset").hidden = !on;
    if (!on) { tower().route(null); return; }
    paintSet(); paintStages(); paintProgress();
    const said = note && note.where === place() ? `<div class="error" role="alert">${esc(note.text)}</div>` : "";
    if (!a) { byId("ranswer").innerHTML = said; return; }
    const p = a.payload;
    if (!r) { byId("ranswer").innerHTML = said || stuckHTML(a, P); return; }
    const k = stepOf(r.steps, at().stage.number), b = JSON.stringify({ ...JSON.parse(a.key), cleared: 0 }), moved = b !== JSON.stringify({ ...body(), cleared: 0 });
    const was = JSON.parse(a.key).cleared + 1;
    const stale = here() ? "" : moved ? "Planned with other options." : P.from !== was ? `Planned from ${was}.` : "";
    // the resets and the cards moved are in the table already
    const list = costItems({ materials: r.cost.materials, hologold: r.cost.hologold }, search().items, r.left || null), top = r.reaches ?? P.goal;
    byId("ranswer").innerHTML = `${said}${stale ? `<p class="cl-warn">${stale}</p>` : ""}
      ${accountNote(a.account, "Plan again", "cl-warn")}
      ${tableHTML(routes(a), r)}
      ${top < P.goal ? `<p class="cl-warn cl-stop">This route stops at ${top}.${wall(a, r) ? `<small>${esc(wall(a, r).reason)}</small>` : ""}</p>` : ""}
      ${r.under ? `<p class="cl-warn">Less safe than the ${percent(p.min_chance)} you accept.</p>` : ""}
      ${list ? `<div class="cl-cost cl-all"><h3>The whole route</h3><ul>${list}</ul></div>` : ""}
      ${k < 0 ? "" : stepHTML(r, k, a, P)}
      <p class="cl-fine">${a.partial ? (here() ? "Still planning: these are the routes so far. " : "Stopped before the end. ") : ""}The best found among the teams searched.</p>
      ${(p.assumptions || []).length ? `<details class="cl-notes"><summary>What this assumes</summary><ul>${p.assumptions.map(t => `<li>${esc(t)}</li>`).join("")}</ul></details>` : ""}`;
    const s = k < 0 ? null : r.steps[k];
    if (s) { wireTodo(a, r, k); wakeFigure(byId("ranswer")); }
    if (s && timed(s)) wireDetail(root, timingKey(s), s.row, { answer: a, stage: at().tower.stages.find(x => x.number === s.stage), cardOf: search().cardsOf(a), songOf: search().songOf, timing: true, find: "Plan again" });
    if (s && s.row) search().states([s.row.leader, ...s.row.members], a.req, a.account).then(changed => { if (changed && active()) paint(); });
  }

  /* -------------------------------------------------------------- wiring */
  byId("rset").addEventListener("click", e => {
    const b = e.target.closest("[data-skips],[data-boards]");
    if (!b) return;
    if (b.dataset.skips) { S.skips = b.dataset.skips; save({ ...S }); } else search().choose({ boards: b.dataset.boards });
    paint();
    byId("rset").querySelector(b.dataset.skips ? `[data-skips="${b.dataset.skips}"]` : `[data-boards="${b.dataset.boards}"]`).focus({ preventScroll: true });
  });
  root.addEventListener("click", e => {
    const hit = sel => e.target.closest(sel);
    let b;
    if (hit("[data-cancel]")) cancel();
    else if ((b = hit("[data-route]"))) {
      const a = answers.get(place()), r = routes(a)[+b.dataset.route];
      a.pick = (r.names || []).join();
      paint();
      // a route that stops under the stage on screen is shown from where it ends
      if (r.steps.length && stepOf(r.steps, at().stage.number) < 0) climb(r.steps[r.steps.length - 1].stage);
      root.querySelector(`[data-route="${b.dataset.route}"]`).focus({ preventScroll: true });
    } else if ((b = hit("[data-reached]"))) reached(+b.dataset.reached);
    else if ((b = hit("[data-aim]"))) { aim(+b.dataset.aim); go(); }
  });

  return {
    paint, go,
    busy: () => !!run,
    moved: () => { if (active()) paint(); },
    /** The bar's button while the route is on screen. */
    bar: () => (active() ? { text: run ? "Planning…" : answers.get(place()) ? "Plan again" : "Plan route", off: !!run, where: byId("goes") } : null),
  };
}
