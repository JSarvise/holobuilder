// Compare page: small shared helpers. No number is computed here; formatting only.
// Copied from opt-util.js (the Optimizer page) and adapted to the .v- prefix, so the two
// pages never depend on each other's files.
export const byId = id => document.getElementById(id);
const QUOTE = String.fromCharCode(34);   // spelled out: a quote inside a regex trips test_js_syntax
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", [QUOTE]: "&quot;" };
const ESC_RE = new RegExp("[&<>" + QUOTE + "]", "g");
export const esc = s => String(s ?? "").replace(ESC_RE, c => ESC[c]);
const NF = new Intl.NumberFormat("en-US");
export const fmt = n => (n == null || Number.isNaN(+n)) ? "—" : NF.format(Math.round(+n));
export const dec = (n, d) => (+n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
// a share of runs (0 to 1): what can happen never reads 0 %, nor what can fail 100 %
export const chance = (p, d = 2) => {
  const x = p * 100, least = 10 ** -d;
  return p <= 0 ? "0%" : p >= 1 - 1e-12 ? "100%" : x < least ? `under ${dec(least, d)}%` : x > 100 - least ? `over ${dec(100 - least, d)}%` : `${dec(x, d)}%`;
};
export const sgn = (n, d = 1) => (n >= 0 ? "+" : "−") + dec(Math.abs(n), d) + "%";
export const sgnN = n => (n >= 0 ? "+" : "−") + fmt(Math.abs(n));
export const mmss = s => { s = Math.round(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
export const thumb = id => `/cardart/thumb/${encodeURIComponent(id)}?w=160`;
export const INK = { Cute: "#F24068", Pure: "#0DC134", Happy: "#FFA712" };
// A team card's own name (the game's card title); the leader is named by her outfit instead. A
// card without a title falls back to the outfit
export const cardTitle = c => (c && (c.title || c.costume_name || c.id)) || "";
export const LETTERS = ["A", "B", "C", "D"];
export const MAX_TEAMS = 4;

export async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  const raw = await r.text();
  let body;
  try { body = raw ? JSON.parse(raw) : {}; } catch (_) {
    throw new Error(`HTTP ${r.status}: the server did not answer JSON (${raw.slice(0, 120)})`);
  }
  if (!r.ok) throw new Error(body.error || body.message || `HTTP ${r.status}`);
  return body;
}
export const postJSON = (url, body, signal) => getJSON(url, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });

let toastTimer;
export function toast(msg) {
  const t = byId("toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), 2600);
}

/* ---- the explanations behind the (i) buttons ---- */
export const NOTES = {
  route: "Every team under the same options, against team A.",
  shared: "<b>From scratch</b> scores every team on one shared board plan. This is the same team on boards planned for it alone.",
  cached: "The score the Optimizer gave this team, on boards planned for it alone: it can differ from this page's.",
  expected: "<b>Expected Score</b>: an average run on this chart. Active Skills fire at random.",
  across: "<b>Average score</b>: the mean of the team's Expected Score over every chart of this difficulty.",
  unitscore: "No song chosen: teams are compared by their <b>Unit Score</b>.",
  max: "The score if every Active Skill fires.",
  unit: "The figures the game's own <b>Unit Score Details</b> shows for this team on these Holomem Boards.",
  run: "How the score varies from run to run when only the Active Skills' luck changes. Runs with GREATs, misses or a broken combo score lower.",
  timeline: "When each Active Skill can fire on this song; the % is its chance. Special Skills fire at the song's five Special cues.",
  gates: "The Outfit and Passive Skills that need members of one generation or element.",
  skills: "What each skill would add on its own; the rows do not add up to the Score Bonus.",
  driver: "A guide to why, not an exact split of the score difference.",
};
export const info = key => `<button class="v-info" type="button" data-note="${key}" aria-label="About this" aria-expanded="false">i</button>`;

/* ---- grades: GET /api/ranks (the master's LiveDeckEvaluationRank and LiveScoreEvaluationRank) ---- */
let RANKS = null;
export async function loadRanks() {
  try { const r = await getJSON("/api/ranks"); RANKS = r && r.available !== false ? r : null; } catch (_) { RANKS = null; }
  return RANKS;
}
// [threshold, letter, superscript], highest first; empty until /api/ranks answered (no badge then, never a guess)
const sup = g => g.plus ? (g.plus === 1 ? "+" : g.plus === 2 ? "++" : `+${g.plus}`) : "";
const table = rows => (rows || []).map(g => [g.threshold, g.letter, sup(g)]).sort((a, b) => b[0] - a[0]);
export const unitGrades = () => table(RANKS && RANKS.unit_score);
export function songGrades(musicId) {
  const s = RANKS && RANKS.song; if (!s) return [];
  return table(s.groups[(s.exceptions || {})[musicId] || s.default_group]);
}
const GCOL = { S: "var(--grade-s)", A: "var(--grade-a)", B: "var(--grade-b)", C: "var(--grade-c)", D: "var(--grade-c)" };
export function badge(v, table, cls = "") {
  const g = table.find(([t]) => v >= t); if (!g) return "";
  return `<div class="v-grade ${cls}" style="--g:${GCOL[g[1]] || "var(--grade-c)"}" role="img" aria-label="Grade ${g[1]}${g[2]}"><span>${g[1]}${g[2] ? `<sup>${g[2]}</sup>` : ""}</span></div>`;
}

/* ---- popovers and tooltips ---- */
export function place(el, x, y) {
  el.hidden = false;
  const w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = Math.min(x + 14, innerWidth - w - 12) + "px";
  el.style.top = (y + 16 + h > innerHeight ? y - h - 12 : y + 16) + "px";
}
let popBtn = null;
export function closePop() { byId("pop").hidden = true; if (popBtn) popBtn.setAttribute("aria-expanded", "false"); popBtn = null; }
export function wirePopovers() {
  document.addEventListener("click", e => {
    const nb = e.target.closest("[data-note]");
    if (nb) {
      e.preventDefault(); e.stopPropagation();
      if (popBtn === nb) return closePop();
      closePop(); popBtn = nb; nb.setAttribute("aria-expanded", "true");
      const p = byId("pop"); p.innerHTML = NOTES[nb.dataset.note] || ""; const r = nb.getBoundingClientRect();
      p.hidden = false; p.style.left = Math.min(r.left - 8, innerWidth - p.offsetWidth - 12) + "px";
      p.style.top = (r.bottom + 8 + p.offsetHeight > innerHeight ? r.top - p.offsetHeight - 8 : r.bottom + 8) + "px";
      return;
    }
    if (!e.target.closest("#pop")) closePop();
  }, true);
  document.addEventListener("keydown", e => { if (e.key === "Escape") closePop(); });
  addEventListener("scroll", closePop, { passive: true });
  document.addEventListener("mouseover", e => {
    const t = e.target.closest("[data-tip]"); const tip = byId("tip");
    if (!t) { if (!e.target.closest(".v-tlw")) tip.hidden = true; return; }
    const [a, b, c] = t.dataset.tip.split("|");
    tip.innerHTML = `<b>${a}</b><div><span class="num">${b}</span>${c ? ` · ${c}` : ""}</div>`;
    place(tip, e.clientX, e.clientY);
  });
  document.addEventListener("mousemove", e => { const t = e.target.closest("[data-tip]"); if (t) place(byId("tip"), e.clientX, e.clientY); });
}

/* ---- section reveal ---- */
const io = "IntersectionObserver" in window
  ? new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }),
    { rootMargin: "0px 0px -40px 0px" }) : null;
