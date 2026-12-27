// Holomem Board page: loads the account's boards and draws the roster, one board, and the
// account-wide summaries. The Optimizer plans a team's boards; this page shows the boards as
// they are.
//
// Sources (all read-only):
//   GET  /api/board       geometry, node glyphs + player-level gates, which boards are captured
//   POST /api/board-doc   every holomem's board as it is (board-export/v0): nodes with cost,
//                         state, unlock path and value; sockets with the placed card and the
//                         nodes its Connect covers; the Connect catalogue; points
//   GET  /api/resources   the Cube/Hexa wallet and Hologold
//   GET  /api/collection  owned cards (team picker, socket card names)
//   GET  /api/songs       song picker
//   POST /api/board-test  test mode: one holomem's board edited in the page, scored against
//                         the real one (nothing is saved; the edit lives in the page)
import {
  byId, esc, fmt, plural, D, BRANCH, BRANCH_ORDER, WHO, effectText, effectShort, nodeKind,
  isGreenAll, groupingOf, songBonusType, matName, wallet, genOf, nameOf, getJSON, postJSON, toast,
  parseWhen, ago, goldHeld, RESET_GOLD, matSort, boosted, fmtValue, connectView, ico, branchMark,
} from "/hbd-util.js";
import { openSongPicker } from "/hb-songpick.js";
import {
  drawBoard, markSelected, viewSets, socketCardFn, initPanZoom, zoomBy, fit, focusConnect, reveal,
} from "/hbd-draw.js";
import { connectStripHTML, connectInfoHTML } from "/hbd-connect.js";
import { shapeSVG, chipGroup, toggle, REACH, reachFrom, byShape } from "/hb-cardfilter.js";

const V = { chr: null, mode: "now", sort: "unspent", find: "", pinned: null, svg: null };
// Test mode: one holomem's board edited in memory ({chr, nodes: Set, slots, levels}), never saved.
// The team and song it is scored on persist for the page's life only.
const T = { on: false, board: null, team: [], song: "", diff: "EXPERT", seq: 0, timer: 0 };
const LS = "hbd.view";
try { const s = JSON.parse(localStorage.getItem(LS) || "{}"); if (s.chr) V.chr = s.chr; if (s.sort) V.sort = s.sort; } catch (_) { /* private mode */ }
const remember = () => { try { localStorage.setItem(LS, JSON.stringify({ chr: V.chr, sort: V.sort })); } catch (_) { /* ignore */ } };

const icon = chr => `<img class="hbd-face" src="/chricon/${esc(chr)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">`;
const pts = c => c.points || {};

/* ------------------------------------------------------------------ the character to draw */
// With the plan shown, the plan doc's copy of the holomem (it carries plan + recommended
// sockets); else the board as it is.
function shownChar(chr) {
  if (T.on && T.board && T.board.chr === chr) return testChar(D.chars.get(chr));
  if (V.mode === "plan" && D.plan) {
    const p = (D.plan.characters || []).find(c => c.chr === chr);
    if (p && p.plan) return p;
  }
  return D.chars.get(chr);
}
// The drawing mode: test mode draws its edit as a plan (added / removed nodes, swapped cards).
const drawMode = () => (T.on ? "plan" : V.mode);
const planChar = chr => D.plan ? (D.plan.characters || []).find(c => c.chr === chr && c.plan) : null;
const planDelta = chr => {
  const p = planChar(chr);
  return p ? { buy: (p.plan.to_buy || []).length, sell: (p.plan.to_sell || []).length } : null;
};

/* ------------------------------------------------------------------ hero */
function hero() {
  const chars = [...D.chars.values()];
  const earned = chars.reduce((a, c) => a + (pts(c).granted || 0), 0);
  const spent = chars.reduce((a, c) => a + (pts(c).spent_on_owned || 0), 0);
  const unspent = chars.reduce((a, c) => a + (pts(c).unspent || 0), 0);
  const idle = chars.filter(c => (pts(c).unspent || 0) > 0).length;
  const touched = chars.filter(c => (c.owned_count || 0) > 1).length;
  const gold = goldHeld();
  // stat tiles (hb.css): no box of their own, split by a 1 px rule; the official item thumb where one exists
  const stat = (v, label, note, cls, art) => `<div class="stat-tile${cls ? " " + cls : ""}">${art || ""}<div><span class="lbl">${label}</span><span class="n">${v}</span>${note ? `<small>${note}</small>` : ""}</div></div>`;
  byId("stats").innerHTML =
    stat(fmt(earned), "Holomem Board Pt earned", "", "", `<img class="si" src="/ui/items/img_resource_thumb_skilltreepoint-cmn.webp" alt="" onerror="this.remove()">`) +
    stat(fmt(spent), "Spent on nodes") +
    stat(fmt(unspent), "Unspent", `on ${plural(idle, "holomem")}`, unspent ? "hot" : "") +
    stat(fmt(touched), "Boards with nodes") +
    (gold != null ? stat(fmt(gold), "Hologold", `covers ${fmt(Math.floor(gold / RESET_GOLD))} node resets`, "", `<img class="si" src="/itemicon/item-gold" alt="" onerror="this.remove()">`) : "");
  const parts = [];
  const d = parseWhen(D.res && D.res.inventory_captured_at);
  if (d) parts.push(`<span title="${esc(D.res.captured_at || "")}">Last refresh ${esc(window.HBFmt ? window.HBFmt.date(d) : d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))} · ${esc(ago(d))}</span>`);
  if (D.board.player_level != null) parts.push(`<span>Player level ${fmt(D.board.player_level)}</span>`);
  parts.push(`<span>${fmt(D.chars.size)} holomems · ${fmt(Object.keys(D.board.models || {}).length)} board layouts</span>`);
  byId("chips").innerHTML = parts.join("");
}

