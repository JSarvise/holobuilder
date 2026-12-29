// Optimizer page: the song stage, the options, the goal switch
// and the hand-off to the score search (opt-score.js) or the event search (opt-event.js).
// Every number on the page comes from the server; this file only lays out the choices.
import { byId, esc, fmt, dec, gap, mmss, toast, getJSON, postJSON, AC, wirePopovers, normCard, loadRanks, when, cardTitle, NO_POWER_UPS, cleanPowerUps, RESET_GAIN, storedOptions, powerUpOf, powerUpText, assumedBonuses, forgetAssumed } from "/opt-util.js";
import { loadRanks as loadGradeRanks } from "/hb-grade.js";
import { showScoreIdle, runScore, cancelScore, forgetDetails, redrawDetails, scoreJob, stopScoreCheck, scoreOptionsMoved } from "/opt-score.js";
import { showEventIdle, runEvent, cancelEvent, eventJob, stopEventCheck, forgetEventDetails, redrawEventDetails, HL, isHighlight, highlightTile, highlightPool, hlPct } from "/opt-event.js";
import { forgetTargetBoards, paintLists as paintTargets } from "/opt-targets.js";
import { bindOptions, closeOnBackdrop, setPressed } from "/opt-options.js";
import { setPowerUpNote } from "/opt-detail.js";
import { forgetGlyphs } from "/opt-boardplan.js";
import { wireCardDialog } from "/opt-carddlg.js";
import { showRatingIdle, runRating, cancelRating, ratingJob, forgetPicked, fitPicked, ratingEmpty, loadRatingList, rereadRating, ratingHolomem, ratingHeader, openHolomemPicker, levelOptions, songCount } from "/opt-rating.js";
import { openSongPicker } from "/hb-songpick.js";
import { REFRESH_START, runRefresh, waitRefresh, isRefreshing } from "/hb-refresh.js";
import { showMaxPoints } from "/hbd-util.js";

