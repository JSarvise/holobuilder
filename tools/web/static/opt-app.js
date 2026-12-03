// Optimizer page: the song stage, the options, the goal switch
// and the hand-off to the score search (opt-score.js) or the event search (opt-event.js).
// Every number on the page comes from the server; this file only lays out the choices.
import { byId, esc, fmt, dec, gap, mmss, toast, getJSON, postJSON, AC, wirePopovers, normCard, loadRanks, when, effective } from "/opt-util.js";
import { loadRanks as loadGradeRanks } from "/hb-grade.js";
import { showScoreIdle, runScore, cancelScore, forgetDetails, redrawDetails, scoreJob, stopScoreCheck, scoreOptionsMoved } from "/opt-score.js";
import { showEventIdle, runEvent, cancelEvent, eventJob, stopEventCheck, forgetEventDetails, redrawEventDetails, HL, isHighlight, highlightTile, highlightPool, hlPct } from "/opt-event.js";
import { initTargets, forgetTargetBoards, paintLists as paintTargets } from "/opt-targets.js";
import { setPowerUpNote } from "/opt-detail.js";
import { wireCardDialog } from "/opt-carddlg.js";
import { showRatingIdle, runRating, cancelRating, ratingJob, forgetPicked, fitPicked, ratingEmpty, loadRatingList, ratingHolomem, ratingHeader, openHolomemPicker, levelOptions } from "/opt-rating.js";
import { openSongPicker } from "/hb-songpick.js";
import { showMaxPoints } from "/hbd-util.js";
import { leaderOpts } from "/opt-score.js";

/* ------------------------------------------------------------------ state */
const DEFAULTS = {
  goal: "score", evgoal: "event_points", song: "", difficulty: "EXPERT", cards: "asis", boards: "develop", sort: "avg",
  boosts: 3, holopass: true, pool: "all", platform: "mobile", top: 5, evtop: 5, evsort: "avg",
  lmember: "", loutfit: "", nooverlap: false, maxpoints: false, infmats: false,
  alevel: "account", abloom: "account", aspt: "account", keephigher: false, maxresets: "-1", resetgain: "0.01", auto: false, multi: false,
  allinvited: false, norefund: false, branches: "GBRY", targets: [], lvmode: "expert", lvlo: 25,
  require: [], exclude: [],
  // each goal's own song: Score and Event remember theirs (S.song is the one shown)
  songs: {},
  // goal "rating" (opt-rating.js): the holomem, the highest level she Full Combos, and the search
  rholomem: "", rlevel: 30, rowned: true, rmode: "each", rboard: "one", rsort: "max", rsongs: "5", rteams: 3,
};
// In general "From a level": the songs at their hardest chart up to the level the player clears
// (Up to level; "Any" = 40), only those of level lvFrom() or harder
const lvTop = () => Math.max(1, Math.min(+S.rlevel || 40, 40));
const lvFrom = () => Math.max(1, Math.min(S.lvlo, lvTop()));
const KEEP = Object.keys(DEFAULTS);
const S = { ...DEFAULTS };
try { Object.assign(S, JSON.parse(localStorage.getItem("hb.optimizer") || "{}")); } catch (_) { /* private mode */ }
for (const k of ["require", "exclude", "targets"]) if (!Array.isArray(S[k])) S[k] = [];
if (!S.songs || typeof S.songs !== "object" || Array.isArray(S.songs)) S.songs = {};
S.songs = { ...S.songs };
// the goal kind a song belongs to: Score's songs, or the event's (both Event figures share one)
const songKind = goal => goal === "score" ? "score" : goal === "event_points" || goal === "event_song" ? "event" : null;
// stored before each goal kept its own song: the one song belonged to the goal stored with it
if (!Object.keys(S.songs).length && songKind(S.goal)) S.songs[songKind(S.goal)] = S.song || "";
// the event chapter the search plans for: "" = the one running now. A Spotlight event lists
// every chapter at once, each with its own holomem, bonus cards, event song and Highlight
// pool, so a later chapter can be planned ahead. Never stored: the next visit is on the clock
S.chapter = "";
// a stored "maxed-account" choice maps to "maxed": both are the same on-demand search on the maxed basis
if (S.cards === "maxed-account") S.cards = "maxed";
// boards planned by default; "Optimize Holomem Boards" off = the account's boards as they are
if (S.boards !== "current") S.boards = "develop";
{ // deep links: /optimizer?goal=event_points&song=m0342&level=27&boosts=3&holopass=1[&event=<chapter key>]
  const q = new URLSearchParams(location.search);
  if (["score", "event_points", "event_song", "rating"].includes(q.get("goal"))) S.goal = q.get("goal");
  if (S.goal === "event_points" || S.goal === "event_song") S.evgoal = S.goal;
  if (q.has("holomem")) S.rholomem = q.get("holomem") || "";
  // the song: the link's own when it names one; else the goal's own saved song (a Score link
  // without one is Every song unless Score kept a song; never the other goal's song)
  if (q.has("song")) S.song = q.get("song") || "";
  else if (songKind(S.goal)) S.song = S.songs[songKind(S.goal)] || "";
  if (q.has("level")) S.rlevel = Math.max(1, Math.min(40, Math.round(+q.get("level") || 30)));
  if (q.has("boosts")) S.boosts = Math.max(1, Math.min(10, +q.get("boosts") || 3));
  if (q.has("holopass")) S.holopass = q.get("holopass") !== "0";
  if (q.has("event")) S.chapter = q.get("event") || "";
}
fixHighlight();
// Highlight (the event's multi Live pick, opt-event.js) is an Event song and ranks by Event
// Points only: the Score goal drops it (back to Every song), Event Song Score gives way to
// Event Points. Returns true when it changed the goal
function fixHighlight() {
  if (!isHighlight(S.song)) return false;
  S.song = HL;
  if (S.goal === "score") { S.song = ""; return false; }
  // Event Song Score in Multi Live ranks by the MULTI SCORE contribution, defined on a pool too
  if (S.goal === "event_song" && !S.multi) { S.goal = S.evgoal = "event_points"; return true; }
  return false;
}
function save() {
  const kind = songKind(S.goal);
  if (kind) S.songs[kind] = S.song;
  try { localStorage.setItem("hb.optimizer", JSON.stringify(Object.fromEntries(KEEP.map(k => [k, S[k]])))); } catch (_) { /* private */ }
  const q = new URLSearchParams();
  q.set("goal", S.goal);
  if (S.song) q.set("song", S.song);
  if (S.rlevel !== 30) q.set("level", S.rlevel);
  if (S.goal === "event_points") { q.set("boosts", S.boosts); q.set("holopass", S.holopass ? "1" : "0"); }
  if (isEvent() && S.chapter) q.set("event", S.chapter);
  if (isRating()) { q.delete("song"); if (S.rholomem) q.set("holomem", S.rholomem); }
  history.replaceState(null, "", "/optimizer?" + q.toString());
}
const isEvent = () => S.goal === "event_points" || S.goal === "event_song";
const isRating = () => S.goal === "rating";
const isHL = () => isEvent() && isHighlight(S.song);
// Event Song Score ranked by Max (opt-event.js reads the same choice), solo or Multi Live; not on
// a Highlight pool: the choice is kept and comes back on one song
const evMaxOff = () => isHL();
const evMax = () => S.goal === "event_song" && S.evsort === "max" && !evMaxOff();
const setProv = html => { const p = byId("prov"); if (p) p.innerHTML = html; };

