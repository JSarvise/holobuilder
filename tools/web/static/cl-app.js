// Challenge Live page: the tower (cl-tower.js) and, beside it, one of two things: the route over a
// stretch of it (cl-range.js, cl-route.js), which comes first, or one stage with its songs
// (cl-flow.js) and its teams (cl-search.js). Every figure is served by /api/tower; what is worked out
// here is in cl-math.js. The progress corrected by hand and the stretch are this viewer's, in
// localStorage.
import { byId, esc, fmt, getJSON } from "/opt-util.js";
import { wakeFigure } from "/opt-detail.js";
import { badge } from "/hb-grade.js";
import { clearedOf, nextStage, rangeOf, stretch } from "/cl-math.js";
import { forgetWallet } from "/cl-detail.js";
import { mountFlow } from "/cl-flow.js";
import { mountRange } from "/cl-range.js";
import { mountRoute } from "/cl-route.js";
import { mountSearch } from "/cl-search.js";
import { mountTower } from "/cl-tower.js";

const D = { towers: [], songs: {}, jobs: [], boards: [] };
const SPAN = 10;                      // how far up a stretch goes until the player says
let T = null, stage = null, song = "", tower = null, flow = null, search = null, route = null, range = null;

/* ------------------------------------------------------------------ what this viewer keeps */
const KEY = "hb.challenge";
let kept = {};
try { kept = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (_) { /* private mode */ }
const keep = () => { try { localStorage.setItem(KEY, JSON.stringify(kept)); } catch (_) { /* private mode */ } };
const mine = () => { kept.towers = kept.towers || {}; return (kept.towers[T.id] = kept.towers[T.id] || {}); };
function progress() {
  const m = mine(), { cleared, corrected } = clearedOf(T.cleared, m.fix);
  const next = nextStage(T.stages, cleared ?? 0), R = planned() ? rangeOf(T.stages, next, { from: m.from, to: m.goal }, SPAN) : null;
  return { cleared, corrected, next, from: R && R.from, goal: R && R.to };
}
function setCleared(n) {
  const top = T.stages[T.stages.length - 1].number;
  mine().fix = { cleared: Math.min(top, Math.max(0, Math.round(n) || 0)), account: T.cleared ?? null };
  if (mine().fix.cleared === T.cleared) delete mine().fix;
  keep(); moved();
}
// the stretch to plan; its start follows the player's next stage until they choose another
function setEnds({ from, to }) {
  const m = mine(), next = progress().next;
  if (next && from === next.number) delete m.from; else m.from = from;
  m.goal = to;
  keep(); moved();
}
// the progress or the stretch changed: everything that says where the player is
function moved() {
  const P = progress();
  tower.progress(P);
  paintCleared(P); paintHead(P); paintLeg(P);
  view(); route.paint(); search.bar();
}

/* ------------------------------------------------------------------ the tower's head */
const KIND = { PERMANENT: "Permanent", EVENT: "Event" };
const towerName = (t, i) => {
  const same = D.towers.filter(x => x.kind === t.kind);
  return `${KIND[t.kind] || `Tower ${i + 1}`}${same.length > 1 ? ` ${same.indexOf(t) + 1}` : ""}`;
};
function paintTowers() {
  const el = byId("towers");
  el.hidden = D.towers.length < 2;
  el.innerHTML = D.towers.map((t, i) => `<button type="button" data-tower="${esc(t.id)}" aria-pressed="${t === T}"${t.end_ms ? ` title="Until ${esc(window.HBFmt.date(t.end_ms))}"` : ""}>${esc(towerName(t, i))}</button>`).join("");
}
function paintCleared(P) {
  const el = byId("cleared"), top = T.stages[T.stages.length - 1].number;
  el.innerHTML = `<label><span>${P.cleared == null ? "Last stage you cleared" : "Cleared"}</span>
      <input type="number" min="0" max="${top}" inputmode="numeric" value="${P.cleared ?? ""}" placeholder="0" aria-label="Last stage you cleared"></label><small>of ${fmt(top)}</small>
    ${P.corrected && T.cleared != null ? `<button type="button" class="cl-link" data-account title="Your account says ${T.cleared}">Back to ${T.cleared}</button>` : ""}`;
  const back = byId("back"), away = !!(P.next && stage && stage.number !== P.next.number);
  back.hidden = !away;
  if (away) back.textContent = `Go to ${P.next.number}`;
}

/* ------------------------------------------------------------------ the stage */
// what the right side shows: the route (where the server plans them), or the chosen stage, its songs
// or the teams found for it (once there is a search of it)
let mode = "route", face = "songs", found = null;
const planned = () => D.jobs.includes("route");
const shownFace = () => (mode === "route" && planned() ? "route" : face === "teams" && found ? "teams" : "songs");
function setMode(m) { mode = m; view(); paintURL(); }
function view(name, has) {
  if (name) face = name;
  if (has !== undefined) found = has;
  const now = shownFace(), was = byId("main").dataset.view, seg = byId("faces"), tabs = byId("mode");
  byId("main").dataset.view = now;
  byId("teams").hidden = now !== "teams";
  byId("range").hidden = now !== "route";
  tabs.hidden = !planned();
  tabs.innerHTML = [["route", "Route"], ["stage", `Stage ${stage ? stage.number : ""}`]].map(([k, t]) => `<button type="button" data-mode="${k}" aria-pressed="${(k === "route") === (now === "route")}">${t}</button>`).join("");
  const faces = [["songs", "Songs"], ...(found ? [["teams", `Teams${found.teams ? ` ${found.teams}` : ""}`]] : [])];
  seg.hidden = faces.length < 2;
  seg.innerHTML = faces.length < 2 ? "" : faces.map(([k, t]) => `<button type="button" data-face="${k}" aria-pressed="${k === now}">${t}</button>`).join("");
  if (now !== was && route) { route.paint(); search.bar(); }
  if (now !== was && now === "teams") wakeFigure(byId("teams"));   // the page has one figure: the route may have had it
}
function paintHead(P) {
  const s = stage, done = P.cleared != null && s.number <= P.cleared, isNext = !!P.next && P.next.number === s.number;
  byId("stage").className = `cl-stage${s.must_play ? " must" : ""}${done ? " done" : ""}${isNext ? " next" : ""}`;
  byId("stagename").innerHTML = `<span class="cl-sr">Stage </span>${s.number}`;
  byId("stagestate").innerHTML = [done ? `<span class="cl-done"><i class="ico" style="--ico:url(/ui/nav/ui_999_ico_check_l.png)"></i>Cleared</span>` : isNext ? "<span class=\"tag\">Next</span>" : "",
    s.must_play ? `<span class="cl-must"><img src="/ui/music/ui_400_img_status_rainbow.png" alt="" fetchpriority="high">Must be played</span>` : ""].join("");
  byId("stagebtns").innerHTML = done
    ? `<button class="btn small" type="button" data-clear="${s.number - 1}">Not cleared yet</button>`
    : `${P.goal != null && s.number > P.from ? `<button class="btn small" type="button" data-goal><i class="ico" style="--ico:url(/ui/nav/ui_999_ico_map_marker.png)"></i>Route to ${s.number}</button>` : ""}
       <button class="btn small" type="button" data-clear="${s.number}">Mark cleared</button>`;
  byId("target").innerHTML = `<span class="n">${fmt(s.clear_score)}</span>`;
}
const DIFF = d => d.charAt(0) + d.slice(1).toLowerCase();
function paintSong() {
  const s = D.songs[song];
  byId("song").innerHTML = !s ? "" : `<h2>${esc(s.title)}</h2><p>${esc(s.singer)}</p>
    <div class="cl-diffs">${s.charts.map(c => `<span class="diff ${c.difficulty.toLowerCase()}"${c.notes ? ` title="${fmt(c.notes)} notes"` : ""}><b>${c.level}</b>${DIFF(c.difficulty)}</span>`).join("")}</div>`;
  if (search) search.song();
}
const reward = r => `<li title="${esc(r.name || r.id)}">${r.icon ? `<img src="${esc(r.icon)}" alt="" fetchpriority="high" onerror="this.style.visibility='hidden'">` : ""}<b class="n">×${fmt(r.quantity)}</b><span>${esc(r.name || r.id)}</span></li>`;
function paintFacts() {
  const s = stage, u = s.unit || {};
  const mates = s.bonus_members.map(m => `<li><img src="${esc(m.icon)}" alt="" fetchpriority="high" onerror="this.style.visibility='hidden'"><span>${esc(m.name)}</span></li>`).join("");
  byId("facts").innerHTML = `
    ${s.bonus_members.length ? `<div class="cl-fact"><h3>Bonus members <b class="eb" title="Each one among the five members, on the score and on the Unit Score">+${fmt(s.bonus_permil / 10)}% each</b></h3><ul class="cl-mates">${mates}</ul></div>` : ""}
    ${u.b > 0 ? `<div class="cl-fact cl-need"><h3>Unit Score needed</h3><p class="n" title="With the members' bonus">${fmt(u.b)}</p>
      <div>${[["A", u.a], ["S", u.s]].filter(g => g[1] > 0).map(([g, v]) => `<span>${badge(g, { size: 22 })}<b class="n">${fmt(v)}</b></span>`).join("")}</div></div>` : ""}
    ${s.rewards.length ? `<div class="cl-fact"><h3>Rewards</h3><ul class="cl-rewards">${s.rewards.map(reward).join("")}</ul></div>` : ""}`;
}
function showStage(s) {
  stage = s;
  const P = progress();
  paintHead(P); paintCleared(P); paintFacts(); paintLeg(P);
  const list = s.songs.map(id => D.songs[id]).filter(Boolean);
  flow.load(list, s.songs.includes(song) ? song : s.songs[0]);
  document.querySelectorAll("[data-turn]").forEach(b => { b.hidden = list.length < 2; });
  paintURL();
  if (search) { view(); search.paint(); route.paint(); }
}
function paintURL() {
  const q = new URLSearchParams();
  if (D.towers.length > 1) q.set("tower", T.id);
  q.set("stage", stage.number);
  if (mode === "stage") q.set("view", "stage");
  history.replaceState(null, "", "/challenge?" + q);
}

/* ------------------------------------------------------------------ what the stretch asks and pays */
function paintLeg(P) {
  const el = byId("leg"), way = P.goal != null ? stretch(T.stages, P.from - 1, P.goal) : null;
  el.hidden = !way;
  if (!way) { el.innerHTML = ""; return; }
  el.innerHTML = `<dl>
        <div><dt>Stages</dt><dd class="n">${fmt(way.stages.length)}</dd></div>
        <div><dt>Must be played</dt><dd class="n">${fmt(way.must.length)}</dd></div>
        <div><dt>Highest target</dt><dd class="n">${fmt(way.target.clear_score)}</dd></div>
        ${way.unit.unit.b > 0 ? `<div><dt>Highest Unit Score needed</dt><dd class="n">${fmt(way.unit.unit.b)}</dd></div>` : ""}
      </dl>
    ${way.rewards.length ? `<ul class="cl-rewards cl-sum">${way.rewards.map(reward).join("")}</ul>` : ""}`;
}

/* ------------------------------------------------------------------ wiring */
function openTower(t, number) {
  T = t; stage = null;
  kept.tower = t.id; keep();
  paintTowers();
  const P = progress();
  tower.load(t, P, number ?? (P.next || t.stages[t.stages.length - 1]).number);
}
const routeTo = n => { setEnds({ from: progress().from, to: n }); setMode("route"); scrollTo(0, 0); };
function wire() {
  flow = mountFlow(byId("flow"), { onSong: id => { song = id; paintSong(); } });
  tower = mountTower(byId("tower"), { onStage: showStage, onGoal: s => { if (planned() && s.number > progress().from) routeTo(s.number); } });
  range = mountRange(byId("range"), { onEnds: setEnds, onStage: n => tower.climb(n), onPlan: () => byId("bar").requestSubmit() });
  document.addEventListener("click", e => {
    const hit = sel => e.target.closest(sel);
    let b;
    if ((b = hit("[data-tower]"))) openTower(D.towers.find(t => t.id === b.dataset.tower));
    else if ((b = hit("[data-turn]"))) flow.turn(+b.dataset.turn);
    else if ((b = hit("[data-mode]"))) { setMode(b.dataset.mode); scrollTo(0, 0); document.querySelector(`[data-mode="${b.dataset.mode}"]`).focus({ preventScroll: true }); }
    else if (hit("[data-goal]")) routeTo(stage.number);
    else if ((b = hit("[data-clear]"))) setCleared(+b.dataset.clear);
    else if (hit("[data-account]")) { delete mine().fix; keep(); moved(); }
    else if ((b = hit("[data-face]"))) { view(b.dataset.face); scrollTo(0, 0); }
    else if ((b = hit("[data-go]"))) { if (b.dataset.go) tower.climb(+b.dataset.go); }
    else if (hit("#back")) { const n = progress().next; if (n) tower.climb(n.number); }
  });
  search = mountSearch(D, { saved: kept.search || {}, save: s => { kept.search = s; keep(); }, at: () => ({ tower: T, stage, song }), climb: n => tower.climb(n), view,
    plan: { bar: () => route && route.bar(), go: () => route.go(), busy: () => !!route && route.busy(), moved: () => route && route.moved() } });
  route = mountRoute({
    range, at: () => ({ tower: T, stage }), progress, boards: () => D.boards, active: () => shownFace() === "route", search: () => search, tower: () => tower, climb: n => tower.climb(n),
    reached: n => { setCleared(n); const P = progress(); if (P.next) tower.climb(P.next.number); },
    aim: n => setEnds({ from: progress().from, to: n }),
    saved: kept.route || {}, save: s => { kept.route = s; keep(); },
  });
  byId("cleared").addEventListener("change", e => { if (e.target.value !== "") setCleared(+e.target.value); });
}
// The account was read again outside this page (hb-shell.js): the stages cleared, the songs and the
// cards are read again in place, and the answers on screen stay.
document.addEventListener("hb:data", e => {
  if (!T) return;
  e.preventDefault();
  getJSON("/api/tower").then(async doc => {
    if (!doc.available) throw new Error(doc.reason);
    Object.assign(D.songs, doc.songs || {});
    for (const t of doc.towers) { const had = D.towers.find(x => x.id === t.id); if (had) had.cleared = t.cleared; else D.towers.push(t); }
    forgetWallet(); route.forget();
    await search.reread();
    paintTowers(); moved(); paintSong();
  }).catch(() => window.HBShell.again());   // the page stays as it was
});
async function init() {
  let doc;
  try { doc = await getJSON("/api/tower"); } catch (e) { doc = { available: false, reason: e.message }; }
  if (!doc.available || !doc.towers.length) {
    const el = byId("none");
    el.hidden = false;
    el.innerHTML = `<h1>Challenge Live</h1><p>${esc(doc.reason || "No tower to show.")}</p>`;
    return;
  }
  D.towers = doc.towers; D.songs = doc.songs || {}; D.jobs = doc.jobs || []; D.boards = doc.route_boards || ["as_is"];
  byId("grid").hidden = false;
  wire();
  const q = new URLSearchParams(location.search);
  if (q.get("view") === "stage") mode = "stage";
  const t = D.towers.find(x => x.id === (q.get("tower") || kept.tower)) || D.towers[0];
  openTower(t, q.has("stage") ? +q.get("stage") : undefined);
}
init();
