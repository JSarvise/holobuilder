// Sandbox page: one team, scored live by POST /api/sandbox. This file holds the team, the
// settings and the pickers; sb-detail.js draws the figures. Nothing is written anywhere but
// the browser's localStorage ("hb.sandbox"): the account and the server stay untouched.
import { byId, esc, fmt, mmss, toast, getJSON, normCard, thumb, chrOf } from "/opt-util.js";
import { openSongPicker } from "/hb-songpick.js";
import { init as initDetail, refresh } from "/sb-detail.js";
import { init as initProcs } from "/sb-procs.js";

/* ------------------------------------------------------------------ state */
const KEY = "hb.sandbox";
// the keys Sandbox shares with the Optimizer ("hb.optimizer"): copied once, on the first visit
const SHARED = { rlevel: 30, lvmode: "expert", lvlo: 25, platform: "mobile", auto: false, multi: false, song: "" };
// the Optimizer's "Up to level" choices (opt-rating.js), then Any (= 40)
const LEVELS = [20, 22, 24, 25, 26, 27, 28, 29, 30, 31, 32];
const six = () => [null, null, null, null, null, null];
// team: [leader, member 1..5] as set; ov: per slot null (account values) or {level, bloom, sp};
// base: the loaded team (Reset all, and the deltas' baseline); follow + target, or a pinned
// order (5 member ids); pins: proc pins [{card, window, state}]
export const S = { ...SHARED, team: six(), ov: six(), base: six(), follow: true, target: "song", order: null, pins: [] };
let stored = null;
try { stored = JSON.parse(localStorage.getItem(KEY) || "null"); } catch (_) { /* private mode */ }
if (stored && typeof stored === "object") Object.assign(S, stored);
else {
  try {
    const o = JSON.parse(localStorage.getItem("hb.optimizer") || "{}");
    for (const k of Object.keys(SHARED)) if (o[k] !== undefined) S[k] = o[k];
  } catch (_) { /* nothing to copy */ }
}
for (const k of ["team", "ov", "base"]) S[k] = Array.from({ length: 6 }, (_, i) => (Array.isArray(S[k]) && S[k][i]) || null);
if (!Array.isArray(S.pins)) S.pins = [];
if (!["song", "all"].includes(S.target)) S.target = "song";
if (!S.follow && !(Array.isArray(S.order) && S.order.length === 5)) { S.follow = true; S.order = null; }
const lvTop = () => Math.max(1, Math.min(+S.rlevel || 40, 40));
export const lvFrom = () => Math.max(1, Math.min(+S.lvlo || 1, lvTop()));

export function save() {
  try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (_) { /* private mode */ }
}

/* ------------------------------------------------------------------ data */
export const D = { cards: new Map(), songs: [], decks: [] };
export const card = id => (id && D.cards.get(id)) || null;
export const song = () => D.songs.find(s => s.music_id === S.song) || null;
export const difficulty = () => (song() || {}).difficulty || "EXPERT";
// the account's values for a card; a card not owned starts at level 1, bloom 0, SP training 0
export function acct(id) {
  const c = card(id);
  return c && c.owned ? { level: c.level ?? 1, bloom: c.bloom ?? 0, sp: c.limit_break ?? 0 } : { level: 1, bloom: 0, sp: 0 };
}
export const cur = s => S.ov[s] || acct(S.team[s]);
// the card's limits: the level cap at that SP training, its max bloom, the highest SP training
export function caps(id, sp) {
  const c = card(id) || {};
  const byLb = Array.isArray(c.level_caps_by_limit_break) ? c.level_caps_by_limit_break : [];
  return { level: byLb[sp] ?? c.level_cap ?? 1, bloom: c.max_bloom ?? 0, sp: byLb.length ? Math.min(4, byLb.length - 1) : 4 };
}
// what the baseline sends per slot: account values (null), a card not owned at its starting values
export const accountOv = team => team.map(id => (card(id) || {}).owned ? null : { level: 1, bloom: 0, sp: 0 });
export const complete = team => team.every(Boolean);