/* ------------------------------------------------------------------ data */
const D = { meta: null, songs: [], evsongs: null, event: null, cards: new Map(), wallet: null };
export const CTX = {
  S, D, out: () => byId("out"),
  song: () => D.songs.find(s => s.music_id === S.song) || null,
  card: id => D.cards.get(id) || null,
  mergeCards(doc) {
    // response card objects carry the level/bloom of THAT basis (maxed answers show maxed faces)
    const m = new Map(D.cards);
    for (const [id, c] of Object.entries(doc || {})) {
      const cat = D.cards.get(id) || {};
      // the catalogue's Outfit Skill keeps its condition; a response copy may carry it resolved
      m.set(id, normCard({ ...cat, ...c, id, costume_skill: cat.costume_skill || c.costume_skill }));
    }
    return m;
  },
  setBusy, syncPlay: () => syncPlay(), rerenderIdle: () => showIdle(),
  // goal Holomem Rating: the header line follows the account's rating once it is read
  onStatus: () => showSong(),
  // a song search served the song's other chart (`chart_check`): the header names it
  onChart: () => showSong(),
};

/* ------------------------------------------------------------------ hero */
function tint(img) {
  try {
    const c = document.createElement("canvas"); c.width = c.height = 32;
    const x = c.getContext("2d", { willReadFrequently: true }); x.drawImage(img, 0, 0, 32, 32);
    const d = x.getImageData(0, 0, 32, 32).data;
    const bins = Array.from({ length: 12 }, () => ({ w: 0, r: 0, g: 0, b: 0 }));
    const hue = (r, g, b) => { const mx = Math.max(r, g, b), mn = Math.min(r, g, b), dd = mx - mn; if (!dd) return 0;
      let h = mx === r ? ((g - b) / dd) % 6 : mx === g ? (b - r) / dd + 2 : (r - g) / dd + 4; h *= 60; return h < 0 ? h + 360 : h; };
    for (let i = 0; i < d.length; i += 4) {
      const r = d[i] / 255, g = d[i + 1] / 255, b = d[i + 2] / 255;
      const mx = Math.max(r, g, b), mn = Math.min(r, g, b), sat = mx ? (mx - mn) / mx : 0;
      if (mx < .12) continue;
      const w = sat * sat * mx, k = Math.floor(hue(r, g, b) / 30) % 12;
      Object.assign(bins[k], { w: bins[k].w + w, r: bins[k].r + r * w, g: bins[k].g + g * w, b: bins[k].b + b * w });
    }
    const best = bins.reduce((a, b) => b.w > a.w ? b : a);
    if (best.w < 2) return untint();
    const r = best.r / best.w, g = best.g / best.w, b = best.b / best.w;
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), dd = mx - mn, l = (mx + mn) / 2;
    const s = dd ? dd / (1 - Math.abs(2 * l - 1)) : 0;
    const root = document.documentElement.style;
    root.setProperty("--h", Math.round(hue(r, g, b)));
    root.setProperty("--s", Math.round(Math.min(.78, Math.max(.32, s)) * 100) + "%");
  } catch (_) { untint(); }
}
function untint() { const r = document.documentElement.style; r.setProperty("--h", 232); r.setProperty("--s", "42%"); }

function showSong() {
  const song = CTX.song();
  const art = byId("jacketart");
  if (isRating()) {
    // the holomem whose ranking is climbed stands where the jacket is
    const h = ratingHolomem(S.rholomem);
    untint();
    art.className = "o-every";
    art.innerHTML = S.rholomem ? `<img class="o-rt-face" src="/chricon/${encodeURIComponent(S.rholomem)}" alt="" onerror="this.remove()">`
      : `<i class="ico" style="--ico:url(/ui/music/ui_999_ico_music_l.png)" aria-hidden="true"></i>`;
    byId("songtitle").innerHTML = h ? `${esc(h.name)} <span class="tag">Holomem Rating</span>` : "Choose a holomem";
    byId("singer").innerHTML = h ? ratingHeader(S) : `<span>Whose high-score ranking are you climbing?</span>`;
    document.title = `${h ? h.name + " · " : ""}Holomem Rating · Optimizer`;
    return;
  }
  const diff = S.difficulty.charAt(0) + S.difficulty.slice(1).toLowerCase();
  if (isHL()) {
    // no jacket of its own: the tile the game composes (opt-event.js highlightTile), its orange
    art.className = "";
    art.innerHTML = highlightTile();
    const root = document.documentElement.style;
    root.setProperty("--h", 41); root.setProperty("--s", "78%");
    byId("songtitle").innerHTML = `Highlight <span class="tag">Event</span>`;
    // the pool before a run is read from the songs list (the search reads its own, the same rule)
    const hp = highlightPool(D);
    const tip = hp.pool.map(s => s.title).join(" · ");
    byId("singer").innerHTML = [
      D.capped ? `<span>Each song at its hardest chart up to level <span class="num">${D.capped}</span></span>` : `<span class="diff ${S.difficulty.toLowerCase()}">${esc(diff)}</span>`,
      chapterNote(),
      `<span title="${esc(tip)}"><span class="num">${fmt(hp.pool.length)}</span> songs of the event holomems</span>`,
      S.goal === "event_points" ? `<span>Highlight Bonus <span class="num">+${hlPct(S.boosts)}%</span> instead of the song length bonus</span>` : ""].join("");
    document.title = "Highlight · Optimizer";
    return;
  }
  if (song) {
    const src = `/jacket/${encodeURIComponent(song.music_id)}`;
    art.className = "";
    art.innerHTML = `<img id="jacketimg" alt="${esc(song.title)} jacket">`;
    const im = byId("jacketimg"); im.onload = () => tint(im); im.onerror = () => untint(); im.src = src;
    const evTag = isEvent() && isEventSong(song.music_id) ? ` <span class="tag">Event song</span>` : "";
    byId("songtitle").innerHTML = esc(song.title || song.music_id) + evTag;
    // one line under the title: singer, the chart's level, notes and length
    // the rows shown may be on the song's other chart (HARD against EXPERT, opt-score.js showView,
    // opt-event.js setView): each goal's own answer says so
    const v = !isRating() && D.view && D.view.song === song.music_id && !!D.view.event === isEvent() ? D.view : null;
    const shown = v ? v.difficulty : S.difficulty;
    const shownName = shown.charAt(0) + shown.slice(1).toLowerCase();
    const level = v ? v.level : song.difficulty_level;
    const gain = v && v.gain > 0
      ? ` <span class="tag" title="Its best team against ${esc(v.over.charAt(0) + v.over.slice(1).toLowerCase())}'s best team">${gap(v.gain * 100)} over ${esc(v.over.charAt(0) + v.over.slice(1).toLowerCase())}${v.estimate ? " (estimate)" : ""}</span>` : "";
    const bits = [song.singer ? esc(song.singer) : "",
      `<span class="diff ${shown.toLowerCase()}">${level != null ? `<b>${level}</b>` : ""}${esc(shownName)}</span>${gain}`,
      song.notes != null && !v ? `<span class="num">${fmt(song.notes)}</span> notes` : "",
      song.seconds != null ? `<span class="num">${mmss(song.seconds)}</span>` : ""];
    const ev = evSong(song.music_id);
    if (S.goal === "event_points" && ev && ev.length_permil != null) bits.push(`Song length bonus <span class="num">+${dec((ev.length_permil - 1000) / 10, 0)}%</span> (estimate)`);
    byId("singer").innerHTML = (isEvent() ? chapterNote() : "") + bits.filter(Boolean).map(x => `<span>${x}</span>`).join("");
    document.title = `${song.title} · Optimizer`;
  } else {
    // "in general": no single song, so no one jacket; the game's own music sprite stands in
    art.className = "o-every";
    art.innerHTML = `<i class="ico" style="--ico:url(/ui/music/ui_999_ico_music_l.png)" aria-hidden="true"></i>`;
    untint();
    byId("songtitle").textContent = "Every song";
    byId("singer").innerHTML = S.goal === "score" && S.lvmode === "range"
      ? `<span>Average over every song at its hardest chart${lvTop() >= 40 ? "" : ` up to level ${lvTop()}`}, the charts of level ${lvFrom()} or more</span>`
      : D.capped ? `<span>Average over every song at its hardest chart up to level ${D.capped}</span><span><span class="num">${fmt(D.songs.length)}</span> charts</span>`
      : `<span>Average over every song, each on its better of Expert and Hard</span><span><span class="num">${fmt(D.songs.length)}</span> songs</span>`;
    document.title = "Optimizer · hololive builder";
  }
}
const evSong = id => (D.evsongs || []).find(s => s.music_id === id) || null;

