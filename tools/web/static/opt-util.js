// Optimizer page: small shared helpers. No number is computed here; formatting only.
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
// a gap between two rows: one decimal, two when it would read 0.0 % (close teams differ by a
// few hundredths), and an exact tie without a sign
export const gap = n => Math.abs(n) < 0.0005 ? "±0%" : sgn(n, Math.abs(n) < 0.05 ? 2 : 1);
export const pct = permil => permil == null ? "—" : `+${dec(permil / 10, permil % 10 ? 1 : 0)}%`;
const diffName = d => String(d).charAt(0) + String(d).slice(1).toLowerCase();
// a chart as the game draws it: the difficulty pill, its level in the disc
export const diffBadge = (d, lv) => d ? `<span class="diff ${esc(String(d).toLowerCase())}">${lv != null ? `<b>${lv}</b>` : ""}${esc(diffName(d))}</span>` : "";
// what a song's other chart gains for a team over its own ("+1.8% vs Expert"); `own` is the figure there
export const chartGain = (played, own, ownDifficulty) => played != null && own
  ? `<span class="o-cgain">${gap((played / own - 1) * 100)} vs ${esc(diffName(ownDifficulty))}</span>` : "";
// "3 on Hard": the songs a team plays at their other chart, one chip per difficulty; hovering names them.
// `moved`: [[DIFFICULTY, title], ...]
export function chartChips(moved) {
  const on = new Map();
  for (const [d, title] of moved) on.set(d, [...(on.get(d) || []), title]);
  return [...on].map(([d, titles]) => `<span class="diff ${esc(String(d).toLowerCase())} o-cchip" data-tip="${esc(titles.map(esc).join("<br>"))}|${titles.length} on ${esc(diffName(d))}"><b>${titles.length}</b>on ${esc(diffName(d))}</span>`).join("");
}
// dates in the app's one style, "15 Oct 19:04" (HBFmt.date, /hb-format.js); the local
// fallback only covers a page loaded without that script
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const when = t => {
  if (window.HBFmt && window.HBFmt.date) return window.HBFmt.date(t);
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(String(t || ""));
  return m ? `${+m[3]} ${MON[+m[2] - 1]} ${m[4]}:${m[5]}` : "—";
};
export const mmss = s => { s = Math.round(s); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
export const thumb = id => `/cardart/thumb/${encodeURIComponent(id)}?w=160`;
export const INK = { Cute: "#F24068", Pure: "#0DC134", Happy: "#FFA712" };
export const chrOf = id => "chr-" + String(id).split("-")[1];
export const AC = [8, 16, 24, 30, 37, 42, 46, 50, 53, 56];   // Live Boost Event Pt multiplier (marathon.live_stamina_score)
// The options a goal acts on: what its panel hides travels in no request and counts in no
// summary. Holomem Rating hides the leader (she always leads), the card pool, the leader overlap
// and Multi Live; the card pool is a Score option, and a Maxed account's pool is five-star
// already (the choice is kept for My cards).
export function effective(S) {
  if (S.goal === "rating") return { ...S, lmember: "", loutfit: "", nooverlap: false, pool: "all", multi: false };
  if (S.goal !== "score") return { ...S, pool: "all" };
  if (S.cards === "maxed" && S.pool !== "all") return { ...S, pool: "all" };
  return S;
}

/* ---- the Member Power-Up typed by hand: one value per Cards choice (`puasis`, `puwhatif`, `pumaxed`,
   permyriad), null while the derived one is used ---- */
const POWER_UPS = ["asis", "whatif", "maxed"].map(cards => "pu" + cards);
export const NO_POWER_UPS = Object.fromEntries(POWER_UPS.map(k => [k, null]));
export const POWER_UP_CAP = 5000;
export const powerUpOf = S => S["pu" + S.cards] ?? null;
// what a request adds for it: nothing while the derived one is used
export const powerUpBody = S => (powerUpOf(S) == null ? {} : { power_up: powerUpOf(S) });
export const powerUpText = v => `${dec(v / 100, 2)}%`;
/** Stored values no search accepts go back to the derived one. */
export function cleanPowerUps(S) {
  for (const k of POWER_UPS) if (!Number.isInteger(S[k]) || S[k] < 0 || S[k] > POWER_UP_CAP) S[k] = null;
}

/* ---- Minimum gain per reset: nothing, unless the player asks for one ---- */
// `resetsfree` marks the options stored since nothing is the default
export const RESET_GAIN = { resetgain: "0", resetsfree: true };
/** Stored options as the page reads them: without the mark, a 0.01 % is the former default, kept
 *  with the other options whether or not it was chosen, so it becomes today's. */
export function storedOptions(o) {
  if (!o || typeof o !== "object") return {};
  return !o.resetsfree && o.resetgain === "0.01" ? { ...o, resetgain: RESET_GAIN.resetgain } : o;
}
// the bonuses a search on other cards than the account's own scores with (/api/meta under the same
// levers): null until they are read, then `arrived()`; {} when they could not be
let assumed = { q: null, v: null, waiting: new Set() };
export const forgetAssumed = () => { assumed = { q: null, v: null, waiting: new Set() }; };
export function assumedBonuses(S, arrived) {
  const q = S.cards === "maxed" ? "basis=maxed"
    : new URLSearchParams({ level: S.alevel, bloom: S.abloom, sp_training: S.aspt, keep_higher: S.keephigher ? "1" : "0" }).toString();
  if (assumed.q !== q) {
    const mine = assumed = { q, v: null, waiting: new Set() };
    getJSON("/api/meta?" + q).catch(() => ({})).then(m => { mine.v = m.assumed || {}; if (assumed === mine) for (const f of mine.waiting) f(); });
  }
  if (!assumed.v) assumed.waiting.add(arrived);
  return assumed.v;
}

// A team card's own name (the game's card title). The outfit names the leader (her Outfit Skill
// is what leading adds), so leader lines use costume_name; a card without a title falls back to it
export const cardTitle = c => (c && (c.title || c.costume_name || c.id)) || "";
// A card in the player's words: "Holomem / Card name (5★)"
export const cardName = (c, id) => c ? `${c.member} / ${cardTitle(c)} (${c.rarity}★)` : id;
// What an answer says when a failure left some of its teams out (the server's `partial`, or `unscored`
// for those another search would leave out too): one line on every page. A team left out for a reason
// (no materials for its boards, a filter) is not one
export const partialNote = doc => !doc ? "" : doc.partial ? "Incomplete: some teams could not be scored. Search again to retry them."
  : doc.unscored ? "Some teams could not be scored." : "";
// The filters a search ran with, named as the Options sheet names them
function filterNames(S, cardOf) {
  const E = effective(S), out = [];
  const outfit = E.loutfit ? " (" + ((cardOf(E.loutfit) || {}).costume_name || "one outfit") + ")" : "";
  if (E.lmember) out.push(`Leader ${E.lmember}${outfit}`);
  if (E.nooverlap) out.push("No leader overlap");
  if (E.require.length) out.push(`Must include ${E.require.map(id => cardName(cardOf(id), id)).join(", ")}`);
  if (E.exclude.length) out.push(`Ban (${E.exclude.length} card${E.exclude.length > 1 ? "s" : ""})`);
  if (E.pool === "5star") out.push("Card pool 5★ only");
  return out;
}
// A search that ends without a team because of its filters, in the player's words (the server's
// message names card ids): a Must include card outside the cards the search can use, or filters
// that leave no legal team. Null for any other failure
export function filterMiss(message, S, cardOf) {
  const msg = String(message || "");
  if (/required cards not in this pool/.test(msg)) {
    const E = effective(S);
    const why = id => {
      const c = cardOf(id) || {};
      if (S.cards !== "maxed" && !c.owned && !c.trial) return "it is not on your account; Cards set to Maxed account plays it";
      if (E.pool === "5star" && String(c.rarity) !== "5") return "Card pool is 5★ only";
      if (E.nooverlap && E.lmember && c.member === E.lmember) return `No leader overlap rules out ${E.lmember}'s cards while she leads`;
      return "the other filters rule it out";
    };
    const ids = msg.match(/card-[\w-]+/g) || [];
    const each = ids.map(id => cardName(cardOf(id), id) + " cannot be in any team of this search (" + why(id) + ")");
    return "Must include: " + (each.join("; ") || "a pinned card cannot be in any team of this search") + ".";
  }
  const names = filterNames(S, cardOf);
  const used = names.length ? " Filters: " + names.join(" · ") + "." : "";
  if (/no legal team satisfies the filters/.test(msg)) return `No team meets these filters${names.length ? `: ${names.join(" · ")}` : ""}.`;
  // the server's own words for a member pool of fewer than five holomems (`ondemand.check_legal`)
  // the server's own words for a member pool or pins no team can hold (`ondemand.check_legal`)
  const own = (from, mark) => {
    const at = msg.indexOf(mark);
    if (at < 0) return null;
    let s = msg.slice(msg.lastIndexOf(from, at)).trim();
    // the event search wraps the message (KeyError: '...'): its closing quote goes
    while (s.endsWith(QUOTE) || s.endsWith("'")) s = s.slice(0, -1);
    return s.charAt(0).toUpperCase() + s.slice(1) + "." + used;
  };
  const said = own("only ", "holomems can be members") || own("Must include holds", "Must include holds");
  if (said) return said;
  if (/no card in the pool matches the leader filter/.test(msg)) return "No card can lead with this Leader choice." + used;
  return null;
}
// the page's answer to a search that found no team for its filters, or failed
export function failedHTML(message, S, cardOf, what = "search") {
  const miss = filterMiss(message, S, cardOf);
  return miss ? `<section class="o-empty"><h2>No team for these filters</h2><p>${esc(miss)} Change or remove one of them in Options, then press <b>Find best team</b>.</p></section>`
    : `<div class="o-error">The ${what} failed: ${esc(message || "no result")}</div>`;
}

// a network failure means the app's own local engine is not answering (stopped, or restarting
// after an update): say so instead of the browser's bare "Failed to fetch"
const ENGINE_DOWN = "The app's local engine is not answering (it may be restarting after an update). Close and reopen the app; if it keeps happening, see Troubleshooting in the docs.";
async function reach(url, opts) {
  try { return await fetch(url, opts); } catch (e) {
    if (e && e.name === "AbortError") throw e;
    throw new Error(ENGINE_DOWN);
  }
}
export async function getJSON(url, opts) {
  const r = await reach(url, opts);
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

/* ---- the account an answer is of ----
   A search's job says which account it was asked on (`account`, a digest of the cards, boards, Board
   Points and materials), and its answer keeps it. Once the account was read again and says something
   else, what the answer served stays as it was: nothing more is worked out for it (its teams and its
   plan are of one account, the files of another), and the page says so where it is read. */
export const ACCOUNT_MOVED = "Your account changed since this search. Search again.";
let account = null;
export const accountMoved = of => !!of && !!account && of !== account;
/** The account as last read (`/api/meta` `account_stamp`, or a job's `account`): every note on screen follows. */
export function accountIs(now) {
  if (now) account = now;
  document.querySelectorAll("[data-account]").forEach(el => { el.hidden = !accountMoved(el.dataset.account); });
}
/** The note beside an answer of the account `of`, hidden while it is the account's; `find`: the button that searches again. */
export const accountNote = (of, find = "Find best team", cls = "o-chartnote") => !of ? ""
  : `<p class="${cls}" data-account="${esc(of)}"${accountMoved(of) ? "" : " hidden"}>Your account changed since this search. Press <b>${find}</b> to search again.</p>`;
/** A request about an answer of the account `of` (a GET without a `body`): never answered on another one, here or by the server. */
export async function askOn(of, url, body) {
  if (accountMoved(of)) throw new Error(ACCOUNT_MOVED);
  const headers = of ? { "X-HB-Account": of } : {};
  return getJSON(url, body === undefined ? { headers } : { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });
}

let toastTimer;
export function toast(msg, ms = 2600) {
  const t = byId("toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("on"), ms);
}

/* ---- the explanations that live behind the (i) buttons ---- */
export const NOTES = {
  multi: "<b>MULTI SCORE contribution</b>: your score plus 1.5 × what you score inside the fever section, if the room's fever succeeds. Your own score, record and rank count without that bonus.",
  expected: "<b>Expected Score</b>: an average run of this team, on the Holomem Boards of this result. Active Skills fire at random.",
  expected_cur: "An average run of this team, with your Holomem Boards as they are now.",
  across: "<b>Average score</b>: the mean of this team's Expected Score over every chart of the search.",
  unitscore: "No song chosen: teams are ranked by their <b>Unit Score</b>.",
  unit: "The figures the game's own <b>Unit Score Details</b> shows for this team once its Holomem Boards are as in this result.",
  run: "How the score varies from run to run when only the Active Skills' luck changes. Runs with GREATs, misses or a broken combo score lower.",
  timeline: "When each Active Skill can fire on this song; the % is its chance. Special Skills fire at the song's five Special cues.",
  reset_price: "The same team with fewer resets: none, or only those that each earn 0.2 % / 0.05 % of the score.",
  ev_points: "<b>Event Pt per Live</b>, from the score, the Event Bonus, the Live Boosts and HoloPass. The song length bonus is an estimate. The Song Score Bonus is not counted: whether it raises Event Pt is not known.",
  ev_song: "<b>Event Song Score</b>: the score raised by the largest Song Score Bonus among the five members.",
};
export const info = key => `<button class="o-info" type="button" data-note="${key}" aria-label="About this" aria-expanded="false">i</button>`;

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
  return `<div class="o-grade ${cls}" style="--g:${GCOL[g[1]] || "var(--grade-c)"}" role="img" aria-label="Grade ${g[1]}${g[2]}"><span>${g[1]}${g[2] ? `<sup>${g[2]}</sup>` : ""}</span></div>`;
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
    if (!t) { if (!e.target.closest(".o-tlw")) tip.hidden = true; return; }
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
  root.querySelectorAll(".o-reveal:not(.in)").forEach(el => io ? io.observe(el) : el.classList.add("in"));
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

/* ---- the last answer survives leaving the page: sessionStorage, per browser
   tab, stamped by the server (`answers_stamp`: the account read, the charts, the version, the scoring
   model) and with the account it is of (`of`), so a refresh or an update in between drops it ---- */
export function stash(name, ctx, value, of = null) {
  try { sessionStorage.setItem("hb.optimizer." + name, JSON.stringify({ read: (ctx.D.meta || {}).answers_stamp ?? null, account: of, value })); }
  catch (_) { /* too large or private mode: the answer just is not kept */ }
}
export function unstash(name, ctx) {
  try {
    const s = JSON.parse(sessionStorage.getItem("hb.optimizer." + name) || "null");
    return s && s.read === ((ctx.D.meta || {}).answers_stamp ?? null) && !accountMoved(s.account) ? s.value : null;
  } catch (_) { return null; }
}

// A team card that opens the card dialog (opt-carddlg.js): its id and the level, Bloom and
// Limit Break this view drew it with (the "As scored" column).
export function cardHook(c) {
  const at = (k, a) => (c && c[k] != null ? ` data-${a}="${esc(c[k])}"` : "");
  return `data-card="${esc((c && c.id) || "")}"${at("level", "lv")}${at("bloom", "bl")}${at("limit_break", "lb")} tabindex="0" role="button" aria-haspopup="dialog" aria-label="${esc(((c && c.member) || "") + " card details")}"`;
}

// Each result card AS THE SEARCH SCORED IT (with "max level, bloom 5" a card must show the
// maxed level and bloom, not the account's own, and a card not owned must still show one):
// POST /api/card-states applies the search's levers to the collection the way the scorer does.
const STATES = new Map();
let statesKey = "";
export function withState(card) {
  const s = card && STATES.get(card.id);
  return s ? { ...card, level: s.level, bloom: s.bloom, limit_break: s.limit_break, trial: s.trial } : card;
}
// resolves true when the states changed (the caller redraws once); the same request twice is a no-op.
// `of`: the account of the answer the cards are in; once it moved the cards keep the levels they had
export async function loadStates(ids, assumptions, of = null) {
  const uniq = [...new Set(ids.filter(Boolean))].sort();
  const key = JSON.stringify([assumptions || null, uniq, of]);
  if (key === statesKey) return false;
  statesKey = key;
  if (accountMoved(of)) { const had = STATES.size > 0; STATES.clear(); return had; }
  try {
    const d = await askOn(of, "/api/card-states", { ids: uniq, ...(assumptions ? { assumptions } : {}) });
    // a later call (other levers, other cards) asked since: its answer is the one to keep
    if (statesKey !== key) return false;
    STATES.clear();
    for (const [k, v] of Object.entries(d.states || {})) STATES.set(k, v);
    return true;
  } catch (_) { return false; }
}