/* ------------------------------------------------------------------ edits */
export function changed() {
  save(); showSong(); refresh();
}
export function setField(s, field, raw) {
  const id = S.team[s]; if (!id) return;
  const v = { ...cur(s) };
  const lim = caps(id, field === "sp" ? +raw : v.sp);
  v[field] = Math.max(field === "level" ? 1 : 0, Math.min(lim[field], Math.round(+raw || 0)));
  v.level = Math.max(1, Math.min(caps(id, v.sp).level, v.level));   // a lower SP training lowers the cap
  const a = acct(id);
  S.ov[s] = (card(id) || {}).owned && v.level === a.level && v.bloom === a.bloom && v.sp === a.sp ? null : v;
  changed();
}
export const resetField = (s, field) => setField(s, field, acct(S.team[s])[field]);
export function swap(s, id) {
  const old = S.team[s];
  S.team[s] = id;
  S.ov[s] = accountOv([id])[0];
  if (s > 0 && S.order) S.order = S.order.map(x => (x === old ? id : x));
  if (s > 0 && S.order && !old) S.order = null;
  if (!S.follow && !(S.order && S.order.length === 5 && S.order.every(Boolean))) { S.follow = true; S.order = null; }
  if (!complete(S.base) && complete(S.team)) S.base = S.team.slice();   // a team built by hand is the loaded one
  changed();
}
function loadDeck(d, note = "") {
  S.team = [d.leader || null, ...Array.from({ length: 5 }, (_, i) => d.members[i] || null)];
  S.ov = six(); S.base = S.team.slice(); S.follow = true; S.target = "song"; S.order = null;
  setNote([note, d.leader_note ? `Leader: ${d.leader_note}; her best owned card stands in.` : ""].filter(Boolean).join(" "));
  changed();
  const empty = S.team.findIndex(x => !x);
  if (empty >= 0) openCardPicker(empty);
}
function resetAll() {
  if (!complete(S.base)) { toast("No loaded team to go back to."); return; }
  S.team = S.base.slice(); S.ov = accountOv(S.team); S.follow = true; S.target = "song"; S.order = null;
  changed();
}
function setNote(text) { const n = byId("sbnote"); n.textContent = text; n.hidden = !text; }

/* ------------------------------------------------------------------ header */
function showSong() {
  const sg = song();
  const art = byId("jacketart");
  if (!sg) { art.innerHTML = ""; byId("songtitle").textContent = "Choose a song"; byId("singer").innerHTML = ""; return; }
  art.innerHTML = `<img alt="${esc(sg.title)} jacket" src="/jacket/${encodeURIComponent(sg.music_id)}">`;
  byId("songtitle").textContent = sg.title || sg.music_id;
  const d = difficulty(), dn = d.charAt(0) + d.slice(1).toLowerCase();
  byId("singer").innerHTML = [sg.singer ? esc(sg.singer) : "",
    `<span class="diff ${esc(d.toLowerCase())}">${sg.difficulty_level != null ? `<b>${esc(sg.difficulty_level)}</b>` : ""}${esc(dn)}</span>`,
    sg.notes != null ? `<span class="num">${fmt(sg.notes)}</span> notes` : "",
    sg.seconds != null ? `<span class="num">${mmss(sg.seconds)}</span>` : ""].filter(Boolean).map(x => `<span>${x}</span>`).join("");
  document.title = `${sg.title} · Sandbox`;
}
function openSongs() {
  openSongPicker(byId("picker"), {
    songs: D.songs, current: S.song,
    sub: s => `<span>${esc(s.singer)} · ${esc(s.difficulty || "")} ${s.difficulty_level ?? ""}</span>`,
    onPick: key => { if (!key) return; S.song = key; changed(); },
  });
}