/* ------------------------------------------------------------------ event chapters */
// A Spotlight event runs one chapter per holomem, in turn. The search plans for the one
// running now unless another is chosen here (S.chapter): its Event Bonus holomem and cards,
// its event song and its Highlight pool are the chosen chapter's (/api/event?event=<key>).
const chapters = () => (D.event && D.event.chapters) || [];
const chapterWho = c => (/\(([^)]+)\)\s*$/.exec(c.title || "") || [])[1] || `Chapter ${c.number}`;
const chapterState = c => c.now ? "now" : c.ends_at_ms && c.ends_at_ms < Date.now() ? "ended" : "soon";
const chapterShown = () => { const key = D.event && D.event.event && D.event.event.key; return chapters().find(c => c.key === key) || null; };
// the header's words for a chapter that is not the running one (the running one needs none)
function chapterNote() {
  const c = chapters().length > 1 ? chapterShown() : null;
  if (!c || c.now) return "";
  return `<span class="o-chnote">Chapter ${esc(String(c.number))} · ${esc(chapterWho(c))} · ${chapterState(c) === "ended" ? "ended" : "upcoming"}</span>`;
}
function renderChapters() {
  const box = byId("chapter"), chs = chapters();
  if (!isEvent() || chs.length < 2) { box.hidden = true; box.innerHTML = ""; return; }
  const shown = chapterShown();
  box.hidden = false;
  box.innerHTML = chs.map(c => {
    const when = c.starts_at_ms ? `${new Date(c.starts_at_ms).toLocaleString()} – ${new Date(c.ends_at_ms).toLocaleString()}` : "";
    const tip = `Chapter ${c.number} · ${chapterWho(c)}${when ? ` · ${when}` : ""}${c.open ? "" : " · not in the last refresh"}`;
    return `<button type="button" data-chapter="${esc(c.key)}" class="${chapterState(c)}" aria-pressed="${!!shown && c.key === shown.key}" ${c.open ? "" : "disabled"} title="${esc(tip)}">
      ${c.chr ? `<img src="/chricon/${esc(c.chr)}" alt="" onerror="this.remove()">` : `<b>${esc(String(c.number))}</b>`}<span>${esc(chapterWho(c))}</span><small class="${chapterState(c)}">${chapterState(c)}</small></button>`;
  }).join("");
}
// the chapter's bonus rows; a chapter the last refresh no longer lists falls back to the running one
// Overlapping loads of one kind (a second chapter, level or Live Boost picked before the first
// answered): the last one ASKED wins, not the last to answer
const loadSeq = {};
const nextLoad = kind => { const n = (loadSeq[kind] || 0) + 1; loadSeq[kind] = n; return () => loadSeq[kind] === n; };
async function loadEvent() {
  const current = nextLoad("event");
  const get = key => getJSON("/api/event" + (key ? `?event=${encodeURIComponent(key)}` : ""));
  let ev = null;
  try { ev = await get(S.chapter); }
  catch (_) {
    if (!current()) return;
    if (S.chapter) { S.chapter = ""; try { ev = await get(""); } catch (_e) { ev = null; } }
  }
  if (!current()) return;
  D.event = ev;
  // the running chapter is the default, not a choice to carry
  const c = chapterShown();
  if (c && c.now) S.chapter = "";
}
const isEventSong = id => !!(D.event && (D.event.event_songs || []).includes(id));

