// The Upgrades page: which new card or bloom raises one objective most (a song, In general, or a
// holomem's Holomem Rating), from the best team or the player's own. One answer first (the largest
// gain the player can act on), then the rest in groups by how the card is obtained. The server
// keeps the engine's result per account state and request (GET /api/upgrades); a run (POST
// /api/upgrades/run) streams its progress and its rows on /events/<id>: estimates first, each one
// replaced once its board plan confirms it. The run belongs to the server: a page opened while it
// runs reads its progress from GET /api/upgrades. A result can end with estimates (≈): opening one
// asks for that row alone (the same POST, with the result's key and the action), and the row takes
// its exact figure where it is. What a result means is up-model.js; this file draws it.
import { openSongPicker } from "/hb-songpick.js";
import { progressCard } from "/opt-progress.js";
import { statMark } from "/hb-cardfilter.js";
import * as M from "/up-model.js";

const F = window.HBFmt;
const QUOTE = String.fromCharCode(34), APOS = String.fromCharCode(39);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", [QUOTE]: "&quot;", [APOS]: "&#39;" };
const ESC_RE = new RegExp("[&<>" + QUOTE + APOS + "]", "g");
const esc = s => String(s ?? "").replace(ESC_RE, c => ESC[c]);
const byId = id => document.getElementById(id);
const KEY = "hb.upgrades", OPT_KEY = "hb.optimizer";
const POLL_MS = 3000;  // a run this page does not stream: how often it asks for the progress
const FACES_MS = 600;   // the wait for more rows before asking for their faces
const MOVE_MS = 180;    // a row that changes place slides there
// the run's stages, in order (`engine.Run`): the progress card's chips
const STAGES = ["build", "base", "screen", "plan"];
const STEPS = ["Account", "Base teams", "Screening", "Board plans"];
const BASES = ["account", "maxed"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const day = t => { const d = new Date(t * 1000); return `${d.getDate()} ${MONTHS[d.getMonth()]}`; };
const pct = x => `+${x.toFixed(2)}${F.SP}%`;
const int = v => Math.round(v).toLocaleString("en-US");
const ui = p => `/ui/${p}`;
const sprite = (p, cls = "") => `<img class="up-i ${cls}" src="${ui(p)}" alt="" onerror="this.style.visibility='hidden'">`;
const ico = (p, cls = "") => `<i class="ico ${cls}" style="--ico:url(${ui(p)})" aria-hidden="true"></i>`;
// a team focus: the game's icon of its stat, as in the card filters
const stat = f => `<span class="up-st" role="img" aria-label="${esc(f)}" title="${esc(f)}">${statMark(M.statOf(f))}</span>`;
const DIFF = { EASY: "Es", NORMAL: "Nm", HARD: "Hd", EXPERT: "Ex" };  // the game's chart chips
const GROUP_NAME = { now: "Now", banner: "On a banner", blooms: "Blooms", lucky: "Lucky pull", later: "Not now" };

function load(k) { try { return JSON.parse(localStorage.getItem(k)) || {}; } catch { return {}; } }
function save() {
  try {
    // an option a link from the Optimizer set, and the player has not changed since: their stored value
    const k = key => M.kept(S, held, key);
    localStorage.setItem(KEY, JSON.stringify({ tiles: S.tiles, active: S.active, difficulty: k("difficulty"), order: k("order"), base: k("base"),
      rank: k("rank"), focus: k("focus"), start: S.start, team: S.team }));
  } catch { /* private window */ }
}
// Up to level is the Optimizer's own choice: one value for both pages
function saveLevel(v) {
  try { const o = load(OPT_KEY); o.rlevel = v; localStorage.setItem(OPT_KEY, JSON.stringify(o)); } catch { /* private window */ }
}
async function getJSON(url, init) {
  const r = await fetch(url, init);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `${r.status}`);
  return j;
}

const opt = load(OPT_KEY), mine = load(KEY);
const team0 = t => t && t.leader && Array.isArray(t.members) && t.members.length === 5
  ? { leader: t.leader, members: t.members.slice(), locked: Array.isArray(t.locked) ? t.locked.slice() : [] } : null;
// the objectives a page before this one kept were its songs
const tiles0 = Array.isArray(mine.tiles) ? mine.tiles : Array.isArray(mine.songs) ? mine.songs.map(s => `song:${s}`) : null;
// never chosen: the song the Optimizer scored last, else In general
const active0 = mine.active || (tiles0 && tiles0[0]) || ((opt.songs || {}).score ? `song:${opt.songs.score}` : "every");
const S = {
  tiles: M.tilesOf(tiles0, active0), active: M.targetOf(active0).spec,
  difficulty: mine.difficulty || (opt.difficulty === "HARD" ? "HARD" : "EXPERT"),
  order: mine.order || (opt.sort === "max" ? "max" : "expected"),
  // the account as it is, or its cards maxed (the Optimizer's own two bases); each its own result
  base: BASES.includes(mine.base) ? mine.base : "account",
  rank: M.RANKS.includes(mine.rank) ? mine.rank : "mine",
  focus: M.FOCI.includes(mine.focus) ? mine.focus : null,
  maxLevel: Math.max(1, Math.min(M.LEVEL_ANY, Math.round(+opt.rlevel || 30))),
  start: mine.start === "team" ? "team" : "best",
  team: team0(mine.team),
  open: null, small: false, opts: false,
};
// the Optimizer's team detail opens this page on its team and objective, with its options for this
// visit only (`held`): rank Mine and focus Any unless the link names others, never the ones stored
// here last; `linkNote`: how the Optimizer's figures were made where they differ from this page's
let held = {}, linkNote = "";
{
  const link = M.deepLink(location.search);
  if (link) {
    held = M.openLink(S, link);
    linkNote = M.linkNote(link.from);
    if (link.maxLevel) { S.maxLevel = link.maxLevel; saveLevel(link.maxLevel); }
    history.replaceState(null, "", "/upgrades");
  }
}
// `docs`: the answer kept per objective of the page, so that another one opens at once; `doc`: the
// active one's; `job`/`jobKey`: the run this page streams and the key of its request (its rows are
// drawn only under that request); `above`: on Hard, each song's Expert level; `order` and `hero`:
// the rows and the answer as drawn last, held while the list is frozen; `cf`: the open estimate's
// confirmation (its row, the result's key, where it stands); `cfJob`: the confirmation this page
// streams; `mine`: the ids of the confirmations it started; `charts`: a Holomem Rating run's base
// team on each song scored so far; `stop`: the run cancelled here whose end has not been said yet
const D = { songs: [], songsOf: null, above: {}, holomems: [], docs: {}, doc: null, job: null, jobKey: null, es: null, err: null, warn: null,
  poll: 0, gone: new Set(), card: null, event: null, live: null, order: [], hero: null, over: false, cf: null, cfJob: null, mine: new Set(), charts: [], stop: null };
// the whole run the server reports for a kept answer: the confirmation of one row is none (it
// leaves the answer and the page as they are)
const runOf = d => { const run = (d || {}).running; return run && !M.isConfirm(run, D.mine) ? run : null; };

const title = id => (D.songs.find(s => s.music_id === id) || {}).title || ((D.doc || {}).titles || {})[id] || id;
const holomem = chr => (D.holomems.find(h => h.chr === chr) || {}).name || chr;
const rating = () => M.targetOf(S.active).kind === "rating";
const labelOf = spec => { const t = M.targetOf(spec); return t.kind === "song" ? title(t.id) : t.kind === "rating" ? holomem(t.id) : "In general"; };
const chart = () => `${S.difficulty === "HARD" ? "Hard" : "Expert"} · ${S.order === "max" ? "Max" : "Expected"}`;
const subOf = spec => {
  const t = M.targetOf(spec);
  return t.kind === "song" ? chart() : t.kind === "rating" ? "Holomem Rating"
    : `Every song${S.maxLevel >= M.LEVEL_ANY ? "" : ` up to Lv ${S.maxLevel}`}`;
};
// an objective's own request: the page's, with that objective the active one
const queryOf = spec => M.query(M.selection({ ...S, active: spec }));