/* ------------------------------------------------------------------ roster */
function roster() {
  const t = V.find.trim().toLowerCase();
  let list = [...D.chars.values()].filter(c => !t || `${c.name} ${genOf(c.chr).map(g => g.n).join(" ")}`.toLowerCase().includes(t));
  const by = {
    unspent: (a, b) => (pts(b).unspent || 0) - (pts(a).unspent || 0) || (pts(b).granted || 0) - (pts(a).granted || 0),
    spent: (a, b) => (pts(b).spent_on_owned || 0) - (pts(a).spent_on_owned || 0),
    name: (a, b) => a.name.localeCompare(b.name),
    plan: (a, b) => {
      const da = planDelta(a.chr), db = planDelta(b.chr);
      const ka = da ? da.buy + da.sell : -1, kb = db ? db.buy + db.sell : -1;
      return kb - ka || a.name.localeCompare(b.name);
    },
  }[V.sort];
  list.sort(by);
  byId("roster").innerHTML = list.map(c => {
    const p = pts(c), g = p.granted || 0, sp = p.spent_on_owned || 0, un = p.unspent || 0;
    const gen = genOf(c.chr)[0];
    const dl = planDelta(c.chr);
    const delta = dl && (dl.buy || dl.sell) ? `<span class="hbd-delta">${dl.buy ? `<i class="b">+${dl.buy}</i>` : ""}${dl.sell ? `<i class="s">−${dl.sell}</i>` : ""}</span>` : "";
    return `<li><button type="button" class="hbd-row" data-chr="${esc(c.chr)}" ${c.chr === V.chr ? 'aria-current="true"' : ""}>
      ${icon(c.chr)}
      <span class="nm"><b title="${esc(c.name)}">${esc(c.name)}</b><small>${gen ? `<i style="--gc:${gen.c};--gc2:${gen.c2}"></i>${esc(gen.n)}` : ""}</small>
        <span class="bar" title="${fmt(sp)} of ${fmt(g)} Pt spent"><i style="width:${g ? (sp / g * 100).toFixed(1) : 0}%"></i></span></span>
      ${delta}
      <span class="un${un ? " hot" : ""}"><b class="num">${fmt(un)}</b><small>unspent</small></span>
    </button></li>`;
  }).join("") || `<li class="hbd-empty">No holomem matches “${esc(V.find)}”.</li>`;
}

/* ------------------------------------------------------------------ one board */
function stageHead(c, ch) {
  const p = pts(c);
  const src = (D.board.characters[c.chr] || {}).source;
  const srcText = { captured: "Read from the game at the last refresh", edited: "Edited by hand in the collection", empty: "No capture: shown empty" }[src] || "";
  const gens = genOf(c.chr).map(g => `<span class="hbd-gen" style="--gc:${g.c};--gc2:${g.c2}">${esc(g.n)}</span>`).join("");
  const plan = drawMode() === "plan" && ch.plan;
  const ptsLine = T.on
    ? `<div class="hbd-kv${ch.plan.point_cost > (p.granted || 0) ? " hot" : ""}"><b class="num">${fmt(ch.plan.point_cost)}</b><small>of ${fmt(p.granted)} Pt in the test</small></div>
       <div class="hbd-kv buy"><b class="num">${fmt((ch.plan.to_buy || []).length)}</b><small>added</small></div>
       <div class="hbd-kv sell"><b class="num">${fmt((ch.plan.to_sell || []).length)}</b><small>removed</small></div>`
    : plan
    ? `<div class="hbd-kv"><b class="num">${fmt(ch.plan.point_cost)}</b><small>of ${fmt(ch.plan.point_budget)} Pt used by the plan</small></div>
       <div class="hbd-kv buy"><b class="num">${fmt((ch.plan.to_buy || []).length)}</b><small>nodes to unlock</small></div>
       <div class="hbd-kv sell"><b class="num">${fmt((ch.plan.to_sell || []).length)}</b><small>nodes to reset</small></div>`
    : `<div class="hbd-kv"><b class="num">${fmt(p.granted)}</b><small>Pt earned</small></div>
       <div class="hbd-kv"><b class="num">${fmt(p.spent_on_owned)}</b><small>spent</small></div>
       <div class="hbd-kv${p.unspent ? " hot" : ""}"><b class="num">${fmt(p.unspent)}</b><small>unspent</small></div>`;
  byId("stagehead").innerHTML = `
    <div class="who">${icon(c.chr).replace("hbd-face", "hbd-face big")}
      <div><h3>${esc(c.name)}</h3><div class="hbd-gens">${gens}<span class="hbd-src" title="${esc(srcText)}">${esc(src === "captured" ? "From the game" : src === "edited" ? "Edited" : "No capture")}</span></div></div></div>
    <div class="hbd-kvs">${ptsLine}</div>`;
}

function legend() {
  const plan = drawMode() === "plan";
  byId("legend").innerHTML = `
    <span><i class="hbd-lg on"></i>Unlocked${T.on ? " in the test" : plan ? " after the plan" : ""}</span>
    <span><i class="hbd-lg off"></i>Not unlocked</span>
    ${T.on ? `<span><i class="hbd-lg buy"></i>Added</span><span><i class="hbd-lg sell"></i>Removed</span>`
    : plan ? `<span><i class="hbd-lg buy"></i>To unlock</span><span><i class="hbd-lg sell"></i>To reset</span>` : ""}
    <span><i class="hbd-lg con"></i>Boosted by a Connect</span>
    <span><i class="hbd-lg gated"></i>Needs a higher player level</span>`;
}

function socketCardName(id) {
  const c = ((D.coll && D.coll.cards) || []).find(x => x.id === id);
  return c ? { member: c.member, title: c.title || c.costume_name || "" } : null;
}
// The Connect strip under the board: one card per socket, hover to see its range (hbd-connect.js).
function socketsPanel(c, ch) {
  byId("sockets").innerHTML = connectStripHTML(ch, drawMode());
}

// The base value and, under a Connect, the boosted one: the figure the game shows.
function valueBlock(ch, n, CV) {
  const base = ((D.chars.get(ch.chr) || {}).nodes || []).find(x => x.id === n.id) || {};
  if (base.value == null || !base.value_unit) return { html: "", shown: null };
  const permil = CV.permil.get(n.id) || 0;
  const b = fmtValue(base.value, base.value_unit);
  if (!permil) return { html: `<div class="hbd-val"><b class="num">${esc(b)}</b><small>Value of this node</small></div>`, shown: b };
  const u = fmtValue(boosted(base.value, permil), base.value_unit);
  const src = (CV.src.get(n.id) || []).map(sk => {
    const c = CV.bySocket.get(sk);
    const nm = socketCardName(c.card);
    return `${esc(nm ? nm.member : c.card)}'s card on ${esc(sk)} (+${fmt(c.info.permil / 10)}%)`;
  }).join(" and ");
  return {
    html: `<div class="hbd-val"><b class="num">${esc(b)}</b><span class="arrow">→</span><b class="num up">${esc(u)}</b>
      <small>Boosted by ${src}. The game rounds the boosted value up.</small></div>`,
    shown: u, up: true,
  };
}