/* ------------------------------------------------------------------ the options bar */
// One line under the header: the search basis as a summary (opens More options), the cached
// answer's provenance (opt-score.js fills #prov), and when the account was read.
const LABEL = {
  cards: { asis: "My cards", whatif: "Upgraded cards", maxed: "Maxed account" },
  boards: { develop: "Boards planned", current: "Boards as they are" },
  sort: { avg: "by Expected", max: "by Max" },
  evgoal: { event_points: "Event Points", event_song: "Event Song Score" },
};
function summary() {
  if (isRating()) return ["Holomem Rating", S.rmode === "one" ? `One team${S.rboard === "per" ? ", a setup per song" : ""}` : "A team per song",
    S.rsort === "max" ? "by Max" : "by Expected", LABEL.cards[S.cards], S.cards === "maxed" ? "" : LABEL.boards[S.boards]].filter(Boolean).join(" · ");
  if (isEvent()) return [S.chapter && chapterShown() ? `Chapter ${chapterShown().number} · ${chapterWho(chapterShown())}` : "", S.goal === "event_song" && S.multi ? "MULTI SCORE contribution" : S.goal === "event_points" && S.multi ? LABEL.evgoal[S.goal] + " · Multi Live (FEVER)" : LABEL.evgoal[S.goal], S.goal === "event_points" ? `Live Boost ${S.boosts} · HoloPass ${S.holopass ? "on" : "off"}` : LABEL.sort[evMax() ? "max" : "avg"],
    LABEL.cards[S.cards], S.cards === "maxed" ? "" : LABEL.boards[S.boards]].filter(Boolean).join(" · ");
  return [LABEL.cards[S.cards], S.cards === "maxed" ? "" : LABEL.boards[S.boards], LABEL.sort[S.sort], S.multi ? "Multi Live (FEVER)" : ""].filter(Boolean).join(" · ");
}
// "Upgraded cards" and "Maxed account" score with other account bonuses than the account's
// own (every card's level raises the Member Power-Up; the maxed account owns every card and
// poster): the sheet shows the figures the search scores with (/api/meta under the same
// levers), as holodori.best does, one line each marked with what they assume
let assumed = { q: null, v: null };
function bonusRows(M) {
  const pct = (v, div, places) => v != null ? `+${dec(v / div, places)}%` : null;
  const own = [["Memory Bonus", pct(M.memory_bonus_permil, 10, 1)], ["Member Power-Up Bonus", pct(M.power_up_permyriad, 100, 2)]];
  if (S.cards === "asis") { setPowerUpNote(null); return own.filter(r => r[1]); }
  const q = S.cards === "maxed" ? "basis=maxed"
    : new URLSearchParams({ level: S.alevel, bloom: S.abloom, sp_training: S.aspt, keep_higher: S.keephigher ? "1" : "0" }).toString();
  if (assumed.q !== q) {
    assumed = { q, v: null };
    getJSON("/api/meta?" + q).catch(() => ({})).then(m => { if (assumed.q === q) { assumed.v = m.assumed || {}; renderFresh(); } });
  }
  const A = assumed.v, wait = A ? "unavailable" : "…";
  // the team detail's Member Power-Up Bonus line says how much the search's levels raise it
  setPowerUpNote(A && A.power_up_permyriad != null && M.power_up_permyriad != null
    ? { own: M.power_up_permyriad, assumed: A.power_up_permyriad } : null);
  const note = S.cards === "maxed" ? "maxed account" : "custom levels applied";
  // "Upgraded cards" changes levels only: the posters, and so the Memory Bonus, stay the account's
  return [S.cards === "maxed" ? ["Memory Bonus", pct(A && A.memory_permil, 10, 1) || wait, note] : own[0],
    ["Member Power-Up Bonus", pct(A && A.power_up_permyriad, 100, 2) || wait, note]].filter(r => r[1]);
}
function renderFresh() {
  const M = D.meta;
  const prov = byId("prov") ? byId("prov").innerHTML : "";
  const n = moreCount();
  byId("fresh").innerHTML = `
    <span class="o-sum">${esc(summary())}</span>
    <span class="o-prov" id="prov">${prov}</span>
    <span class="when">${!M || M.error ? `Account unavailable${M && M.error ? `: ${esc(M.error)}` : ""}` : `Account read <span class="num">${esc(when(M.snapshot_mtime))}</span>`}</span>
    <button class="btn small" type="button" id="refresh"${REFRESHING ? " disabled" : ""}><svg class="i s"><use href="#i-refresh"/></svg>${REFRESHING ? "Refreshing…" : "Refresh"}</button>`;
  byId("refresh").onclick = refresh;
  const cnt = byId("optcount");
  cnt.hidden = !n; cnt.textContent = n ? `+${n}` : ""; cnt.title = n ? `${n} more option${n > 1 ? "s" : ""} set` : "";
  byId("moreopts").onclick = () => byId("more").showModal();
  // the account's own figures live in the More options sheet
  byId("acct").innerHTML = !M || M.error ? `<div><dt>Account</dt><dd>unavailable</dd></div>` : [
    M.owned != null ? ["Cards", `${M.owned} / ${M.catalogue}`] : null,
    M.boards_with_nodes != null ? ["Holomem Boards", M.boards_with_nodes] : null,
    ...bonusRows(M),
    ["Read", when(M.snapshot_mtime)],
  ].filter(Boolean).map(([k, v, note]) => `<div><dt>${k}</dt><dd class="num">${esc(String(v))}</dd>${note ? `<dd class="note">(${esc(note)})</dd>` : ""}</div>`).join("");
  const sc = byId("scenario");
  // Score and Event alike: both goals offer the maxed account, so the notice follows S.cards
  // whichever goal is shown
  sc.hidden = S.cards !== "maxed";
  const pts = M && M.max_level_board_points ? ` (${fmt(M.max_level_board_points)} Pt each)` : "";
  sc.textContent = `Every 5★ card at max level and bloom, every holomem at max level with a complete Holomem Board${pts}, no material limit.`;
}
// a refresh in flight: the button stays "Refreshing…" across re-renders and across a
// page reload (the server says so in /api/meta), so a second one is never started
let REFRESHING = false;
async function refresh() {
  REFRESHING = true; renderFresh();
  toast("Refreshing your account: cards, boards, songs. This takes a few minutes.");
  try {
    const r = await postJSON("/api/refresh", {});
    // the game refuses the account (DATE_CHANGED) until the game itself is opened once on the new
    // game day; the project never does that daily login for you
    toast(r.returncode === 0 ? "Refresh finished."
      : r.returncode === 3 ? "hololive Dreams is in maintenance: nothing was refreshed. Refresh again once it ends."
      : r.returncode === 4 ? "This PC does not have the game's build constants yet: run refresh.cmd (refresh.sh on Linux) once (it finds them in your game install). Nothing was refreshed."
      : /DATE_CHANGED/.test(r.stdout || "") ? "The game refused your account for today: open hololive Dreams once, then refresh again."
      : `Refresh exited ${r.returncode}: partial (see the server log).`);
    D.meta = await getJSON("/api/meta");
    afterRefresh();
  } catch (e) {
    toast("Refresh failed: " + e.message);
    if (/already running/.test(e.message)) return watchRefresh();
  }
  REFRESHING = false; renderFresh();
}
// the account changed: every kept team detail is dropped, and the one on screen is computed again
// on the refreshed boards, cards and cubes (only the goal on screen draws; the other just forgets)
function afterRefresh() {
  // the account moved: the target picker's boards and the assumed Power-Up are read again
  forgetTargetBoards(); assumed = { q: null, v: null }; renderFresh();
  checkFilters(true);
  if (isEvent()) { forgetDetails(); redrawEventDetails(); }
  else { forgetEventDetails(); redrawDetails(); }
}
// a refresh started before this page loaded: wait for the server to finish it
async function watchRefresh() {
  REFRESHING = true; renderFresh();
  for (;;) {
    await new Promise(ok => setTimeout(ok, 10000));
    const m = await getJSON("/api/meta").catch(() => null);
    if (m && !m.refresh_running) { D.meta = m; afterRefresh(); break; }
  }
  REFRESHING = false; renderFresh(); toast("Refresh finished.");
}