// ------------------------------------------------------------------ the objectives
function tileArt(spec) {
  const t = M.targetOf(spec);
  if (t.kind === "song") return `<span class="up-tg-art"><img src="/jacket/${esc(t.id)}?w=160" alt=""></span>`;
  if (t.kind === "rating") return `<span class="up-tg-art up-round"><img src="/chricon/${esc(t.id)}" alt=""></span>`;
  return `<span class="up-tg-art up-disc">${ico("music/ui_999_ico_music_l.png")}</span>`;
}
function tileState(spec) {
  const d = D.docs[spec];
  const run = runOf(d);
  if ((D.job && D.jobKey && d && d.key === D.jobKey) || (run && run.key === d.key)) return `<em class="up-live">Calculating…</em>`;
  if (d && d.result && d.result.created) return `<em>${esc(day(d.result.created))}</em>`;
  return d ? `<em>Not calculated</em>` : `<em>&nbsp;</em>`;
}
function drawObjectives() {
  const tiles = S.tiles.map(spec => {
    const on = spec === S.active, name = labelOf(spec);
    return `<span class="up-tg${on ? " on" : ""}">
      <button type="button" class="up-tg-b" data-tile="${esc(spec)}" aria-pressed="${on}">${tileArt(spec)}
        <span class="up-tg-t"><b title="${esc(name)}">${esc(name)}</b><small>${esc(subOf(spec))}</small>${tileState(spec)}</span></button>
      ${spec === "every" ? "" : `<button type="button" class="up-rm" data-rm="${esc(spec)}" aria-label="Remove ${esc(name)}">×</button>`}</span>`;
  });
  if (S.tiles.length < M.MAX_TILES) {
    tiles.push(`<button type="button" class="up-tg-add" id="addsong"><span class="up-tg-art">+</span><b>Song</b></button>`,
      `<button type="button" class="up-tg-add" id="addholomem"><span class="up-tg-art up-round">+</span><b>Holomem</b></button>`);
  }
  byId("objs").innerHTML = tiles.join("");
  // Holomem Rating is found from the best team: it takes no team of the player's
  const start = rating() ? "best" : S.start;
  byId("start").querySelectorAll("button").forEach(b => {
    b.setAttribute("aria-pressed", String(b.dataset.v === start));
    b.disabled = rating() && b.dataset.v === "team";
  });
}

const OPTS = () => [
  { k: "base", label: "Cards", ico: "nav/ui_999_ico_unit.png", v: [["account", "My cards"], ["maxed", "Maxed"]] },
  // on the maxed base every holomem is at rank 50: no choice to make
  S.base === "maxed" ? null : { k: "rank", label: "Holomem Rank", ico: "nav/ui_999_ico_player_rank.png", v: [["mine", "Mine"], ["reachable", "Reachable"], ["all50", "All 50"]] },
  { k: "focus", label: "Team", ico: "leader_outfit/ui_999_ico_tshirt.png", v: [["", "Any"], ...M.FOCI.map(f => [f, stat(f)])], raw: true },
  // a Holomem Rating is every chart of her songs, by Max
  rating() ? null : { k: "difficulty", label: "Chart", ico: "music/ui_999_ico_chart.png", v: [["EXPERT", "Expert"], ["HARD", "Hard"]] },
  rating() ? null : { k: "order", label: "By", ico: "music/ui_999_ico_crown.png", v: [["expected", "Expected"], ["max", "Max"]] },
].filter(Boolean);

function drawOpts() {
  const n = M.moved(S);
  byId("optn").textContent = n ? `+${n}` : "";
  byId("optn").hidden = !n;
  byId("optbtn").setAttribute("aria-expanded", String(S.opts));
  byId("opts").hidden = !S.opts;
  byId("assume").hidden = !S.opts;
  if (!S.opts) return;
  const levels = [...new Set([15, 20, 22, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, S.maxLevel])].filter(v => v < M.LEVEL_ANY).sort((a, b) => a - b);
  byId("opts").innerHTML = OPTS().map(o => `<div class="up-opt">
      <span class="up-opt-l">${ico(o.ico)}${esc(o.label)}</span>
      <div class="seg" data-k="${o.k}">${o.v.map(([v, t]) => `<button type="button" data-v="${esc(v)}" aria-pressed="${String((S[o.k] || "") === v)}">${o.raw ? t : esc(t)}</button>`).join("")}</div>
    </div>`).join("") + `<div class="up-opt"><span class="up-opt-l">${ico("music/ui_999_ico_chart.png")}Every song up to level</span>
      <select id="maxlevel" aria-label="Every song up to level">${levels.map(v => `<option value="${v}"${v === S.maxLevel ? " selected" : ""}>${v}</option>`).join("")}<option value="${M.LEVEL_ANY}"${S.maxLevel >= M.LEVEL_ANY ? " selected" : ""}>Any</option></select></div>`;
}

// what the figures assume: under the options, where it is chosen
function drawAssume() {
  const maxed = S.base === "maxed";
  const top = ((D.doc || {}).ranks || {}).top_points || 361;
  const rk = maxed || S.rank === "all50" ? `<b>Rk 50</b><small class="num">${top} pt</small>`
    : S.rank === "reachable" ? `<b>Rk reachable</b><small>≈</small>` : `<b>Rk mine</b>`;
  const parts = [
    `<span class="up-as" title="Holomem Boards planned">${["red", "blue", "green", "yellow"].map(c => sprite(`board/ui_710_ico_node_${c}_lv2.png`)).join("")}<b>Boards planned</b></span>`,
    `<span class="up-as" title="Board materials"><img class="up-i" src="${ui("items/img_item_thumb_skill-tree-leader-1.webp")}" alt=""><b>${maxed ? "∞" : "My materials"}</b></span>`,
    `<span class="up-as" title="Holomem Rank">${ico("nav/ui_999_ico_player_rank.png")}${rk}</span>`,
    `<span class="up-as" title="A new 5-star card enters at">${sprite("rarity/ui_999_img_card_star.png")}<b>New ★5 · Lv 80 · LB4 · ✿${maxed ? 5 : 0}</b></span>`,
  ];
  if (S.focus) parts.push(`<span class="up-as">${stat(S.focus)}<b>team</b></span>`);
  byId("assume").innerHTML = parts.join("");
  byId("linknote").hidden = !linkNote;
  byId("linknote").textContent = linkNote;
}

// ------------------------------------------------------------------ My team
// the six places, each locked (kept) or free (an action may take it); the Best team's #1 of the
// objective is where it starts
function baseTeam(r) {
  const x = M.objectivesOf(r)[0];
  return x && x.rec.base_team ? { leader: x.rec.base_team[0], members: x.rec.base_team[1].slice(), locked: [] } : null;
}
// the Best team's #1 for the page's other choices: the best team's own result, never the shown
// «My team» one (whose base team is the team given), nor a kept result of another selection
// (another rank, base, level or account state): without its own, the page says so
async function bestTeam() {
  try {
    const doc = await getJSON(`/api/upgrades?${M.query(M.selection({ ...S, start: "best" }))}`);
    return baseTeam(doc.result);
  } catch { return null; }
}
function drawMyTeam() {
  const el = byId("myteam");
  el.hidden = S.start !== "team" || rating();
  if (el.hidden) return;
  // the result shown is the best team's until a team is given: its #1, from this selection's own
  // result only (a kept result of another selection is no team for this one)
  if (!S.team && !(D.doc || {}).team) S.team = baseTeam((D.doc || {}).result);
  if (!S.team) {
    el.innerHTML = `<div class="up-mt">${Array.from({ length: 6 }, () => `<span class="up-mt-s up-mt-empty"></span>`).join("")}</div>`;
    return;
  }
  const ids = [S.team.leader, ...S.team.members];
  el.innerHTML = `<div class="up-mt">${ids.map((id, j) => {
    const on = S.team.locked.includes(j);
    return `<button type="button" class="up-mt-s" data-lock="${j}" aria-pressed="${on}" title="${on ? "Kept" : "An upgrade may take this place"}">${face(id, { lead: j === 0, w: 200 })}<span class="up-lock">${ico("nav/ui_999_ico_lock.png")}</span></button>`;
  }).join("")}
    <span class="up-mt-k"><button type="button" class="btn small" id="team1" title="The Best team's #1 of this objective">#1</button></span></div>`;
}
byId("myteam").addEventListener("click", e => {
  const b = e.target.closest("[data-lock]");
  if (b && S.team) {
    const j = +b.dataset.lock;
    S.team.locked = S.team.locked.includes(j) ? S.team.locked.filter(x => x !== j) : [...S.team.locked, j].sort((a, c) => a - c);
    changed();
    return;
  }
  if (e.target.closest("#team1")) bestTeam().then(t => {
    if (t) { S.team = t; changed(); return; }
    D.warn = "#1: no Best team result for this selection. Run Best team first.";
    drawList();
  });
});