function socketInfo(ch, id) {
  const html = connectInfoHTML(ch, id, drawMode());
  return T.on ? html.replace("on the target board", "in the test") : html;
}

function nodeInfo(id) {
  const ch = shownChar(V.chr);
  if (!ch) return;
  const host = byId("nodeinfo");
  if (!id) {
    // resting state: this board by branch, one line each (the compact key); a node or Connect replaces it
    const V0 = viewSets(ch, drawMode());
    const row = (b, on, all, scope) => `<li title="${esc(WHO[b])}">${branchMark(b)}<span><b>${esc(BRANCH[b].name)}</b><small>${scope}</small></span>${all != null ? `<em class="num">${on}<small>/${all}</small></em>` : ""}</li>`;
    const SCOPE = { R: "While she leads", B: "Her own cards", G: "Every team", Y: "Songs she sings", S: "Boosts the nodes in range" };
    const sock = (ch.sockets || []);
    const sockOn = sock.filter(s => V0.final.has(s.socket) || s.socket === "S-001").length;
    host.innerHTML = `<div class="hbd-rest"><h4>${esc(ch.name)}'s board${T.on ? " in the test" : V.mode === "plan" ? " with the plan" : ""}</h4>
      <ul class="hbd-key">${BRANCH_ORDER.map(b => {
        const mine = (ch.nodes || []).filter(n => n.branch === b);
        return row(b, mine.filter(n => V0.final.has(n.id)).length, mine.length, SCOPE[b]);
      }).join("")}${row("S", sockOn, sock.length, SCOPE.S)}</ul>
      <p class="hbd-ro-hint">${T.on ? "Click a node to add or remove it; click a Connect below to change its card." : "Hover a node or a Connect to read it here; click to keep it."}</p></div>`;
    return;
  }
  const V2 = viewSets(ch, drawMode());
  const CV = connectView(ch, socketCardFn(ch, drawMode()));
  if (id.startsWith("S-")) { host.innerHTML = socketInfo(ch, id, CV); return; }
  const n = (ch.nodes || []).find(x => x.id === id);
  if (!n) return;
  const b = BRANCH[n.branch];
  const g = (D.board.nodes || {})[id] || {};
  const lvl = g.req_level;
  const gated = lvl != null && D.board.player_level != null && lvl > D.board.player_level;
  const cost = Object.entries(n.cost || {}).filter(([k]) => k !== "points").sort((a, c) => matSort(a[0], c[0]))
    .map(([k, v]) => `<span class="mat"><img src="/itemicon/${esc(k)}" alt="" onerror="this.style.visibility='hidden'"><b class="num">${fmt(v)}</b><small>${esc(matName(k))}</small></span>`).join("");
  let state;
  if (T.on && V2.buy.has(id)) state = `<p class="st buy">${ico("plus")}Added in the test.</p>`;
  else if (T.on && V2.sell.has(id)) state = `<p class="st sell">${ico("x")}Removed in the test.</p>`;
  else if (V2.buy.has(id)) state = `<p class="st buy">${ico("plus")}The plan unlocks this node.</p>`;
  else if (V2.sell.has(id)) state = `<p class="st sell">${ico("x")}The plan resets this node: ${fmt(RESET_GOLD)} Hologold, its Pt and materials come back.</p>`;
  else if (V2.final.has(id)) state = `<p class="st on">${ico("check")}Unlocked.</p>`;
  else if (n.state === "buyable" && !gated) state = `<p class="st">Can be unlocked now.</p>`;
  else {
    const path = (n.unlock_path || []).filter(x => !V2.final.has(x));
    state = `<p class="st">Not unlocked.${path.length > 1 ? ` Reached through ${plural(path.length, "node")}, ${fmt(n.unlock_points)} Pt in all.` : ""}</p>`;
  }
  const kind = nodeKind(n);
  const note = kind === "reward" ? `<p class="dim">Rewards only: no effect on score.</p>` : kind === "life" ? `<p class="dim">LIFE only: no effect on score.</p>` : "";
  const gl = g.icon ? `<span class="gl" style="--g1:${b.g1};--g2:${b.g2}"><img src="/icon/${esc(g.icon)}.png" alt="">${g.icon_inner ? `<img class="in" src="/icon/${esc(g.icon_inner)}.png" alt="">` : ""}</span>` : "";
  const val = valueBlock(ch, n, CV);
  // the game's text with the number filled; a boosted number in the connect colour
  const MARK = String.fromCharCode(1);
  const text = esc(effectText(n.effect, ch.name, val.shown ? MARK : null))
    .replace(MARK, val.up ? `<span class="up">${esc(val.shown)}</span>` : esc(val.shown || ""));
  host.innerHTML = `<div class="hbd-ni" style="--bh:${b.ink}">
    <div class="top">${gl}<div><span class="tag">${esc(b.name)}${n.star === 2 ? " · large node" : ""}</span><h4>${esc(effectShort(n.effect, ch.name, val.shown))}</h4></div></div>
    <p class="eff">${text}</p>
    ${val.html}
    <p class="who">${esc(WHO[n.branch])}</p>${note}
    <div class="cost"><span class="mat pt"><b class="num">${fmt((n.cost || {}).points)}</b><small>Holomem Board Pt</small></span>${cost}</div>
    ${lvl ? `<p class="lvl${gated ? " bad" : ""}">${ico("lock")}Player level ${fmt(lvl)} or higher${gated ? ` · you are ${fmt(D.board.player_level)}` : ""}</p>` : ""}
    ${state}
    <p class="id">${esc(id)}</p></div>`;
}

function stage() {
  const c = D.chars.get(V.chr);
  if (!c) return;
  D.testLevels = T.on && T.board ? T.board.levels : null;
  const ch = shownChar(V.chr);
  stageHead(c, ch);
  legend();
  const glyphs = {}, req = {}, values = {};
  for (const [id, n] of Object.entries(D.board.nodes || {})) { glyphs[id] = { icon: n.icon, inner: n.icon_inner }; req[id] = n.req_level; }
  for (const n of c.nodes || []) values[n.id] = { value: n.value ?? null, unit: n.value_unit || null };
  V.svg = drawBoard(byId("canvas"), ch, {
    mode: drawMode(), glyphs, reqLevel: req, playerLevel: D.board.player_level, values,
    onPick: (id, click) => {
      if (click && T.on) { toggleNode(id); return; }
      if (click) { pin(V.pinned === id ? null : id, id); return; }
      if (!V.pinned) { nodeInfo(id); focusConnect(V.svg, id); }
    },
  });
  byId("canvas").onmouseleave = () => { if (!V.pinned) { nodeInfo(null); focusConnect(V.svg, null); } };
  V.pinned = null;
  nodeInfo(null);
  socketsPanel(c, ch);
  testPanel();
}

