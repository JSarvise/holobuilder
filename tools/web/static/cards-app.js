// Collection page (/cards): every card in the catalogue, owned or not, with the level, Bloom
// and Limit Break the account has; filters, sort, search; a detail drawer with the card's
// skills at its Bloom, its stats and the current event's bonus; and the collection
// edits (level / Bloom / Limit Break per card, the account scalars, the default for
// unlisted cards) written ONLY by Save, through the existing POST /api/collection.
// Data: GET /api/collection (cards + bounds), GET /api/event (bonus cards; optional).

import { esc, SKILL_FACETS, BOOSTS, boostOf, boostIcon } from "/cards-skills.js";
import { heroHTML, genTags, valueRow, skillsHTML as skillsBlock, statsHTML as statsBlock, eventHTML as eventBlock, eventOf as evOf, eventIndex } from "/hb-carddetail.js";
import { doc, fetchCollection, adopt, readAgain, discard, valuesOf, setCard, clearCard, entryOf, player, touch, save, fingerprint, isTrial, setTrial } from "/cards-doc.js";
import { STATS3, STAT_LABEL, mainStat, statMark, chipGroup, activeRow, toggle, byShape, shapeSVG } from "/hb-cardfilter.js";

const byId = id => document.getElementById(id);
const F = window.HBFmt;   // hb-format.js: exact numbers, one placeholder
const fmt = n => (n == null || Number.isNaN(+n) ? F.NA : F.num(Math.round(+n)));
const pctOf = permil => `+${(permil / 10).toFixed(permil % 10 ? 1 : 0)}${F.SP}%`;
const chrOf = id => "chr-" + String(id).split("-")[1];
const rarOf = c => parseInt(c.rarity, 10) || 3;
const ELS = ["Cute", "Pure", "Happy"];
const elIcon = t => `/chrome/element/ui_999_ico_element_${String(t).toLowerCase()}_cl.png`;
const STATS = [["performance", "Performance"], ["technique", "Technique"], ["sense", "Sense"]];

const S = {
  cards: [],
  byId: {},
  order: {},          // catalogue index
  event: null,        // { title, byCard: {id: {live, song}}, byChr: {chr: permil} }
  statMax: {},
  view: [],           // filtered + sorted ids
  open: null,         // card id in the drawer
  preview: null,      // bloom being previewed in the drawer's form
  q: "",
  own: "",
  rar: "",
  el: new Set(),
  stat: new Set(),    // card type: main stat
  sel: {},            // facet key -> Set
  sort: "catalogue",
  dir: 1,             // 1: the sort's own direction, -1: reversed
  group: "none",
  basis: "max",       // the stat sorts: "max" (the catalogue's maxed card) or "now" (the account's)
  boostFrom: "any",   // the Boosts filter reads the Passive, the leader outfit or either
  connect: {},        // card id -> Connect area (GET /api/board; optional)
  extents: {},        // Connect area -> cells
};