// another objective: its kept answer opens at once, then is asked for again
function activate(spec) {
  S.tiles = M.tilesOf(S.tiles, spec);
  S.active = M.targetOf(spec).spec;
  S.open = null;
  D.order = [];
  D.doc = D.docs[S.active] || null;
  settle();
  save(); drawHead(); drawAll(); refresh();
}
function pickHolomem() {
  const dlg = byId("hpick");
  dlg.innerHTML = `<div class="up-hp-h"><b>Holomem Rating</b><button type="button" class="btn small" data-close>Close</button></div>
    <div class="up-hp-g">${D.holomems.map(h => `<button type="button" class="up-hp" data-chr="${esc(h.chr)}">
      <img src="/chricon/${esc(h.chr)}" alt="" loading="lazy"><b>${esc(h.name)}</b><small class="num">${int(h.rating || 0)}</small></button>`).join("")}</div>`;
  dlg.showModal();
}
byId("hpick").addEventListener("click", e => {
  const b = e.target.closest("[data-chr]");
  if (b) activate(`rating:${b.dataset.chr}`);
  if (b || e.target.closest("[data-close]") || e.target === byId("hpick")) byId("hpick").close();
});
byId("objs").addEventListener("click", e => {
  const rm = e.target.closest("[data-rm]");
  if (rm) {
    S.tiles = S.tiles.filter(s => s !== rm.dataset.rm);
    if (S.active === rm.dataset.rm) activate("every"); else { save(); drawObjectives(); }
    return;
  }
  const tile = e.target.closest("[data-tile]");
  if (tile) { if (tile.dataset.tile !== S.active) activate(tile.dataset.tile); return; }
  if (e.target.closest("#addsong")) {
    openSongPicker(byId("picker"), { songs: D.songs, current: "", onPick: k => { if (k) activate(`song:${k}`); } });
  } else if (e.target.closest("#addholomem")) pickHolomem();
});
byId("start").addEventListener("click", e => {
  const b = e.target.closest("button[data-v]");
  if (b && !b.disabled && S.start !== b.dataset.v) { S.start = b.dataset.v; changed(); }
});
byId("optbtn").addEventListener("click", () => { S.opts = !S.opts; drawOpts(); });
byId("opts").addEventListener("click", e => {
  const b = e.target.closest("button[data-v]"), k = b && b.closest("[data-k]");
  if (!k) return;
  const key = k.dataset.k, v = b.dataset.v || null;
  if (S[key] === v) return;
  S[key] = v;
  if (key === "difficulty") loadSongs().then(changed); else changed();
});
byId("opts").addEventListener("change", e => {
  if (e.target.id !== "maxlevel") return;
  S.maxLevel = +e.target.value;
  saveLevel(S.maxLevel);
  changed();
});
byId("run").addEventListener("click", run);
function cancelRun() {
  // name the run this page shows: a run that has ended meanwhile is not followed by the next one's stop
  const job_id = D.job || (runOf(D.doc) || {}).job_id;
  if (!job_id) return;
  // its end may not reach the request it is of: a run this page does not stream (it was loaded again
  // since it began) sends it no word, and the page may be on another objective by then
  if (runIsMine()) D.stop = { job_id, ask: queryOf(S.active), created: (D.doc.result || {}).created };
  fetch("/api/upgrades/cancel", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ job_id: job_id }),
  });
}

// an option changed: every objective's kept answer is another one
function changed() { settle(); D.docs = {}; D.order = []; save(); drawHead(); refresh().then(others); }
// what a run or a button said belongs to the objective and options it was said under
function settle() { D.warn = null; D.err = null; D.incomplete = false; D.cancelled = false; D.partial = null; }
function drawHead() { drawObjectives(); drawOpts(); drawAssume(); drawMyTeam(); }

// ------------------------------------------------------------------ the result
async function refresh() {
  const seq = (refresh.seq = (refresh.seq || 0) + 1);
  const spec = S.active;
  try {
    // the cards of the rows a run has sent so far, all of them (the answer's faces replace the page's)
    const sel = M.query(M.selection(S));
    const faces = D.partial ? M.facesWanted(D.partial.result.evaluation, {}) : D.job ? M.facesWanted(D.live, {}) : [];
    const doc = await getJSON(`/api/upgrades?${sel}${faces.length ? `&faces=${faces.join(",")}` : ""}`);
    if (seq !== refresh.seq) return;
    // a confirmation going on has the row before the kept result does
    const c = D.cfJob;
    if (c && c.result && doc.result && c.key === doc.key) doc.result = c.result;
    D.doc = D.docs[spec] = doc;
    // the run cancelled here has ended: said on its own request, once the page is on it, if it left
    // nothing there
    const stop = D.stop;
    if (stop && stop.ask === queryOf(spec) && (doc.running || {}).job_id !== stop.job_id) {
      D.stop = null;
      if (stop.created === (doc.result || {}).created) D.cancelled = true;
    }
    // the last run of this request failed in part: what it confirmed is shown again
    const f = doc.failed;
    if (f && f.incomplete && f.payload && !doc.result && !(D.partial && D.partial.key === doc.key)) {
      const part = M.partialOf(f.payload);
      if (part) D.partial = { ...part, key: doc.key };
    }
  } catch (err) {
    if (seq !== refresh.seq) return;
    D.doc = { error: err.message };
  }
  const run = runOf(D.doc);
  clearTimeout(D.poll);
  if (run && !D.es) {
    // stream it if it can still be opened, else read its progress again in a moment
    if (run.job && !D.gone.has(run.job)) follow(run.job, run.key);
    else D.poll = setTimeout(refresh, POLL_MS);
  }
  // a confirmation this page does not stream (another page's, or its own before a reload): asked
  // again until it has ended, for the row it brings and for Run to come back
  else if ((D.doc || {}).running && !run && !D.cfJob) D.poll = setTimeout(refresh, POLL_MS);
  drawObjectives();
  drawAll();
  confirmOpen();
}
// the other objectives of the page: what each has kept, one request at a time
async function others() {
  const seq = (others.seq = (others.seq || 0) + 1);
  for (const spec of S.tiles) {
    if (spec === S.active || D.docs[spec]) continue;
    try {
      const doc = await getJSON(`/api/upgrades?${queryOf(spec)}`);
      if (seq !== others.seq) return;
      D.docs[spec] = doc;
    } catch { /* that objective says Not calculated */ }
    drawObjectives();
  }
}

// while a run of this very request streams its rows, those rows; else the kept result
function shown() {
  // what a run that failed in part confirmed, for the request it answered; it is never kept
  if (D.partial && D.partial.key && D.partial.key === (D.doc || {}).key) return D.partial.result;
  // a run this page does not stream (it opened or was reloaded mid-run): the rows the server has
  // gathered of it
  const going = runOf(D.doc);
  const run = D.job ? { key: D.jobKey, gathered: D.live } : going && going.partial ? { key: going.key, gathered: going.partial } : null;
  return M.shownOf(D.doc, run);
}
// what the shown result was computed with: its rank, base and level, not the page's choice now
const basis = () => M.basisOf(shown(), D.doc);
// the run going on (streamed here or read from GET) answers the page's request
const runIsMine = () => {
  const d = D.doc || {}, key = D.job ? D.jobKey : (runOf(d) || {}).key;
  return !!key && key === d.key;
};