// Keep one node or socket open (click), or let go (null; the hovered one stays shown).
function pin(id, fallback) {
  V.pinned = id;
  markSelected(V.svg, id);
  focusConnect(V.svg, id);
  nodeInfo(id || fallback || null);
}

export function show(chr, mode, scroll) {
  if (!D.chars.has(chr)) return;
  V.chr = chr;
  if (T.on && (!T.board || T.board.chr !== chr)) { T.board = realBoard(chr); T.result = null; }
  if (mode) setMode(mode, true);
  remember();
  roster(); stage();
  if (scroll) byId("h-boards").scrollIntoView({ behavior: "smooth", block: "start" });
}
function setMode(mode, quiet) {
  V.mode = mode === "plan" && D.plan ? "plan" : "now";
  if (!quiet) stage();
}

/* ------------------------------------------------------------------ test mode */
// Nodes and Connect cards tried on one holomem's board, scored against the real board by
// POST /api/board-test. Lives in the page only: leaving test mode or the reset drops it.
function realBoard(chr) {
  const c = D.chars.get(chr) || {};
  const nodes = new Set((c.nodes || []).filter(n => n.state === "owned").map(n => n.id));
  const slots = {};
  for (const s of c.sockets || []) if (s.placed_card) slots[s.socket] = s.placed_card;
  return { chr, nodes, slots, levels: {} };
}
// The real board was read again under a test: what the test changed stays, and the rest follows the
// board (a node unlocked in the game meanwhile is no node the test took off). `was`: the real board
// the test was drawn on.
function rebase(test, was) {
  const now = realBoard(test.chr), nodes = new Set(), slots = {};
  for (const id of new Set([...test.nodes, ...was.nodes, ...now.nodes])) {
    const mine = test.nodes.has(id);
    if (mine !== was.nodes.has(id) ? mine : now.nodes.has(id)) nodes.add(id);
  }
  for (const s of new Set([...Object.keys(test.slots), ...Object.keys(was.slots), ...Object.keys(now.slots)])) {
    const card = test.slots[s] !== was.slots[s] ? test.slots[s] : now.slots[s];
    if (card) slots[s] = card;
  }
  Object.assign(test, { nodes, slots });
}
// The real board with the test drawn as a plan over it.
function testChar(base) {
  const B = T.board, owned = viewSets(base, "now").owned;
  const fin = new Set([...B.nodes, "S-001"]);
  const cost = new Map((base.nodes || []).map(n => [n.id, (n.cost || {}).points || 0]));
  return {
    ...base,
    plan: {
      optimised_nodes: [...fin], to_buy: [...fin].filter(x => !owned.has(x)), to_sell: [...owned].filter(x => !fin.has(x)),
      point_cost: [...fin].reduce((a, id) => a + (cost.get(id) || 0), 0), point_budget: (base.points || {}).granted,
    },
    sockets: (base.sockets || []).map(s => ({ ...s, recommended_card: B.slots[s.socket] || null })),
  };
}
function unlockWithPath(id) {
  const n = ((D.chars.get(T.board.chr) || {}).nodes || []).find(x => x.id === id) || {};
  for (const p of n.unlock_path || []) if (p !== "S-001") T.board.nodes.add(p);
  if (id !== "S-001") T.board.nodes.add(id);
}
function toggleNode(id) {
  if (id === "S-001") { openConPick(id); return; }
  const B = T.board;
  if (B.nodes.has(id)) { B.nodes.delete(id); delete B.slots[id]; }
  else unlockWithPath(id);
  changed(id);
}
function changed(focus) {
  stage();
  if (focus) { nodeInfo(focus); focusConnect(V.svg, focus); }
  scheduleScore();
}
function setTest(on) {
  T.on = on;
  T.board = on ? realBoard(V.chr) : null;
  T.result = null;
  byId("testbtn").setAttribute("aria-pressed", String(on));
  byId("testreset").hidden = !on;
  byId("testpanel").hidden = !on;
  stage();
  if (on) scheduleScore();
}

// the Connect picker: any catalogue card with a Connect effect, owned or not, at Lv 1 or 2.
// Every Connect effect is the same ("Holomem Board Effect UP x% to All within range"), so the
// quick filters are what does differ: ownership, rarity, the shape, and which branches the
// shape reaches from THIS socket (board geometry only: no score is computed here).
const CP = { sock: "S-001", lv: 2, own: new Set(), rar: new Set(), shape: new Set(), reach: new Set(), sort: "pct" };
// the collection's card, else the socket catalogue's (a catalogue card the collection cannot load)
const cardRec = id => ((D.coll && D.coll.cards) || []).find(x => x.id === id)
  || (((D.board && D.board.sockets) || {}).cards || []).find(x => x.id === id) || null;