/* ------------------------------------------------------------------ options */
function setPressed(group, value) {
  group.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === String(value))));
}
function bindSeg(id, key, cast = v => v) {
  const g = byId(id);
  setPressed(g, key === "holopass" ? (S[key] ? "1" : "0") : S[key]);
  g.addEventListener("click", e => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    S[key] = cast(b.dataset.v); setPressed(g, b.dataset.v); changed(key);
  });
}
function applyGoal() {
  // Highlight ranks by Event Points only: Event Song Score is off while it is the song
  const evs = byId("evgoal").querySelector('[data-v="event_song"]');
  evs.title = isHL() ? "On Highlight, Event Song Score ranks by the MULTI SCORE contribution (Multi Live)" : "";
  document.querySelectorAll("[data-goal]").forEach(el => {
    const g = el.dataset.goal.split(" ");
    el.hidden = !(g.includes(S.goal) || (g.includes("event") && isEvent()));
  });
  byId("assumerow").hidden = S.cards !== "whatif";
  // a Maxed account's pool is the five-star catalogue: Card pool has nothing to choose there
  if (S.cards === "maxed") byId("pool").closest(".o-sel").hidden = true;
  // every card maxed: the boards are complete by definition (nothing to choose)
  byId("boardgroup").hidden = S.cards === "maxed";
  byId("resetrow").hidden = !(S.boards === "develop" && !S.infmats);
  byId("resetgainrow").hidden = byId("resetrow").hidden;
  byId("planrows").hidden = S.boards !== "develop";
  byId("refundrow").hidden = !(S.boards === "develop" && !S.infmats);
  byId("lvgroup").hidden = !!S.song || S.goal !== "score";
  // Max = a team's run if every Active skill fires; Every song averages it over the charts
  byId("sort").querySelector('[data-v="max"]').title = S.song ? "Each team's run if every Active Skill fires"
    : "Each team's average over the songs if every Active Skill fires";
  setPressed(byId("sort"), S.sort);
  // Event Song Score by Max: a Highlight row is a mean over a pool of songs, no single run
  const emx = byId("evsort").querySelector('[data-v="max"]');
  emx.disabled = evMaxOff();
  emx.title = isHL() ? "A Highlight pool has no single best run to rank by"
    : "Each team's run if every Active Skill fires";
  setPressed(byId("evsort"), evMaxOff() ? "avg" : S.evsort);
  byId("lvrow").hidden = S.lvmode !== "range";
  byId("lvlo").max = String(lvTop());
  byId("lvlo").value = String(lvFrom());
  byId("lvnote").textContent = lvTop() >= 40 ? "and up" : `to ${lvTop()}, your level`;
  byId("boostx").textContent = `×${AC[S.boosts - 1]} Event Pt`;
  setPressed(byId("goal"), isEvent() ? "event" : isRating() ? "rating" : "score");
  // Holomem Rating: each song is played at its own hardest chart within the level; the holomem leads
  byId("leadergroup").hidden = isRating();
  byId("rboardrow").hidden = S.rmode !== "one";
  byId("rteamsrow").hidden = S.rmode === "one";
  byId("change").textContent = isRating() ? "Change holomem" : "Change song";
  byId("jacket").setAttribute("aria-label", isRating() ? "Change holomem" : "Change song");
  if (!busy) byId("playlabel").textContent = isRating() ? "Find best teams" : "Find best team";
  syncPlay();
  // "All" is capped by the search mode: 8 songs for one team, 20 for a team per song
  byId("rsongs").querySelector('[data-v="all"]').textContent = S.rmode === "one" ? "Up to 8" : "All (up to 20)";
  if (isEvent()) setPressed(byId("evgoal"), S.goal);
  renderChapters();
}
// options set beyond the three the summary names (Cards, Boards, Sort): only those the goal shows
// and acts on (`effective`); Maxed account hides the board options
function moreCount() {
  const E = effective(S);
  const levers = E.targets.length || E.branches !== "GBRY" || E.maxresets !== "-1" || E.resetgain !== "0.01" || (!E.infmats && E.norefund);
  const shared = [E.lmember, E.nooverlap, E.require.length, E.exclude.length,
    E.cards !== "maxed" && E.boards === "develop" && (E.maxpoints || E.infmats || E.allinvited || levers)];
  return [...shared, E.pool !== "all", E.platform !== "mobile", E.auto, E.multi].filter(Boolean).length;
}
async function changed(key) {
  // first, before any load: a change that moves the running search's request (another goal,
  // song, holomem or option) cancels it, since its answer would not be these options'. A
  // view-only change (Teams to show, Sort on Every song) is not in its key and leaves it running
  const job = runningJob(), cancelled = !!job && job.keyNow(S) !== job.key;
  if (cancelled) job.cancel(true);
  // another goal's view takes the page: the Score answer's other-chart check has no view left
  if (key === "goal" && S.goal !== "score") stopScoreCheck();
  if (key === "goal" && !isEvent()) stopEventCheck();
  // the songs picked by hand were the holomem's within that level and owned filter
  // the songs ticked by hand belong to one holomem: another one starts from her best estimated.
  // A level or owned-filter change keeps them (reconciled with her new list, opt-rating.js),
  // an explicit "none ticked" included: the automatic pick comes only from its button
  if (key === "rholomem") forgetPicked();
  // the songs ticked by hand under the new mode's cap (One team: 8): the page says which are left out
  if (key === "rmode") {
    const gone = fitPicked(S);
    if (gone.length) toast(`One team is searched on at most 8 songs: ${gone.join(", ")} ${gone.length > 1 ? "are" : "is"} no longer ticked.`, 6000);
  }
  if (key === "pool" || key === "cards" || key === "goal") prunePins();
  if (key === "cards" && pinDraw.outfits) { const had = S.loutfit; pinDraw.outfits(); if (had && !S.loutfit) toast("A Maxed account plays 5★ outfits: the leader's outfit is back to the best she has."); }
  // Highlight: Event Song Score is the MULTI SCORE contribution, so picking it turns Multi Live on,
  // and turning Multi Live off gives way to Event Points again
  if (key === "goal" && isHL() && S.goal === "event_song" && !S.multi) {
    S.multi = true; byId("multi").checked = true;
    toast("On Highlight, Event Song Score ranks by the MULTI SCORE contribution: Multi Live (FEVER) is on.");
  }
  if (key === "multi" && fixHighlight()) { toast("Highlight ranks by Event Points without Multi Live: switched to Event Points."); key = "goal"; }
  save(); applyGoal();
  if (key === "branches") paintTargets();
  checkFilters();
  if (key === "boosts" && isEvent()) {
    D.evsongs = null;
    renderFresh(); showSong(); showIdle(true);
    await loadEventSongs(); showSong();
    return;
  }
  if (key === "rlevel") await loadSongs();
  if (key === "song") syncDifficulty();
  if (key === "chapter") { await loadEvent(); save(); renderChapters(); }
  if (key === "goal" || key === "rlevel" || key === "chapter") {
    if (isEvent()) await loadEventSongs();
    if (isEvent() && !S.song) S.song = defaultEventSong();
  }
  // the song may have changed above (an event's default song): its own chart under the level
  syncDifficulty();
  if (["rholomem", "rowned", "rmode", "rboard", "rsort", "rsongs", "rteams"].includes(key) || (key === "rlevel" && isRating())) { if (isRating()) { showSong(); renderFresh(); showIdle(); } return; }
  if (["goal", "song", "rlevel", "cards", "boards", "maxpoints", "infmats", "maxresets", "resetgain", "alevel", "abloom", "aspt", "keephigher", "allinvited", "norefund", "branches", "targets", "lvmode", "lvlo", "boosts", "holopass", "chapter"].includes(key)) { setProv(""); showSong(); renderFresh(); showIdle(); }
  else if (key === "sort" || key === "evsort" || key === "top" || key === "evtop") { renderFresh(); showIdle(true); }
  else if (isEvent()) { renderFresh(); showIdle(); }   // a leader or pinned-card change: the event answer shown no longer applies
  else { renderFresh(); if (cancelled) showIdle(true); else if (S.goal === "score") scoreOptionsMoved(S); }
}
// the one search in flight on the page, whichever goal started it
const runningJob = () => scoreJob() || eventJob() || ratingJob();