export function reveal(root = document) {
  root.querySelectorAll(".v-reveal:not(.in)").forEach(el => io ? io.observe(el) : el.classList.add("in"));
}

/* ---- the leader's Outfit Skill in plain words ---- */
const STAT = { all_stats: "all parameters", sense: "Sense", technique: "Technique", performance: "Performance" };
export function outfitText(sk, gameText) {
  // the game's own sentence (/api/collection costume_text) when served; else one line built from the parsed skill
  if (gameText) return gameText;
  if (!sk) return "";
  let t = sk.family === "stat_up" && STAT[sk.effect_type]
    ? `+${dec(sk.magnitude, Number.isInteger(sk.magnitude) ? 0 : 1)}% to ${STAT[sk.effect_type]}` : `${sk.family} · ${sk.effect_type}`;
  const c = sk.condition || {};
  if (c.kind === "generation" || c.kind === "type") t += ` with ${c.count} ${c.target} members`;
  else if (c.kind === "leader_generation") t += ` when the leader is ${c.target}`;
  else if (c.kind && c.kind !== "ungated") t += ` (condition: ${c.kind})`;
  return t;
}

/* ---- one card shape for the face: rarity as an int ---- */
export function normCard(c) {
  const r = typeof c.rarity === "number" ? c.rarity : parseInt(String(c.rarity || "3"), 10) || 3;
  return { ...c, rarity: r };
}