// the nodes a shape covers from the open socket, by branch: {R: n, B: n, G: n, Y: n, all: n}
function reachOf(info) {
  const ch = D.chars.get(V.chr) || {};
  const s = (ch.sockets || []).find(x => x.socket === CP.sock);
  if (!CP.at || CP.at.chr !== V.chr) CP.at = { chr: V.chr, map: new Map((ch.nodes || []).filter(n => n.branch !== "S" && n.pos).map(n => [`${n.pos[0]},${n.pos[1]}`, n.branch])) };
  return reachFrom(CP.at.map, s && s.pos, info.cells);
}
function openConPick(sock) {
  CP.sock = sock;
  const cur = T.board.slots[sock];
  const info = cur ? (D.doc.connect_cards || {})[cur] : null;
  CP.lv = cur ? T.board.levels[cur] || (info && info.level) || 2 : 2;
  byId("conptitle").textContent = sock;
  byId("conq").value = "";
  drawConPick();
  byId("conpick").showModal(); byId("conq").focus();
}
function drawConPick() {
  byId("conlv").querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(+b.dataset.v === CP.lv)));
  const q = byId("conq").value.trim().toLowerCase();
  const cur = T.board.slots[CP.sock];
  const all = Object.entries((D.doc && D.doc.connect_cards) || {}).map(([id, info]) => {
    const c = cardRec(id);
    return { id, info, c, rar: String((c && c.rarity) || info.rare || "").replace(/\D/g, ""), reach: reachOf(info) };
  });
  const passOwn = r => !CP.own.size || (r.c && r.c.owned);
  const passRar = r => !CP.rar.size || CP.rar.has(r.rar);
  const passShape = r => !CP.shape.size || CP.shape.has(r.info.area);
  const passReach = r => !CP.reach.size || [...CP.reach].some(b => r.reach[b] > 0);
  const passQ = r => !q || `${r.c ? `${r.c.member} ${r.c.title || ""} ${r.c.costume_name || ""}` : ""} ${r.info.area} ${r.id}`.toLowerCase().includes(q);
  // each chip's count: the cards it would show with the other groups' filters as they are
  const count = (pred, others) => all.filter(r => others.every(f => f(r)) && pred(r)).length;
  const pm = r => (r.info.permil_levels || [])[CP.lv - 1] || r.info.permil;
  const cellsOfArea = a => all.find(r => r.info.area === a).info.cells || [];
  const areas = [...new Set(all.map(r => r.info.area))].sort(byShape(cellsOfArea));
  byId("confilt").innerHTML = `<div class="hbd-cfrow">
    ${chipGroup({ key: "own", opts: [{ v: "owned", html: "Owned", n: count(r => r.c && r.c.owned, [passRar, passShape, passReach, passQ]) }], sel: CP.own })}
    ${chipGroup({ key: "rar", opts: ["5", "4"].map(v => ({ v, html: `${v}★`, n: count(r => r.rar === v, [passOwn, passShape, passReach, passQ]) })), sel: CP.rar })}
    ${chipGroup({ key: "reach", opts: REACH.map(([b, lab]) => ({ v: b, html: `<i class="hbf-dot br-${b}" aria-hidden="true"></i>${lab}`, title: `Reaches a ${BRANCH[b].name} node from ${CP.sock}`,
      n: count(r => r.reach[b] > 0, [passOwn, passRar, passShape, passQ]) })), sel: CP.reach, cls: "reach" })}
    <div class="seg hbd-cfsort" role="group" aria-label="Order"><button type="button" data-sort="pct" aria-pressed="${CP.sort === "pct"}">Boost</button><button type="button" data-sort="reach" aria-pressed="${CP.sort === "reach"}">Nodes reached</button></div>
  </div>
  ${chipGroup({ key: "shape", opts: areas.map(a => ({ v: a, html: shapeSVG(cellsOfArea(a)), title: `${cellsOfArea(a).length} cells`,
    n: count(r => r.info.area === a, [passOwn, passRar, passReach, passQ]) })), sel: CP.shape, cls: "shapes" })}`;
  const rows = all.filter(r => passOwn(r) && passRar(r) && passShape(r) && passReach(r) && passQ(r))
    .sort((a, b) => (CP.sort === "reach" ? b.reach.all - a.reach.all : 0) || pm(b) - pm(a)
      || a.info.area.localeCompare(b.info.area) || String(a.c ? a.c.member : a.id).localeCompare(String(b.c ? b.c.member : b.id)));
  const reachHTML = r => (r.reach.all
    ? REACH.filter(([b]) => r.reach[b]).map(([b, lab]) => `<i title="${r.reach[b]} ${lab} node${r.reach[b] === 1 ? "" : "s"}"><i class="hbf-dot br-${b}" aria-hidden="true"></i>${r.reach[b]}</i>`).join("")
    : `<i class="none">No node from ${esc(CP.sock)}</i>`);
  byId("congrid").innerHTML = rows.map(r => {
    const { id, info, c } = r;
    return `<button type="button" class="hbd-contile" data-card="${esc(id)}" ${id === cur ? 'aria-current="true"' : ""} title="${esc(`${c ? `${c.member} · ${c.title || ""}` : id} · ${info.area}`)}">
      <img src="/cardart/thumb/${encodeURIComponent(id)}?w=160" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
      ${shapeSVG(info.cells || [], "shape")}
      <span><b>${esc(c ? c.title || c.costume_name || id : id)}</b><small>${esc(c ? c.member : "")}${c && !c.owned ? " · not owned" : ""}</small><span class="hbd-reach">${reachHTML(r)}</span></span>
      <em class="num">+${fmt(pm(r) / 10)}%</em></button>`;
  }).join("") || `<p class="hbd-empty">No Connect card matches.</p>`;
}
function placeCard(id) {
  const B = T.board;
  for (const [k, v] of Object.entries(B.slots)) if (v === id) delete B.slots[k];
  if (id) { B.slots[CP.sock] = id; B.levels[id] = CP.lv; unlockWithPath(CP.sock); }
  else delete B.slots[CP.sock];
  byId("conpick").close();
  changed(CP.sock);
}
byId("conq").addEventListener("input", drawConPick);
byId("confilt").addEventListener("click", e => {
  const s = e.target.closest("[data-sort]");
  if (s) { CP.sort = s.dataset.sort; drawConPick(); return; }
  const b = e.target.closest(".hbf-chip"); if (!b) return;
  toggle(CP[b.dataset.f], b.dataset.v);
  drawConPick();
});
byId("conlv").addEventListener("click", e => {
  const b = e.target.closest("button[data-v]"); if (!b) return;
  CP.lv = +b.dataset.v;
  const cur = T.board.slots[CP.sock];
  if (cur) { T.board.levels[cur] = CP.lv; changed(CP.sock); }
  drawConPick();
});
byId("congrid").addEventListener("click", e => { const b = e.target.closest("[data-card]"); if (b) placeCard(b.dataset.card); });
byId("conempty").addEventListener("click", () => placeCard(null));