/* the More options sheet */
function wireMore() {
  byId("optboards").checked = S.boards === "develop";
  byId("optboards").addEventListener("change", e => { S.boards = e.target.checked ? "develop" : "current"; changed("boards"); });
  const checks = { nooverlap: "nooverlap", maxpoints: "maxpoints", infmats: "infmats", keephigher: "keephigher", allinvited: "allinvited", norefund: "norefund", auto: "auto", multi: "multi" };
  for (const [id, key] of Object.entries(checks)) {
    byId(id).checked = !!S[key];
    byId(id).addEventListener("change", e => { S[key] = e.target.checked; changed(key); });
  }
  byId("alevel").value = S.alevel; byId("abloom").value = S.abloom;
  byId("alevel").onchange = e => { S.alevel = e.target.value; changed("alevel"); };
  byId("maxresets").value = S.maxresets;
  byId("maxresets").onchange = e => { S.maxresets = e.target.value; changed("maxresets"); };
  byId("resetgain").value = S.resetgain;
  byId("resetgain").onchange = e => { S.resetgain = e.target.value; changed("resetgain"); };
  byId("abloom").onchange = e => { S.abloom = e.target.value; changed("abloom"); };
  byId("aspt").value = S.aspt;
  byId("aspt").onchange = e => { S.aspt = e.target.value; changed("aspt"); };
  // branches the plan may change: at least one stays on
  const paintBranches = () => byId("branches").querySelectorAll("[data-b]").forEach(b => b.setAttribute("aria-pressed", S.branches.includes(b.dataset.b)));
  paintBranches();
  byId("branches").addEventListener("click", e => {
    const b = e.target.closest("[data-b]"); if (!b) return;
    const has = S.branches.includes(b.dataset.b);
    const next = "GBRY".split("").filter(x => x === b.dataset.b ? !has : S.branches.includes(x)).join("");
    if (!next) { toast("Keep at least one branch."); return; }
    S.branches = next; paintBranches(); changed("branches");
  });
  bindSeg("lvmode", "lvmode");
  // From level: the lowest chart level kept, never above the level the player clears
  byId("lvlo").value = String(lvFrom());
  byId("lvlo").onchange = e => {
    S.lvlo = Math.max(1, Math.min(lvTop(), Math.round(+e.target.value || 1)));
    e.target.value = String(S.lvlo);
    changed("lvlo");
  };
  initTargets(S, D.cards.values(), () => changed("targets"));
  bindSeg("pool", "pool"); bindSeg("platform", "platform");
  bindSeg("rmode", "rmode"); bindSeg("rboard", "rboard"); bindSeg("rsort", "rsort"); bindSeg("rsongs", "rsongs");
  bindSeg("rteams", "rteams", Number);
  byId("rowned").checked = !!S.rowned;
  byId("rowned").addEventListener("change", e => { S.rowned = e.target.checked; changed("rowned"); });
  byId("rlevel").innerHTML = levelOptions().map(v => `<option value="${v}">${v}</option>`).join("") + `<option value="40">Any</option>`;
  byId("rlevel").value = String(S.rlevel);
  if (byId("rlevel").value !== String(S.rlevel)) { S.rlevel = 30; byId("rlevel").value = "30"; }
  byId("rlevel").onchange = e => { S.rlevel = +e.target.value; changed("rlevel"); };
  bindSeg("top", "top", Number); bindSeg("evtop", "evtop", Number); bindSeg("evsort", "evsort");
}
const pinDraw = {};
// Must include = a member of the pool: 5★ only with Card pool "5★ only" (a Score option) or with a
// Maxed account (its pool is the five-star catalogue)
const fiveOnly = () => effective(S).pool === "5star" || S.cards === "maxed";
// Card pool switched to 5★ only (or Maxed account): a member pinned below 5★ can no longer be in the team
function prunePins() {
  if (!fiveOnly()) { if (pinDraw.require) pinDraw.require(); return; }
  const drop = S.require.filter(id => D.cards.has(id) && String(D.cards.get(id).rarity) !== "5");
  if (drop.length) {
    S.require = S.require.filter(id => !drop.includes(id));
    toast(`${S.cards === "maxed" ? "A Maxed account plays 5★ cards" : "Card pool is 5★ only"}: unpinned ${drop.map(id => (D.cards.get(id) || {}).member || id).join(", ")} from Must include.`);
  }
  if (pinDraw.require) pinDraw.require();
}
function fillLeaders() {
  // every card the game has, the account's own first: a maxed basis (or a collection that adds
  // cards) plays cards the account does not hold, so the lists cannot stop at owned.json
  const owned = [...D.cards.values()].sort((a, b) => (b.owned ? 1 : 0) - (a.owned ? 1 : 0));
  const members = [...new Set(owned.map(c => c.member))].sort((a, b) => a.localeCompare(b));
  byId("lmember").insertAdjacentHTML("beforeend", members.map(m => `<option>${esc(m)}</option>`).join(""));
  const outfits = () => {
    const o = byId("loutfit");
    // a Maxed account plays her 5★ outfits only
    o.innerHTML = `<option value="">The best outfit she has</option>` + owned.filter(c => c.member === S.lmember && (S.cards !== "maxed" || String(c.rarity) === "5"))
      .map(c => `<option value="${esc(c.id)}">${esc(c.costume_name || c.id)} · ${c.rarity}★${c.owned ? "" : " · not owned"}</option>`).join("");
    o.disabled = !S.lmember; o.value = S.loutfit || "";
    if (o.value !== (S.loutfit || "")) S.loutfit = "";
  };
  byId("lmember").value = S.lmember || ""; if (byId("lmember").value !== (S.lmember || "")) S.lmember = "";
  outfits();
  pinDraw.outfits = outfits;
  byId("lmember").onchange = e => { S.lmember = e.target.value; S.loutfit = ""; outfits(); changed("lmember"); };
  byId("loutfit").onchange = e => { S.loutfit = e.target.value; changed("loutfit"); };
  // the card pins: Must include / Ban (every card, the account's own first). The leader is chosen
  // above (holomem + outfit), so there is no separate "Leader card" pin
  const label = c => `${c.member} / ${c.costume_name || c.id} (${c.rarity}★)${c.owned ? "" : " · not owned"}`;
  const byLabel = new Map(owned.map(c => [label(c), c.id]));
  byId("cardlist").innerHTML = owned.map(c => `<option value="${esc(label(c))}">`).join("");
  // Must include = a MEMBER: with Card pool "5★ only" it offers 5★ cards only; the leader pin
  // and the ban list keep every card (outfits are not in the pool filter)
  byId("cardlist").insertAdjacentHTML("afterend", `<datalist id="cardlist5">${owned.filter(c => String(c.rarity) === "5").map(c => `<option value="${esc(label(c))}">`).join("")}</datalist>`);
  const memberOK = id => !fiveOnly() || String((D.cards.get(id) || {}).rarity) === "5";
  for (const key of ["require", "exclude"]) {
    const box = byId("pin-" + key);
    const draw = () => {
      const list = key === "require" && fiveOnly() ? "cardlist5" : "cardlist";
      box.innerHTML = S[key].map(id => { const c = D.cards.get(id); return `<span class="o-chip">${esc(c ? label(c) : id)}<button type="button" data-unpin="${esc(id)}" aria-label="Remove">×</button></span>`; }).join("")
        + `<input list="${list}" placeholder="Type a holomem or outfit, pick a card${list === "cardlist5" ? " (5★ only)" : ""}" aria-label="Add a card">`;
      box.querySelector("input").addEventListener("change", e => {
        const id = byLabel.get(e.target.value);
        if (id && !S[key].includes(id) && (key !== "require" || memberOK(id))) {
          // a card is either required or banned: pinning it in one list takes it out of the other
          const other = key === "require" ? "exclude" : "require";
          if (S[other].includes(id)) { S[other] = S[other].filter(x => x !== id); pinDraw[other](); toast(`Taken out of ${other === "require" ? "Must include" : "Ban"}: a card cannot be both.`); }
          S[key] = [...S[key], id]; draw(); changed(key);
        }
        else e.target.value = "";
      });
    };
    pinDraw[key] = draw;
    box.addEventListener("click", e => { const b = e.target.closest("[data-unpin]"); if (b) { S[key] = S[key].filter(x => x !== b.dataset.unpin); draw(); changed(key); } });
    draw();
  }
}

