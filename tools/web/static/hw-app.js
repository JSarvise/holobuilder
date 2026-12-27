// Holowork page: each slot's offer, the works running with a live countdown, the finished ones
// to collect, and for each free slot its lineup and whether to start now or wait. Everything
// comes from GET /api/holowork; this file lays it out, ticks the countdowns and keeps the
// cube priority, the Protect choices and the achievement steps' order in localStorage.

import { badge } from "/hb-grade.js";
import { runRefresh, waitRefresh, refreshRunning, isRefreshing } from "/hb-refresh.js";

const $ = s => document.querySelector(s);
const QUOTE = String.fromCharCode(34);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", [QUOTE]: "&quot;" };
const ESC_RE = new RegExp("[&<>" + QUOTE + "]", "g");
const esc = s => String(s ?? "").replace(ESC_RE, c => ESC[c]);
const F = window.HBFmt;
const KEY = "hb.holowork";

const COLOURS = {
  green: { name: "Green", ink: "var(--br-support1)", item: "item-skill_tree_allmember-1" },
  yellow: { name: "Yellow", ink: "var(--br-support2)", item: "item-skill_tree_content-1" },
  red: { name: "Red", ink: "var(--br-leader)", item: "item-skill_tree_leader-1" },
  blue: { name: "Blue", ink: "var(--br-member)", item: "item-skill_tree_card-1" },
};
const ORDER = Object.keys(COLOURS);
// The objective the server weighs: the cube colours in the player's order, each place worth
// twice the next. A colour switched off is worth nothing. The ratio inside a slot's pair (Green
// against Yellow, Red against Blue) is what turns its advice from Start now to Wait.
const LADDER = [8, 4, 2, 1];
const colourName = c => COLOURS[c]?.name || c;

// The Holowork node categories, in the game's order, and the reward items each one raises
const CATS = ["cube", "lesson", "training"];
const CAT_NAME = { cube: "Cube", lesson: "Lesson Pt", training: "Training" };
function catsOf(list) {
  const got = CATS.filter(c => Array.isArray(list) && list.includes(c));
  return got.length ? got : ["cube"];
}
function itemCategory(item) {
  if (item.startsWith("item-skill_tree_")) return "cube";
  if (item.startsWith("item-card_level_up")) return "lesson";
  if (item.startsWith("item-card_limit_break")) return "training";
  return null;
}
const STATUS = {
  free: "Free",
  working: "Working",
  finished: "Finished",
  stale: "Offer changed",
  unknown: "Unknown offer",
};

function load() {
  try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch { return {}; }
}
// The objective the page stored before the priority list: one colour goes first, the others
// after it in the usual order; a mix is its colours by weight, a weight of 0 switched off.
function fromObjective(obj, mix) {
  if (COLOURS[obj]) return { order: [obj, ...ORDER.filter(c => c !== obj)], off: [] };
  const w = c => Number(mix?.[c]) || 0;
  const order = [...ORDER].sort((a, b) => w(b) - w(a));
  const off = order.filter(c => w(c) <= 0);
  return off.length === ORDER.length ? { order: ORDER, off: ORDER.slice(1) } : { order, off };
}
const stored = load();
const SORTS = ["rate", "prize", "near"];
const prefs = Object.assign({ order: ORDER, off: [], scope: ["cube"], buy: false, sort: "rate" },
  !stored.order && stored.obj ? fromObjective(stored.obj, stored.mix) : {}, stored);
delete prefs.obj; delete prefs.mix; delete prefs.allSteps;
if (!SORTS.includes(prefs.sort)) prefs.sort = "rate";
// every colour once, the ones switched on first, at least one on
prefs.order = [...new Set([...(Array.isArray(prefs.order) ? prefs.order : []), ...ORDER])].filter(c => COLOURS[c]);
prefs.off = prefs.order.filter(c => (prefs.off || []).includes(c));
if (prefs.off.length === ORDER.length) prefs.off.shift();
prefs.order = [...prefs.order.filter(c => !prefs.off.includes(c)), ...prefs.off];
prefs.scope = catsOf(prefs.scope);
const save = () => localStorage.setItem(KEY, JSON.stringify(prefs));
const switchedOn = () => prefs.order.filter(c => !prefs.off.includes(c));

function objective() {
  return switchedOn().map((c, i) => `${c}:${LADDER[i]}`).join(",");
}

function img(src, cls) {
  return `<img class="${cls}" src="${src}" alt="" loading="lazy" data-miss="1">`;
}
function wireMisses(root) {
  root.querySelectorAll("img[data-miss]").forEach(im => im.addEventListener("error", () => {
    const span = document.createElement("span");
    span.className = im.className + " hw-miss";
    im.replaceWith(span);
  }, { once: true }));
}