const TP = { slot: 0 };
function openTeamPick(slot) {
  TP.slot = slot;
  byId("cptitle").textContent = slot === 0 ? "Leader" : `Member ${slot}`;
  byId("cq").value = "";
  drawTeamPick();
  byId("cardpick").showModal(); byId("cq").focus();
}
function drawTeamPick() {
  const q = byId("cq").value.trim().toLowerCase();
  const others = new Set(T.team.filter((id, i) => id && i > 0 && i !== TP.slot).map(id => (cardRec(id) || {}).member));
  const list = ((D.coll && D.coll.cards) || []).filter(c => c.owned && (TP.slot === 0 || !others.has(c.member))
    && (!q || `${c.member} ${c.title || ""} ${c.costume_name || ""}`.toLowerCase().includes(q)))
    .sort((a, b) => (b.rarity || 0) - (a.rarity || 0) || String(a.member).localeCompare(String(b.member)));
  byId("cgrid").innerHTML = list.slice(0, 240).map(c => `<button type="button" class="hbd-ctile" data-card="${esc(c.id)}" ${T.team[TP.slot] === c.id ? 'aria-current="true"' : ""}>
    ${window.HBCard ? window.HBCard.face(c, { role: false, w: 160 }) : ""}<b>${esc(c.title || c.costume_name || c.id)}</b><small>${esc(c.member)}</small></button>`).join("")
    || `<p class="hbd-empty">No card matches.</p>`;
}
byId("cq").addEventListener("input", drawTeamPick);
byId("cgrid").addEventListener("click", e => {
  const b = e.target.closest("[data-card]"); if (!b) return;
  while (T.team.length < 6) T.team.push(null);
  T.team[TP.slot] = b.dataset.card;
  const next = T.team.findIndex(x => !x);
  if (next >= 0) { TP.slot = next; byId("cptitle").textContent = `Member ${next}`; byId("cq").value = ""; drawTeamPick(); }
  else byId("cardpick").close();
  testPanel(); scheduleScore();
});
function pickSong() {
  openSongPicker(byId("picker"), {
    songs: D.songs, current: T.song || "@unit",
    specials: [{ key: "@unit", title: "Unit Score", sub: "No song: the deck screen", icon: "i-gauge", words: "unit score deck screen" }],
    onPick: k => { T.song = k === "@unit" ? "" : k; testPanel(); scheduleScore(); },
  });
}

function scheduleScore() {
  clearTimeout(T.timer);
  T.timer = setTimeout(score, 300);
}
async function score() {
  if (!T.on || !T.board) return;
  const B = T.board, seq = ++T.seq;
  const team = T.team.length === 6 && T.team.every(Boolean) ? T.team : [];
  const levels = {};
  for (const id of Object.values(B.slots)) if (B.levels[id]) levels[id] = B.levels[id];
  T.busy = true; testPanel();
  try {
    const r = await postJSON("/api/board-test", {
      chr: B.chr, nodes: [...B.nodes], slots: B.slots, levels, team,
      song: team.length ? T.song : "", difficulty: T.diff,
    });
    if (seq !== T.seq) return;
    T.result = r; T.error = null;
  } catch (e) {
    if (seq !== T.seq) return;
    T.result = null; T.error = e.message;
  }
  T.busy = false; testPanel();
}
const signed = (d, digits = 0) => `${d > 0 ? "+" : d < 0 ? "−" : "±"}${digits ? Math.abs(d).toFixed(digits) : fmt(Math.abs(Math.round(d)))}`;
function testPanel() {
  const host = byId("testpanel");
  if (!T.on) { host.innerHTML = ""; return; }
  const song = T.song ? (D.songs.find(s => s.music_id === T.song) || {}).title || T.song : "";
  const slots = Array.from({ length: 6 }, (_, i) => {
    const id = T.team[i], c = id ? cardRec(id) : null;
    return `<button type="button" class="hbd-tslot${id ? " has" : ""}" data-slot="${i}" title="${esc(c ? `${c.member} · ${c.title || ""}` : i ? `Member ${i}` : "Leader")}">
      ${id ? `<img src="/cardart/thumb/${encodeURIComponent(id)}?w=120" alt="" onerror="this.style.visibility='hidden'">` : ico("plus")}
      <small>${i ? esc(c ? c.member : `Member ${i}`) : "Leader"}</small></button>`;
  }).join("");
  const r = T.result;
  let body = "";
  if (T.error) body = `<p class="error">${esc(T.error)}</p>`;
  else if (r && r.real) {
    const lines = [["Unit Score", "unit_score"], ["Overall Power", "overall_power"], ["Holomem Board", "board_power"]];
    if (r.song) lines.push(["Expected", "song_est"], ["Max", "song_max"]);
    const row = ([label, k]) => {
      const a = r.real[k], b = r.test[k], d = b - a;
      return `<tr><th>${esc(label)}</th><td class="num">${fmt(Math.round(a))}</td><td class="num">${fmt(Math.round(b))}</td>
        <td class="num d${d > 0 ? " up" : d < 0 ? " down" : ""}">${signed(d)}${a ? ` <small>${signed(d / a * 100, 2)}%</small>` : ""}</td></tr>`;
    };
    const cards = r.real.cards.map((c, i) => {
      const t = r.test.cards[i], sum = o => o.performance + o.technique + o.sense;
      const d = sum(t.board) - sum(c.board);
      const tip = ["performance", "technique", "sense"].map(s => `${s}: ${fmt(c.board[s])} → ${fmt(t.board[s])}`).join("\n");
      const mine = "chr-" + c.id.split("-")[1] === T.board.chr;
      return `<li class="${mine ? "mine" : ""}" title="${esc(`${c.member}\n${tip}`)}"><img src="/cardart/thumb/${encodeURIComponent(c.id)}?w=120" alt="" onerror="this.style.visibility='hidden'">
        <b class="num">${fmt(sum(t.board))}</b><small class="num d${d > 0 ? " up" : d < 0 ? " down" : ""}">${signed(d)}</small></li>`;
    }).join("");
    const moved = (r.moved || []).map(m => `<p class="dim">${esc((cardRec(m.card) || {}).member || m.card)}'s card comes off ${esc(nameOf(m.chr))}'s ${esc(m.socket)}.</p>`).join("");
    body = `<table class="hbd-tscore"><thead><tr><th></th><th>Real</th><th>Test</th><th>Δ</th></tr></thead><tbody>${lines.map(row).join("")}</tbody></table>
      <div class="hbd-tcards"><h5>Board stats per card</h5><ul>${cards}</ul></div>${moved}`;
  } else if (!(T.team.length === 6 && T.team.every(Boolean))) body = `<p class="dim">Pick a team to score the test.</p>`;
  host.innerHTML = `<div class="hbd-thead"><h4>Test score</h4>${T.busy ? `<span class="dim">Scoring…</span>` : ""}</div>
    <div class="hbd-tteam">${slots}
      <button type="button" class="hbd-tsong" id="tsong">${song ? esc(song) : "Unit Score only"}</button>
      <div class="seg" id="tdiff" role="group" aria-label="Difficulty">${["HARD", "EXPERT"].map(d => `<button type="button" data-v="${d}" aria-pressed="${d === T.diff}" ${song ? "" : "disabled"}>${d}</button>`).join("")}</div>
    </div>${body}`;
}
byId("testpanel").addEventListener("click", e => {
  const s = e.target.closest("[data-slot]"); if (s) { openTeamPick(+s.dataset.slot); return; }
  if (e.target.closest("#tsong")) { pickSong(); return; }
  const d = e.target.closest("#tdiff button[data-v]"); if (d && !d.disabled) { T.diff = d.dataset.v; testPanel(); scheduleScore(); }
});
byId("testbtn").addEventListener("click", () => setTest(!T.on));
byId("testreset").addEventListener("click", () => { T.board = realBoard(V.chr); T.result = null; stage(); scheduleScore(); });