/* ------------------------------------------------------------------ song picker */
function openPicker() {
  if (isRating()) { openHolomemPicker(byId("hmpicker"), S, chr => { S.rholomem = chr; changed("rholomem"); }); return; }
  // the shared picker (hb-songpick.js): predictive search over songs, talents and groups,
  // holodori.best-style sorts; event goals open on the songs ranked by the length bonus, best first
  const sorts = [];
  if (isEvent() && D.evsongs) {
    const rank = new Map(D.evsongs.map((s, i) => [s.music_id, i]));
    const byBonus = (a, b) => (rank.get(a.music_id) ?? 1e9) - (rank.get(b.music_id) ?? 1e9);
    // an event running with songs of its own: they open the list (each marked), then the rest
    // by the length bonus; with none the list opens on the length bonus as before
    if ((D.event && D.event.event_songs || []).length) {
      sorts.push({ key: "evsongs", label: "Event songs first", cmp: (a, b) => (isEventSong(b.music_id) - isEventSong(a.music_id)) || byBonus(a, b) });
    }
    sorts.push({ key: "event", label: "Length bonus", cmp: byBonus });
  }
  openSongPicker(byId("picker"), {
    songs: D.songs, current: S.song || (isEvent() ? null : ""), sorts,
    badge: s => isEvent() && isEventSong(s.music_id) ? "Event song" : "",
    // the event's Highlight pick (Event Points only), the first tile on an event goal
    specials: isEvent() ? [{ key: HL, title: "Highlight", sub: `Random of ${highlightPool(D).pool.length} event songs · +${hlPct(S.boosts)}%`, art: highlightTile(), words: "highlight pickup random multi live event holomems" }]
      : [{ key: "", title: "In general", sub: "Every song, on average", icon: "i-globe", words: "every song in general average" }],
    sub: s => {
      const ev = isEvent() ? evSong(s.music_id) : null;
      return ev && ev.length_permil != null
        ? `<span class="evs">+${dec((ev.length_permil - 1000) / 10, 0)}% length${isEventSong(s.music_id) ? " · event song" : ""}</span>`
        : `<span>${esc(s.singer)} · ${esc(s.difficulty || S.difficulty)} ${s.difficulty_level ?? ""}</span>`;
    },
    onPick: key => {
      S.song = key;
      if (fixHighlight()) { toast("Highlight ranks by Event Points only: switched to Event Points."); changed("goal"); return; }
      changed("song");
    },
  });
}