function drawMeta() {
  const d = D.doc || {}, r = shown();
  const parts = [];
  const tried = r ? Object.keys((r.evaluation || {}).actions || {}).length : 0;
  if (tried) parts.push(`<span><b class="num">${tried}</b> ${r.live ? "so far" : "tried"}</span>`);
  if (r && r.created) parts.push(`<span>${esc(F.date(r.created * 1000))}</span>`);
  for (const n of M.noticesOf(r)) parts.push(`<span class="warn" title="${esc(n.title)}">${esc(n.text)}</span>`);
  const sync = (d.obtain || {}).sync;
  if (sync) parts.push(`<span class="up-nowrap" title="Banners as of ${esc(F.date(sync * 1000))}">${sprite("nav/ui_999_ico_sync.png")}Banners ${esc(day(sync))}</span>`);
  byId("upmeta").innerHTML = parts.join("");
}

// the open event's bonus of a card (‰), from GET /api/upgrades
const bonusOf = id => ((((D.doc || {}).event || {}).cards || {})[id]) || 0;
const obtainOf = id => ((((D.doc || {}).obtain || {}).cards || {})[id]) || null;
const ctx = () => ({ bonus: bonusOf, obtain: obtainOf, base: basis().base });
const cardOf = id => ((D.doc || {}).cards || {})[id] || { id };
const nameOf = id => cardOf(id).member || id;

function face(id, opts, state) {
  const c = cardOf(id);
  return window.HBCard.face(state ? { ...c, ...state } : c, opts);
}
// the card of the action as it plays: a new 5-star at level 80, bloom 0 (bloom 5 on the maxed
// base, as the route's face already shows); a bloom at its new bloom
function stateOf(act) {
  return act.kind === "bloom" ? { bloom: (act.bloom || [])[1] } : basis().base === "maxed" ? null : { level: 80, bloom: 0 };
}

// the game's 8 digits, leading zeros dimmed
function score8(v) {
  const s = String(Math.round(v || 0)).padStart(8, "0");
  const lead = s.match(/^0*/)[0];
  return `<span class="z">${lead}</span>${Number(s.slice(lead.length) || 0).toLocaleString("en-US")}`;
}
const figure = (v, unit) => unit === "rating" ? int(v) : score8(v);

// how the card is obtained: a dot and words. Featured on an open banner (green), a pull on luck
// (amber: the standard pool, a banner that does not feature it), closed (hollow)
function sourceHTML(row) {
  const s = M.sourceOf(row.act, obtainOf(row.act.card));
  const until = s.end && !s.standard ? ` · until ${esc(day(s.end))}` : "";
  const odds = s.pick ? `You can pick it${until}` : s.p10 == null ? "" : `<b class="num">${(s.p10 * 100).toFixed(2)}${F.SP}%</b> in 10 pulls${until}`;
  const tone = s.open ? (s.featured ? "" : " luck") : "";
  if (s.kind === "bloom") {
    const where = s.open ? `${esc(s.banner)}${odds ? " · " + odds : ""}` : s.needs === "Another copy" ? "Not on a banner now" : "";
    return `<span class="up-src${s.open ? tone : " own"}"><b>${esc(s.needs)}</b>${where ? `<span>${where}</span>` : ""}</span>`;
  }
  if (s.open) return `<span class="up-src${tone}"><b title="${esc(s.banner)}">${esc(s.banner)}</b>${odds ? `<span>${odds}</span>` : ""}</span>`;
  if (s.last) return `<span class="up-src closed"><b>Banner closed</b><span title="${esc(s.last.banner)}">${esc(s.last.banner)}${s.last.end ? ` · ${esc(day(s.last.end))}` : ""}</span></span>`;
  return `<span class="up-src closed"><b>No banner yet</b></span>`;
}

function eventHTML(id) {
  const b = bonusOf(id);
  if (!b) return "";
  const e = D.event && D.event.open ? D.event : null;
  const name = (e && e.title) || ((D.doc || {}).event || {}).name || "";
  const when = e && e.starts_at && e.ends_at ? `${day(Date.parse(e.starts_at) / 1000)}–${day(Date.parse(e.ends_at) / 1000)}` : "";
  return `<span class="up-ev" title="${esc(name)}${when ? " · " + esc(when) : ""}">${sprite("nav/ui_999_ico_event.png")}<b>+${b / 10}${F.SP}%</b>${name ? `<span>${esc(name)}</span>` : ""}${when ? `<small>${esc(when)}</small>` : ""}</span>`;
}

// the action's own holomem: her Holomem Rank before and after it, when the result says
function rankChip(row) {
  const b = basis(), r = M.ownRank(row, b.rank, b.base);
  if (!r || r.to == null || r.from == null || r.to === r.from) return "";
  return `<span class="up-rkchip" title="Holomem Rank${r.estimate ? " (estimate)" : ""}">${ico("nav/ui_999_ico_player_rank.png")}${r.from}<b>▲${r.to}</b>${r.estimate ? "≈" : ""}</span>`;
}

// what a row gains: points first, then its share. An estimate is rounded and says so (≈)
function round(v, est) {
  if (!est) return Math.round(v);
  const step = v >= 10000 ? 1000 : v >= 1000 ? 100 : 1;
  return Math.round(v / step) * step;
}
function gainHTML(x, cls = "") {
  const unit = x.unit === "rating" ? "Rating" : "pts";
  const share = x.unit === "rating" && !x.before ? "" : `<i class="num">${pct(x.pct)}</i>`;
  return `<span class="up-gain ${cls}${x.est ? " est" : ""}"><b class="num">${x.est ? "≈" + F.SP : ""}+${int(round(x.points, x.est))}</b><small>${unit}</small>${share}</span>`;
}

// from what to what: an estimate's base is the result's own, its figure after is rounded (≈)
function fromtoHTML(x) {
  const after = x.est ? `≈${F.SP}${figure(x.before + round(x.points, true), x.unit)}` : figure(x.after, x.unit);
  return `<p class="up-fromto num${x.est ? " est" : ""}">${figure(x.before, x.unit)}<span class="up-arrow">→</span><b>${after}</b></p>`;
}
// the open estimate's confirmation, when `row` is that estimate
const cfOf = row => (row.x.est && !row.chk && D.cf && D.cf.name === row.name && D.cf.key === (D.doc || {}).key ? D.cf : null);

function banner(html, cls) {
  const b = byId("banner");
  b.hidden = !html;
  b.className = "up-banner" + (cls ? " " + cls : "");
  b.innerHTML = html || "";
}

// the team: six game cards, leader first; `marks` the places that change, `card` the action's
function stripHTML(ids, marks, o) {
  return `<div class="up-strip">${ids.map((id, j) => {
    const me = !o.out && id === o.card;
    const tag = !marks[j] && !me ? "" : o.out ? "Out" : me ? (o.act.kind === "bloom" ? `Bloom ${esc((o.act.bloom || [])[1])}` : "New") : "Joins";
    const cls = me || (marks[j] && !o.out) ? " in" : marks[j] ? " out" : "";
    return `<div class="up-slot${cls}">${face(id, { lead: j === 0, w: 300 }, me ? o.state : null)}${o.ranks ? rankHTML(id, o.p) : ""}${tag ? `<span class="up-tag">${tag}</span>` : ""}</div>`;
  }).join("")}</div>`;
}
function rankHTML(id, p) {
  const top = ((D.doc || {}).ranks || {}).top_points || 361;
  const b = basis();
  const k = M.rankFor(M.chrOf(id), p, b.rank, b.base, { ranks: ((D.doc || {}).ranks || {}).holomems, topPoints: top });
  if (!k || k.rank == null) return "";
  const w = k.points != null ? Math.min(100, (100 * k.points) / (k.top || top)).toFixed(0) : 0;
  const up = k.up > 0 ? `<small class="num">▲${k.up}${k.estimate ? "≈" : ""}</small>` : k.estimate ? `<small>≈</small>` : "<span></span>";
  return `<span class="up-rk" title="Holomem Rank ${k.rank}${k.points != null ? `, ${k.points} board points` : ""}${k.estimate ? " (estimate)" : ""}">${ico("nav/ui_999_ico_player_rank.png")}<b class="num">${k.rank}</b>${up}<span></span><span class="up-pts"><i style="width:${w}%"></i></span></span>`;
}
// the team after the action (leader first) and which places changed; null when it stays as it is
function teamAfter(row, rec) {
  const t = M.teamsOf(row.p, rec);
  if (!t) return null;
  const before = t.before || [], after = t.after || before;
  return after.length ? { before, after, marks: M.entering(after, before), same: !t.after } : null;
}