/* ------------------------------------------------------------------ options sheet */
function setPressed(group, value) {
  group.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === String(value))));
}
function bindSeg(id, key, after = changed) {
  const g = byId(id);
  setPressed(g, S[key]);
  g.addEventListener("click", e => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    S[key] = b.dataset.v; setPressed(g, b.dataset.v); after();
  });
}
function wireOptions() {
  byId("moreopts").onclick = () => byId("more").showModal();
  const lvrow = () => { byId("lvrow").hidden = S.lvmode !== "range"; byId("lvlo").max = String(lvTop()); byId("lvlo").value = String(lvFrom()); };
  byId("rlevel").innerHTML = LEVELS.map(v => `<option value="${v}">${v}</option>`).join("") + `<option value="40">Any</option>`;
  byId("rlevel").value = String(S.rlevel);
  if (byId("rlevel").value !== String(S.rlevel)) { S.rlevel = 30; byId("rlevel").value = "30"; }
  byId("rlevel").onchange = async e => { S.rlevel = +e.target.value; lvrow(); await loadSongs(); changed(); };
  bindSeg("lvmode", "lvmode", () => { lvrow(); changed(); });
  byId("lvlo").onchange = e => { S.lvlo = Math.max(1, Math.min(lvTop(), Math.round(+e.target.value || 1))); lvrow(); changed(); };
  lvrow();
  bindSeg("platform", "platform");
  for (const k of ["auto", "multi"]) {
    byId(k).checked = !!S[k];
    byId(k).addEventListener("change", e => { S[k] = e.target.checked; changed(); });
  }
}

/* ------------------------------------------------------------------ saved decks */
function openDecks() {
  const name = chr => { for (const c of D.cards.values()) if (chrOf(c.id) === chr) return c.member; return chr; };
  const groups = new Map();
  D.decks.forEach((d, i) => { if (!groups.has(d.holomem)) groups.set(d.holomem, []); groups.get(d.holomem).push([d, i]); });
  byId("decklist").innerHTML = D.decks.length ? [...groups].map(([chr, list]) => `<section class="sb-dgroup">
      <h4>${esc(name(chr))}</h4>
      ${list.map(([d, i]) => `<button class="sb-deck" type="button" data-deck="${i}">
        <span class="sb-dname"><b>${esc(d.name || "Deck " + d.number)}</b><small>Deck ${esc(d.number)}${d.leader_note ? " · leader: " + esc(d.leader_note) : ""}</small></span>
        <span class="sb-dcards">${[d.leader, ...d.members].map((id, k) => id
          ? `<img src="${thumb(id)}" alt="${esc((card(id) || {}).member || id)}" title="${esc(((card(id) || {}).member || id) + (k ? "" : " (leader)"))}" loading="lazy">`
          : `<i></i>`).join("")}</span></button>`).join("")}</section>`).join("")
    : `<p class="v-noresult">No saved deck in the account data.</p>`;
  byId("decks").showModal();
}

/* ------------------------------------------------------------------ the card picker (as Compare's) */
const CP = { s: 0, own: "owned", elem: "", rar: "" };
const slotName = s => (s === 0 ? "Leader" : "Member " + s);
export function openCardPicker(s) {
  CP.s = s;
  byId("ctitle").textContent = slotName(s);
  byId("cq").value = "";
  setPressed(byId("cown"), CP.own); setPressed(byId("celem"), CP.elem); setPressed(byId("crar"), CP.rar);
  drawCardGrid();
  if (!byId("cardpick").open) byId("cardpick").showModal();
  byId("cq").focus();
}
function drawCardGrid() {
  const q = byId("cq").value.trim().toLowerCase();
  // members are distinct holomems; the leader is a slot of its own and may also be a member
  const taken = CP.s === 0 ? new Set() : new Set(S.team.filter((id, i) => id && i > 0 && i !== CP.s).map(id => (card(id) || {}).member));
  const list = [...D.cards.values()].filter(c => (CP.own === "all" || c.owned) && (!CP.elem || c.type === CP.elem) && (!CP.rar || c.rarity === +CP.rar)
    && (!q || `${c.member} ${c.costume_name || ""} ${c.title || ""}`.toLowerCase().includes(q)))
    .sort((a, b) => b.rarity - a.rarity || String(a.member).localeCompare(String(b.member)));
  byId("ccount").textContent = `${list.length} card${list.length === 1 ? "" : "s"}`;
  byId("cgrid").innerHTML = list.slice(0, 240).map(c => {
    const off = taken.has(c.member);
    return `<button class="v-ctile" type="button" data-card="${esc(c.id)}" ${off ? "disabled" : ""} ${S.team[CP.s] === c.id ? 'aria-current="true"' : ""}
        title="${off ? esc(c.member) + " is already a member of this team" : esc(c.member + " / " + (c.costume_name || ""))}">
      ${window.HBCard.face(c, { role: false, w: 200 })}
      <b>${esc(c.costume_name || c.title || c.id)}</b><span>${esc(c.member)}${c.owned ? "" : " · not owned"}</span></button>`;
  }).join("") || `<p class="v-noresult">No card matches. Clear a filter or show every card.</p>`;
}
function wireCardPicker() {
  byId("cq").oninput = drawCardGrid;
  for (const [id, key] of [["cown", "own"], ["celem", "elem"], ["crar", "rar"]]) {
    byId(id).addEventListener("click", e => { const b = e.target.closest("button[data-v]"); if (!b) return; CP[key] = b.dataset.v; setPressed(byId(id), CP[key]); drawCardGrid(); });
  }
  byId("cgrid").addEventListener("click", e => {
    const b = e.target.closest("[data-card]"); if (!b || b.disabled) return;
    if (S.team[CP.s] !== b.dataset.card) swap(CP.s, b.dataset.card);
    // on to the next empty slot, or close
    const next = S.team.findIndex(c => !c);
    if (next >= 0) openCardPicker(next); else byId("cardpick").close();
  });
}