/* ------------------------------------------------------------------ state */
const DEFAULTS = {
  goal: "score", evgoal: "event_points", song: "", difficulty: "EXPERT", cards: "asis", boards: "develop", sort: "avg",
  boosts: 3, holopass: true, pool: "all", platform: "mobile", top: 5, evtop: 5, evsort: "avg",
  lmember: "", loutfit: "", nooverlap: false, maxpoints: false, infmats: false,
  alevel: "account", abloom: "account", aspt: "account", keephigher: false, ...NO_POWER_UPS, maxresets: "-1", ...RESET_GAIN, auto: false, multi: false,
  allinvited: false, norefund: false, branches: "GBRY", targets: [], lvmode: "expert", lvlo: 25,
  require: [], exclude: [],
  // each goal's own song: Score and Event remember theirs (S.song is the one shown)
  songs: {},
  // goal "rating" (opt-rating.js): the holomem, the highest level she Full Combos, and the search
  rholomem: "", rlevel: 30, rowned: true, rmode: "each", rboard: "one", rsort: "max", rsongs: "auto", rsongsauto: true, rteams: 3,
};
// In general "From a level": the songs at their hardest chart up to the level the player clears
// (Up to level; "Any" = 40), only those of level lvFrom() or harder
const lvTop = () => Math.max(1, Math.min(+S.rlevel || 40, 40));
const lvFrom = () => Math.max(1, Math.min(S.lvlo, lvTop()));
const KEEP = Object.keys(DEFAULTS);
const S = { ...DEFAULTS };
try {
  const kept = storedOptions(JSON.parse(localStorage.getItem("hb.optimizer") || "{}"));
  // stored before "auto" existed: every visit wrote its default, "5", so it is no choice
  if (kept.rsongs === "5" && !kept.rsongsauto) kept.rsongs = "auto";
  Object.assign(S, kept, { rsongsauto: true });
} catch (_) { /* private mode */ }
// the options a link from Upgrades sets for its own search, each with the player's stored value:
// `save` keeps writing the stored one while the option still holds the link's value, so the visit
// never becomes the player's choice (one the player changes here is theirs again)
const held = {};
function holdLink(values) {
  for (const [k, v] of Object.entries(values)) {
    if (!(k in held)) held[k] = { stored: S[k] };
    held[k].link = v;
    S[k] = v;
  }
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
for (const k of ["require", "exclude", "targets"]) if (!Array.isArray(S[k])) S[k] = [];
cleanPowerUps(S);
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
// a team linked from Upgrades ("View in Optimizer"): its outfit leads and its five are Must include,
// pinned once the cards are read (the leader pin names her holomem), then searched (`linkedTeam`).
// `trial`: a new card of the team the account does not own, tried as owned only on the player's
// click (`tryLinked`); `bloom`: a card whose bloom the team was valued with is not applied here
let linkTeam = null;
// Upgrades' two bases as the Optimizer's cards: My cards on boards planned within the materials
// (All 50 ranks: on Max Holomem Board Pt, still within the materials), and "My cards, upgraded" at
// level and bloom Max on Max Holomem Board Pt with unlimited materials
const LINK_CARDS = {
  asis: { cards: "asis", boards: "develop", maxpoints: false, infmats: false, allinvited: false },
  all50: { cards: "asis", boards: "develop", maxpoints: true, infmats: false, allinvited: false },
  maxed: { cards: "whatif", alevel: "max", abloom: "5", aspt: "account", keephigher: false, boards: "develop",
    maxpoints: true, infmats: true, allinvited: false },
};
// how Upgrades scores a team: a manual run on mobile, solo, every song up to the level, the boards'
// four branches with refunds, as many resets as gain anything, no board targets of the player's
const LINK_PLAY = { platform: "mobile", auto: false, multi: false, lvmode: "expert", branches: "GBRY", targets: [],
  norefund: false, maxresets: "-1", ...RESET_GAIN, ...NO_POWER_UPS };
// a new card tried from a link: Upgrades' new card, level 80, limit break 4, bloom 0
const LINK_TRIAL = { level: 80, bloom: 0, limit_break: 4 };
{ // deep links: /optimizer?goal=event_points&song=m0342&level=27&boosts=3&holopass=1[&event=<chapter key>][&sort=avg|max]
  //   [&cards=asis|maxed][&leader=<card>&members=<five cards>[&trial=<card>][&bloom=<card>]]
  const q = new URLSearchParams(location.search);
  if (["score", "event_points", "event_song", "rating"].includes(q.get("goal"))) S.goal = q.get("goal");
  if (S.goal === "event_points" || S.goal === "event_song") S.evgoal = S.goal;
  if (q.has("holomem")) S.rholomem = q.get("holomem") || "";
  // the song: the link's own when it names one; else the goal's own saved song (a Score link
  // without one is Every song unless Score kept a song; never the other goal's song)
  if (q.has("song")) S.song = q.get("song") || "";
  else if (songKind(S.goal)) S.song = S.songs[songKind(S.goal)] || "";
  const members = (q.get("members") || "").split(",").filter(Boolean);
  const fromUpgrades = S.goal === "score" && q.get("leader") && members.length === 5;
  // a link from Upgrades sets its level and order for this visit only (`holdLink`)
  const set = fromUpgrades ? holdLink : o => Object.assign(S, o);
  if (q.has("level")) set({ rlevel: Math.max(1, Math.min(40, Math.round(+q.get("level") || 30))) });
  if (q.has("boosts")) S.boosts = Math.max(1, Math.min(10, +q.get("boosts") || 3));
  if (q.has("holopass")) S.holopass = q.get("holopass") !== "0";
  if (q.get("multi") === "1" || q.get("multi") === "0") S.multi = q.get("multi") === "1";
  if (q.has("event")) S.chapter = q.get("event") || "";
  // the order: Expected (avg) or Max, as Upgrades links one objective
  if (q.get("sort") === "avg" || q.get("sort") === "max") set({ sort: q.get("sort") });
  if (fromUpgrades) {
    linkTeam = { leader: q.get("leader"), members, trial: q.get("trial") || "", bloom: q.get("bloom") || "",
      maxed: q.get("cards") === "maxed", search: location.search };
    // the cards Upgrades scored on: My cards (the default; at All 50 ranks), or its cards maxed
    holdLink({ ...LINK_CARDS[linkTeam.maxed ? "maxed" : q.get("rank") === "all50" ? "all50" : "asis"], ...LINK_PLAY });
  }
}
// the linked team pinned: true when every card of it is known, "trial" when its new card is not
// the account's yet (nothing pinned until it is tried); the pins are the page's own (kept, shown in
// More options, cleared there), the card pool every rarity and nothing of it excluded
function linkedTeam() {
  if (!linkTeam) return false;
  const L = D.cards.get(linkTeam.leader);
  if (!L || !linkTeam.members.every(id => D.cards.has(id))) {
    toast("The linked team has a card this page does not know.");
    return false;
  }
  const t = linkTeam.trial && D.cards.get(linkTeam.trial);
  if (t && !t.owned && !t.trial) return "trial";
  const six = new Set([L.id, ...linkTeam.members]);
  holdLink({ nooverlap: false, pool: "all" });
  Object.assign(S, { lmember: L.member, loutfit: L.id, require: [...linkTeam.members],
    exclude: S.exclude.filter(id => !six.has(id)) });
  return true;
}
// the linked new card as the Collection holds it, when the player's own entry (or trial) has other
// values than Upgrades' new card: "Lv 40 · LB 0 · ✿3", else "". On "My cards, upgraded" every card
// is at level and bloom Max: no difference to tell
function trialDiffers() {
  const id = linkTeam && linkTeam.trial;
  if (!id || linkTeam.maxed) return "";
  const c = D.cards.get(id);
  const entry = ((D.collDoc || {}).cards || {})[id];
  if (!c || c.owned || (entry == null && !c.trial)) return "";
  if (c.level === LINK_TRIAL.level && c.bloom === LINK_TRIAL.bloom && c.limit_break === LINK_TRIAL.limit_break) return "";
  return `Lv ${c.level ?? "?"} · LB ${c.limit_break ?? "?"} · ✿${c.bloom ?? "?"}`;
}
normalizeSong();
function normalizeSong() {
  if (isHighlight(S.song)) S.song = S.goal === "score" ? "" : HL;
}
function save() {
  const kind = songKind(S.goal);
  if (kind) S.songs[kind] = S.song;
  // an option a link from Upgrades set, and the player has not changed since: their stored value
  for (const k of Object.keys(held)) if (!same(S[k], held[k].link)) delete held[k];
  const kept = k => (k in held ? held[k].stored : S[k]);
  try { localStorage.setItem("hb.optimizer", JSON.stringify(Object.fromEntries(KEEP.map(k => [k, kept(k)])))); } catch (_) { /* private */ }
  const q = new URLSearchParams();
  q.set("goal", S.goal);
  if (S.song) q.set("song", S.song);
  if (isHL()) q.set("multi", S.multi ? "1" : "0");
  if (S.rlevel !== 30) q.set("level", S.rlevel);
  if (S.goal === "event_points") { q.set("boosts", S.boosts); q.set("holopass", S.holopass ? "1" : "0"); }
  if (isEvent() && S.chapter) q.set("event", S.chapter);
  if (isRating()) { q.delete("song"); if (S.rholomem) q.set("holomem", S.rholomem); }
  history.replaceState(null, "", "/optimizer?" + q.toString());
}
const isEvent = () => S.goal === "event_points" || S.goal === "event_song";
const isRating = () => S.goal === "rating";
const isHL = () => isEvent() && isHighlight(S.song);
// Event Song Score ranked by Max (opt-event.js reads the same choice), solo or Multi Live, on one
// song or a Highlight pool (the mean of each song's Max)
const evMax = () => S.goal === "event_song" && S.evsort === "max";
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
  onStatus: () => { setPressed(byId("rsongs"), songCount(S)); showSong(); },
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
    byId("songtitle").innerHTML = h ? `${esc(h.name)} <span class="tag">Holomem Rating</span>` : "Choose a holomem"; byId("songtitle").title = "";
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
    byId("songtitle").innerHTML = `Highlight <span class="tag">Event</span>`; byId("songtitle").title = "";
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
    byId("songtitle").title = song.title || song.music_id;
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
    byId("songtitle").textContent = "Every song"; byId("songtitle").title = "";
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
// the holomem in "Title (Pekora)", else a title that is the holomem's name alone ("Nakiri Ayame")
const chapterWho = c => (/\(([^)]+)\)\s*$/.exec(c.title || "") || [])[1] || c.title || `Chapter ${c.number}`;
// "Chapter 2 · Pekora"; a chapter with no title, or titled by its number, is "Chapter 1" alone
const chapterLabel = c => { const n = `Chapter ${c.number}`, who = chapterWho(c); return who === n ? n : `${n} · ${who}`; };
const chapterState = c => c.now ? "now" : c.ends_at_ms && c.ends_at_ms < Date.now() ? "ended" : "soon";
const chapterShown = () => { const key = D.event && D.event.event && D.event.event.key; return chapters().find(c => c.key === key) || null; };
// the header's words for a chapter that is not the running one (the running one needs none)
function chapterNote() {
  const c = chapters().length > 1 ? chapterShown() : null;
  if (!c || c.now) return "";
  return `<span class="o-chnote">${esc(chapterLabel(c))} · ${chapterState(c) === "ended" ? "ended" : "upcoming"}</span>`;
}
function renderChapters() {
  const box = byId("chapter"), chs = chapters();
  if (!isEvent() || chs.length < 2) { box.hidden = true; box.innerHTML = ""; return; }
  const shown = chapterShown();
  box.hidden = false;
  box.innerHTML = chs.map(c => {
    const when = c.starts_at_ms ? `${new Date(c.starts_at_ms).toLocaleString()} – ${new Date(c.ends_at_ms).toLocaleString()}` : "";
    const tip = `${chapterLabel(c)}${when ? ` · ${when}` : ""}${c.open ? "" : " · not in the last refresh"}`;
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
  const hand = powerUpOf(S), cards = LABEL.cards[S.cards] + (hand == null ? "" : ` · Member Power-Up ${powerUpText(hand)} set by hand`);
  if (isRating()) return ["Holomem Rating", S.rmode === "one" ? `One team${S.rboard === "per" ? ", a setup per song" : ""}` : "A team per song",
    S.rsort === "max" ? "by Max" : "by Expected", cards, S.cards === "maxed" ? "" : LABEL.boards[S.boards]].filter(Boolean).join(" · ");
  if (isEvent()) return [S.chapter && chapterShown() ? chapterLabel(chapterShown()) : "", S.goal === "event_song" && S.multi ? "MULTI SCORE contribution" : S.goal === "event_points" && S.multi ? LABEL.evgoal[S.goal] + " · Multi Live (FEVER)" : LABEL.evgoal[S.goal], S.goal === "event_points" ? `Live Boost ${S.boosts} · HoloPass ${S.holopass ? "on" : "off"}` : LABEL.sort[evMax() ? "max" : "avg"],
    cards, S.cards === "maxed" ? "" : LABEL.boards[S.boards]].filter(Boolean).join(" · ");
  return [cards, S.cards === "maxed" ? "" : LABEL.boards[S.boards], LABEL.sort[S.sort], S.multi ? "Multi Live (FEVER)" : ""].filter(Boolean).join(" · ");
}
// "Upgraded cards" and "Maxed account" score with other account bonuses than the account's
// own (every card's level raises the Member Power-Up; the maxed account owns every card and
// poster): the sheet shows the figures the search scores with (/api/meta under the same
// levers), as holodori.best does, one line each marked with what they assume
function bonusRows(M) {
  const pct = (v, div, places) => v != null ? `+${dec(v / div, places)}%` : null, hand = powerUpOf(S);
  const own = [["Memory Bonus", pct(M.memory_bonus_permil, 10, 1)], ["Member Power-Up Bonus", pct(M.power_up_permyriad, 100, 2)]];
  if (hand != null) own[1] = ["Member Power-Up Bonus", pct(hand, 100, 2), "set by hand"];
  if (S.cards === "asis") { setPowerUpNote(hand == null ? null : { own: M.power_up_permyriad, assumed: hand, hand: true }); return own.filter(r => r[1]); }
  const A = assumedBonuses(S, renderFresh), wait = A ? "unavailable" : "…";
  // the team detail's Member Power-Up Bonus line says how much the search's levels raise it, or that
  // it was typed
  setPowerUpNote(hand != null ? { own: M.power_up_permyriad, assumed: hand, hand: true } : A && A.power_up_permyriad != null && M.power_up_permyriad != null
    ? { own: M.power_up_permyriad, assumed: A.power_up_permyriad } : null);
  const note = S.cards === "maxed" ? "maxed account" : "custom levels applied";
  // "Upgraded cards" changes levels only: the posters, and so the Memory Bonus, stay the account's
  return [S.cards === "maxed" ? ["Memory Bonus", pct(A && A.memory_permil, 10, 1) || wait, note] : own[0],
    hand != null ? own[1] : ["Member Power-Up Bonus", pct(A && A.power_up_permyriad, 100, 2) || wait, note]].filter(r => r[1]);
}
function renderFresh() {
  const M = D.meta;
  const prov = byId("prov") ? byId("prov").innerHTML : "";
  const n = O.count();
  byId("fresh").innerHTML = `
    <span class="o-sum" title="${esc(summary())}">${esc(summary())}</span>
    <span class="o-prov" id="prov">${prov}</span>
    <span class="when">${!M || M.error ? `Account unavailable${M && M.error ? `: ${esc(M.error)}` : ""}` : `Account read <span class="num">${esc(when(M.snapshot_mtime))}</span>`}</span>
    <button class="btn small" type="button" id="refresh"${isRefreshing() ? " disabled" : ""}><svg class="i s"><use href="#i-refresh"/></svg>${isRefreshing() ? "Refreshing…" : "Refresh"}</button>`;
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
// (hb-refresh.js, shared with the Holowork page's button)
async function refresh() {
  toast(REFRESH_START);
  const r = await runRefresh(renderFresh, toast);
  toast(r.text, r.note ? 8000 : undefined);  // a note asks for something: time to read it
  if (!r.ran) return;
  try {
    D.meta = r.meta || await getJSON("/api/meta");
    await afterRefresh();
  } catch (e) {
    toast("Refresh failed: " + e.message);
  }
}
// the account changed: every kept team detail is dropped, and the one on screen is computed again
// on the refreshed boards, cards and cubes (only the goal on screen draws; the other just forgets)
async function afterRefresh() {
  // the account moved: the target picker's boards and the assumed Power-Up are read again
  forgetTargetBoards(); forgetGlyphs(); forgetAssumed(); renderFresh();
  O.check(true);
  if (isEvent()) { forgetDetails(); redrawEventDetails(); }
  else { forgetEventDetails(); redrawDetails(); }
  await reread();
}
// Everything the page read when it opened, read again and drawn where it is on screen: the songs,
// the cards, the event, the grades and the Holomem Rating. The answer on screen stays (and the
// search running), and none starts.
async function reread() {
  if (window.HBShell && window.HBShell.current) window.HBShell.current();
  showMaxPoints(D.meta);
  await Promise.all([loadSongs(true), loadCards(), loadRanks(), loadGradeRanks(true), rereadRating(CTX),
    loadEvent().then(() => (isEvent() ? loadEventSongs() : null))]);
  if (isEvent() && !S.song) S.song = defaultEventSong();
  syncDifficulty();
  O.cardsMoved(); renderChapters(); showSong(); renderFresh(); syncPlay();
  // a view with no answer yet says what the event holds: it is drawn again
  if (isEvent() && !byId("out").querySelector(".o-sel > .o-team")) showIdle(true);
  if (byId("picker").open || byId("hmpicker").open) openPicker();
}
// read again by another page's Refresh, or outside the app (hb-shell.js)
document.addEventListener("hb:data", async e => {
  e.preventDefault();
  const meta = await getJSON("/api/meta").catch(() => null);
  if (!meta) { window.HBShell.again(); return; }
  D.meta = meta;
  await afterRefresh();
});
// a refresh started before this page loaded: wait for the server to finish it
async function watchRefresh() {
  const r = await waitRefresh(renderFresh);
  D.meta = r.meta; await afterRefresh(); toast(r.text);
}

/* ------------------------------------------------------------------ options */
// the sheet's own choices, shared with Challenge Live (opt-options.js)
const O = bindOptions(S, D, { changed: key => changed(key), filtered: () => syncPlay(),
  ledBy: () => (isRating() && ratingHolomem(S.rholomem) ? ratingHolomem(S.rholomem).name : "") });
const { bindSeg } = O;
function applyGoal() {
  document.querySelectorAll("[data-goal]").forEach(el => {
    const g = el.dataset.goal.split(" ");
    el.hidden = !(g.includes(S.goal) || (g.includes("event") && isEvent()));
  });
  O.show();
  byId("lvgroup").hidden = !!S.song || S.goal !== "score";
  // Max = a team's run if every Active skill fires; Every song averages it over the charts
  byId("sort").querySelector('[data-v="max"]').title = S.song ? "Each team's run if every Active Skill fires"
    : "Each team's average over the songs if every Active Skill fires";
  setPressed(byId("sort"), S.sort);
  // Event Song Score by Max: on a Highlight pool, the mean over the pool of each song's Max
  byId("evsort").querySelector('[data-v="max"]').title = isHL()
    ? "Each team's mean over the pool if every Active Skill fires" : "Each team's run if every Active Skill fires";
  setPressed(byId("evsort"), S.evsort);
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
  setPressed(byId("rsongs"), songCount(S));
  if (isEvent()) setPressed(byId("evgoal"), S.goal);
  renderChapters();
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
  if (key === "pool" || key === "cards" || key === "goal") O.prunePins();
  if (key === "cards") O.outfitsMoved();
  save(); applyGoal();
  O.check();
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
  if (["goal", "song", "rlevel", "cards", "boards", "maxpoints", "infmats", "maxresets", "resetgain", "alevel", "abloom", "aspt", "keephigher", "powerup", "allinvited", "norefund", "branches", "targets", "lvmode", "lvlo", "boosts", "holopass", "chapter"].includes(key)) { setProv(""); showSong(); renderFresh(); showIdle(); }
  else if (key === "sort" || key === "evsort" || key === "top" || key === "evtop") { renderFresh(); showIdle(true); }
  else if (isEvent()) { renderFresh(); showIdle(); }   // a leader or pinned-card change: the event answer shown no longer applies
  // a Rating answer is only for the options it ran with: it leaves the page, and comes back if they do
  else { renderFresh(); if (cancelled || isRating()) showIdle(true); else if (S.goal === "score") scoreOptionsMoved(S); }
}
// Another page changed the stored targets (Protect on the Holowork page): take them as if they
// had been picked here, before this page saves its own state over them
globalThis.addEventListener?.("storage", e => {
  if (e.key !== "hb.optimizer" || !e.newValue) return;
  let t;
  try { t = JSON.parse(e.newValue).targets; } catch (_) { return; }
  if (!Array.isArray(t) || JSON.stringify(t) === JSON.stringify(S.targets)) return;
  S.targets = t;
  paintTargets();
  changed("targets");
});
// the one search in flight on the page, whichever goal started it
const runningJob = () => scoreJob() || eventJob() || ratingJob();

/* the More options sheet */
function wireMore() {
  O.wire();
  O.bindChecks(["multi"]);
  bindSeg("lvmode", "lvmode");
  // From level: the lowest chart level kept, never above the level the player clears
  byId("lvlo").value = String(lvFrom());
  byId("lvlo").onchange = e => {
    S.lvlo = Math.max(1, Math.min(lvTop(), Math.round(+e.target.value || 1)));
    e.target.value = String(S.lvlo);
    changed("lvlo");
  };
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
    specials: isEvent() ? [{ key: HL, title: "Highlight", sub: `${highlightPool(D).pool.length} songs of the event holomems${S.goal === "event_points" ? ` · +${hlPct(S.boosts)}%` : ""}`, art: highlightTile(), words: "highlight pickup random multi live event holomems" }]
      : [{ key: "", title: "In general", sub: "Every song, on average", icon: "i-globe", words: "every song in general average" }],
    sub: s => {
      const ev = isEvent() ? evSong(s.music_id) : null;
      return ev && ev.length_permil != null
        ? `<span class="evs">+${dec((ev.length_permil - 1000) / 10, 0)}% length${isEventSong(s.music_id) ? " · event song" : ""}</span>`
        : `<span><span class="sp-who">${esc(s.singer)}</span><span class="sp-lv">· ${esc(s.difficulty || S.difficulty)} ${s.difficulty_level ?? ""}</span></span>`;
    },
    onPick: key => {
      S.song = key;
      changed("song");
    },
  });
}

/* ------------------------------------------------------------------ run / idle */
let busy = false;
// Find best team(s): off while a search runs, and on Holomem Rating while no song is ticked
function syncPlay() { byId("play").disabled = busy || O.blocked() || (isRating() && ratingEmpty()); }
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
  // a run of the player's own: its answer is no longer the one kept from before the link
  const out = byId("out");
  if (out && out.classList) out.classList.remove("o-linkwait");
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
closeOnBackdrop();

/* ------------------------------------------------------------------ loading */
// `keep`: read again; the songs known stay if the answer fails
async function loadSongs(keep) {
  const current = nextLoad("songs");
  try {
    // each song at its hardest chart up to the level (`songs.chart_picks`, the Holomem Rating's
    // rule); `max_level` null: the level leaves every song at its Expert chart
    const doc = await getJSON(`/api/songs?max_level=${encodeURIComponent(S.rlevel)}`);
    if (!current()) return;
    D.songs = (doc.songs || []).filter(s => s.notes != null || s.difficulty_level != null);
    D.capped = doc.max_level ?? null;
  } catch (e) { if (!current() || keep) return; D.songs = []; D.capped = null; toast("Songs unavailable: " + e.message); }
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

async function loadCards() {
  const coll = await getJSON("/api/collection").catch(() => null);
  if (!coll) return;
  for (const c of coll.cards || []) D.cards.set(c.id, normCard(c));
  // the collection document as the file holds it (`document_on_disk`: else an empty one stands in)
  D.collDoc = coll.document_on_disk ? coll.document : null;
  D.coll = { gen_labels: coll.gen_labels || {}, skill_bloom_step: coll.skill_bloom_step || {} };
}

async function init() {
  wirePopovers();
  wireCardDialog(CTX);
  const [meta] = await Promise.all([
    getJSON("/api/meta").catch(e => ({ error: e.message })),
    loadCards(), loadRanks(), loadGradeRanks(),
  ]);
  D.meta = meta;
  showMaxPoints(meta);
  // before the options are drawn: they show the linked team's pins
  const linked = linkedTeam();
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
      S.goal = g; normalizeSong();
      changed("goal");
    }
  });
  byId("evgoal").addEventListener("click", e => {
    const b = e.target.closest("button[data-v]"); if (!b || b.dataset.v === S.goal) return;
    S.goal = S.evgoal = b.dataset.v; changed("goal");
  });
  bindSeg("sort", "sort");
  bindSeg("holopass", "holopass", v => v === "1");
  wireMore();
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
  save(); applyGoal(); O.check(); showSong(); renderFresh(); showIdle();
  if (meta.refresh_running) watchRefresh();
  if (linked) linkNote(linked);
  // a linked team is scored at once: the search with its six cards pinned answers that team
  // (not when the card tried has the player's own values: the note says so first)
  if (linked === true && !meta.refresh_running && !trialDiffers()) { toast("Team from Upgrades: its leader and members are pinned in More options.", 6000); play(); }
}
// above the answer, kept while it is redrawn: the linked new card to try, or the bloom not applied
function linkNote(linked) {
  const name = id => { const c = D.cards.get(id) || {}; return `${c.member || id} · ${cardTitle(c) || ""}`; };
  const b = linkTeam.bloom && D.cards.get(linkTeam.bloom);
  // the card tried with the player's own values, not Upgrades' level 80, limit break 4, bloom 0
  const own = trialDiffers();
  const differs = own ? `<small>${esc(own)} in your Collection · Upgrades: Lv 80 · LB 4 · ✿0</small>` : "";
  const html = linked === "trial"
    ? `<span>${esc(name(linkTeam.trial))} · not owned</span>${differs}<button type="button" class="btn small primary" id="lktry"
        title="Saved as a card you are trying (Collection), level 80, limit break 4, bloom 0, until the next account refresh">Try as owned</button>`
    : own ? `<span>${esc(name(linkTeam.trial))}</span>${differs}`
    : b ? `<span>${esc(name(linkTeam.bloom))}: bloom not applied</span><small>bloom ${esc(b.bloom ?? "?")} here</small>` : "";
  // Every song: each song on its own boards here, one set of boards for all in Upgrades
  const every = !S.song ? `<small>Boards set per song here (Upgrades: one set)</small>` : "";
  if (!html && !every) return;
  byId("out").insertAdjacentHTML("beforebegin", `<p class="o-warn" id="lknote">${html}${every}</p>`);
  // the answer below is the one kept from before the link, not the linked team: dimmed until
  // the card is tried (or the player runs a search)
  if (linked === "trial") byId("out").classList.add("o-linkwait");
  const btn = byId("lktry");
  if (btn) btn.onclick = () => tryLinked(btn);
}
// the linked new card tried as owned through the Collection's own write (`POST /api/collection`,
// its `trial` list and the card's values) on the document as it is now, then the link itself
// again (the page's own address no longer carries the team, `save`): the team is pinned and
// searched. Without a collection document nothing is written.
async function tryLinked(btn) {
  btn.disabled = true;
  try {
    const now = await getJSON("/api/collection");
    // only into the player's own file: without one the server stands an empty document in
    if (!now || !now.document_on_disk || !now.document || typeof now.document !== "object") throw new Error("no collection file to add the card to");
    const doc = JSON.parse(JSON.stringify(now.document));
    const id = linkTeam.trial;
    doc.trial = [...new Set([...(doc.trial || []), id])].sort();
    doc.cards = { ...(doc.cards || {}) };
    if (!doc.cards[id]) doc.cards[id] = { ...LINK_TRIAL };
    await postJSON("/api/collection", doc);
    location.replace("/optimizer" + linkTeam.search);
  }
  catch (e) { btn.disabled = false; toast("Could not try the card: " + e.message, 6000); }
}
init();