// the Optimizer on the objective, on the team after the action (the team as it is when the action
// leaves it). The new card goes along to be tried as owned, in the team or as a Connect; a bloom
// goes along to be marked as not applied
function optimizerHTML(row, o, team) {
  const b = basis();
  const c = { songs: D.songs, songsOf: D.songsOf, above: D.above, maxLevel: b.max_level ?? M.LEVEL_ANY, base: b.base, rank: b.rank };
  const link = M.optimizerLink(o, c, team, team && row.act.kind !== "bloom" ? row.act.card : null, team && row.act.kind === "bloom" ? row.act.card : null);
  return link ? `<a class="btn small up-optlk" href="${esc(link)}">${ico("nav/ui_999_ico_arrow.png")}Open in Optimizer</a>` : "";
}

// ------------------------------------------------------------------ an action opened: now -> with it
function detail(row, obj, hero = false) {
  const { act, p, x } = row;
  const t = teamAfter(row, obj.rec);
  const ranks = basis().base === "account" && basis().rank !== "mine";
  let teams = "";
  if (t && !t.same) {
    teams = `<div class="up-ba"><div><p class="up-cap">Now</p>${stripHTML(t.before, M.leaving(t.after, t.before), { out: true, act })}</div>
      <span class="up-arrow big" aria-hidden="true">→</span>
      <div><p class="up-cap">With it</p>${stripHTML(t.after, t.marks, { card: act.card, act, state: stateOf(act), ranks, p })}</div></div>`;
  } else if (t) {
    teams = `<div class="up-ba"><div><p class="up-cap">${t.after.includes(act.card) ? "Your team with it" : "Your team stays"}</p>${stripHTML(t.after, t.marks, { card: act.card, act, state: stateOf(act), ranks, p })}</div></div>`;
  }
  // a Holomem Rating row: each song of hers, its rating before and after; the total is the row's
  const songs = x.unit === "rating" ? M.ratingSongs(p) : [];
  const list = songs.length ? `<div class="up-songs">${songs.map(s => `<div class="up-song${s.same ? " same" : ""}"${s.mark === "≥" ? ' title="At least this: the song does not count in her Rating"' : ""}>
      <img src="/jacket/${esc(s.song)}?w=80" alt=""><b title="${esc(title(s.song))}">${esc(title(s.song))}</b>
      <span class="diff ${esc(String(s.difficulty || "").toLowerCase())}"><b>${esc(DIFF[s.difficulty] || s.difficulty || "")}</b></span>
      <span class="num">${int(s.before)}<span class="up-arrow">→</span><b>${s.mark}${s.mark ? " " : ""}${int(s.after)}</b></span></div>`).join("")}</div>` : "";
  // where the gain comes from, in the row's own unit
  const k = M.parts(p, act.kind), per = v => x.before * v / 100;
  const lead = k.lead ? "var(--t-leader)" : "var(--t-member)";
  const term = (v, colour, label) => v > 1e-9 && per(v) >= 0.5 ? `<div class="term"><i style="background:${colour}"></i><span>${label}</span><b class="n num">+${int(per(v))}</b></div>` : "";
  // an estimate has no parts yet: what its confirmation says, if it failed
  const cf = cfOf(row);
  const terms = row.chk ? `<p class="up-chk">Checking boards…</p>`
    : x.est ? (cf && cf.state === "failed" ? `<p class="up-cf bad" title="${esc(cf.message || "")}">Could not confirm<button type="button" class="btn small" data-again>Try again</button></p>` : "")
    : term(k.team, lead, "Team") + term(k.connect, "var(--connect)", "Connect") + term(k.rank, "var(--t-board)", "Holomem Rank") + term(k.power_up, "var(--t-powerup)", "Member Power-Up");
  const c = p.connect;
  const con = c && k.connect > 1e-9 ? `<div class="up-con">${sprite("board/ui_710_ico_socket.png")}${c.board_card ? `<span class="up-thumb">${face(c.board_card, { role: false, w: 120 })}</span>` : ""}
      <span><b>${esc(M.socketOf(c, nameOf) || "Connect")}</b>${c.displaced ? ` · moves ${esc(nameOf(c.displaced))} aside` : ""}</span></div>` : "";
  const fromto = row.chk ? "" : fromtoHTML(x);
  return `<div class="up-detail"><div class="up-x-l">${teams}${list}</div>
    <div class="up-why"><p class="up-cap">${x.est ? "Estimate" : x.unit === "rating" ? "Holomem Rating" : "Where the gain comes from"}</p>${fromto}${terms}${con}
      ${hero ? "" : eventHTML(act.card)}${hero ? "" : optimizerHTML(row, obj.o, t ? t.after : null)}</div></div>`;
}

const says = row => esc(M.sentence(row.act, row.p, nameOf));

function rowHTML(row, obj, scale) {
  const c = cardOf(row.act.card), open = S.open === row.name, x = row.x;
  const shownFace = row.act.kind === "bloom" ? c : { ...c, level: null, bloom: null };
  // under the figure: its bar; an estimate being confirmed says so there
  const cf = cfOf(row);
  const under = row.chk ? `<span class="up-chk">Checking boards…</span>`
    : cf && cf.state !== "failed" ? `<span class="up-cf"><i class="up-spin" aria-hidden="true"></i>${cf.state === "wait" ? "Waiting for the run…" : "Confirming…"}</span>`
    : `<span class="meter"><i style="width:${(100 * x.points / scale).toFixed(1)}%"></i></span>`;
  return `<div class="up-row${open ? " open" : ""}${x.est ? " est" : ""}${row.chk ? " chk" : ""}" role="listitem" data-name="${esc(row.name)}">
    <button type="button" class="up-row-b" data-row="${esc(row.name)}" aria-expanded="${open}">
      <span class="up-thumb">${window.HBCard.face(shownFace, { role: false, w: 120 })}</span>
      <span class="up-who"><b>${esc(c.member || row.act.card)}</b><small>${esc(c.title || "")}</small></span>
      <span class="up-says">${says(row)}${rankChip(row)}${eventHTML(row.act.card)}</span>
      ${sourceHTML(row)}
      <span class="up-fig">${gainHTML(x)}${under}</span>
      <span class="up-chev" aria-hidden="true">›</span>
    </button>${open ? detail(row, obj) : ""}</div>`;
}

// the one answer: the card, what to do, what it gains, where it comes from, the team with it
function heroHTML(row, obj, label) {
  const c = cardOf(row.act.card), x = row.x, open = S.open === row.name;
  const t = teamAfter(row, obj.rec);
  const stars = "★".repeat(+String(row.act.card).split("-")[2] || 0);
  return `<section class="up-hero${row.chk ? " chk" : ""}" data-name="${esc(row.name)}">
    <div class="up-hero-card">${face(row.act.card, { role: false, w: 400 }, stateOf(row.act))}</div>
    <div class="up-hero-what">
      <span class="lbl">${esc(label)}</span>
      <h2>${row.act.kind === "bloom" ? "Bloom" : "Get"} ${esc(c.member || row.act.card)}</h2>
      <p class="up-title">${esc(c.title || "")} ${stars}</p>
      <p class="up-says">${says(row)}${rankChip(row)}</p>
      ${gainHTML(x, "big")}
      ${row.chk ? `<p class="up-chk">Checking boards…</p>` : fromtoHTML(x)}
      ${sourceHTML(row)}${eventHTML(row.act.card)}
      <div class="up-hero-act"><button type="button" class="btn" data-row="${esc(row.name)}" aria-expanded="${open}">Before and after</button>${optimizerHTML(row, obj.o, t ? t.after : null)}</div>
    </div>
    ${t ? `<div class="up-hero-team"><p class="up-cap">${t.after.includes(row.act.card) ? "Your team with it" : "Your team stays"}</p>${stripHTML(t.after, t.marks, { card: row.act.card, act: row.act, state: stateOf(row.act) })}</div>` : ""}
    ${open ? detail(row, obj, true) : ""}
  </section>`;
}