let toastT;
function toast(msg) {
  const t = byId("toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("on"), 3200);
}
const genLabel = g => ((doc.data && doc.data.gen_labels) || {})[g] || g;
const steps = () => (doc.data && doc.data.skill_bloom_step) || {};
const maxLB = c => Math.max(0, (c.level_caps_by_limit_break || []).length - 1);

const eventOf = card => evOf(card, S.event);

// ---------------------------------------------------------------- facets (panel)
// the Boosts a card carries, from its Passive, its leader outfit or either (S.boostFrom)
const boostsOf = c => [...new Set([S.boostFrom !== "outfit" && boostOf((c.skills || {}).PASSIVE), S.boostFrom !== "passive" && boostOf(c.costume_skill)].filter(Boolean))];
const cellsOf = area => S.extents[area] || [];
const FACETS = [
  // holomem faces grouped by unit; a unit's name selects all its members (buildPanel)
  { key: "member", label: "holomem", col: "faces", pick: c => (c.member ? [c.member] : []) },
  ...SKILL_FACETS,
  { key: "boost", label: "", col: "boosts", order: BOOSTS, icon: boostIcon, pick: boostsOf },
  // the card has a Connect skill, and the shape of its range, drawn and ordered as in the
  // Holomem Board's socket picker (no board data, no chip). A card's shape is the same at Lv 1
  // and Lv 2: the level changes only its %.
  { key: "connect", label: "Connect", col: "connect", pick: c => (S.connect[c.id] ? ["has"] : []), text: () => "Has Connect" },
  { key: "shape", label: "", col: "connect", sortBy: () => byShape(cellsOf), cls: "shapes",
    icon: a => shapeSVG(cellsOf(a)), text: () => "", tip: a => `${cellsOf(a).length} cells`,
    pick: c => (S.connect[c.id] ? [S.connect[c.id]] : []) },
  // the event's bonus has its own chip in the bar; "Changed, not saved" and "Trying" show
  // only while some card is
  { key: "flag", label: "Show only", col: "state",
    fixed: [["bloom", "Can still Bloom"], ["lb", "Can still SP Train"], ["trying", "Trying"], ["edited", "Changed, not saved"]],
    shown: { trying: () => S.cards.some(c => isTrial(c.id)), edited: () => S.cards.some(c => valuesOf(c).changed) },
    pick: c => {
      const out = [];
      const v = valuesOf(c);
      if (eventOf(c)) out.push("event");
      if (c.owned && v.bloom != null && c.max_bloom != null && v.bloom < c.max_bloom) out.push("bloom");
      if (c.owned && v.limit_break != null && maxLB(c) && v.limit_break < maxLB(c)) out.push("lb");
      if (isTrial(c.id)) out.push("trying");
      if (v.changed) out.push("edited");
      return out;
    } },
];
const FLAG_TEXT = { event: "Event Bonus", ...Object.fromEntries(FACETS.find(f => f.key === "flag").fixed) };
for (const f of FACETS) S.sel[f.key] = new Set();

// `skip`: a facet left out, to count what its chips would show
function passes(c, skip) {
  if (S.own === "owned" && !c.owned) return false;
  if (S.own === "unowned" && c.owned) return false;
  if (S.rar && String(rarOf(c)) !== S.rar) return false;
  if (S.el.size && !S.el.has(c.type)) return false;
  if (S.stat.size && !S.stat.has(mainStat(c))) return false;
  for (const f of FACETS) {
    const set = S.sel[f.key];
    if (f.key !== skip && set.size && !f.pick(c).some(v => set.has(v))) return false;
  }
  if (S.q) {
    const hay = `${c.member} ${c.costume_name || ""} ${c.title || ""} ${c.id}`.toLowerCase();
    if (!S.q.split(/\s+/).every(w => hay.includes(w))) return false;
  }
  return true;
}

// The stats the stat sorts read: maxed, or the account's now (owned cards only).
const statsOf = c => (S.basis === "now" ? c.stats_now : c.stats);
const total = c => { const s = statsOf(c); return s ? (s.performance || 0) + (s.technique || 0) + (s.sense || 0) : -1; };
const STAT_SORTS = new Set(["total", "performance", "technique", "sense"]);
// a card with no figure for the sort goes last whichever way the order runs
const lacks = c => STAT_SORTS.has(S.sort) && !statsOf(c);
const SORTS = {
  catalogue: () => 0,
  holomem: (a, b) => chrOf(a.id).localeCompare(chrOf(b.id)) || rarOf(b) - rarOf(a),
  rarity: (a, b) => rarOf(b) - rarOf(a),
  level: (a, b) => (valuesOf(b).level ?? -1) - (valuesOf(a).level ?? -1),
  bloom: (a, b) => (valuesOf(b).bloom ?? -1) - (valuesOf(a).bloom ?? -1),
  lb: (a, b) => (valuesOf(b).limit_break ?? -1) - (valuesOf(a).limit_break ?? -1),
  total: (a, b) => total(b) - total(a),
  performance: (a, b) => ((statsOf(b) || {}).performance ?? -1) - ((statsOf(a) || {}).performance ?? -1),
  technique: (a, b) => ((statsOf(b) || {}).technique ?? -1) - ((statsOf(a) || {}).technique ?? -1),
  sense: (a, b) => ((statsOf(b) || {}).sense ?? -1) - ((statsOf(a) || {}).sense ?? -1),
  event: (a, b) => ((eventOf(b) || {}).permil || 0) - ((eventOf(a) || {}).permil || 0),
};

// ---------------------------------------------------------------- hero
function hero() {
  const cards = S.cards;
  const owned = cards.filter(c => c.owned);
  const ev = S.event;
  // the event's bonus cards are one click away, beside Owned: the chip filters on them
  byId("cdchips").innerHTML = "";
  byId("cdev").hidden = !(ev && ev.title);
  if (ev && ev.title) byId("cdev").innerHTML = `<button type="button" class="hbf-chip cd-evbar" data-act="event" aria-pressed="${S.sel.flag.has("event")}" title="Cards with a bonus in ${esc(ev.title)}">Event Bonus<small>${fmt(cards.filter(c => eventOf(c)).length)}</small></button>`;
  const stat = (b, small) => `<div class="stat-tile cd-stat"><div><span class="lbl">${small}</span><b class="n">${b}</b></div></div>`;
  const byR = r => cards.filter(c => rarOf(c) === r);
  const maxBloom = owned.filter(c => c.bloom != null && c.max_bloom != null && c.bloom >= c.max_bloom).length;
  const maxTrain = owned.filter(c => c.limit_break != null && maxLB(c) && c.limit_break >= maxLB(c)).length;
  byId("cdstats").innerHTML =
    [5, 4, 3].map(r => stat(`${fmt(byR(r).filter(c => c.owned).length)}<i>/${fmt(byR(r).length)}</i>`, `${r}★ owned`)).join("") +
    stat(`${fmt(maxBloom)}<i>/${fmt(owned.length)}</i>`, "at full Bloom") + stat(`${fmt(maxTrain)}<i>/${fmt(owned.length)}</i>`, "at full SP Train");
}

// ---------------------------------------------------------------- notes above the grid
function notes() {
  const out = [];
  const d = doc.data;
  if (d && d.curve_available === false)
    out.push(`<div class="cd-note warn">dumps/card_level_curve.json is missing, so no level can be resolved. Run <code>python tools/refresh/card_level_curve.py</code>.</div>`);
  if (doc.staleDraft)
    out.push(`<div class="cd-note warn"><b>This browser holds an unsaved draft started before the collection on disk last changed</b> (an account refresh rewrites it). Saving the draft would put its older values back. <button type="button" class="cd-linkbtn" data-act="discard">Discard the draft</button></div>`);
  else if (doc.dirty)
    out.push(`<div class="cd-note">Showing an unsaved draft from this browser, not the file on disk. <button type="button" class="cd-linkbtn" data-act="discard">Discard it</button></div>`);
  byId("cdnotes").innerHTML = out.join("");
}

// ---------------------------------------------------------------- toolbar
function buildBar() {
  const rars = [...new Set(S.cards.map(rarOf))].sort((a, b) => a - b);
  byId("cdrar").innerHTML = `<button type="button" data-v="" aria-pressed="true">All</button>` +
    rars.map(r => `<button type="button" data-v="${r}" aria-pressed="false">${r}★</button>`).join("");
  byId("cdel").innerHTML = ELS.map(t => `<button type="button" data-v="${t}" aria-pressed="false" title="${t}" aria-label="${t}"><img src="${elIcon(t)}" alt=""></button>`).join("");
  byId("cdstat").innerHTML = STATS3.map(([k, lab]) => `<button type="button" data-v="${k}" aria-pressed="false" title="Card type: strongest in ${lab}">${statMark(k)}${lab}</button>`).join("");
  const seg = (id, key) => byId(id).addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    S[key] = b.dataset.v;
    byId(id).querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    render();
  });
  seg("cdown", "own");
  seg("cdrar", "rar");
  const multi = (id, key) => byId(id).addEventListener("click", e => {
    const b = e.target.closest("button"); if (!b) return;
    toggle(S[key], b.dataset.v);
    b.setAttribute("aria-pressed", String(S[key].has(b.dataset.v)));
    render();
  });
  multi("cdel", "el");
  multi("cdstat", "stat");
  seg("cdbasis", "basis");
  byId("cdq").addEventListener("input", e => { S.q = e.target.value.trim().toLowerCase(); render(); });
  byId("cdsort").addEventListener("change", e => { S.sort = e.target.value; S.dir = 1; render(); });
  byId("cdgroup").addEventListener("change", e => { S.group = e.target.value; render(); });
  byId("cddir").addEventListener("click", () => { S.dir = -S.dir; render(); });
  syncBar();
  byId("cdftog").addEventListener("click", () => {
    const p = byId("cdpanel"); p.hidden = !p.hidden;
    byId("cdftog").setAttribute("aria-expanded", String(!p.hidden));
    if (!p.hidden) updateCounts();
  });
  buildPanel();
}