/* ------------------------------------------------------------------ run / idle */
let busy = false;
// Find best team(s): off while a search runs, and on Holomem Rating while no song is ticked
let filterKey = "", filterPending = false, filterIssues = [], filterError = "";
function paintFilters() {
  const reasons = filterIssues.map(i => i.reason).join(" ") || filterError;
  const off = S.cards !== "maxed" && S.boards === "develop"
    && S.targets.some(t => !S.branches.includes(t.node[0]));
  for (const [id, message] of [["filter-reasons", reasons], ["filter-summary", [reasons, off ? "Secondary target: branch off." : ""].filter(Boolean).join(" ")]]) {
    const el = byId(id); el.textContent = message; el.hidden = !message;
  }
  for (const b of document.querySelectorAll("[data-unpin]")) {
    const chip = b.closest(".o-chip"), reason = filterIssues.filter(i => i.cards.includes(b.dataset.unpin)).map(i => i.reason).join(" ");
    chip.classList.toggle("invalid", !!reason); chip.title = reason;
  }
  const leader = filterIssues.filter(i => i.leader).map(i => i.reason).join(" ");
  for (const id of ["lmember", "loutfit"]) {
    const el = byId(id); el.setAttribute("aria-invalid", String(!!leader)); el.title = leader;
  }
  syncPlay();
}
async function checkFilters(force = false) {
  const E = effective(S);
  const body = { ...leaderOpts(E), basis: E.cards === "maxed" ? "maxed" : "account", pool: E.pool, require: E.require, exclude: E.exclude };
  if (isRating() && ratingHolomem(E.rholomem)) body.leader_member = ratingHolomem(E.rholomem).name;
  const key = JSON.stringify(body);
  if (!force && key === filterKey) { paintFilters(); return; }
  filterKey = key;
  const current = nextLoad("filters");
  filterIssues = []; filterError = "";
  filterPending = !!(body.leader_member || E.require.length || E.exclude.length || E.nooverlap || E.pool !== "all");
  paintFilters();
  if (!filterPending) return;
  try {
    const reply = await postJSON("/api/search/filters", body);
    if (current()) filterIssues = reply.issues;
  } catch (_) { if (current()) { filterError = "Filter check unavailable."; filterKey = ""; } }
  if (current()) { filterPending = false; paintFilters(); }
}
function syncPlay() { byId("play").disabled = busy || filterPending || !!filterIssues.length || (isRating() && ratingEmpty()); }
function setBusy(on) {
  busy = on;
  syncPlay();
  byId("playlabel").textContent = on ? "Searching…" : isRating() ? "Find best teams" : "Find best team";
}
function showIdle(keepLive) {
  // an Event or Rating search draws its own progress over the idle view; the Score goal's idle
  // view keeps a running search's progress itself (opt-score.js idleOnDemand)
  if (busy && !scoreJob()) return;
  if (isRating()) showRatingIdle(CTX, keepLive);
  else if (isEvent()) showEventIdle(CTX, keepLive); else showScoreIdle(CTX, keepLive);
}
async function play() {
  if (busy) return;
  if (isRating()) {
    if (!S.rholomem) { toast("Choose a holomem first."); openPicker(); return; }
    runRating(CTX);
  } else if (isEvent()) {
    if (!S.song) { toast("Choose a song first."); openPicker(); return; }
    runEvent(CTX);
  } else runScore(CTX);
  byId("out").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
}
document.addEventListener("click", e => {
  // Cancel stops the search in flight, whichever goal started it
  if (e.target.closest("[data-cancel]")) { const job = runningJob(); if (job) job.cancel(false); else if (isRating()) cancelRating(); else if (isEvent()) cancelEvent(); else cancelScore(); return; }
  const c = e.target.closest("[data-close]"); if (c) { c.closest("dialog").close(); return; }
});
// a click on the backdrop closes a dialog -- only when the press began there too: a press inside
// that ends elsewhere (a dropdown opening under the pointer) would otherwise be attributed to the
// backdrop and close "More options" from its leader dropdown
document.querySelectorAll("dialog").forEach(d => {
  let fromBackdrop = false;
  d.addEventListener("pointerdown", e => { fromBackdrop = e.target === d; });
  d.addEventListener("click", e => { if (e.target === d && fromBackdrop) d.close(); });
});

/* ------------------------------------------------------------------ loading */
async function loadSongs() {
  const current = nextLoad("songs");
  try {
    // each song at its hardest chart up to the level (`songs.chart_picks`, the Holomem Rating's
    // rule); `max_level` null: the level leaves every song at its Expert chart
    const doc = await getJSON(`/api/songs?max_level=${encodeURIComponent(S.rlevel)}`);
    if (!current()) return;
    D.songs = (doc.songs || []).filter(s => s.notes != null || s.difficulty_level != null);
    D.capped = doc.max_level ?? null;
  } catch (e) { if (!current()) return; D.songs = []; D.capped = null; toast("Songs unavailable: " + e.message); }
  if (S.song && !isHighlight(S.song) && !D.songs.some(s => s.music_id === S.song)) { toast(`No chart of ${S.song} up to level ${S.rlevel}.`); S.song = ""; }
  syncDifficulty();
}
// the chart a song search scores on: the song's own pick under the level; Expert names the
// nominal chart of Every song and Highlight (their charts are picked server-side, `max_level`)
function syncDifficulty() {
  const s = !isHighlight(S.song) && S.song ? D.songs.find(x => x.music_id === S.song) : null;
  S.difficulty = (s && s.difficulty) || "EXPERT";
}
async function loadEventSongs() {
  const current = nextLoad("evsongs");
  let songs = [];
  try { songs = (await getJSON(`/api/event/songs?boosts=${S.boosts}&max_level=${encodeURIComponent(S.rlevel)}${S.chapter ? `&event=${encodeURIComponent(S.chapter)}` : ""}`)).songs || []; }
  catch (_) { songs = []; }
  if (current()) D.evsongs = songs;
}
const defaultEventSong = () => ((D.evsongs || []).find(s => s.chart_available !== false && s.length_permil != null) || {}).music_id || "";

async function init() {
  wirePopovers();
  wireCardDialog(CTX);
  const [meta, coll] = await Promise.all([
    getJSON("/api/meta").catch(e => ({ error: e.message })),
    getJSON("/api/collection").catch(() => ({ cards: [] })),
    loadRanks(), loadGradeRanks(),
  ]);
  D.meta = meta;
  showMaxPoints(meta);
  for (const c of coll.cards || []) D.cards.set(c.id, normCard(c));
  D.coll = { gen_labels: coll.gen_labels || {}, skill_bloom_step: coll.skill_bloom_step || {} };
  byId("boosts").innerHTML = AC.map((_, i) => `<option value="${i + 1}">${i + 1}</option>`).join("");
  byId("boosts").value = String(S.boosts);
  byId("boosts").onchange = e => { S.boosts = +e.target.value; changed("boosts"); };
  // Goal: Score or Event; which event figure ranks the teams is chosen in More options
  byId("goal").addEventListener("click", e => {
    const b = e.target.closest("button[data-v]"); if (!b) return;
    const g = b.dataset.v === "event" ? (S.evgoal || "event_points") : b.dataset.v === "rating" ? "rating" : "score";
    if (g !== S.goal) {
      // the goal's own song comes back (save() keeps each one); Rating has none of its own
      const kind = songKind(g);
      if (kind && kind !== songKind(S.goal)) S.song = S.songs[kind] || "";
      S.goal = g; fixHighlight();
      changed("goal");
    }
  });
  byId("evgoal").addEventListener("click", e => {
    const b = e.target.closest("button[data-v]"); if (!b || b.dataset.v === S.goal) return;
    S.goal = S.evgoal = b.dataset.v; changed("goal");
  });
  bindSeg("cards", "cards"); bindSeg("sort", "sort");
  bindSeg("holopass", "holopass", v => v === "1");
  wireMore(); fillLeaders(); prunePins();
  byId("jacket").onclick = openPicker; byId("change").onclick = openPicker; byId("play").onclick = play;
  await Promise.all([loadSongs(), loadRatingList()]);
  await loadEvent();
  byId("chapter").addEventListener("click", e => {
    const b = e.target.closest("[data-chapter]");
    if (!b || b.disabled || busy || b.getAttribute("aria-pressed") === "true") return;
    S.chapter = b.dataset.chapter; changed("chapter");
  });
  if (isEvent()) { await loadEventSongs(); if (!S.song) S.song = defaultEventSong(); }
  syncDifficulty();
  save(); applyGoal(); checkFilters(); showSong(); renderFresh(); showIdle();
  if (meta.refresh_running) watchRefresh();
}
init();