// the largest gain of all when no open banner has its card: one line, and why
function topHTML(row) {
  if (!row) return "";
  const c = cardOf(row.act.card);
  return `<button type="button" class="up-wait" data-jump="${esc(row.name)}">
    <span class="up-thumb">${window.HBCard.face({ ...c, level: null, bloom: null }, { role: false, w: 120 })}</span>
    <span class="up-wait-t"><b>Bigger, not now · ${esc(c.member || row.act.card)}</b><span>${esc(M.sentence(row.act, row.p, nameOf))}</span></span>
    ${sourceHTML(row)}${gainHTML(row.x)}</button>`;
}

// «My team»: the gain its own cards already give reordered, and that team in the Optimizer; the
// rows below count from it
function freeHTML(r) {
  const b = basis();
  return M.freeOf(r).map(({ o, pct: p, team }) => {
    const link = M.optimizerLink(o, { songs: D.songs, songsOf: D.songsOf, above: D.above, maxLevel: b.max_level ?? M.LEVEL_ANY, base: b.base, rank: b.rank }, team);
    return `<div class="up-free"><span>Your team can already gain <b class="num">${pct(p)}</b> by reordering</span>${link ? `<a class="btn small" href="${esc(link)}">${ico("nav/ui_999_ico_arrow.png")}Optimizer</a>` : ""}</div>`;
  }).join("");
}

// the list drawn again: a row that changes place slides there
function redraw(html) {
  const list = byId("list");
  const was = new Map();
  for (const el of list.querySelectorAll("[data-name]")) was.set(el.dataset.name, el.getBoundingClientRect().top);
  list.innerHTML = html;
  if (!was.size || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) return;
  for (const el of list.querySelectorAll("[data-name]")) {
    const y = was.get(el.dataset.name);
    const d = y == null ? 0 : y - el.getBoundingClientRect().top;
    if (Math.abs(d) < 1) continue;
    el.style.transition = "none";
    el.style.transform = `translateY(${d}px)`;
    requestAnimationFrame(() => { el.style.transition = `transform ${MOVE_MS}ms ease`; el.style.transform = ""; });
  }
}

// nothing kept for the objective: what the page is for, and a song to press
function emptyHTML() {
  const any = Object.values(D.docs).some(d => d && d.result);
  const have = S.tiles.filter(s => s.startsWith("song:")).map(s => s.slice(5));
  const ev = D.event && D.event.open ? D.event.songs || [] : [];
  const picks = [...ev, ...D.songs.map(s => s.music_id)].filter((id, i, a) => a.indexOf(id) === i && !have.includes(id) && D.songs.some(s => s.music_id === id)).slice(0, 6);
  return `<div class="up-empty">
    <div>${sprite("bloom/ui_999_ico_potential.png", "up-i-big")}</div>
    <div><h2>${any ? "No result for this selection" : "Which card to get or bloom next"}</h2>
      <p><b>${esc(labelOf(S.active))}</b> · ${esc(subOf(S.active))}</p>
      <p class="up-empty-run"><button type="button" class="btn btn-lg" data-run>Run</button></p>
      ${picks.length ? `<p class="up-cap">Or a song</p><div class="up-try">${picks.map(id => `<button type="button" class="up-tg-art" data-try="${esc(id)}" title="${esc(title(id))}" aria-label="${esc(title(id))}"><img src="/jacket/${esc(id)}?w=160" alt=""></button>`).join("")}</div>` : ""}
    </div></div>`;
}

// a Holomem Rating run before its first row: the base team's score on each song of hers, as it comes
function chartsHTML(charts) {
  if (!charts.length) return "";
  return `<p class="up-cap">Base team · <span class="num">${charts.length}</span> ${charts.length === 1 ? "song" : "songs"}</p>
    <div class="up-songs">${charts.map(c => `<div class="up-song"><img src="/jacket/${esc(c.song)}?w=80" alt=""><b title="${esc(title(c.song))}">${esc(title(c.song))}</b>
      <span class="diff ${esc(String(c.difficulty || "").toLowerCase())}"><b>${esc(DIFF[c.difficulty] || c.difficulty || "")}</b></span>
      <span class="num"><b>${int(c.points || 0)}</b></span></div>`).join("")}</div>`;
}

function drawList() {
  const r = shown(), list = byId("list"), d = D.doc || {};
  const busy = !!(D.job || runOf(d));
  // a failure of this page's run, or the last run's of this request as the server remembers it
  const last = !d.result && d.failed ? d.failed : null;
  const failed = D.err || d.error || (last && !busy ? last.message || "The run failed" : null);
  // dimmed while a run of this very request is to replace it; a run of another request leaves it
  list.classList.toggle("busy", busy && !!r && !r.live && runIsMine());
  // once there is an answer under it, the run is one low strip: nothing pushes the answer down
  byId("prog").classList.toggle("low", busy && !!r);
  const partial = r && r.partial ? D.partial : null;
  if (partial) {
    const n = partial.failed.length;
    banner(`${ico("nav/ui_999_ico_cancel.png")}<b title="${esc(partial.failed.map(nameOf).join(", "))}">${n} ${n === 1 ? "card" : "cards"} could not be calculated</b><span class="tag muted">Not kept</span><button type="button" class="btn small" data-run>Run</button>`);
  } else if (failed) {
    banner(`${ico("nav/ui_999_ico_cancel.png")}<b>${D.incomplete || (!D.err && last && last.incomplete) ? "Run incomplete · not kept" : "Run failed"}</b><span>${esc(failed)}</span><button type="button" class="btn small" data-run>Run again</button>${r && r.created ? `<span class="up-sp"></span><span class="tag muted">Last result below · ${esc(F.date(r.created * 1000))}</span>` : ""}`, "bad");
  } else if (D.cancelled) {
    banner(`${ico("nav/ui_999_ico_cancel.png")}<b>Run cancelled · not kept</b><button type="button" class="btn small" data-run>Run again</button>${r && r.created ? `<span class="up-sp"></span><span class="tag muted">Last result below · ${esc(F.date(r.created * 1000))}</span>` : ""}`);
  } else if (D.warn) {
    banner(`${ico("nav/ui_999_ico_lock.png")}<b>${esc(D.warn)}</b>`, "bad");
  } else if (r && !r.live && !d.result) {
    banner(`<span class="tag muted">Not your selection</span><span>An older result of this objective${r.created ? ` · ${esc(F.date(r.created * 1000))}` : ""}</span><span class="up-sp"></span>${busy ? "" : `<button type="button" class="btn small" data-run>Run</button>`}`);
  } else banner("");
  const obj = M.objectivesOf(r)[0];
  const base = byId("base");
  base.hidden = !obj;
  if (!obj) {
    D.order = [];
    // the songs of the run that answers this request, streamed here or read from the server
    const charts = !busy || !runIsMine() ? [] : D.job ? D.charts : (runOf(d) || {}).charts || [];
    list.innerHTML = busy ? chartsHTML(charts) : D.doc ? emptyHTML() : "";
    return;
  }
  const unit = obj.o.difficulty === "RATING" || obj.o.holomem ? "rating" : "score";
  const whose = basis().team ? "My team" : "Your best team";
  // what planning the boards gives by itself, before any card
  const boards = unit === "score" && !basis().team ? M.boardsOf(r, obj.rec) : null;
  // the very figure the rows start from, never rounded: an estimated base (≈) too
  base.innerHTML = `<span>${unit === "rating" ? "Holomem Rating" : whose} · ${esc(labelOf(S.active))}${unit === "rating" ? "" : ` · ${esc(subOf(S.active))}`}</span><b class="n num${obj.rec.base_est ? " est" : ""}">${obj.rec.base_est ? "≈" + F.SP : ""}${figure(obj.rec.base, unit)}</b>`;
  // the order holds while a row is open or the pointer is over the list: nothing moves under it
  // (nor does the open row leave it, or go up to be the answer, for what its confirmation says)
  const all = M.rowsOf(r, { ...ctx(), keep: S.open });
  // an open row the result no longer has holds nothing
  if (S.open != null && !all.some(row => row.name === S.open)) S.open = null;
  const frozen = (S.open != null || D.over) && D.order.length > 0;
  const rows = M.ordered(all, D.order, frozen);
  D.order = rows.map(row => row.name);
  const free = freeHTML(r);
  const whole = M.settled(r);
  const lay = M.layoutOf(rows, { whole, hold: frozen ? D.hero : undefined });
  D.hero = lay.hero ? lay.hero.name : null;
  const scale = Math.max(1e-9, ...rows.map(row => row.x.points));
  const groups = lay.groups.map(g => {
    const n = `<span class="up-count num">${g.rows.length}</span>`;
    const body = `<div class="up-list" role="list">${g.rows.map(row => rowHTML(row, obj, scale)).join("")}</div>`;
    if (g.group !== "later") return `<h2 class="sh up-sh">${GROUP_NAME[g.group]}${n}</h2>${body}`;
    // folded while there is an answer above it
    const open = S.small || !lay.hero;
    return `<h2 class="sh up-sh"><button type="button" class="up-fold" data-fold aria-expanded="${open}">${GROUP_NAME.later}${n}<span class="up-chev" aria-hidden="true">›</span></button></h2>${open ? body : ""}`;
  }).join("");
  // the Member Power-Up is the same for any new 5-star: said once, with what the list leaves out,
  // and only of a whole result (a row still to confirm can end over either figure)
  const pu = whole && unit === "score" ? M.powerUpOf(obj.rec) : 0, out = whole ? M.leftOut(r, rows) : 0;
  const note = [pu >= M.SHOWN ? `Any new ★5 at Lv 80: <b class="num">+${pu.toFixed(2)}${F.SP}%</b>` : "",
    out && unit === "score" ? `<span class="num">${out}</span> under ${M.LISTED}${F.SP}% not listed` : "",
    // an estimate of the request's own kept result is confirmed when opened
    whole && r === d.result && rows.some(row => row.x.est) ? `<b>≈</b> estimate, confirmed when opened` : ""].filter(Boolean).join(" · ");
  const none = rows.length || r.live ? "" : `<div class="up-none">${ico("nav/ui_999_ico_search.png")}<b>No card or bloom raises it</b></div>`;
  // the first gain is the boards' own, before any card
  const first = boards ? `<div class="up-boards">${sprite("board/ui_710_ico_socket.png")}<span class="up-boards-t">Boards as they are <b class="num">${int(boards.before)}</b><span class="up-arrow">→</span>replanned <b class="num">${int(boards.after)}</b></span>${gainHTML({ unit: "score", points: boards.points, pct: boards.pct, est: false })}</div>` : "";
  redraw(free + first + none + (lay.hero ? heroHTML(lay.hero, obj, M.heroLabelOf(lay.hero.group, r, D.job ? D.prog : (runOf(d) || {}).progress)) : "") + topHTML(lay.top) + groups + (note ? `<p class="up-note">${note}</p>` : ""));
}