const at = ms => `${F.time(new Date(ms))}`;
let lastChange = Date.now(), nextChange = null;
const until = ms => F.dur(Math.max(0, (ms - Date.now()) / 1000));
// "2:05:09" to the end of a work, from the clock of this PC
function left(ms) {
  const s = Math.max(0, Math.ceil((ms - Date.now()) / 1000));
  const p2 = n => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${p2(Math.floor(s / 60) % 60)}:${p2(s % 60)}`;
}
function tick() {
  const nx = $("#hwnext");
  if (nx && nextChange) nx.textContent = until(nextChange);
  document.querySelectorAll("[data-hours]").forEach(el => {
    const t = at(Date.now() + Number(el.dataset.hours) * 3600000);
    if (el.textContent !== t) el.textContent = t;
  });
  document.querySelectorAll("[data-end]").forEach(el => {
    const end = Number(el.dataset.end);
    if (Date.now() < end) { el.querySelector(".hw-left").textContent = left(end); return; }
    // ended: it waits to be collected until the next answer says so
    el.className = "hw-st finished"; el.removeAttribute("data-end");
    el.textContent = STATUS.finished;
  });
}
setInterval(tick, 1000);

// The game's pictures show once they load (a refresh extracts them): the power's icon is the
// Holowork icon, and an offer's stars are Holowork's own star. Until then the power stands alone
// and the stars are a text "★N".
function whenLoaded(src, cls) {
  if (typeof Image === "undefined") return;
  const probe = new Image();
  probe.onload = () => document.body.classList.add(cls);
  probe.src = src;
}
whenLoaded("/ui/nav/ui_999_ico_work.png", "hw-icon");
whenLoaded("/ui/work/ui_900_img_star.png", "hw-star");

// The game's offer board (dumps/work_art): its header strip behind the title and its background,
// dimmed, behind the offers. Each shows once its picture loads; without them the page is plain.
const boardShown = new Set();
function boardArt(art) {
  if (!art || typeof Image === "undefined") return;
  for (const [key, file] of [["head", art.head], ["bg", art.bg]]) {
    const url = `/workart/${encodeURIComponent(file || "")}`;
    if (!file || boardShown.has(url)) continue;
    boardShown.add(url);
    const probe = new Image();
    probe.onload = () => {
      document.body.style.setProperty(`--hw-${key}`, `url("${url}")`);
      document.body.classList.add(`hw-${key}`);
    };
    probe.src = url;
  }
}

const pct = permil => F.num(permil / 10, { d: permil % 10 ? 1 : 0 });

// A member is the card the game puts in the slot, drawn as the game's square card (art, element,
// unit, Bloom, Lv); under it its power ("≈" when estimated without the boards' file), Prime and
// its Holowork nodes' bonus on what the offer pays. Its title and holomem are in the tooltip.
function member(m) {
  const tags = [
    m.prime ? `<i class="hw-tag p" title="Prime Member">Prime</i>` : "",
    m.node_permil ? `<i class="hw-tag b" title="Holowork nodes">+${pct(m.node_permil)} %</i>` : "",
  ].join("");
  const name = m.title ? `${m.title} · ${m.name}` : m.name;
  const card = window.HBCard
    ? window.HBCard.face({ id: m.card_id, member: m.name, type: m.type, rarity: m.rarity, level: m.level, bloom: m.bloom },
      { role: false, square: true, w: 200 })
    : img(`/chricon/${encodeURIComponent(m.chr)}`, "hw-face");
  return `<div class="hw-mem${m.prime ? " hw-prime" : ""}" title="${esc(name)}">
    ${card}
    <span class="hw-pw">${m.power == null ? "—" : `${m.estimated ? "≈" : ""}${F.num(m.power)}`}</span>
    <span class="hw-tags">${tags}</span></div>`;
}

function team(list) {
  const cells = list.map(member);
  while (cells.length < 5) cells.push(`<div class="hw-mem hw-vacant"><span class="hw-slotbox"></span></div>`);
  return `<div class="hw-team">${cells.join("")}</div>`;
}

// an item's picture; Fishing's bait has its own, from the refresh's work_art step
const itemIcon = item => item.startsWith("park_fishing_bait-")
  ? `/workart/${encodeURIComponent(item.replace("park_fishing_", ""))}.webp`
  : `/itemicon/${encodeURIComponent(item)}`;

function rewards(list) {
  return `<div class="hw-rew">${list.filter(r => r.quantity > 0).map(r =>
    `<span class="hw-rw" title="${esc(r.name)}">${img(itemIcon(r.item), "")}${r.low ? `${F.num(r.low)}–` : ""}${F.num(r.quantity)}<span>${esc(r.name)}</span></span>`).join("")}</div>`;
}

// Start now, or wait for the colour the priority prefers; how far it looked is in the tooltip
function choice(c) {
  if (!c) return "";
  const why = c.until_ms == null ? ""
    : ` title="Weighed to ${at(c.until_ms)}: the next offers at ${at(c.next_change_ms)}, then ${F.num(c.hours, { d: 0 })} h of work."`;
  if (c.advice !== "wait") return `<div class="hw-choice start"${why}><b>Start now</b></div>`;
  const col = COLOURS[c.other_colour];
  return `<div class="hw-choice wait"${why}><b>${col ? `<i class="sw" style="--c:${col.ink}"></i>` : ""}Wait for ${esc(colourName(c.other_colour))}</b>
    <span>New offers at ${at(c.next_change_ms)}</span></div>`;
}

// the recommended lineup's Holowork nodes: the Protect dialog, on what the slot pays
function teamProtect(s) {
  const list = (s.team || []).map(m => holomem(m.chr)).filter(Boolean);
  if (!list.length) return "";
  const n = holoworkTargets(list).length;
  return `<div class="hw-tp"><button type="button" class="hw-prot${n ? " on" : ""}" data-protect-slot="${s.slot}"
    aria-haspopup="dialog">${n ? `Team targets · ${n}` : "Protect team"}</button></div>`;
}

function status(s) {
  if (s.status === "working" && s.end_ms) {
    return `<span class="hw-st working" data-end="${s.end_ms}" title="Ends at ${at(s.end_ms)}">Working<span class="hw-left">${left(s.end_ms)}</span></span>`;
  }
  return `<span class="hw-st ${s.status}">${STATUS[s.status] || s.status}</span>`;
}

function slotCard(s) {
  const o = s.offer || {};
  const col = COLOURS[o.colour];
  const stars = o.stars ? `<span class="hw-stars" title="${o.stars} stars"><b>★${o.stars}</b>${"<i></i>".repeat(o.stars)}</span>` : "";
  const hours = o.hours ? `<span class="hw-hrs">${F.num(o.hours, { d: o.hours % 1 ? 1 : 0 })} h</span>` : "";
  // the game's cover of the work, its stars and duration drawn on it; without the picture the
  // header carries them, and the work's icon shows beside its name once it loads
  const asset = o.asset ? encodeURIComponent(o.asset) : "";
  const cover = asset ? `<div class="hw-cover"><img src="/workart/${asset}.webp" alt=""
    onload="this.closest('.hw-slot').classList.add('has-cover')" onerror="this.parentNode.remove()">${stars}${hours}</div>` : "";
  const icon = asset ? `<img class="hw-wi" src="/workart/${asset}_icon.webp?w=64" alt="" onerror="this.remove()">` : "";
  const head = `${cover}<div class="dlg-h"${col ? ` style="--c:${col.ink}"` : ""}>
    <h2>${icon}${esc(s.name)}</h2>
    ${stars}
    ${col ? `<span class="hw-col"><i class="sw" style="--c:${col.ink}"></i>${col.name}</span>` : ""}
    ${hours}
    ${status(s)}</div>`;
  let body = "";
  if (s.status === "stale") {
    body = `<p class="hw-note">The game has a new offer here since ${at(lastChange)}. Open Holowork in the game, then Refresh.</p>`;
  } else if (s.status === "unknown") {
    body = `<p class="hw-note">Not in the local master data: no forecast.</p>`;
  } else {
    // what the server could work out, then what it could not and why
    const plannedFor = s.planned_for ? `<small>Lineup kept for ${esc(COLOURS[s.planned_for]?.name || s.planned_for)}</small>` : "";
    const next = s.next_rank ? `<small>${badge(s.next_rank.rank, { size: 22 })} at ${F.num(s.next_rank.power)}</small>` : "";
    const group = o.group_name || o.group;
    const prime = group && o.bonus_permil
      ? `<p class="hw-group"><i class="hw-tag p">Prime Members</i>${esc(group)} · +${pct(o.bonus_permil)} % power${
        (o.prime || []).map(p => img(`/chricon/${encodeURIComponent(p.chr)}`, "hw-pf").replace("<img ", `<img title="${esc(p.name)}" `)).join("")}</p>` : "";
    const members = s.team || [];
    const est = Boolean(s.power_estimated);
    body = `${prime}${members.length || !s.missing ? team(members) : ""}
      ${s.rank ? `<div class="hw-sum">${badge(s.rank, { size: 44, title: `${est ? "Estimated rank" : "Rank"} ${s.rank}` })}<span class="hw-pwi" title="${est ? "Estimated total power" : "Total power"}"></span><span class="hw-v">${est ? "≈" : ""}${F.num(s.power)}</span>${next}${plannedFor}</div>` : ""}
      ${s.rewards ? rewards(s.rewards) : ""}
      ${s.missing ? `<p class="hw-note">${esc(s.missing)}</p>` : ""}
      ${s.status === "finished" ? `<p class="hw-note">Collect it in the game, then Refresh.</p>` : ""}
      ${s.status === "free" ? teamProtect(s) : ""}
      ${s.status === "free" ? choice(s.choice) : ""}`;
  }
  return `<section class="dlg hw-slot" id="hw-slot-${s.slot}" style="${col ? `--c:${col.ink}` : ""}">${head}<div class="dlg-b">${body}</div></section>`;
}

// Holowork nodes: who holds a bonus and how far it is from the most a holomem can hold, and
// Protect: those nodes go to the Optimizer's own secondary targets (its stored "hb.optimizer"),
// "keep" for the ones held, so a plan never resets them, and "buy" for the missing ones when
// asked; a socket whose Connect card raises a held one is kept with its card ({chr, socket}).
// The Optimizer reads that list as if they had been picked on its board.
const OPT = "hb.optimizer";
let boardNodes = null, lastDoc = null;
function optTargets() {
  try {
    const t = (JSON.parse(localStorage.getItem(OPT)) || {}).targets;
    return Array.isArray(t) ? t : [];
  } catch { return []; }
}
// the Optimizer's stored state when it reads as an object (an absent key reads as empty), else null
function optState() {
  const raw = localStorage.getItem(OPT);
  if (raw === null) return {};
  try {
    const o = JSON.parse(raw);
    return o && typeof o === "object" && !Array.isArray(o) ? o : null;
  } catch { return null; }
}
function setOptTargets(targets) {
  let o = {};
  try { o = JSON.parse(localStorage.getItem(OPT)) || {}; } catch { o = {}; }
  o.targets = targets;
  localStorage.setItem(OPT, JSON.stringify(o));
}
const isWorkNode = node => !!(boardNodes && boardNodes.nodes[node]);
// a target's place on the board: a node, or a socket (S-...) whose card it keeps
const placeOf = t => t.socket || t.node;
const keyOf = t => `${t.chr}/${placeOf(t)}`;
// a socket whose card raises one of the holomem's Holowork nodes
const isWorkSocket = t => !!(t.socket && holomem(t.chr)?.sockets?.[t.socket]);
const isWorkTarget = t => isWorkNode(t.node) || isWorkSocket(t);
const categoryOf = node => boardNodes?.nodes[node]?.category;
const holomem = chr => (boardNodes?.holomems || []).find(h => h.chr === chr);
const paidCategory = s => (s.offer?.rewards || s.rewards || []).map(r => itemCategory(r.item)).find(Boolean) || null;
const MODE_NAME = { keep: "Keep only", buy: "Buy if possible" };
const holoworkTargets = list => optTargets().filter(t => isWorkTarget(t) && list.some(h => h.chr === t.chr));

// The Protect dialog edits the Optimizer's Secondary targets for some holomems and node
// categories. Protect writes "keep" on each node they hold and, with Buy if possible, "buy" on
// each one they lack, and "keep" on each socket whose card raises a node they hold; Remove takes
// every target of theirs on those nodes and sockets away, the ones set by hand included. The table lists each node it changes before Save, and Save changes only what
// it lists: when the targets change under an open table, it is drawn again and asks for another
// Save. Undo puts the stored targets back byte for byte, unless something else changed them since.
let edit = null;
function changes(e) {
  const now = new Map(optTargets().map(t => [keyOf(t), t.mode]));
  const out = [];
  for (const h of e.list) {
    for (const node of [...h.nodes, ...h.missing]) {
      if (!e.scope.includes(categoryOf(node))) continue;
      const was = now.get(`${h.chr}/${node}`);
      if (e.act === "remove") {
        if (was) out.push({ chr: h.chr, node, mode: was, was });
        continue;
      }
      const mode = h.nodes.includes(node) ? "keep" : prefs.buy ? "buy" : null;
      if (mode && mode !== was) out.push({ chr: h.chr, node, mode, was });
    }
    for (const [socket, nodes] of Object.entries(h.sockets || {})) {
      if (!nodes.some(n => e.scope.includes(categoryOf(n)))) continue;
      const was = now.get(`${h.chr}/${socket}`);
      // Remove leaves a socket that still raises a node kept outside the kinds removed
      const stays = nodes.some(n => !e.scope.includes(categoryOf(n)) && now.has(`${h.chr}/${n}`));
      if (e.act === "remove" ? was && !stays : was !== "keep") out.push({ chr: h.chr, socket, mode: "keep", was });
    }
  }
  return out;
}
function openProtect(list, title, scope) {
  if (!list.length) return;
  edit = { list, title, scope, act: "protect", saved: false };
  paintEdit();
  $("#hwprot").showModal?.();
}
function paintEdit() {
  const e = edit;
  if (!e) return;
  $("#hwpt").textContent = e.title;
  $("#hwpopts").hidden = e.saved;
  document.querySelectorAll("#pact button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.act === e.act)));
  document.querySelectorAll("#pscope button").forEach(b => b.setAttribute("aria-pressed", String(e.scope.includes(b.dataset.cat))));
  document.querySelectorAll("#pmode button").forEach(b => b.setAttribute("aria-pressed", String((b.dataset.buy === "1") === !!prefs.buy)));
  $("#pmodew").hidden = e.act === "remove";
  const list = e.saved ? e.done : changes(e);
  if (!e.saved) e.shown = JSON.stringify(list);
  const names = new Map(e.list.map(h => [h.chr, h.name]));
  const rows = [...new Set(list.map(c => c.chr))].map(chr => {
    const cell = mode => list.filter(c => c.chr === chr && c.mode === mode).map(c =>
      `<span>${esc(placeOf(c))}${c.was && c.was !== c.mode ? `<small>was ${MODE_NAME[c.was]}</small>` : ""}</span>`).join("") || "—";
    return `<tr><th scope="row">${esc(names.get(chr))}</th><td>${cell("keep")}</td><td>${cell("buy")}</td></tr>`;
  }).join("");
  const verb = e.act === "remove" ? (e.saved ? "Removed from" : "Removes from") : (e.saved ? "Saved to" : "Adds to");
  $("#hwpprev").innerHTML = list.length ? `<table class="hw-ptab"><caption>${verb} Secondary targets · ${list.length}</caption>
    <thead><tr><th>Holomem</th><th>${MODE_NAME.keep}</th><th>${MODE_NAME.buy}</th></tr></thead><tbody>${rows}</tbody></table>` : "";
  if (!e.saved) $("#hwpmsg").textContent = list.length ? "" : e.act === "remove" ? "No target to remove." : "Nothing new to save.";
  const go = $("#hwpsave");
  go.textContent = e.saved ? "Undo" : e.act === "remove" ? "Remove" : "Save";
  go.disabled = !e.saved && !list.length;
  $("#hwpcancel").textContent = e.saved ? "Done" : "Cancel";
}
function saveEdit() {
  const e = edit;
  if (!e) return;
  if (e.saved) {
    // Undo, only over the very targets Save left
    if (localStorage.getItem(OPT) !== e.after) {
      $("#hwpmsg").textContent = "The targets changed since: Undo is not possible.";
      $("#hwpsave").disabled = true;
      return;
    }
    if (e.before === null) localStorage.removeItem(OPT);
    else localStorage.setItem(OPT, e.before);
    closeEdit();
    repaintProtect();
    return;
  }
  const list = changes(e);
  if (JSON.stringify(list) !== e.shown) {
    // the targets changed since the table was drawn: show what Save would do now
    paintEdit();
    $("#hwpmsg").textContent = "The targets changed since: check the list and save again.";
    return;
  }
  if (!list.length) return;
  if (!optState()) {
    // Save never replaces settings it cannot read
    $("#hwpmsg").textContent = "The Optimizer's saved settings are unreadable: nothing was saved. Open the Optimizer to reset them.";
    return;
  }
  const keys = new Set(list.map(keyOf));
  e.before = localStorage.getItem(OPT);
  setOptTargets([...optTargets().filter(t => !keys.has(keyOf(t))),
    ...(e.act === "remove" ? [] : list.map(({ chr, node, socket, mode }) => socket ? { chr, socket, mode } : { chr, node, mode }))]);
  e.after = localStorage.getItem(OPT);
  e.saved = true; e.done = list;
  $("#hwpmsg").textContent = "Saved.";
  paintEdit();
  repaintProtect();
}
function closeEdit() {
  edit = null;
  $("#hwprot").close?.();
}

// A holomem's nodes of one category, one dot each: filled when owned, hollow when missing,
// ringed when a Secondary target (dashed: Buy if possible). The bonus counts the Connect of the
// holomem's sockets (`h.connect`), so it can pass the nodes' own maximum: full means every node
// is owned.
function nodeDots(h, cat, t) {
  const top = boardNodes.max[cat];
  if (!top) return "";
  const v = h.bonus[cat] || 0;
  const ids = Object.keys(boardNodes.nodes).filter(n => boardNodes.nodes[n].category === cat).sort();
  const dots = ids.map(n => {
    const owned = h.nodes.includes(n);
    const tg = t.find(x => x.chr === h.chr && x.node === n);
    const up = h.connect?.[n] ? ` · Connect +${pct(h.connect[n])} %` : "";
    const tip = `${n} +${pct(boardNodes.nodes[n].permil)} %${up} · ${owned ? "owned" : "missing"}${tg ? ` · ${MODE_NAME[tg.mode] || tg.mode}` : ""}`;
    return `<i class="${owned ? "o" : "m"}${tg ? ` t ${tg.mode}` : ""}" title="${tip}"></i>`;
  }).join("");
  const full = ids.every(n => h.nodes.includes(n));
  return `<span class="hw-mt${full ? " full" : ""}" title="${CAT_NAME[cat]}: +${pct(v)} %${h.connect ? " with Connect" : ""} · nodes up to +${pct(top)} %">
    <b>${CAT_NAME[cat]}</b><em>+${pct(v)} %</em><span class="hw-dots">${dots}</span></span>`;
}
function boardSection() {
  const bn = boardNodes;
  $("#nsec").hidden = !bn;
  if (!bn) { $("#ns").innerHTML = ""; return; }
  const t = optTargets();
  const list = bn.holomems.filter(h => h.nodes.length || t.some(x => x.chr === h.chr && isWorkTarget(x)));
  const none = bn.holomems.length - list.length;
  $("#ns").innerHTML = list.map(h => {
    const n = t.filter(x => x.chr === h.chr && isWorkTarget(x)).length;
    return `<div class="hw-ns-row">${img(`/chricon/${encodeURIComponent(h.chr)}`, "")}
      <b title="${esc(h.name)}">${esc(h.name)}</b>${CATS.map(c => nodeDots(h, c, t)).join("")}
      <button type="button" class="hw-prot${n ? " on" : ""}" data-protect="${esc(h.chr)}" aria-haspopup="dialog">${n ? `Targets · ${n}` : "Protect"}</button></div>`;
  }).join("") + (none ? `<p class="hw-note">${none} holomems hold no Holowork node.</p>` : "");
  wireMisses($("#ns"));
}

// Achievement steps: each owned holomem's next "finish N works" prize, all of them, in the order
// chosen: prize per work still missing, whole prize, or fewest works to go.
const prizeOf = m => m.rewards.reduce((a, r) => a + r.quantity, 0);
const STEP_KEY = {
  rate: m => prizeOf(m) / Math.max(1, m.remaining),
  prize: m => prizeOf(m),
  near: m => -m.remaining,
};
function milestones(doc) {
  const all = doc.achievements || doc.milestones || [];
  const key = STEP_KEY[prefs.sort];
  const list = [...all].sort((a, b) => key(b) - key(a) || a.remaining - b.remaining || String(a.name).localeCompare(String(b.name)));
  const slotName = n => (doc.slots || []).find(s => s.slot === n)?.name || `slot ${n}`;
  $("#msec").hidden = !list.length;
  $("#ms").innerHTML = list.map(m => {
    const prize = m.rewards.map(r => `<span class="hw-rw" title="${esc(r.name)}">${img(itemIcon(r.item), "")}${F.num(r.quantity)}</span>`).join("");
    const where = m.slot ? `<a class="hw-tag in" href="#hw-slot-${m.slot}">In ${esc(slotName(m.slot))}</a>` : m.working ? `<i class="hw-tag">Working</i>` : "";
    return `<div class="hw-ms-row">${img(`/chricon/${encodeURIComponent(m.chr)}`, "")}
      <div><b title="${esc(m.name)}">${esc(m.name)}</b>${where}
        <span class="hw-bar" title="${m.progress} / ${m.threshold} works"><i style="--p:${Math.min(1, m.progress / Math.max(1, m.threshold))}"></i></span>
        <span>${m.progress} / ${m.threshold} · ${m.remaining} to go</span></div>${prize}</div>`;
  }).join("");
  document.querySelectorAll("#mssort button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.sort === prefs.sort)));
  wireMisses($("#ms"));
}

// The summary under the title: when the offers change, then each slot in the game's order with
// what to do there, until when, and everything it pays, the offer's own colour first. A waiting
// slot names the colour to wait for and when the next offers come, never what the skipped offer
// would have paid.
function slotRewards(s) {
  const own = COLOURS[s.offer?.colour]?.item;
  const paid = (s.rewards || []).filter(r => r.quantity > 0);
  return own ? [...paid.filter(r => r.item === own), ...paid.filter(r => r.item !== own)] : paid;
}
function tile(s) {
  const c = s.choice;
  let cls = "", act = STATUS[s.status] || s.status, when = "";
  let prizes = slotRewards(s).map(r => `<i title="${esc(r.name || r.item)}">${img(itemIcon(r.item), "hw-prize")}${F.num(r.quantity)}</i>`);
  if (s.status === "free" && c?.advice === "wait") {
    const col = COLOURS[c.other_colour];
    cls = "wait"; act = `Wait for ${esc(colourName(c.other_colour))}`;
    when = `New offers at ${at(c.next_change_ms)}`;
    prizes = col ? [`<i>${img(itemIcon(col.item), "hw-prize")}</i>`] : [];
  } else if (s.status === "free" && c) {
    cls = "start"; act = "Start now";
    if (s.offer?.hours) when = `ends <time data-hours="${s.offer.hours}">${at(Date.now() + s.offer.hours * 3600000)}</time>`;
  } else if (s.status === "working" && s.end_ms) {
    cls = "work"; when = `ends ${at(s.end_ms)}`;
  } else if (s.status === "finished") {
    cls = "done"; act = "Collect";
  }
  return `<a class="hw-link ${cls}" href="#hw-slot-${s.slot}">
    <strong>${esc(s.name)}</strong><b>${act}</b><span>${when}</span>
    ${prizes.length ? `<em>${prizes.join("")}</em>` : ""}</a>`;
}
function nowLine(doc) {
  const slots = [...(doc.slots || [])].sort((a, b) => a.slot - b.slot);
  return `<div class="hw-clock"><span>Next offers</span><b>${at(doc.next_change_ms)}</b>
    <span>in <b id="hwnext">${until(doc.next_change_ms)}</b></span></div>${slots.map(tile).join("")}`;
}

// Only the last request paints: an older answer that arrives after it is dropped. The page asks
// again when it is shown again, and at the next offer change or end of a work.
let asked = 0, again = null;
function askAgainAt(doc) {
  clearTimeout(again);
  const ends = (doc.slots || []).map(s => s.end_ms).filter(ms => ms && ms > Date.now());
  const at = Math.min(doc.next_change_ms || Infinity, ...ends);
  if (Number.isFinite(at)) again = setTimeout(refresh, Math.min(at - Date.now() + 1000, 2 ** 31 - 1));
}

async function refresh() {
  const mine = ++asked;
  const q = new URLSearchParams({ objective: objective() });
  let doc;
  try {
    const r = await fetch(`/api/holowork?${q}`);
    doc = await r.json();
  } catch (e) {
    doc = { available: false, reason: "Could not reach the server." };
  }
  if (mine !== asked) return;
  const empty = $("#empty");
  if (!doc.available) {
    empty.hidden = false; empty.textContent = doc.reason || "No Holowork data yet: run Refresh.";
    $("#slots").innerHTML = ""; $("#msec").hidden = true; $("#nsec").hidden = true; lastDoc = null;
    $("#hwmeta").innerHTML = "<span>No data</span>";
    $("#hwnow").innerHTML = ""; nextChange = null;
    return;
  }
  const notes = [doc.solver, ...(doc.missing || [])].filter(Boolean);
  empty.hidden = !notes.length; empty.textContent = notes.join(" ");
  askAgainAt(doc);
  const read = doc.captured_at ? F.toDate(doc.captured_at) : null;
  $("#hwmeta").innerHTML = [
    read ? `<span>Read <b>${F.ago(read)}</b></span>` : "",
    `<span>${doc.offers_logged} offers logged</span>`,
  ].join("");
  lastChange = doc.last_change_ms || lastChange;
  nextChange = doc.next_change_ms || null;
  $("#hwnow").innerHTML = nowLine(doc);
  wireMisses($("#hwnow"));
  boardArt(doc.board_art);
  lastDoc = doc;
  boardNodes = doc.board_nodes || null;
  $("#slots").innerHTML = doc.slots.map(slotCard).join("");
  wireMisses($("#slots"));
  boardSection();
  milestones(doc);
}

// The cube priority: the colours in order, each a chip with the game's cube. A click switches a
// colour off or back on (at the end of the order); dragging, or the arrow keys, reorders.
function paintPriority() {
  const on = switchedOn();
  $("#prio").innerHTML = prefs.order.map(c => {
    const i = on.indexOf(c);
    return `<button type="button" class="hw-pc${i < 0 ? " off" : ""}" data-col="${c}" draggable="${i >= 0}"
      aria-pressed="${i >= 0}" aria-label="${COLOURS[c].name}: ${i < 0 ? "off" : `place ${i + 1}`}" style="--c:${COLOURS[c].ink}">
      <em>${i < 0 ? "Off" : i + 1}</em>${img(`/itemicon/${COLOURS[c].item}`, "hw-cube")}<span>${COLOURS[c].name}</span></button>`;
  }).join("");
  wireMisses($("#prio"));
}
function setOrder(order, off) {
  prefs.off = order.filter(c => off.includes(c));
  prefs.order = [...order.filter(c => !off.includes(c)), ...prefs.off];
  save(); paintPriority(); refresh();
}
function switchColour(c) {
  const on = switchedOn();
  if (on.includes(c)) {
    if (on.length === 1) return; // something must be wanted
    setOrder([...on.filter(x => x !== c), ...prefs.off, c], [...prefs.off, c]);
  } else {
    setOrder([...on, c, ...prefs.off.filter(x => x !== c)], prefs.off.filter(x => x !== c));
  }
}
// moves a switched-on colour to `to` (an index among the switched-on ones)
function moveColour(c, to) {
  const on = switchedOn().filter(x => x !== c);
  if (on.length === switchedOn().length) return;
  on.splice(Math.max(0, Math.min(on.length, to)), 0, c);
  setOrder([...on, ...prefs.off], prefs.off);
}

function wire() {
  const prio = $("#prio");
  prio.addEventListener("click", e => {
    const b = e.target.closest("[data-col]"); if (b) switchColour(b.dataset.col);
  });
  prio.addEventListener("keydown", e => {
    const b = e.target.closest("[data-col]"); if (!b) return;
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const c = b.dataset.col;
    moveColour(c, switchedOn().indexOf(c) + step);
    prio.querySelector?.(`[data-col="${c}"]`)?.focus();
  });
  prio.addEventListener("dragstart", e => {
    const b = e.target.closest("[data-col]"); if (b) e.dataTransfer.setData("text/plain", b.dataset.col);
  });
  prio.addEventListener("dragover", e => e.preventDefault());
  prio.addEventListener("drop", e => {
    e.preventDefault();
    const c = e.dataTransfer.getData("text/plain"), b = e.target.closest("[data-col]");
    if (!COLOURS[c] || !b || b.dataset.col === c) return;
    const at = switchedOn().indexOf(b.dataset.col);
    moveColour(c, at < 0 ? switchedOn().length : at);
  });
  paintPriority();
  // Protect: one holomem (the categories last chosen) or a free slot's lineup (what it pays)
  $("#ns").addEventListener("click", e => {
    const b = e.target.closest("[data-protect]"); if (!b) return;
    const h = holomem(b.dataset.protect);
    if (h) openProtect([h], h.name, prefs.scope);
  });
  $("#slots").addEventListener("click", e => {
    const b = e.target.closest("[data-protect-slot]"); if (!b || !lastDoc) return;
    const s = lastDoc.slots.find(x => String(x.slot) === b.dataset.protectSlot);
    if (!s) return;
    openProtect((s.team || []).map(m => holomem(m.chr)).filter(Boolean), `${s.name} team`, [paidCategory(s) || "cube"]);
  });
  $("#pact").addEventListener("click", e => {
    const b = e.target.closest("[data-act]"); if (!b || !edit || edit.saved) return;
    edit.act = b.dataset.act; paintEdit();
  });
  $("#pscope").addEventListener("click", e => {
    const b = e.target.closest("[data-cat]"); if (!b || !edit || edit.saved) return;
    const cat = b.dataset.cat;
    const next = edit.scope.includes(cat) ? edit.scope.filter(c => c !== cat) : catsOf([...edit.scope, cat]);
    if (!next.length) return;
    edit.scope = next;
    if (edit.list.length === 1) { prefs.scope = next; save(); }
    paintEdit();
  });
  $("#pmode").addEventListener("click", e => {
    const b = e.target.closest("[data-buy]"); if (!b || !edit || edit.saved) return;
    prefs.buy = b.dataset.buy === "1"; save(); paintEdit();
  });
  $("#hwpsave").addEventListener("click", saveEdit);
  $("#hwpcancel").addEventListener("click", closeEdit);
  $("#hwprot").addEventListener("close", () => { edit = null; });
  $("#hwrefresh").addEventListener("click", accountRefresh);
  $("#mssort").addEventListener("click", e => {
    const b = e.target.closest("[data-sort]"); if (!b || !SORTS.includes(b.dataset.sort)) return;
    prefs.sort = b.dataset.sort; save();
    if (lastDoc) milestones(lastDoc);
  });
}
// Refresh: the Optimizer's account refresh (hb-refresh.js), and like there a refresh already
// running when the page opens keeps the button busy until it ends. Once it has run in full the
// page loads again, otherwise (or with a note to show) it reads the slots again and says what happened
function paintRefresh() {
  const b = $("#hwrefresh");
  b.disabled = isRefreshing();
  b.querySelector("span").textContent = isRefreshing() ? "Refreshing…" : "Refresh";
}
const accountRefresh = async () => refreshed(await runRefresh(paintRefresh));
async function refreshed(r) {
  if (r.ok && !r.note) { location.reload(); return; }
  if (r.ran) await refresh();
  const empty = $("#empty");
  empty.hidden = false; empty.textContent = r.text;
}
function repaintProtect() {
  if (!lastDoc) return;
  $("#slots").innerHTML = lastDoc.slots.map(slotCard).join("");
  wireMisses($("#slots"));
  boardSection();
}
// the Optimizer changed its targets in another tab: the buttons say so
// the Optimizer changed its targets in another tab: the buttons say so, and an open table is
// drawn again with what Save would now change
window.addEventListener?.("storage", e => {
  if (e.key !== OPT && e.key !== null) return;
  repaintProtect();
  if (edit && !edit.saved) {
    const was = edit.shown;
    paintEdit();
    if (edit.shown !== was) $("#hwpmsg").textContent = "The targets changed in another tab: the list shows what Save does now.";
  }
});

document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refresh(); });
// the account was read again outside this page (hb-shell.js): in place, a table being edited stays
document.addEventListener("hb:data", e => { e.preventDefault(); refresh(); });
wire();
refresh();
refreshRunning().then(on => on && waitRefresh(paintRefresh).then(refreshed));