/* ------------------------------------------------------------------ across the account */
function idlePanel() {
  const chars = [...D.chars.values()].filter(c => (pts(c).unspent || 0) > 0)
    .sort((a, b) => pts(b).unspent - pts(a).unspent);
  const total = chars.reduce((a, c) => a + pts(c).unspent, 0);
  if (!chars.length) { byId("idle").innerHTML = `<p class="hbd-empty">Every holomem has spent all of her Pt.</p>`; return; }
  byId("idle").innerHTML = `<p class="hbd-lede"><b class="num">${fmt(total)}</b> Pt sit unspent on ${plural(chars.length, "holomem")}.
    Overall Boost to All helps every team from any board, so these points are never wasted there.</p>
    <div class="hbd-idlegrid">${chars.map(c => {
      const left = (c.nodes || []).filter(n => isGreenAll(n) && n.state !== "owned").length;
      return `<button type="button" class="hbd-idlec" data-chr="${esc(c.chr)}" title="Show ${esc(c.name)}'s board">${icon(c.chr)}
        <span><b>${esc(c.name)}</b><small>${left ? `${left} Overall Boost to All left` : "Overall Boost to All complete"}</small></span>
        <em class="num">${fmt(pts(c).unspent)}</em></button>`;
    }).join("")}</div>`;
}

// For one holomem: the nodes still needed to reach every Overall Boost to All node (union of
// the server's unlock paths) and what they cost, summed from the server's per-node costs.
function greenLeft(c) {
  const byIdN = new Map((c.nodes || []).map(n => [n.id, n]));
  const need = new Set();
  for (const n of c.nodes || []) {
    if (!isGreenAll(n) || n.state === "owned") continue;
    for (const p of n.unlock_path || [n.id]) { const m = byIdN.get(p); if (m && m.state !== "owned") need.add(p); }
  }
  const cost = { points: 0 };
  for (const id of need) for (const [k, v] of Object.entries(byIdN.get(id).cost || {})) cost[k] = (cost[k] || 0) + v;
  return { nodes: need.size, cost };
}
function greenPanel() {
  const chars = [...D.chars.values()];
  let own = 0, all = 0;
  const rows = chars.map(c => {
    const g = (c.nodes || []).filter(isGreenAll);
    const o = g.filter(n => n.state === "owned").length;
    own += o; all += g.length;
    return { c, o, n: g.length, left: greenLeft(c) };
  });
  const tot = {};
  for (const r of rows) for (const [k, v] of Object.entries(r.left.cost)) tot[k] = (tot[k] || 0) + v;
  const mats = Object.keys(tot).filter(k => k !== "points").sort(matSort).map(k => {
    const have = wallet(k), short = have != null && tot[k] > have;
    return `<span class="mat${short ? " short" : ""}"><img src="/itemicon/${esc(k)}" alt="" onerror="this.style.visibility='hidden'"><b class="num">${fmt(tot[k])}</b><small>${esc(matName(k))} · you hold ${fmt(have)}</small></span>`;
  }).join("");
  rows.sort((a, b) => b.o / (b.n || 1) - a.o / (a.n || 1) || a.c.name.localeCompare(b.c.name));
  byId("greens").innerHTML = `<p class="hbd-lede"><b class="num">${fmt(own)}</b> of ${fmt(all)} unlocked across ${plural(chars.length, "board")}.
    These help every card of every team, whoever owns the board, and they stack with no cap.</p>
    <div class="hbd-need"><small>To finish them on every board</small><div class="cost"><span class="mat pt"><b class="num">${fmt(tot.points)}</b><small>Holomem Board Pt</small></span>${mats}</div></div>
    <div class="hbd-gbars">${rows.map(r => `<button type="button" data-chr="${esc(r.c.chr)}" title="${esc(r.c.name)}: ${r.o} of ${r.n}${r.left.nodes ? ` · ${r.left.cost.points} Pt to finish` : ""}">
      <span>${esc(r.c.name)}</span><span class="bar"><i style="width:${r.n ? (r.o / r.n * 100).toFixed(1) : 0}%"></i></span><b class="num">${r.o}/${r.n}</b></button>`).join("")}</div>`;
}

function groupPanel() {
  const by = new Map();
  for (const c of D.chars.values()) {
    for (const n of c.nodes || []) {
      const grp = groupingOf(n);
      if (!grp) continue;
      const e = by.get(grp) || new Map();
      const r = e.get(c.chr) || { c, own: 0, n: 0 };
      r.n++; if (n.state === "owned") r.own++;
      e.set(c.chr, r); by.set(grp, e);
    }
  }
  const groups = [...by.entries()].map(([g, m]) => ({ g, rows: [...m.values()], own: [...m.values()].reduce((a, r) => a + r.own, 0) }))
    .sort((a, b) => b.own - a.own || a.g.localeCompare(b.g));
  byId("groupings").innerHTML = `<p class="hbd-lede">Each holomem's board has three nodes that raise All Stats for her own group. The game caps the total a card can receive from them at <b class="num">900</b>, so after two or three full chains in one group more add nothing.</p>
    <div class="hbd-grps">${groups.map(x => {
      const gen = (Object.values((window.HB_GENS || {}).by || {}).flat().find(g => g.n === x.g)) || {};
      return `<div class="hbd-grp" style="--gc:${gen.c || "var(--ink-3)"};--gc2:${gen.c2 || "var(--blk)"}"><header><i></i><b>${esc(x.g)}</b><small>${plural(x.own, "node")} unlocked</small></header>
        <div>${x.rows.sort((a, b) => b.own - a.own).map(r => `<button type="button" data-chr="${esc(r.c.chr)}" class="pip${r.own ? "" : " none"}" title="${esc(r.c.name)}: ${r.own} of ${r.n}">${icon(r.c.chr)}<span>${"●".repeat(r.own)}${"○".repeat(Math.max(0, r.n - r.own))}</span></button>`).join("")}</div></div>`;
    }).join("")}</div>`;
}