byId("list").addEventListener("click", e => {
  if (e.target.closest("a")) return;
  if (e.target.closest("[data-run]")) { run(); return; }
  if (e.target.closest("[data-fold]")) { S.small = !S.small; drawList(); return; }
  if (e.target.closest("[data-again]")) { confirmOpen(true); return; }
  const pick = e.target.closest("[data-try]");
  if (pick) { activate(`song:${pick.dataset.try}`); return; }
  const jump = e.target.closest("[data-jump]");
  const r = jump || e.target.closest("[data-row]");
  if (!r) return;
  const k = jump ? jump.dataset.jump : r.dataset.row;
  if (jump) S.small = true;
  S.open = S.open === k && !jump ? null : k;
  drawList();
  confirmOpen();
  if (jump) {
    const el = [...byId("list").querySelectorAll("[data-name]")].find(x => x.dataset.name === k);
    if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
  }
});
// the pointer over the list holds its order; once it leaves, the rows take their places
byId("list").addEventListener("mouseenter", () => { D.over = true; });
byId("list").addEventListener("mouseleave", () => { D.over = false; if (S.open == null) drawList(); });
byId("banner").addEventListener("click", e => { if (e.target.closest("[data-run]")) run(); });

// My team is drawn again with each answer: its faces come with the result
function drawAll() { drawMeta(); drawAssume(); drawMyTeam(); drawList(); drawRun(); }

// ------------------------------------------------------------------ the run
// the Optimizer's progress card (opt-progress.js): built once per run, then only updated; the
// time left is the engine's, measured on this run's stages (`eta_s`)
function drawRun(p) {
  const run = runOf(D.doc);
  const busy = !!(D.job || run);
  if (!p && !D.job && run) p = run.progress;
  byId("run").hidden = busy;
  // one run at a time: none is started while a row is being confirmed
  byId("run").disabled = !busy && !!(D.cfJob || (D.doc || {}).running);
  byId("prog").hidden = !busy;
  if (!busy) {
    D.pace = null;
    if (D.card) { D.card.stop(); D.card = null; }
    byId("prog").replaceChildren();
    return;
  }
  if (!D.card) {
    // a run the page came to when it was going: its time is the server's, from its start
    const since = run && (!D.job || run.job_id === D.job) ? run.elapsed_s || 0 : 0;
    D.card = progressCard("upgrades", STEPS, { best: false, measured: true, since });
    D.card.el.querySelector("[data-cancel]").addEventListener("click", cancelRun);
    byId("prog").replaceChildren(D.card.el);
  }
  if (!p) return;
  const plan = p.stage === "plan";
  // a progress read from GET is `age_s` old (the server's count); a streamed one is fresh
  const age = p.age_s || 0;
  // the rows confirmed over all of them, and the time left at the pace they are confirmed at:
  // what the plans show while the engine sends no count or no time of its own. The pace is the
  // plans' own: a row confirmed while the screening still runs is priced alone, far slower
  const tl = M.tally(D.job ? D.live : run && run.partial), now = { t: performance.now() / 1000, n: tl.confirmed };
  if (plan && !D.pace) D.pace = now;
  const own = plan ? M.paceLeft(D.pace, now, tl.total) : null;
  D.card.update({
    active: Math.max(0, STAGES.indexOf(p.stage)),
    detail: p.stage === "base" && p.objective ? labelOf(S.active)
      : plan ? (p.plan_total ? `${p.plan_done || 0} / ${p.plan_total}` : tl.total ? `${tl.confirmed} / ${tl.total}` : "")
      : p.stage === "screen" && p.total ? `${p.done} / ${p.total}` : "",
    // the plans are confirmed in parallel batches: before the engine has timed one (`eta_s`), a
    // count of confirmed rows is no rate to extrapolate
    done: plan ? (p.eta_s == null ? undefined : p.plan_done) : p.done,
    total: plan ? (p.eta_s == null ? undefined : p.plan_total) : p.total,
    eta: p.eta_s == null ? own : Math.max(0, p.eta_s - age),
  });
}

async function run() {
  settle();
  const sel = M.selection(S);
  // «My team» with no team yet is not run as the best team
  if (S.start === "team" && !rating() && !sel.team) { D.warn = "My team: no team yet. Run Best team first."; drawList(); return; }
  try {
    const r = await getJSON("/api/upgrades/run", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sel),
    });
    // a run already going (another page's): read its progress, do not take its stream
    if (r.already) refresh();
    else follow(r.job_id, r.key);
  } catch (err) {
    D.err = err.message;
    drawList();
  }
}

// the faces of the streamed rows: one request at a time (a new one drops the one in flight),
// asked again while some are still missing
function askFaces() {
  if (D.faceT || !M.facesWanted(D.live, (D.doc || {}).cards).length) return;
  D.faceT = setTimeout(async () => {
    await refresh();
    D.faceT = null;
    if (D.job) askFaces();
  }, FACES_MS);
}