// The view (filters, sort, group) is remembered per browser between visits. A stored value the
// page no longer offers (an ended event, a member gone, no board data) is dropped.
const VIEW_KEY = "hb.cards.view";
function saveView() {
  const sel = {};
  for (const f of FACETS) if (S.sel[f.key].size) sel[f.key] = [...S.sel[f.key]];
  try {
    localStorage.setItem(VIEW_KEY, JSON.stringify({ sort: S.sort, dir: S.dir, group: S.group, basis: S.basis,
      q: S.q, own: S.own, rar: S.rar, el: [...S.el], stat: [...S.stat], sel, boostFrom: S.boostFrom }));
  } catch (_) { /* per-viewer convenience only */ }
}
function restoreView() {
  let v;
  try { v = JSON.parse(localStorage.getItem(VIEW_KEY) || "{}") || {}; } catch (_) { return; }
  const list = x => (Array.isArray(x) ? x.map(String) : []);
  if (SORTS[v.sort]) S.sort = v.sort;
  if (v.dir === -1) S.dir = -1;
  if (v.group in GROUPS) S.group = v.group;
  if (v.basis === "now") S.basis = "now";
  if (typeof v.q === "string") S.q = v.q.trim().toLowerCase();
  if (v.own === "owned" || v.own === "unowned") S.own = v.own;
  if (S.cards.some(c => String(rarOf(c)) === v.rar)) S.rar = v.rar;
  for (const t of list(v.el)) if (ELS.includes(t)) S.el.add(t);
  for (const k of list(v.stat)) if (STAT_LABEL[k]) S.stat.add(k);
  if (["passive", "outfit"].includes(v.boostFrom)) S.boostFrom = v.boostFrom;
  for (const f of FACETS) {
    const offered = new Set(f.fixed ? f.fixed.map(x => x[0]) : facetOpts(f).map(o => o.v));
    if (f.key === "flag" && S.event) offered.add("event");
    for (const x of list((v.sel || {})[f.key])) if (offered.has(x)) S.sel[f.key].add(x);
  }
}
// the toolbar's controls as S holds them
function syncBar() {
  byId("cdq").value = S.q;
  const press = (id, on) => byId(id).querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(on(b.dataset.v))));
  press("cdown", x => x === S.own);
  press("cdrar", x => x === S.rar);
  press("cdel", x => S.el.has(x));
  press("cdstat", x => S.stat.has(x));
  press("cdbasis", x => x === S.basis);
  byId("cdsort").value = S.sort; byId("cdgroup").value = S.group;
}

// The panel: the holomem faces by unit across, then four columns (skills, boosts, Connect, state).
const COLS = ["skills", "boosts", "connect", "state"];
function facetOpts(f) {
  if (f.fixed) return f.fixed.filter(([v]) => !f.shown || !f.shown[v] || f.shown[v]()).map(([v, lab]) => ({ v, html: esc(lab) }));
  const count = {};
  for (const c of S.cards) for (const v of f.pick(c)) if (v) count[v] = (count[v] || 0) + 1;
  const vals = Object.keys(count);
  if (f.order) vals.sort((a, b) => (f.order.indexOf(a) + 1 || 99) - (f.order.indexOf(b) + 1 || 99));
  else if (f.sortBy) vals.sort(f.sortBy());
  else vals.sort();
  const live = liveCount(f);
  return vals.map(v => ({ v, html: `${f.icon ? f.icon(v) : ""}${esc(f.text ? f.text(v) : v)}`, n: live[v] || 0, title: typeof f.tip === "function" ? f.tip(v) : f.tip || "" }));
}
// Each chip's count: the cards it would show with every other filter as it is (its own group
// left out, so its chips stay additive).
function liveCount(f) {
  const n = {};
  for (const c of S.cards) if (passes(c, f.key)) for (const v of f.pick(c)) if (v) n[v] = (n[v] || 0) + 1;
  return n;
}
function updateCounts() {
  for (const f of FACETS) {
    if (f.fixed || f.key === "member") continue;
    const live = liveCount(f);
    for (const b of byId("cdpanel").querySelectorAll(`.hbf-chip[data-f="${f.key}"]`)) {
      const k = live[b.dataset.v] || 0, sm = b.querySelector("small");
      if (sm) sm.textContent = k;
      b.classList.toggle("zero", !k);
    }
  }
}
// unit -> its members' names, in the order the faces are drawn; a holomem in two units is in both
function unitMembers() {
  const gOrder = Object.keys((doc.data && doc.data.gen_labels) || {});
  const first = {};
  for (const c of S.cards.slice().sort((a, b) => chrOf(a.id).localeCompare(chrOf(b.id)))) if (c.member && !(c.member in first)) first[c.member] = c;
  const units = new Map();
  for (const [name, c] of Object.entries(first)) for (const g of c.generations || []) {
    if (!units.has(g)) units.set(g, []);
    units.get(g).push(name);
  }
  return { first, units: [...units.entries()].sort((a, b) => (gOrder.indexOf(a[0]) + 1 || 99) - (gOrder.indexOf(b[0]) + 1 || 99)) };
}
function facesHTML() {
  const { first, units } = unitMembers();
  const sel = S.sel.member;
  const face = n => `<button type="button" class="hbf-chip cd-face" data-f="member" data-v="${esc(n)}" aria-pressed="${sel.has(n)}" title="${esc(n)}"><img src="/chricon/${encodeURIComponent(chrOf(first[n].id))}" alt="${esc(n)}" loading="lazy" onerror="this.remove()"></button>`;
  return `<div class="cd-units">${units.map(([g, names]) => `<div class="cd-unit"><button type="button" class="cd-unitbtn" data-unit="${esc(g)}" aria-pressed="${names.every(n => sel.has(n))}" title="All of ${esc(genLabel(g))}">${esc(genLabel(g))}</button><div class="cd-unitfaces">${names.map(face).join("")}</div></div>`).join("")}</div>`;
}
function buildPanel() {
  const html = f => chipGroup({ key: f.key, label: f.label, opts: facetOpts(f), sel: S.sel[f.key], cls: f.cls });
  // Boosts: the stat a Passive or a leader outfit raises, read from either or one of them
  const from = `<div class="cd-glab"><p>Boosts</p><div class="seg cd-bfrom" role="group" aria-label="Boost from">${[["any", "Any"], ["passive", "Passive"], ["outfit", "Outfit"]].map(([v, l]) => `<button type="button" data-from="${v}" aria-pressed="${S.boostFrom === v}">${l}</button>`).join("")}</div></div>`;
  const col = c => FACETS.filter(f => f.col === c).map(f => (f.key === "boost" ? from + html(f) : html(f))).join("");
  byId("cdpanel").innerHTML = `${facesHTML()}<div class="cd-pcols">${COLS.map(c => `<div class="cd-pcol">${col(c)}</div>`).join("")}</div>`;
}