function yellowPanel() {
  const rows = [...D.chars.values()].map(c => {
    const k = { solo: [0, 0], group: [0, 0], any: [0, 0] };
    for (const n of c.nodes || []) { const t = songBonusType(n); if (t) { k[t][1]++; if (n.state === "owned") k[t][0]++; } }
    return { c, k, own: k.solo[0] + k.group[0] + k.any[0] };
  }).filter(r => r.own).sort((a, b) => b.own - a.own);
  byId("yellows").innerHTML = `<p class="hbd-lede">A singer's own board raises the score of the songs she sings, in any team, whether she is in it or not. The game caps it at <b class="num">+10%</b> per song, summed over the song's singers.</p>
    ${rows.length ? `<div class="hbd-ylist">${rows.map(r => `<button type="button" data-chr="${esc(r.c.chr)}">${icon(r.c.chr)}<b>${esc(r.c.name)}</b>
      <span>${["solo", "group", "any"].filter(t => r.k[t][1]).map(t => `<em title="${t === "any" ? "Songs by the whole cast" : t === "solo" ? "Solo songs" : "Unit songs"}">${t === "any" ? "All songs" : t === "solo" ? "Solo" : "Unit"} <b class="num">${r.k[t][0]}/${r.k[t][1]}</b></em>`).join("")}</span></button>`).join("")}</div>`
    : `<p class="hbd-empty">No holomem has a per-song score bonus node yet.</p>`}`;
}

/* ------------------------------------------------------------------ boot */
// `again`: read again with the page open; the board shown, a test and what is typed stay
async function load(again) {
  try {
    const [board, res, coll, songs] = await Promise.all([
      getJSON("/api/board"), getJSON("/api/resources").catch(() => null),
      getJSON("/api/collection").catch(() => null), getJSON("/api/songs").catch(() => null),
    ]);
    if (!board.available) throw new Error(board.reason || "The board data is not on disk.");
    D.board = board; D.res = res && res.available !== false ? res : null; D.coll = coll;
    D.songs = (songs && songs.songs) || [];
    const state = {};
    for (const [chr, c] of Object.entries(board.characters || {})) state[chr] = { nodes: c.nodes || [], slots: c.slots || {} };
    D.doc = await postJSON("/api/board-doc", { board_state: state, cards: [], basis: "account" });
    const was = T.on && T.board ? realBoard(T.board.chr) : null;
    for (const c of D.doc.characters || []) D.chars.set(c.chr, c);
    if (was) rebase(T.board, was);
  } catch (e) {
    if (again) { window.HBShell.again(); toast(e.message); return; }
    byId("chips").innerHTML = "";
    byId("body").innerHTML = `<div class="error" style="margin-top:32px"><b>The boards could not be loaded.</b> ${esc(e.message)}</div>`;
    return;
  }
  hero();
  if (!D.chars.has(V.chr)) {
    const first = [...D.chars.values()].sort((a, b) => (pts(b).spent_on_owned || 0) - (pts(a).spent_on_owned || 0))[0];
    V.chr = first && first.chr;
  }
  const q = again ? null : new URLSearchParams(location.search).get("chr");
  if (q && D.chars.has(q)) V.chr = q;
  byId("sort").querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === V.sort)));
  if (V.sort === "plan") V.sort = "unspent";
  roster(); stage();
  idlePanel(); greenPanel(); groupPanel(); yellowPanel();
  // a test is scored against the real board, which is another one now
  if (again && T.on) scheduleScore();
}

byId("roster").addEventListener("click", e => { const b = e.target.closest("[data-chr]"); if (b) show(b.dataset.chr); });
byId("find").addEventListener("input", e => { V.find = e.target.value; roster(); });
byId("sort").addEventListener("click", e => {
  const b = e.target.closest("button[data-v]"); if (!b || b.disabled) return;
  V.sort = b.dataset.v; remember();
  byId("sort").querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
  roster();
});
document.querySelector(".hbd-acct").addEventListener("click", e => {
  const b = e.target.closest("[data-chr]"); if (b) show(b.dataset.chr, "now", true);
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && V.pinned) pin(null);
});
// the Connect strip and the range list drive the board too
byId("sockets").addEventListener("mouseover", e => {
  const t = e.target.closest("[data-socket]");
  if (!t || V.pinned) return;
  nodeInfo(t.dataset.socket); focusConnect(V.svg, t.dataset.socket);
});
byId("sockets").addEventListener("mouseleave", () => { if (!V.pinned) { nodeInfo(null); focusConnect(V.svg, null); } });
byId("sockets").addEventListener("click", e => {
  const t = e.target.closest("[data-socket]"); if (!t) return;
  if (T.on) { openConPick(t.dataset.socket); return; }
  pin(V.pinned === t.dataset.socket ? null : t.dataset.socket); reveal(V.svg, t.dataset.socket);
});
byId("nodeinfo").addEventListener("click", e => {
  const t = e.target.closest("[data-goto]"); if (!t) return;
  pin(t.dataset.goto); reveal(V.svg, t.dataset.goto);
});
// zoom: wheel / pinch / drag / double-click / keys live in hbd-draw.js; the bar and full screen here
initPanZoom(byId("canvas"), z => { byId("zoomlvl").textContent = `${Math.round(z * 100)}%`; });
document.querySelector(".hbd-zoombar").addEventListener("click", e => {
  const b = e.target.closest("[data-zoom]"); if (!b) return;
  const k = b.dataset.zoom;
  if (k === "in") zoomBy(1.3);
  else if (k === "out") zoomBy(1 / 1.3);
  else if (k === "fit") fit();
  else if (k === "full") toggleFull();
});
function toggleFull() {
  const vp = byId("viewport");
  if (document.fullscreenElement) document.exitFullscreen();
  else if (vp.requestFullscreen) vp.requestFullscreen().then(() => byId("canvas").focus()).catch(() => toast("Full screen is not available here."));
}
byId("canvas").addEventListener("keydown", e => { if ((e.key === "f" || e.key === "F") && !e.ctrlKey && !e.metaKey) toggleFull(); });
document.querySelectorAll("dialog").forEach(d => d.addEventListener("click", e => {
  if (e.target === d || e.target.closest("[data-close]")) d.close();
}));
window.addEventListener("error", e => toast(`Page error: ${e.message}`));
// the account was read again outside this page (hb-shell.js)
document.addEventListener("hb:data", e => { if (D.doc) { e.preventDefault(); load(true); } });
load();