function follow(job, key) {
  if (D.es) D.es.close();
  D.job = job;
  D.jobKey = key || null;
  const spec = S.active;
  D.live = null; D.prog = null; D.pace = null; D.charts = [];
  D.order = [];
  D.gone.add(job);   // a stream opens once: after it, the progress comes from GET /api/upgrades
  drawRun({ stage: "build", done: 0, total: 0, eta_s: null });
  drawObjectives();
  drawList();
  const es = D.es = new EventSource(`/events/${encodeURIComponent(job)}`);
  // the stream is over: the rows stay until the kept result has come, then give way to it
  const close = async () => {
    if (D.es !== es) return;
    es.close();
    D.es = null;
    await refresh();
    if (D.job !== job) return;
    D.job = null; D.jobKey = null; D.live = null;
    // the run was of an objective the page has left since: what that one has kept is asked again
    if (spec !== S.active) { delete D.docs[spec]; others(); }
    drawObjectives(); drawAll();
    confirmOpen();
  };
  // a run that fails or is cancelled keeps nothing: its rows so far are no answer. The kept result's
  // rows stay as they are when they are the ones shown, with the open one, which may be waiting for
  // this run to end to be confirmed
  const drop = () => {
    const kept = (D.doc || {}).result, stays = !!kept && shown() === kept;
    D.live = null;
    if (!stays) { D.order = []; S.open = null; }
    drawMeta(); drawList();
  };
  es.onmessage = m => {
    const ev = JSON.parse(m.data);
    if (ev.type === "progress") {
      D.prog = ev;
      if (ev.chart) { D.charts = M.chartsWith(D.charts, ev.chart); if (!D.live) drawList(); }
      // the rows first: the run's strip counts them
      if (ev.provisional) D.live = M.absorb(D.live, ev.provisional, true);
      if (ev.confirmed) D.live = M.absorb(D.live, ev.confirmed);
      drawRun(ev);
      if (ev.provisional || ev.confirmed) {
        drawMeta(); drawList();
        askFaces();
      }
    }
    // the whole result: it replaces every row sent so far
    else if (ev.type === "result" && ev.payload && ev.payload.evaluation) {
      D.live = { objectives: ev.payload.evaluation.objectives || {}, actions: ev.payload.evaluation.actions || {} };
      drawMeta(); drawList();
      askFaces();
    }
    // a run that failed in part shows what it confirmed, with how many cards it could not
    // calculate; nothing of it is kept. Any other failure leaves the last complete result below
    else if (ev.type === "error") {
      const part = ev.incomplete && ev.payload ? M.partialOf(ev.payload) : null;
      if (part) D.partial = { ...part, key: key || (D.doc || {}).key };
      else { D.err = ev.message; D.incomplete = !!ev.incomplete; }
      drop();
    }
    // said on the request it was a run of: on another one, Run again would run that other one
    else if (ev.type === "cancelled") { D.cancelled = !key || key === (D.doc || {}).key; if (D.cancelled) D.stop = null; drop(); }
    else if (ev.type === "end") close();
  };
  es.onerror = close;
}

// ------------------------------------------------------------------ one estimate, confirmed
// The open row when it is an estimate of the request's own kept result: the one to confirm. An
// older result, a run's rows and what a failed run left are not asked about.
function wanted() {
  const d = D.doc || {}, r = shown();
  return S.open && d.result && r === d.result && M.estimateOf(r, S.open) ? S.open : null;
}
// Ask for it, once: the server runs one thing at a time, so while a run or another confirmation
// goes on the row waits and says so, and is asked for when that ends (each answer of the server
// comes back here). A confirmation that failed is asked again only by its Try again (`again`).
async function confirmOpen(again) {
  const name = wanted(), key = (D.doc || {}).key;
  if (!name) { D.cf = null; return; }
  const c = D.cf && D.cf.name === name && D.cf.key === key ? D.cf : null;
  if (c && (c.state === "ask" || (c.state === "failed" && !again))) return;
  const set = (state, message) => {
    if (c && D.cf === c && c.state === state) return c;
    D.cf = { name, key, state, message };
    drawList();
    return D.cf;
  };
  if (D.cfJob) { set(D.cfJob.name === name && D.cfJob.key === key ? "run" : "wait"); return; }
  if (D.job || D.doc.running) {
    set("wait");
    if (!D.es) { clearTimeout(D.poll); D.poll = setTimeout(refresh, POLL_MS); }
    return;
  }
  const mine = set("ask");
  try {
    const r = await getJSON("/api/upgrades/run", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...M.selection(S), key, confirm: name }),
    });
    // a run started meanwhile: the answer names that run, not this row's
    if (r.already) {
      if (D.cf === mine) { D.cf = { name, key, state: "wait" }; drawList(); }
      clearTimeout(D.poll);
      D.poll = setTimeout(refresh, POLL_MS);
      return;
    }
    followConfirm(r.job_id, name, key);
    if (D.cf === mine) { D.cf = { name, key, state: "run" }; drawList(); }
  } catch (err) {
    if (D.cf === mine) { D.cf = { name, key, state: "failed", message: err.message }; drawList(); }
    // the result it was asked of may be another one by now
    refresh();
  }
}
// Its stream: the row confirmed (`progress.confirmed`, that row alone) goes over the kept result
// at once, then the whole list the server has kept (`result.payload`). The stream goes on when the
// row is closed; a failure leaves the estimate as it was.
function followConfirm(job, name, key) {
  D.cancelled = false;   // the list goes on from here: a run cancelled before is no longer the news
  D.mine.add(job);
  D.gone.add(job);
  const es = new EventSource(`/events/${encodeURIComponent(job)}`);
  const me = D.cfJob = { job, name, key, es, result: null, done: false, failed: null, over: false };
  const kept = () => Object.values(D.docs).filter(d => d && d.key === key && d.result);
  const put = result => { me.result = result; for (const d of kept()) d.result = result; drawMeta(); drawList(); };
  const close = async () => {
    if (me.over) return;
    me.over = true;
    es.close();
    if (D.cfJob === me) D.cfJob = null;
    const failed = me.failed || (me.done ? null : "The confirmation stopped");
    if (failed && D.cf && D.cf.name === name && D.cf.key === key) D.cf = { name, key, state: "failed", message: failed };
    // the kept result as the server has it now, with its faces; then the next row waiting
    await refresh();
  };
  es.onmessage = m => {
    const ev = JSON.parse(m.data);
    if (ev.type === "progress" && ev.confirmed) { const d = kept()[0]; if (d) put(M.overlay(d.result, ev.confirmed)); }
    else if (ev.type === "result") { me.done = true; if (ev.payload && ev.payload.evaluation) put(ev.payload); }
    else if (ev.type === "error") me.failed = ev.message || "The confirmation failed";
    else if (ev.type === "cancelled") me.failed = "Cancelled";
    else if (ev.type === "end") close();
  };
  es.onerror = close;
  drawRun();
}

// ------------------------------------------------------------------ start
async function loadSongs() {
  try { D.songs = (await getJSON(`/api/songs?difficulty=${S.difficulty}`)).songs || []; } catch { D.songs = []; }
  D.songsOf = S.difficulty;
  // on Hard, each song's Expert level: the Optimizer's level picks the Expert chart where it is no
  // higher (`M.optimizerLink`)
  D.above = {};
  if (S.difficulty === "HARD") {
    try { for (const s of (await getJSON("/api/songs?difficulty=EXPERT")).songs || []) D.above[s.music_id] = s.difficulty_level; } catch { /* without them the links stay */ }
  }
  // a song with no chart here is no objective
  const charted = spec => !spec.startsWith("song:") || !D.songs.length || D.songs.some(s => s.music_id === spec.slice(5));
  if (!charted(S.active)) S.active = "every";
  S.tiles = M.tilesOf(S.tiles.filter(charted), S.active);
}

async function loadEvent() {
  // the open event's name, dates and logo (its bonus per card comes with the result)
  try {
    const ev = await getJSON("/api/event");
    const e = ev.event || {};
    D.event = { open: !!(e.key && (ev.open_events || []).includes(e.key)), title: e.title, starts_at: e.starts_at, ends_at: e.ends_at, logo: e.logo, songs: ev.event_songs || [] };
  } catch { D.event = null; }
}

// the holomems, for the Holomem Rating objectives: their names and faces
async function loadHolomems() {
  try { D.holomems = (await getJSON("/api/rating")).holomems || []; } catch { D.holomems = []; }
  drawObjectives();
}

(async () => {
  await Promise.all([loadSongs(), loadEvent()]);
  save();
  drawHead();
  loadHolomems();
  await refresh();
  others();
})();