function clearFilters() {
  S.q = ""; S.own = ""; S.rar = ""; S.el.clear(); S.stat.clear();
  for (const f of FACETS) S.sel[f.key].clear();
  byId("cdq").value = "";
  syncBar();
  buildPanel();
  render();
}

// Every filter in force, one removable pill each: what filters the grid without opening the panel.
function activeFilters() {
  const out = [];
  if (S.q) out.push({ f: "q", v: "", text: `“${esc(S.q)}”` });
  if (S.own) out.push({ f: "own", v: "", text: S.own === "owned" ? "Owned" : "Not owned" });
  if (S.rar) out.push({ f: "rar", v: "", text: `${S.rar}★` });
  for (const t of S.el) out.push({ f: "el", v: t, text: `<img src="${elIcon(t)}" alt="">${esc(t)}` });
  for (const k of S.stat) out.push({ f: "stat", v: k, text: `${statMark(k)}${STAT_LABEL[k]}` });
  // a unit whose every member is picked is one pill
  const { units } = unitMembers();
  const whole = units.filter(([, names]) => names.length > 1 && names.every(n => S.sel.member.has(n)));
  const covered = new Set(whole.flatMap(([, names]) => names));
  for (const [g] of whole) out.push({ f: "unit", v: g, text: esc(genLabel(g)) });
  const small = { ac_chance: "Active", ac_boost: "Active", sp_extra: "Special", boost: S.boostFrom === "any" ? "Boosts" : S.boostFrom === "passive" ? "Passive" : "Outfit", shape: "Connect" };
  for (const f of FACETS) for (const v of S.sel[f.key]) {
    if (f.key === "member" && covered.has(v)) continue;
    const lab = f.key === "flag" ? FLAG_TEXT[v] : f.text ? f.text(v) : v;
    out.push({ f: f.key, v, text: `${small[f.key] ? `<small>${esc(small[f.key])}</small> ` : ""}${f.icon ? f.icon(v) : ""}${esc(lab)}` });
  }
  return out;
}
function dropFilter(f, v) {
  if (f === "q") { S.q = ""; byId("cdq").value = ""; }
  else if (f === "own" || f === "rar") { S[f] = ""; byId(f === "own" ? "cdown" : "cdrar").querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-pressed", String(i === 0))); }
  else if (f === "unit") { for (const n of (unitMembers().units.find(u => u[0] === v) || [, []])[1]) S.sel.member.delete(n); buildPanel(); }
  else if (f === "el" || f === "stat") { S[f].delete(v); const b = byId(f === "el" ? "cdel" : "cdstat").querySelector(`[data-v="${CSS.escape(v)}"]`); if (b) b.setAttribute("aria-pressed", "false"); }
  else { S.sel[f].delete(v); buildPanel(); }
  render();
}

// the panel's own pills (a whole unit is one), the Event Bonus chip in the bar left out
function panelCount() {
  const keys = new Set(["unit", ...FACETS.map(f => f.key)]);
  return activeFilters().filter(p => keys.has(p.f) && !(p.f === "flag" && p.v === "event")).length;
}

// ---------------------------------------------------------------- grid
function lbPips(lb, max) {
  if (!max) return "";
  let s = "";
  for (let i = 0; i < max; i++) s += `<i class="${lb != null && i < lb ? "on" : ""}"></i>`;
  return `<span class="cd-pips" title="SP Train ${lb ?? F.NA} of ${max}" aria-label="SP Train ${lb ?? "unknown"} of ${max}">${s}</span>`;
}

// a try counts for the searches only once it is on disk (Save to disk), so the UI says
// whether it has been saved
const trySaved = id => ((doc.disk && doc.disk.trial) || []).includes(id) === isTrial(id);

function faceOf(c, v, w) {
  return window.HBCard.face({ id: c.id, member: c.member, type: c.type, rarity: rarOf(c),
    level: c.owned || v.typed ? v.level : null, bloom: c.owned || v.typed ? v.bloom : null }, { w, role: false });
}

function tile(c) {
  const v = valuesOf(c);
  const ev = eventOf(c);
  const meta = c.owned
    ? lbPips(v.limit_break, maxLB(c))
    : isTrial(c.id) ? `<span class="cd-try" title="${trySaved(c.id) ? "Tried as if owned: the searches use it until the next account refresh" : "Not saved yet: press Save to disk so the searches use it"}">${trySaved(c.id) ? "Trying" : "Trying · not saved"}</span>`
    : "";
  return `<button type="button" class="cd-tile${c.owned || isTrial(c.id) ? "" : " unowned"}${v.changed ? " changed" : ""}${S.open === c.id ? " open" : ""}" data-id="${esc(c.id)}">
    ${faceOf(c, v, 300)}
    ${v.changed ? `<span class="cd-chg" title="Changed in this browser, not saved">Edited</span>` : ""}
    <span class="cd-cap" title="${esc(`${c.member} / ${c.title || c.costume_name || ""}${c.title && c.costume_name && c.costume_name !== c.title ? " · outfit " + c.costume_name : ""}`)}"><b><span class="cd-ms" title="Card type: ${esc(STAT_LABEL[mainStat(c)] || "")}">${statMark(mainStat(c))}</span>${esc(c.member)}</b><small>${esc(c.title || c.costume_name || "")}</small></span>
    <span class="cd-meta">${meta}${shapeHTML(c)}${sortValue(c) ? `<span class="cd-sv">${sortValue(c)}</span>` : ""}${ev ? `<span class="cd-evb" title="${ev.holomemOnly ? "holomem Bonus" : "Event Bonus"} in ${esc(S.event.title || "the current event")}">${pctOf(ev.permil)}</span>` : ""}</span>
  </button>`;
}

// Group by: each group a header with its count; the drawer's arrows follow the grouped order.
const GROUPS = {
  none: null,
  stat: { key: c => mainStat(c) || "", order: k => ["performance", "technique", "sense"].indexOf(k), head: k => `${statMark(k)}${STAT_LABEL[k] || "No stats"}` },
  type: { key: c => c.type, order: k => ELS.indexOf(k), head: k => `<img src="${elIcon(k)}" alt="">${esc(k)}` },
  rarity: { key: c => String(rarOf(c)), order: k => -Number(k), head: k => `${k}★` },
  unit: { key: c => (c.generations || [])[0] || "", order: k => { const i = Object.keys((doc.data && doc.data.gen_labels) || {}).indexOf(k); return i < 0 ? 99 : i; }, head: k => esc(genLabel(k)) },
  member: { key: c => c.member || "", order: null, head: k => esc(k) },
  pa_effect: { key: c => boostOf((c.skills || {}).PASSIVE) || "", order: k => BOOSTS.indexOf(k), head: k => `<small>Passive</small> ${boostIcon(k)}${esc(k)}` },
};

// the card's Connect range, drawn as in the socket picker
function shapeHTML(c) {
  const a = S.connect[c.id];
  return a ? `<span class="cd-shape" title="Connect · ${cellsOf(a).length} cells">${shapeSVG(cellsOf(a))}</span>` : "";
}

function sortValue(c) {
  const s = statsOf(c);
  if (!STAT_SORTS.has(S.sort) || !s) return "";
  return `${S.sort === "total" ? "" : statMark(S.sort)}<span class="num">${fmt(S.sort === "total" ? total(c) : s[S.sort])}</span>`;
}

function render() {
  const list = S.cards.filter(passes);
  const cmp = SORTS[S.sort] || SORTS.catalogue;
  list.sort((a, b) => lacks(a) - lacks(b) || S.dir * (cmp(a, b) || (S.sort === "catalogue" ? S.order[a.id] - S.order[b.id] : 0)) || S.order[a.id] - S.order[b.id]);
  byId("cdbasis").hidden = !STAT_SORTS.has(S.sort);
  saveView();
  const g = GROUPS[S.group];
  let html;
  if (g && list.length) {
    const by = new Map();
    for (const c of list) { const k = g.key(c); if (!by.has(k)) by.set(k, []); by.get(k).push(c); }
    const keys = [...by.keys()].sort((a, b) => (g.order ? g.order(a) - g.order(b) : 0) || String(a).localeCompare(String(b)));
    S.view = keys.flatMap(k => by.get(k).map(c => c.id));
    html = keys.map(k => `<h3 class="cd-gh">${g.head(k)}<small class="num">${fmt(by.get(k).length)}</small></h3>${by.get(k).map(tile).join("")}`).join("");
  } else {
    S.view = list.map(c => c.id);
    html = list.map(tile).join("");
  }
  const grid = byId("cdgrid");
  grid.innerHTML = list.length ? html
    : `<p class="cd-empty">${S.cards.length ? "No card matches these filters." : "No cards loaded."}</p>`;
  const n = panelCount();
  byId("cdftxt").textContent = n ? `Filters · ${n}` : "Filters";
  if (!byId("cdpanel").hidden) updateCounts();
  byId("cdftog").classList.toggle("on", n > 0);
  byId("cdactive").innerHTML = activeRow(activeFilters());
  byId("cddir").classList.toggle("rev", S.dir === -1);
  byId("cdcount").innerHTML = list.length === S.cards.length
    ? `<b class="num">${fmt(list.length)}</b> cards`
    : `<b class="num">${fmt(list.length)}</b> of ${fmt(S.cards.length)}`;
  const evc = byId("cdev").querySelector("[data-act=event]");
  if (evc) evc.setAttribute("aria-pressed", String(S.sel.flag.has("event")));
  notes();
  saveBar();
}

// ---------------------------------------------------------------- drawer
function openCard(id, { push = true } = {}) {
  const c = S.byId[id];
  if (!c) return;
  S.open = id;
  S.preview = null;
  drawDrawer();
  const d = byId("cddrawer");
  d.hidden = false;
  requestAnimationFrame(() => d.classList.add("on"));
  document.body.classList.add("drawer-open");
  byId("cdgrid").querySelectorAll(".cd-tile.open").forEach(t => t.classList.remove("open"));
  const t = byId("cdgrid").querySelector(`.cd-tile[data-id="${CSS.escape(id)}"]`);
  if (t) t.classList.add("open");
  if (push) history.replaceState(null, "", `#${id}`);
}

function closeDrawer() {
  const d = byId("cddrawer");
  d.classList.remove("on");
  d.hidden = true;
  document.body.classList.remove("drawer-open");
  const t = byId("cdgrid").querySelector(".cd-tile.open");
  if (t) { t.classList.remove("open"); t.focus({ preventScroll: true }); }
  S.open = null;
  history.replaceState(null, "", location.pathname);
}

function step(dir) {
  if (!S.open || !S.view.length) return;
  const i = S.view.indexOf(S.open);
  const next = S.view[(i + dir + S.view.length) % S.view.length];
  if (next) {
    openCard(next);
    const t = byId("cdgrid").querySelector(`.cd-tile[data-id="${CSS.escape(next)}"]`);
    if (t) t.scrollIntoView({ block: "nearest" });
  }
}

function skillsHTML(c, bloom) { return skillsBlock(c, bloom, { steps: steps(), genLabel }); }
// the account's stats now beside the maxed ones; not for a card with unsaved changes, whose
// figures are only known once saved
function statsHTML(c) { return statsBlock(c, S.statMax, valuesOf(c).changed ? null : c.stats_now); }
function eventHTML(c) { return eventBlock(c, S.event); }

function drawDrawer() {
  const c = S.byId[S.open];
  if (!c) return;
  const v = valuesOf(c);
  const e = entryOf(c.id) || {};
  const bloomShown = S.preview !== null ? S.preview : v.bloom;
  const caps = c.level_caps_by_limit_break || [];
  const gens = genTags(c, genLabel);
  const showVals = c.owned || v.typed;
  const capFor = lb => (lb != null && caps[lb] != null ? caps[lb] : c.level_cap);
  const diff = f => (v.changed && c[f] !== v[f] ? c[f] : undefined);

  const tryTip = isTrial(c.id)
    ? "The Optimizer and the event search use this card as if you had it, at the values above, until the next account refresh."
    : "The Optimizer and the event search use it as if you had it, at its max values unless you change them below, until the next account refresh.";
  byId("drbody").innerHTML = `
    ${heroHTML(c, faceOf(c, { ...v, bloom: bloomShown }, 600), `${gens}<span class="dr-tag ${c.owned || isTrial(c.id) ? "own" : "no"}">${c.owned ? "Owned" : isTrial(c.id) ? "Trying as owned" : "Not owned"}</span>`)}

    <section class="dr-sec"><h3>${c.owned ? "On your account" : "Try it"}</h3>
      ${showVals ? `<div class="dr-vals">
        ${valueRow("Level", v.level, capFor(v.limit_break), diff("level"), v.pending && e.level === undefined && c.level != null)}
        ${valueRow("Bloom", v.bloom, c.max_bloom, diff("bloom"), v.pending && e.bloom === undefined && c.bloom != null)}
        ${valueRow("SP Train", v.limit_break, maxLB(c) || null, diff("limit_break"), v.pending && e.limit_break === undefined && c.limit_break != null)}
      </div>` : ""}
      ${!c.owned && !trySaved(c.id) ? `<div class="dr-trysave" role="status"><p><b>${isTrial(c.id) ? "Not in the searches yet." : "Still in the searches until you save."}</b>
        ${isTrial(c.id) ? "The Optimizer and the event search only use it once it is saved." : "Save to take it out of the searches."}</p>
        <button type="button" class="btn primary" id="drtrysave">Save to disk</button></div>` : ""}
      ${c.owned ? "" : `<div class="dr-try"><button type="button" class="btn small${isTrial(c.id) ? "" : " primary"}" id="drtry" title="${tryTip}">${isTrial(c.id) ? "Stop trying" : "Try as owned"}</button></div>`}
      ${v.changed ? `<p class="dr-fine chg">Changed in this browser. Not on disk until you press Save.</p>` : ""}
    </section>

    <section class="dr-sec"><h3>Skills${bloomShown != null ? ` at Bloom ${bloomShown}` : ""}</h3><div id="drskills">${skillsHTML(c, bloomShown)}</div></section>
    <section class="dr-sec cd-drstats"><h3>Stats <small>${c.stats_now && !v.changed ? "now / maxed" : "maxed"}</small></h3>${statsHTML(c)}</section>
    ${S.event && eventOf(c) ? `<section class="dr-sec"><h3>Event</h3>${eventHTML(c)}</section>` : ""}

    <section class="dr-sec dr-edit"><h3>Change values</h3>
      <div class="dr-form">
        <label><span>Level</span><input id="drlvl" type="number" min="1" step="1" inputmode="numeric" placeholder="${c.level_cap ? `1 to ${capFor(e.limit_break ?? c.limit_break)}` : "level"}" value="${e.level ?? ""}"></label>
        <label><span>Bloom</span><select id="drbloom"><option value="">Default</option>${
          Array.from({ length: (c.max_bloom ?? 5) + 1 }, (_, b) => `<option value="${b}"${e.bloom === b ? " selected" : ""}>${b}</option>`).join("")}</select></label>
        <label><span>SP Train</span><select id="drlb"${caps.length ? "" : " disabled"}><option value="">Default</option>${
          caps.map((cap, i) => `<option value="${i}"${e.limit_break === i ? " selected" : ""}>${i} · Lv cap ${cap}</option>`).join("")}</select></label>
      </div>
      ${caps.length ? "" : `<p class="dr-fine" id="drhint">card_caps.json is not on disk, so the level cap is unknown.</p>`}
      <p class="dr-err" id="drerr" hidden></p>
      <div class="dr-acts">
        <button type="button" class="btn primary small" id="drapply">Apply</button>
        <button type="button" class="btn small" id="drdefault"${Object.keys(e).length ? "" : " disabled"}>Use the default</button>
      </div>
    </section>`;
  wireForm(c);
}

function wireForm(c) {
  const lvl = byId("drlvl"), bloom = byId("drbloom"), lb = byId("drlb"), err = byId("drerr"), apply = byId("drapply");
  const caps = c.level_caps_by_limit_break || [];
  function check() {
    const lbv = lb.value === "" ? (valuesOf(c).limit_break ?? null) : Number(lb.value);
    const cap = lbv != null && caps[lbv] != null ? caps[lbv] : c.level_cap;
    lvl.max = cap ? String(cap) : "";
    let msg = "";
    if (lvl.value !== "") {
      const n = Number(lvl.value);
      if (!Number.isInteger(n) || n < 1) msg = "Level must be a whole number from 1.";
      else if (cap && n > cap) msg = `Level ${n} is above the cap of ${cap} at SP Train ${lbv}. Raise the SP Train first.`;
    }
    err.hidden = !msg; err.textContent = msg; apply.disabled = !!msg;
  }
  lvl.addEventListener("input", check);
  lb.addEventListener("change", check);
  bloom.addEventListener("change", () => {
    S.preview = bloom.value === "" ? null : Number(bloom.value);
    const b = S.preview !== null ? S.preview : valuesOf(c).bloom;
    byId("drskills").innerHTML = skillsHTML(c, b);
    const h = byId("drskills").closest(".dr-sec").querySelector("h3");
    h.textContent = b != null ? `Skills at Bloom ${b}` : "Skills";
  });
  apply.addEventListener("click", () => {
    check();
    if (apply.disabled) return;
    setCard(c.id, { level: lvl.value, bloom: bloom.value, limit_break: lb.value });
    afterEdit(`${c.member} · ${c.title || c.costume_name || ""}: changed (not saved yet)`);
  });
  const tryBtn = byId("drtry");
  if (tryBtn) tryBtn.addEventListener("click", () => {
    const on = !isTrial(c.id), top = maxLB(c), caps = c.level_caps_by_limit_break || [];
    setTrial(c, on, { level: caps[top] ?? c.level_cap, bloom: c.max_bloom ?? 5, limit_break: caps.length ? top : null });
    afterEdit(`${c.member} · ${c.title || c.costume_name || ""}: ${on ? "tried as owned" : "no longer tried"} — press Save to disk`);
  });
  const trySave = byId("drtrysave");
  if (trySave) trySave.addEventListener("click", () => doSave());
  byId("drdefault").addEventListener("click", () => {
    clearCard(c.id);
    afterEdit(`${c.member} · ${c.title || c.costume_name || ""}: back to the default (not saved yet)`);
  });
  check();
}

function afterEdit(msg) {
  S.preview = null;
  render();
  if (S.open) openCard(S.open, { push: false });
  if (msg) toast(msg);
}

// ---------------------------------------------------------------- account values
function acct() {
  const d = doc.data;
  const p = player();
  const pu = p.power_up_permyriad;
  const auto = typeof pu === "string" && pu.trim().toLowerCase() === "auto";
  const def = doc.work.card_default;
  const defOpts = ["max", "unknown"];
  if (typeof def === "string" && !defOpts.includes(def)) defOpts.push(def);
  byId("cdacct").innerHTML = `
    <label class="cd-field"><span>Posters collected</span>
      <input id="acposters" type="number" min="0" max="${esc(d.memory_max_posters)}" step="1" placeholder="—" value="${p.posters ?? ""}">
      <small id="acpostersh"></small></label>
    <div class="cd-field"><span>Member Power-Up %</span>
      <div class="cd-inrow"><input id="acpower" type="number" min="0" max="${(d.power_up_cap_permyriad || 5000) / 100}" step="0.01" placeholder="—"
        value="${!auto && typeof pu === "number" ? pu / 100 : ""}"${auto ? " disabled" : ""}>
      <label class="cd-check"><input id="acauto" type="checkbox"${auto ? " checked" : ""}> Auto</label></div>
      <small id="acpowerh"></small></div>
    <label class="cd-field"><span>Account level</span>
      <input id="aclevel" type="number" min="${d.player_level_min ?? 1}" max="${d.player_level_max ?? ""}" step="1" placeholder="—" value="${p.level ?? ""}">
      <small id="aclevelh"></small></label>
    <label class="cd-field"><span>Cards the collection does not name</span>
      <select id="acdefault">${defOpts.map(o => `<option value="${esc(o)}"${o === def ? " selected" : ""}>${o === "max" ? "Score them maxed" : o === "unknown" ? "Unknown (not scored as maxed)" : esc(o)}</option>`).join("")}</select>
      <small>Written as <code>card_default</code>. An account refresh names every owned card.</small></label>`;
  acctHints();
  const bind = (id, fn) => byId(id).addEventListener("input", () => { fn(byId(id)); touch(); acctHints(); render(); });
  bind("acposters", el => { if (el.value === "") delete player().posters; else player().posters = Number(el.value); });
  bind("aclevel", el => { if (el.value === "") delete player().level; else player().level = Number(el.value); });
  bind("acpower", el => {
    // Typed as the percent the Members list shows (9.74), stored as permyriad (974).
    if (el.value === "") delete player().power_up_permyriad; else player().power_up_permyriad = Math.round(Number(el.value) * 100);
  });
  byId("acauto").addEventListener("change", e => {
    const inp = byId("acpower");
    if (e.target.checked) { player().power_up_permyriad = "auto"; inp.disabled = true; inp.value = ""; }
    else { delete player().power_up_permyriad; inp.disabled = false; }
    touch(); acctHints(); render();
  });
  byId("acdefault").addEventListener("change", e => { doc.work.card_default = e.target.value; touch(); render(); });
}

function acctHints() {
  const d = doc.data;
  const p = player();
  // Memory Bonus by posters: min(2 x posters, posters + 30) permil.
  const permil = t => (t === 0 ? 0 : Math.min(2 * t, t + 30));
  byId("acpostersh").textContent = p.posters !== undefined
    ? `Memory Bonus ${(permil(p.posters) / 10).toFixed(1)}% of Member Parameter (max ${d.memory_max_posters} posters)`
    : "Not set: read as absent, not as zero.";
  const reach = d.power_up_reachable_permyriad;
  const roster = d.power_up_reachable_roster_size != null ? `${d.power_up_reachable_roster_size}-card roster` : "roster";
  const pu = p.power_up_permyriad;
  byId("acpowerh").textContent = typeof pu === "string"
    ? "Auto: the solver derives it from your own cards."
    : pu === undefined ? "Not set: read as absent, not as zero."
      : reach != null && pu > reach ? `Above the ${(reach / 100).toFixed(2)}% the current ${roster} can reach.`
        : reach != null ? `The ${roster} reaches ${(reach / 100).toFixed(2)}% today; the cap is ${((d.power_up_cap_permyriad || 5000) / 100)}%.` : "";
  const gates = d.board_level_gates || [];
  const all = gates.reduce((n, g) => n + g.nodes, 0);
  const lv = p.level || 0;
  const open = gates.reduce((n, g) => (g.level <= lv ? n + g.nodes : n), 0);
  const next = gates.find(g => g.level > lv);
  byId("aclevelh").textContent = p.level === undefined ? "Not set: the board editor gates nothing."
    : !all ? "skilltree.json is not on disk, so nothing can be gated."
      : `${fmt(open)} of ${fmt(all)} Holomem Board nodes open${next ? `; ${next.nodes} more at level ${next.level}` : "; every gate met"}.`;
}

// ---------------------------------------------------------------- save bar
function saveBar() {
  const bar = byId("cdsave");
  bar.hidden = !doc.dirty;
  document.body.classList.toggle("has-save", doc.dirty);
  if (!doc.dirty) return;
  const changed = S.cards.filter(c => valuesOf(c).changed).length;
  const disk = doc.disk || {};
  const acctChanged = fingerprint(disk.player || {}) !== fingerprint(doc.work.player || {}) || disk.card_default !== doc.work.card_default;
  const bits = [];
  if (changed) bits.push(`${changed} card${changed === 1 ? "" : "s"}`);
  if (acctChanged) bits.push("account values");
  const tries = fingerprint(disk.trial || []) !== fingerprint(doc.work.trial || []);
  byId("cdsavemsg").innerHTML = doc.staleDraft
    ? `<b>Draft older than the file on disk.</b> Changed: ${esc(bits.join(" and ") || "values")}. Saving replaces the newer file.`
    : `<b>Unsaved:</b> ${esc(bits.join(" and ") || "changes")}. Nothing on disk has changed yet.${tries ? " <b>Cards tried as owned reach the searches only after Save to disk.</b>" : ""}`;
  bar.classList.toggle("stale", doc.staleDraft);
}

async function doSave() {
  const btn = byId("cdsavebtn");
  btn.disabled = true;
  try {
    // Guard: the file may have moved since this page loaded (a refresh merges the account into it).
    const now = await fetchCollection();
    const moved = fingerprint(now.document || {}) !== doc.base;
    if ((moved || doc.staleDraft) && !window.confirm(
      "state/collection.json changed after this draft was started (an account refresh rewrites it).\n\n" +
      "Saving writes the draft over it, including any older values the draft still holds. Save anyway?")) return;
    const res = await save();
    const bits = [`Saved to ${res.path || "state/collection.json"}`];
    if (res.cards_restated !== undefined) bits.push(`${res.cards_restated} cards restated`);
    if (res.not_fully_scorable && res.not_fully_scorable.length) bits.push(`${res.not_fully_scorable.length} below Bloom ${doc.data.fully_scorable_bloom}`);
    if (res.warnings && res.warnings.length) bits.push(`${res.warnings.length} warnings`);
    adopt(await fetchCollection(), { keepDraft: false });
    ingest();
    acct();
    render();
    if (S.open) openCard(S.open, { push: false });
    toast(bits.join(" · "));
  } catch (e) {
    toast(`Not saved: ${e.message || e}`);
  } finally {
    btn.disabled = false;
  }
}

function doDiscard() {
  discard();
  acct();
  render();
  if (S.open) openCard(S.open, { push: false });
  toast("Draft discarded: showing the file on disk.");
}

// ---------------------------------------------------------------- load
function ingest() {
  S.cards = doc.data.cards || [];
  S.byId = {}; S.order = {};
  S.cards.forEach((c, i) => { S.byId[c.id] = c; S.order[c.id] = i; });
  S.statMax = {};
  for (const [k] of STATS) S.statMax[k] = Math.max(1, ...S.cards.map(c => (c.stats || {})[k] || 0));
}

async function loadEvent() {
  try {
    const r = await fetch("/api/event");
    if (!r.ok) return;
    S.event = eventIndex(await r.json());
  } catch (_) { /* no event: the page works without it */ }
}

// Which cards have a Connect skill (GET /api/board, sockets.cards); the page works without it.
async function loadBoard() {
  try {
    const r = await fetch("/api/board");
    if (!r.ok) return;
    const b = (await r.json()) || {};
    const s = b.sockets || {};
    for (const c of s.cards || []) if (c.area) S.connect[c.id] = c.area;
    S.extents = s.extents || {};
  } catch (_) { /* no board data: no Has Connect chip */ }
}

async function main() {
  buildEvents();
  let data;
  try {
    [data] = await Promise.all([fetchCollection(), loadEvent(), loadBoard()]);
  } catch (e) {
    byId("cdchips").innerHTML = `<span>Could not load the collection</span>`;
    byId("cdgrid").innerHTML = `<div class="error">${esc(e.message || e)}</div>`;
    return;
  }
  adopt(data);
  ingest();
  restoreView();
  hero();
  buildBar();
  acct();
  render();
  const want = decodeURIComponent(location.hash.slice(1));
  if (want && S.byId[want]) openCard(want, { push: false });
}

// The account was read again outside this page (hb-shell.js): in place, with the filters, the card
// open and the draft as they are (a draft older than the file says so, cards-doc.js `readAgain`).
document.addEventListener("hb:data", async e => {
  if (!doc.data) return;   // it never loaded: the page loads again
  e.preventDefault();
  let data;
  try { [data] = await Promise.all([fetchCollection(), loadEvent(), loadBoard()]); } catch (_) { window.HBShell.again(); return; }
  readAgain(data); ingest(); hero();
  const typed = heldForm(), at = document.activeElement && document.activeElement.id;
  acct(); render();
  if (S.open) openCard(S.open, { push: false });
  typed();
  if (at && byId(at) && document.activeElement !== byId(at)) byId(at).focus({ preventScroll: true });
});
// what is typed under Change values and not applied yet, to put back once the card is drawn again
function heldForm() {
  const drawn = el => el.options ? ([...el.options].find(o => o.defaultSelected) || { value: "" }).value : el.defaultValue;
  const open = S.open, held = ["drlvl", "drbloom", "drlb"].map(byId).filter(el => el && el.value !== drawn(el)).map(el => [el.id, el.value]);
  return () => {
    if (!open || S.open !== open) return;
    for (const [id, value] of held) {
      const el = byId(id);
      if (!el) continue;
      el.value = value;
      el.dispatchEvent(new Event(id === "drlvl" ? "input" : "change"));
    }
  };
}

function buildEvents() {
  byId("cdgrid").addEventListener("click", e => {
    const t = e.target.closest(".cd-tile");
    if (t) openCard(t.dataset.id);
  });
  byId("cdpanel").addEventListener("click", e => {
    const u = e.target.closest("[data-unit]");
    if (u) {
      const names = (unitMembers().units.find(x => x[0] === u.dataset.unit) || [, []])[1];
      const on = !names.every(n => S.sel.member.has(n));
      for (const n of names) if (on) S.sel.member.add(n); else S.sel.member.delete(n);
      buildPanel(); render(); return;
    }
    const from = e.target.closest("[data-from]");
    if (from) { S.boostFrom = from.dataset.from; buildPanel(); render(); return; }
    const b = e.target.closest(".hbf-chip"); if (!b) return;
    const set = toggle(S.sel[b.dataset.f], b.dataset.v);
    if (b.dataset.f === "member") buildPanel();   // the unit names follow their members
    else b.setAttribute("aria-pressed", String(set.has(b.dataset.v)));
    render();
  });
  byId("cdactive").addEventListener("click", e => {
    if (e.target.closest("[data-clear]")) { clearFilters(); return; }
    const b = e.target.closest(".hbf-act"); if (b) dropFilter(b.dataset.f, b.dataset.v);
  });
  byId("cdev").addEventListener("click", e => {
    if (!e.target.closest("[data-act=event]")) return;
    toggle(S.sel.flag, "event"); render();
  });
  byId("cdnotes").addEventListener("click", e => {
    const b = e.target.closest("[data-act]"); if (!b) return;
    if (b.dataset.act === "discard") doDiscard();
  });
  const dlg = byId("cdacctdlg");
  byId("cdacctbtn").addEventListener("click", () => dlg.showModal());
  dlg.addEventListener("click", e => { if (e.target === dlg || e.target.closest("[data-close]")) dlg.close(); });
  byId("drclose").addEventListener("click", closeDrawer);
  byId("drprev").addEventListener("click", () => step(-1));
  byId("drnext").addEventListener("click", () => step(1));
  byId("cdsavebtn").addEventListener("click", doSave);
  byId("cddiscard").addEventListener("click", doDiscard);
  document.addEventListener("keydown", e => {
    if (!S.open) return;
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test((e.target && e.target.tagName) || "");
    if (e.key === "Escape") { e.preventDefault(); closeDrawer(); }
    else if (!typing && e.key === "ArrowRight") { e.preventDefault(); step(1); }
    else if (!typing && e.key === "ArrowLeft") { e.preventDefault(); step(-1); }
  });
}

main();