/* ------------------------------------------------------------------ loading */
async function loadSongs() {
  try {
    const doc = await getJSON(`/api/songs?max_level=${encodeURIComponent(S.rlevel)}`);
    D.songs = (doc.songs || []).filter(s => s.notes != null || s.difficulty_level != null);
  } catch (e) { D.songs = []; toast("Songs unavailable: " + e.message); }
  if (!song() && D.songs.length) {
    if (S.song) toast(`No chart of ${S.song} up to level ${S.rlevel}: showing ${D.songs[0].title}.`);
    S.song = D.songs[0].music_id;
  }
}
document.addEventListener("click", e => {
  const c = e.target.closest("[data-close]"); if (c) { c.closest("dialog").close(); return; }
  const d = e.target.closest("[data-deck]");
  if (d) { byId("decks").close(); loadDeck(D.decks[+d.dataset.deck]); }
});
// a click on the backdrop closes a dialog, only when the press began there too
document.querySelectorAll("dialog").forEach(d => {
  let fromBackdrop = false;
  d.addEventListener("pointerdown", e => { fromBackdrop = e.target === d; });
  d.addEventListener("click", e => { if (e.target === d && fromBackdrop) d.close(); });
});

async function init() {
  const [coll, decks] = await Promise.all([
    getJSON("/api/collection").catch(() => ({ cards: [] })),
    getJSON("/api/decks").catch(() => ({ available: false })),
    loadSongs(),
  ]);
  for (const c of coll.cards || []) D.cards.set(c.id, normCard(c));
  D.decks = decks.available ? decks.decks || [] : [];
  wireOptions(); wireCardPicker();
  byId("jacket").onclick = openSongs; byId("change").onclick = openSongs;
  byId("loaddeck").onclick = openDecks; byId("resetall").onclick = resetAll;
  const ctx = { S, D, card, song, difficulty, acct, cur, caps, accountOv, complete, lvFrom, save, changed, setField, resetField, openCardPicker };
  initDetail(ctx); initProcs(ctx);
  const has = S.team.some(Boolean);
  const lost = S.team.some(id => id && !card(id));
  if (has && !lost) { changed(); return; }
  const note = lost ? "A card of your last team is no longer in the catalogue: opened your first saved deck." : "";
  if (D.decks.length) { loadDeck(D.decks[0], note); return; }
  S.team = six(); S.ov = six(); S.base = six(); S.order = null; S.follow = true;
  setNote(lost ? "A card of your last team is no longer in the catalogue, and the account has no saved deck." : "");
  changed(); openCardPicker(0);
}
init();
