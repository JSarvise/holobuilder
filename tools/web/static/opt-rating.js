// Optimizer page, goal "Rating": the Holomem Rating (the game's per-holomem high-score
// ranking). Your rating, rank and borders on the chosen holomem, the songs that count for her,
// and the searches (POST /api/rating/run + SSE): a team per song, or one team for all of them.
// Every number comes from the server (rating_mode.py, hbuilder.domain.rating).
import { byId, esc, fmt, gap, toast, getJSON, postJSON, thumb, when, info, NOTES, cardHook, stash, unstash, effective, filterMiss, diffBadge, cardTitle, powerUpBody, partialNote, accountIs, accountNote } from "/opt-util.js";
import { score } from "/hb-grade.js";
import { progressCard } from "/opt-progress.js";
import { assumptionsOf, renderTeams, forgetDetails, estimate, titleCase } from "/opt-score.js";

NOTES.rating = "Your three best songs of hers added up, each worth its highest score divided by 5,000, rounded up. "
  + "Only solo and unit songs she sings count, with her leading. The ranking is weekly and closes on Monday at 5:00.";
NOTES.ratingmax = "Max: the run if every Active Skill fires; the ranking keeps your best run. Expected: an average run.";
NOTES.ratinggain = "What her rating gains if you reach this score: only your three best songs count.";

let list = null;          // GET /api/rating: every holomem, your rating and rank on each
let status = null;        // GET /api/rating/status for {holomem, level, owned}
let statusKey = "";
let picked = null;        // the songs chosen by hand (music ids), or null when the run chooses them
let result = null;        // {key, doc, account, cards}: the account it was searched on, and its cards then
let live = null;          // {key, job, es, ctx, songs: Map}
let pc = null;            // the progress card
let plan = null;          // {key, searched}: how many songs a run with none ticked searches, as the server says
let selSong = null;       // the song whose teams are laid out below the list (a music id)
let teamSel = 0;         // one team for every song: which of the served teams is shown

// the last answer comes back when the page is opened again (opt-util.stash, per browser tab, as the
// Score and Event goals keep theirs); a refresh of the account drops it
let restored = false;
function remember(ctx) {
  if (result) stash("rating", ctx, { result: { ...result, cards: undefined }, selSong, teamSel, picked: picked ? [...picked] : null }, result.account);
}
function restore(ctx) {
  restored = true;
  const k = unstash("rating", ctx);
  if (!k || !k.result) return;
  result = { ...k.result, cards: new Map(ctx.D.cards) }; selSong = k.selSong || null; teamSel = k.teamSel || 0;
  picked = Array.isArray(k.picked) ? new Set(k.picked) : null;
}

const LEVELS = [20, 22, 24, 25, 26, 27, 28, 29, 30, 31, 32];
const statusQuery = S => `holomem=${encodeURIComponent(S.rholomem)}&max_level=${S.rlevel}&owned=${S.rowned ? 1 : 0}`;
// the options a run acts on (`effective`): a hidden Score option never starts another run
const runKey = (S0, ticks = picked) => { const S = effective(S0); return JSON.stringify([S.rholomem, S.rlevel, S.rowned, S.rmode, S.rboard, S.rsort, S.rmode === "one" ? 0 : S.rteams,
  ticks ? [...ticks].sort() : null, S.cards, S.boards, S.maxpoints, S.infmats, S.platform, S.auto, S.pool,
  S.cards === "whatif" ? [S.alevel, S.abloom, S.aspt, !!S.keephigher] : 0, S.maxresets, S.resetgain, S.allinvited,
  S.norefund, S.branches, JSON.stringify(S.targets), S.loutfit, S.nooverlap, S.require, S.exclude, powerUpBody(S)]); };

export async function loadRatingList(force) {
  if (list && !force) return list;
  try { list = await getJSON("/api/rating"); } catch (e) { list = list || { holomems: [], error: e.message }; }
  return list;
}
export const ratingHolomem = id => ((list && list.holomems) || []).find(h => h.chr === id) || null;
export const levelOptions = () => LEVELS;

// `again`: asked again although it is known; the one known stays until the answer, and if it fails
let statusAsk = 0;
async function loadStatus(S, again) {
  const q = statusQuery(S);
  if (status && statusKey === q && !again) return status;
  const had = statusKey === q && status && !status.error ? status : null, mine = ++statusAsk;
  statusKey = q;
  // the last one asked for wins, not the last answer to arrive
  let got;
  try { got = await getJSON("/api/rating/status?" + q); } catch (e) { got = had || { error: e.message }; }
  if (statusKey !== q) return null;
  if (mine === statusAsk) status = got;
  return status;
}
// How many of her songs a run with none ticked searches: the server's own rule (`rating_mode.searched`)
async function loadPlan(S, again) {
  const key = runKey(S, null);
  if (plan && plan.key === key && !again) return;
  let searched = null;
  try { ({ searched = null } = await postJSON("/api/rating/songs", body(S, null))); } catch (_) { /* the run says why */ }
  if (runKey(S, null) === key) plan = { key, searched };
}
const planned = S => plan && plan.key === runKey(S, null) ? plan.searched : null;
// whether the songs a run searches are known before it: those ticked, or every one of hers
const known = S => !!picked || planned(S) != null && planned(S) >= ((status && status.songs) || []).length;
// The account or the game's data was read again (opt-app.js `afterRefresh`): every holomem's rating
// and rank, and the chosen one's songs, records and borders. The answer on screen, the songs ticked
// and a search running stay as they are.
export async function rereadRating(ctx) {
  const S = ctx.S, shown = S.goal === "rating" && !!S.rholomem;
  if (!shown) { status = null; statusKey = ""; }
  const [, st] = await Promise.all([loadRatingList(true), shown ? loadStatus(S, true) : null, shown ? loadPlan(S, true) : null]);
  if (!st || S.goal !== "rating" || st.holomem !== S.rholomem) return;
  reconcilePicked(st);
  render(ctx);
}

/* ------------------------------------------------------------------ header */
// the stage's line under the title: the account's rating, rank and the next border
export function ratingHeader(S) {
  const h = ratingHolomem(S.rholomem) || {};
  const st = status && status.holomem === S.rholomem ? status : null;
  const rating = st ? st.rating : h.rating;
  const rank = st ? st.rank : h.rank;
  const nb = st && st.next_border;
  return [
    rating != null ? `<span>Your rating <span class="num">${fmt(rating)}</span></span>` : "",
    `<span>${rank ? `Rank <span class="num">#${fmt(rank)}</span>` : list && list.ranking_read_at ? "Not ranked yet" : "Rank not read yet"}</span>`,
    nb ? `<span>Top ${fmt(nb.rank)} needs <span class="num">${fmt(nb.rating)}</span>${nb.gap ? ` (<span class="num">+${fmt(nb.gap)}</span>)` : ""}</span>` : "",
  ].filter(Boolean).join("");
}

/* ------------------------------------------------------------------ the holomem picker */
export async function openHolomemPicker(dlg, S, onPick) {
  const doc = await loadRatingList();
  // drawn again while open (the ratings were read again): what was typed stays
  const typed = dlg.open && dlg.querySelector(".o-rt-find") ? dlg.querySelector(".o-rt-find").value : "";
  const rows = [...(doc.holomems || [])].sort((a, b) => (b.rating - a.rating) || a.name.localeCompare(b.name));
  dlg.innerHTML = `<div class="dlg-h"><h2>Choose a holomem</h2><span class="r">Your rating on each holomem's ranking</span>
      <button class="o-x" type="button" data-close aria-label="Close"><svg class="i"><use href="#i-x"/></svg></button></div>
    <div class="o-rt-pick-b">
      <input class="o-rt-find" type="search" placeholder="Search a holomem" aria-label="Search a holomem">
      <div class="o-rt-grid" role="listbox">${rows.map(h => `<button type="button" role="option" class="o-rt-hm" data-chr="${esc(h.chr)}" aria-selected="${h.chr === S.rholomem}" data-name="${esc(h.name.toLowerCase())}">
        <img src="/chricon/${esc(h.chr)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
        <span class="nm">${esc(h.name)}</span>
        <span class="num rt">${fmt(h.rating)}</span>
        <span class="rk">${h.rank ? `#${fmt(h.rank)}` : "—"}</span></button>`).join("")}</div>
    </div>`;
  const find = dlg.querySelector(".o-rt-find");
  find.oninput = () => {
    const q = find.value.trim().toLowerCase();
    dlg.querySelectorAll(".o-rt-hm").forEach(b => { b.hidden = !!q && !b.dataset.name.includes(q); });
  };
  dlg.onclick = e => {
    const b = e.target.closest(".o-rt-hm");
    if (b) { dlg.close(); onPick(b.dataset.chr); return; }
    if (e.target.closest("[data-close]")) dlg.close();
  };
  if (typed) { find.value = typed; find.oninput(); }
  if (!dlg.open) dlg.showModal();
  find.focus();
}

/* ------------------------------------------------------------------ idle */
export async function showRatingIdle(ctx, keepLive) {
  const S = ctx.S;
  if (!restored) { restore(ctx); keepLive = true; }
  if (!keepLive) { selSong = null; teamSel = 0; }
  if (!S.rholomem) {
    ctx.out().innerHTML = `<section class="o-empty"><h2>Choose a holomem</h2><p>She leads every team: a play counts for the leader's ranking. ${info("rating")}</p></section>`;
    return;
  }
  if (live && live.key !== runKey(S)) cancelRating(true);
  // another holomem: nothing of the previous one stays on screen while hers loads
  if (!status || status.holomem !== S.rholomem) ctx.out().innerHTML = `<section class="o-empty"><h2>Reading her songs…</h2></section>`;
  const [st] = await Promise.all([loadStatus(S), loadPlan(S)]);
  if (!st || st.holomem !== S.rholomem && !st.error) return;
  reconcilePicked(st);
  if (ctx.onStatus) ctx.onStatus();
  render(ctx);
}

/* ------------------------------------------------------------------ run */
// the run's request: only what Rating shows (`effective`). One team has no "Teams per song":
// it lists the server's default number of teams
// Whether a search plans each team's boards (the server's `Assumptions.replan`): not the boards as they are
function plansBoards(S0) {
  const a = assumptionsOf(effective(S0));
  return !!a && a.boards === "plan";
}

// What a `progress` event of a rating search shows on the progress card (`progressCard.update`).
// One team: one step, its rounds and its plans. A team per song: the step is the song the event
// names; the batch of every song's board plans (`sub` "materials") is the step after the songs,
// counted plan by plan as they come back, and stays on while each song's answer is put together
// (`sub` "answers")
export function progressOf(S, ev, order, songs, steps) {
  if (S.rmode === "one") {
    return { active: 0, detail: ev.round ? `round ${ev.round}` : ev.sub === "materials" ? "planning within your materials" : "",
      // a time left only from a count within the step (the one team's plans per song)
      ...(ev.sub === "materials" ? { done: ev.done, total: ev.total } : {}) };
  }
  const i = ev.song != null ? order.get(ev.song) ?? 0 : 0;
  const batch = steps > songs ? { active: steps - 1 } : {};
  // no time left from this count: its total grows while the batch runs (a plan brings its candidates)
  if (ev.sub === "materials") return { ...batch, detail: `${ev.done} of ${ev.total} plans so far` };
  if (ev.sub === "answers") return { ...batch, detail: `finishing song ${ev.done + 1} of ${ev.total}` };
  // every song's other chart is probed in one batch before any is settled
  if (ev.sub === "probes") return { ...batch, detail: `trying Hard on ${ev.total === 1 ? "1 song" : ev.total + " songs"}` };
  // after every song on its own chart: each song's other chart (Hard for an Expert pick). The
  // songs ARE the steps, so their count says nothing about how long the step running takes
  return { active: i, detail: ev.stage === "charts" ? `trying Hard: ${ev.done + 1} of ${ev.total}` : `song ${i + 1} of ${songs}` };
}

function body(S0, ticks = picked) {
  const S = effective(S0);
  const a = assumptionsOf(S);
  const b = {
    holomem: S.rholomem, mode: S.rmode, max_level: S.rlevel, owned_only: !!S.rowned,
    objective: S.rsort === "max" ? "max" : "expected",
    basis: S.cards === "maxed" ? "maxed" : "account", platform: S.platform, auto: !!S.auto, ...powerUpBody(S),
  };
  // the one team's boards (one setup or one per song): a One team option only
  if (S.rmode === "one") b.one_board = S.rboard !== "per";
  if (S.rmode !== "one") b.teams = S.rteams;
  if (ticks) b.songs = chosenSongs(S).map(s => s.music_id);
  if (a) b.assumptions = a;
  if (S.require.length) b.require = S.require;
  if (S.exclude.length) b.exclude = S.exclude;
  return b;
}
// the most songs one team is scored on (`rating_mode.MAX_MERGED_SONGS`); a team per song has no limit
const MAX_ONE = 8;
const capOf = S => S.rmode === "one" ? MAX_ONE : Infinity;
// the songs a run may search: those ticked by hand (none ticked = none searched), else every song of
// hers, and the server says which of them it searches (`rating_mode.songs_to_search`)
function chosenSongs(S) {
  const songs = (status && status.songs) || [];
  return picked ? songs.filter(s => picked.has(s.music_id)).slice(0, capOf(S)) : songs;
}
// the songs ticked by hand against the holomem's list as now read (another level or owned
// filter): the ones no longer in it drop out; an empty choice stays empty
function reconcilePicked(st) {
  if (!picked || !st || !Array.isArray(st.songs)) return;
  const ids = new Set(st.songs.map(s => s.music_id));
  picked = new Set([...picked].filter(id => ids.has(id)));
}
// every song unticked by hand: nothing to search, so Find best teams waits (opt-app.js syncPlay)
export const ratingEmpty = () => !!picked && picked.size === 0;
// the songs ticked by hand under the mode's cap (A team per song -> One team): the ticks keep
// the best estimated ones; answers the titles left out, for the page to say
export function fitPicked(S) {
  if (!picked) return [];
  const ticked = ((status && status.songs) || []).filter(s => picked.has(s.music_id));
  const out = ticked.slice(capOf(S));
  if (out.length) picked = new Set(ticked.slice(0, capOf(S)).map(s => s.music_id));
  return out.map(s => s.title || s.music_id);
}

export async function runRating(ctx) {
  const S = ctx.S;
  if (!S.rholomem) { toast("Choose a holomem first."); return; }
  // her songs as they are now: the account may have been read again since the page listed them
  const asked = runKey(S);
  ctx.setBusy(true);
  const [st] = await Promise.all([loadStatus(S, true), loadPlan(S, true)]);
  ctx.setBusy(false);
  // another goal, holomem or option meanwhile: its view waited for this one to end, and is drawn now
  if (!st || S.goal !== "rating" || runKey(S) !== asked || (!st.error && st.holomem !== S.rholomem)) { ctx.rerenderIdle(); return; }
  reconcilePicked(st);
  const songs = chosenSongs(S);
  if (!songs.length) { toast("No song of hers can be searched with these options."); return; }
  cancelRating(true);
  result = null;
  forgetDetails();  // its teams' details are opt-score.js's
  const key = runKey(S);
  // the songs searched, null while the run is still choosing them
  const mine = live = { key, ctx, songs: new Map(), ids: known(S) ? songs.map(s => s.music_id) : null };
  ctx.setBusy(true);
  // A team per song: the songs of one difficulty go through the server together. Each song's
  // teams are searched one after another; when the boards are planned (within the materials or
  // under a constraint) every song's plans then run in ONE batch, a step of its own after the songs
  const began = Date.now();
  let shown, order, steps;
  const goOn = some => {
    shown = some;
    order = new Map(some.map((s, i) => [s.music_id, i]));
    steps = !mine.ids ? ["Choosing the songs"] : S.rmode === "one"
      ? [`Searching one team for ${some.length} songs`]
      : [...some.map(s => `Searching ${s.title}`), ...(plansBoards(S) ? ["Planning every song's boards"] : [])];
    if (pc) pc.stop();
    pc = progressCard(`rating:${S.rmode}:${some.length}`, steps, { best: false, since: (Date.now() - began) / 1000 });
    render(ctx);
  };
  goOn(songs);
  let started;
  try { started = await postJSON("/api/rating/run", body(S)); }
  catch (e) { if (live === mine) { live = null; ctx.setBusy(false); endCard(); toast("The search could not start: " + e.message); render(ctx); } return; }
  if (live !== mine) { fetch("/cancel/" + started.job_id, { method: "POST" }).catch(() => {}); return; }
  mine.job = started.job_id;
  accountIs(started.account);
  const es = mine.es = new EventSource("/events/" + started.job_id);
  let doc = null, failed = null;
  // over once, by the stream's end or by its cut: an answer that arrived before the cut is whole
  const over = lost => {
    es.close();
    if (live !== mine) return;
    live = null;
    ctx.setBusy(false);
    endCard(!!doc);
    if (doc) { result = { key, doc, account: started.account, cards: new Map(ctx.D.cards) }; selSong = null; teamSel = 0; remember(ctx); }
    else toast(lost ? "Lost the search's event stream." : filterMiss(failed, S, id => ctx.D.cards.get(id) || null) || "The search failed: " + (failed || "no result"), 6000);
    render(ctx);
  };
  es.onmessage = m => {
    let ev; try { ev = JSON.parse(m.data); } catch (_) { return; }
    if (live !== mine) return;
    if (ev.type === "progress" && pc) pc.update(mine.ids ? progressOf(S, ev, order, shown.length, steps.length)
      : { active: 0, detail: ev.total ? `${ev.done + 1} of ${ev.total}` : "" });
    else if (ev.type === "songs") {
      // the ones the run goes on with, in the page's order
      const chose = !mine.ids;
      mine.ids = ev.songs;
      if (chose || ev.songs.length < shown.length) goOn(songs.filter(s => ev.songs.includes(s.music_id)));
    } else if (ev.type === "song") {
      mine.songs.set(ev.song.music_id, ev.song);
      render(ctx);
    } else if (ev.type === "result") doc = ev.payload;
    else if (ev.type === "error") failed = ev.message || "the search failed";
    else if (ev.type === "end") over(false);
  };
  es.onerror = () => over(true);
}
function endCard(answered) { if (pc) { if (answered) pc.done(); else pc.stop(); } pc = null; }
// the search in flight, for the page's one running-job record (opt-app.js `runningJob`)
export const ratingJob = () => live ? { key: live.key, keyNow: S => S.goal === "rating" ? runKey(S) : null, cancel: quiet => cancelRating(quiet) } : null;
// the songs picked by hand belong to one holomem, level and owned filter: another one starts
// with none
export function forgetPicked() { picked = null; }
export function cancelRating(quiet) {
  if (!live) return;
  if (live.es) live.es.close();
  if (live.job) fetch("/cancel/" + live.job, { method: "POST" }).catch(() => {});
  const ctx = live.ctx;
  live = null;
  ctx.setBusy(false);
  endCard();
  if (!quiet) { toast("Search cancelled."); render(ctx); }
}

/* ------------------------------------------------------------------ rendering */
const jacket = id => `<img class="o-rt-jk" src="/jacket/${encodeURIComponent(id)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">`;
// One team: a song this team rates higher on its other chart (`chart_check`), which its rating counts
const chartTag = r => {
  const c = r && r.chart_check;
  if (!c || !c.wins) return "";
  const name = (d, lv) => `${d[0] + d.slice(1).toLowerCase()}${lv != null ? " " + lv : ""}`;
  return `<span class="tag" title="Your rating keeps your best score on any difficulty: on ${esc(name(c.other, c.other_level))} this team rates ${fmt(c.other_rating)}, on ${esc(name(c.difficulty, c.level))} ${fmt(c.rating)}.">rates more than ${esc(name(c.difficulty, c.level))}</span>`;
};
// A team per song: the song's other chart when it rates higher, in place of the one shown or offered
// beside it (`rating_mode._check_chart`, the Score goal's own rule); the button changes between them
const chartSwap = r => {
  const c = r && r.chart_check, o = r && r.other_chart;
  if (!c || !o) return "";
  const name = (d, lv) => esc(`${titleCase(d)}${lv != null ? " " + lv : ""}`);
  const other = name(c.other, c.other_level), shown = r.difficulty === c.other;
  return `<span class="tag" title="${other} rates ${fmt(c.other_rating)} with her best team there, ${name(c.difficulty, c.level)} ${fmt(c.rating)}">${shown ? `${gap(c.gain * 100)} over ${name(c.difficulty, c.level)}` : `${other} ${gap(c.gain * 100)}`}${estimate(c)}</span><button class="o-link" type="button" data-rtchart="${esc(r.music_id)}">Show ${name(o.difficulty, o.level)}</button>`;
};
// the answer with `id` on its other chart: its teams and its rating
function swapChart(ctx, doc, id) {
  doc.songs = doc.songs.map(s => {
    if (s.music_id !== id || !s.other_chart) return s;
    const { other_chart: next, ...was } = s;
    return { ...next, other_chart: was };
  });
  selSong = id;
  remember(ctx);
  render(ctx);
}
/* the order of the songs wherever they carry a Rating: the highest first, a tie by the score it is
   read from (Max or Expected, as the search ranked) */
const scoreIn = (s, byMax) => { const r = s.rows ? s.rows[0] : s; return r ? (byMax ? r.max : r.expected) || 0 : 0; };
export const byRating = byMax => (a, b) => (b.rating || 0) - (a.rating || 0) || scoreIn(b, byMax) - scoreIn(a, byMax);
// the rows of her songs: as listed (best estimated first) until the answer is whole, so no row moves
// while a search runs; then the ones searched by their Rating and the others after them. A song the
// answer has and the list lacks has its row too: what the prediction adds is always on the page
export function songRows(st, doc, byMax) {
  const songs = st.songs || [];
  if (!doc) return songs;
  const known = new Map([...(st.skipped || []), ...songs].map(s => [s.music_id, s])), done = [...(doc.songs || [])].sort(byRating(byMax));
  const ids = new Set(done.map(s => s.music_id));
  return [...done.map(s => known.get(s.music_id) || s), ...songs.filter(s => !ids.has(s.music_id))];
}
// the holomem's rating now and once the scores of `served` are reached (`rating_mode.predicted`, on her
// records as last read, so an answer from before a Refresh counts from them too): her three best
// songs, in the rows' own order
export function reached(st, served, byMax) {
  const best = new Map(), scores = new Map([...(st.songs || []), ...(st.skipped || [])].map(s => [s.music_id, (s.current || {}).score || 0]));
  // three records are enough: a fourth is never among the three best
  for (const t of st.top || []) best.set(t.music_id, { ...t, score: scores.get(t.music_id) || 0, new: false });
  for (const s of served) {
    if (s.rating > ((best.get(s.music_id) || {}).rating || 0)) best.set(s.music_id, { music_id: s.music_id, rating: s.rating, score: scoreIn(s, byMax), new: true });
  }
  const top = [...best.values()].sort((a, b) => b.rating - a.rating || b.score - a.score || (a.music_id < b.music_id ? -1 : 1)).slice(0, 3);
  const now = st.rating || 0, after = top.reduce((sum, t) => sum + t.rating, 0);
  return { now, after, gain: after - now, top };
}
const gainChip = g => g > 0 ? `<span class="o-rt-gain up num">+${fmt(g)}</span>` : `<span class="o-rt-gain num">±0</span>`;
const mini = (ids, cardOf) => `<span class="o-rt-team">${ids.map((id, k) => {
  const c = cardOf(id) || {};
  return `<img src="${thumb(id)}" alt="${esc(c.member || id)}" title="${esc((k ? "" : "Leader · ") + (c.member || id) + ((k ? c.title || c.costume_name : c.costume_name) ? " / " + (k ? c.title || c.costume_name : c.costume_name) : ""))}"${k ? "" : ` class="lead"`} loading="lazy">`;
}).join("")}</span>`;

function tiles(st) {
  const nb = st.next_border;
  const sum = (st.top || []).reduce((a, t) => a + t.rating, 0);
  return `<div class="o-tiles o-rt-tiles">
    <div class="stat-tile prime"><div><span class="lbl">Holomem Rating ${info("rating")}</span><span class="n">${fmt(st.rating)}</span><small>${esc(st.name)} · your best 3 songs added</small></div></div>
    <div class="o-sidetiles">
      <div class="stat-tile"><div><span class="lbl">Rank</span><span class="n">${st.rank ? "#" + fmt(st.rank) : "—"}</span><small>${st.rank ? "on her weekly ranking" : st.ranking_read_at ? "not in the ranking yet" : "not read yet"}</small></div></div>
      <div class="stat-tile"><div><span class="lbl">Next border</span><span class="n">${nb ? fmt(nb.rating) : "—"}</span><small>${nb ? `Top ${fmt(nb.rank)} · ${nb.gap ? `+${fmt(nb.gap)} to go` : "reached"}` : (st.borders || []).length ? "you are in the top tier" : "borders not read yet"}</small></div></div>
      <div class="stat-tile"><div><span class="lbl">Account total</span><span class="n">${st.account_total != null ? fmt(st.account_total) : "—"}</span><small>every holomem's rating added</small></div></div>
    </div></div>`;
}
function borderLine(st) {
  const bs = st.borders || [];
  const bits = [];
  if (bs.length) bits.push("Borders " + bs.map(b => `top ${fmt(b.rank)} <span class="num">${fmt(b.rating)}</span>`).join(" · "));
  if (st.ranking_note) bits.push(esc(st.ranking_note));
  else if (st.ranking_read_at) bits.push(`ranking read ${esc(when(st.ranking_read_at))}`);
  if (st.captured_at) bits.push(`records read ${esc(when(st.captured_at))}`);
  return bits.length ? `<p class="o-rt-note">${bits.join(" · ")}</p>` : "";
}

function render(ctx) {
  const S = ctx.S, out = ctx.out();
  const st = status;
  if (!st) { out.innerHTML = `<section class="o-empty"><h2>Reading your rating…</h2></section>`; return; }
  if (st.error) { out.innerHTML = `<div class="o-error">Your Holomem Rating is unavailable: ${esc(st.error)}</div>`; return; }
  const cardOf = id => ctx.card(id);
  const key = runKey(S);
  const doc = result && result.key === key ? result.doc : null;
  const running = live && live.key === key ? live : null;
  if (doc && !selSong) selSong = firstSong(doc);
  const noRecords = !st.have_records
    ? `<div class="o-error">Your records are not on this PC yet: press Refresh (it reads your highest scores, the songs you own and your rank).</div>` : "";
  const head = `${noRecords}${tiles(st)}${borderLine(st)}${partialNote(doc) ? `<p class="o-chartnote">${partialNote(doc)}</p>` : ""}${doc ? accountNote(result.account, "Find best teams") : ""}${doc && window.hbExportButton ? `<div class="hb-xsearch-row">${window.hbExportButton()}</div>` : ""}`;
  const prog = running && pc ? `<div class="o-progwrap" data-rt-prog></div>` : "";
  const body = S.rmode === "one" && doc ? oneTeam(ctx, doc, cardOf) : songTable(ctx, st, doc, running, cardOf);
  const detail = doc && selSong ? `<section class="o-rt-detail" aria-label="Teams on the chosen song">${detailHead(ctx, doc)}<div id="o-rt-detail"></div></section>` : "";
  out.innerHTML = `<section class="o-rt">${head}${prog}${doc && S.rmode !== "one" ? summary(st, doc, doc.songs || [], S.rsort === "max") : ""}${body}${skippedList(st, doc)}${detail}</section>`;
  const pw = out.querySelector("[data-rt-prog]"); if (pw && pc) pw.replaceChildren(pc.el);
  out.onclick = e => {
    const pick = e.target.closest("[data-pick]");
    if (pick) { togglePick(ctx, pick.dataset.pick); return; }
    if (e.target.closest("[data-pickreset]")) { picked = null; render(ctx); return; }
    const sw = e.target.closest("[data-rtchart]");
    if (sw) { if (doc) swapChart(ctx, doc, sw.dataset.rtchart); return; }
    const tm = e.target.closest("[data-rtteam]");
    if (tm) { teamSel = +tm.dataset.rtteam; remember(ctx); render(ctx); return; }
    const sg = e.target.closest("[data-rtsong]");
    if (sg && !e.target.closest("label, input")) {
      selSong = sg.dataset.rtsong; remember(ctx); render(ctx);
      const d = out.querySelector(".o-rt-detail");
      if (d) d.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    }
  };
  if (detail) showDetail(ctx, doc);
  if (ctx.syncPlay) ctx.syncPlay();
}
// the song whose teams open first: the best rating the search found
function firstSong(doc) {
  if (doc.mode === "one") {
    const T = (doc.rows || [])[0];
    return T ? ([...T.charts].sort(byRating(doc.ranked_by === "max"))[0] || {}).music_id || null : null;
  }
  const done = (doc.songs || []).filter(s => (s.rows || []).length);
  return done.length ? done.sort(byRating(doc.objective === "max"))[0].music_id : null;
}
function chosenEntry(doc) {
  if (doc.mode === "one") {
    const T = (doc.rows || [])[Math.min(teamSel, (doc.rows || []).length - 1)];
    const c = T && T.charts.find(x => x.music_id === selSong);
    return T && c ? { T, c } : null;
  }
  const e = (doc.songs || []).find(x => x.music_id === selSong);
  return e && (e.rows || []).length ? { e } : null;
}
function detailHead(ctx, doc) {
  const got = chosenEntry(doc);
  if (!got) return "";
  const s = got.e || got.c;
  const what = doc.mode === "one" ? "Pick a team to see it above, on every song." : "";
  return `<div class="o-rt-dhead" id="o-rt-dhead">${jacket(s.music_id)}<div><h2>${esc(s.title || s.music_id)} ${diffBadge(s.difficulty, s.level)}</h2>${what ? `<p>${what}</p>` : ""}</div></div>`;
}
// the chosen song's teams, as the Score goal lays out a search: the setlist and the selected
// team with its Unit Score, Skill uptime and Holomem Board plan (/api/row-detail rebuilds the
// row's own board, under the options the search ran with)
function showDetail(ctx, doc) {
  const got = chosenEntry(doc);
  const el = document.getElementById("o-rt-detail");
  if (!got || !el) return;
  const byMax = ctx.S.rsort === "max";
  let ranking, difficulty, music, title, seconds, basis;
  if (got.e) {
    const e = got.e;
    ({ music_id: music, difficulty, title, seconds, basis } = e);
    // each team names the chart shown: a team found on both has its own details on each
    ranking = e.rows.map(t => ({ leader: t.leader, leader_name: t.leader_name, members: t.members, member_order: t.member_order,
      best: t.expected, song_max: t.max, refined: t.refined, planner: t.planner, difficulty, level: e.level ?? null }));
  } else {
    const { T, c } = got;
    ({ music_id: music, difficulty, title } = c);
    basis = doc.basis; seconds = doc.seconds;
    // one board for every song: the detail is the team on THAT board (the search's
    // `shared_board`), shown on this song, as the row was scored
    ranking = doc.rows.map(t => {
      const tc = t.charts.find(x => x.music_id === c.music_id) || {};
      // each team on the chart it is rated on there: One team tries every song's other chart team
      // by team, so two teams of one answer can play the song on different charts
      return { leader: t.leader, leader_name: t.leader_name, members: t.members, member_order: t.member_order,
        best: tc.expected, song_max: tc.max, refined: tc.refined || false, difficulty: tc.difficulty || null,
        level: tc.level ?? null,
        shared: doc.one_board ? doc.shared_board || null : null,
        common_board: doc.one_board ? t.common_board || null : null };
    });
  }
  // the detail is a Score detail of the run's own options: nothing Rating hides (Multi Live) reaches it
  const S = { ...effective(ctx.S), goal: "score", song: music, difficulty, sort: byMax ? "max" : "avg", top: Math.max(3, ranking.length), lvmode: "expert" };
  // One team can play the song on a different chart team by team
  const mixed = new Set(ranking.map(t => t.difficulty).filter(Boolean)).size > 1;
  const onChart = mixed ? "the chart each team plays this song on" : "this song's " + difficulty + " chart";
  const sctx = { ...ctx, S, out: () => document.getElementById("o-rt-detail"), song: () => ({ music_id: music, title }) };
  renderTeams(sctx, {
    scope: "song", on_demand: true, state: "fresh", seconds,
    variant: doc.mode === "one" ? `one:${doc.one_board ? "board" : "per-song" + (byMax ? ":max" : "")}` : `each${byMax ? ":max" : ""}`,
    // Ranked by Max: each row's boards are planned for the Max (one setup for every song too, then
    // scored as it stands) and every figure is read at the slot order best for the Max
    plan_objective: byMax ? "max" : null,
    objective: `${byMax ? "Max (every Active fires)" : "expected score"} on ${onChart}, her leading`,
    basis,
  }, ranking, got.e ? { account: result.account, cards: result.cards } : {
    account: result.account, cards: result.cards,
    // a team picked in the setlist is the one the songs above are rated with
    selected: teamSel,
    onSelect: i => {
      if (i === teamSel) return;
      teamSel = i; remember(ctx); paintOne(ctx, doc);
      // the song's heading names the chart the selected team plays it on
      const head = document.getElementById("o-rt-dhead");
      if (head) head.outerHTML = detailHead(ctx, doc);
    },
  });
}
function paintOne(ctx, doc) {
  const box = document.getElementById("o-rt-onebox");
  if (box) box.innerHTML = oneTeamInner(ctx, doc, id => ctx.card(id));
}
function togglePick(ctx, id) {
  const S = ctx.S;
  // from the ticks on screen: the songs of the answer shown, else every one of hers where a run
  // searches them all, else none
  const doc = result && result.key === runKey(S) ? result.doc : null;
  if (!picked) picked = new Set((doc ? doc.songs : known(S) ? chosenSongs(S) : []).map(s => s.music_id));
  if (picked.has(id)) picked.delete(id); else picked.add(id);
  if (picked.size > capOf(S)) { picked.delete(id); fitPicked(S); toast(`One team is searched on at most ${capOf(S)} songs.`); }
  render(ctx);
}

function summary(st, doc, served, byMax) {
  const pred = reached(st, served, byMax);
  const names = new Map([...(st.skipped || []), ...(st.songs || []), ...(doc.songs || [])].map(s => [s.music_id, s.title]));
  const title = id => names.get(id) || id;
  return `<div class="o-rt-sum">
    <div class="o-rt-arrow"><span class="lbl">If you reach these scores</span>
      <span class="n">${fmt(pred.now)}</span><svg class="i"><use href="#i-chev"/></svg><span class="n hi">${fmt(pred.after)}</span>${gainChip(pred.gain)}</div>
    <ol class="o-rt-top">${pred.top.map(t => `<li class="${t.new ? "new" : ""}">${jacket(t.music_id)}<span>${esc(title(t.music_id))}</span><span class="num">${fmt(t.rating)}</span>${t.new ? `<span class="tag">new</span>` : `<span class="tag muted">kept</span>`}</li>`).join("")}</ol>
  </div>`;
}

function songTable(ctx, st, doc, running, cardOf) {
  const S = ctx.S;
  // a search running ticks the songs it searches, whatever the list says meanwhile, and an answer the
  // ones it searched. Until the run chooses them nobody knows which: no tick, and only how many
  const ids = running ? running.ids : doc && !picked ? doc.songs.map(s => s.music_id) : known(S) ? chosenSongs(S).map(s => s.music_id) : null;
  const chosen = new Set(ids || []);
  const res = new Map();
  if (doc) for (const s of doc.songs || []) res.set(s.music_id, s);
  if (running) for (const [k, v] of running.songs) res.set(k, v);
  const byMax = S.rsort === "max";
  const songs = songRows(st, doc, byMax);
  // the three songs that count: with an answer, those of the rating it reaches
  const top3 = new Set((doc ? reached(st, doc.songs || [], byMax).top : st.top || []).map(t => t.music_id));
  const ticks = picked ? ` · ${fmt(chosen.size)} to search${S.rmode === "one" ? ` · up to ${MAX_ONE} for one team` : ""}`
    : !ids && planned(S) ? ` · ${fmt(planned(S))} to search` : "";
  const hdr = `<div class="dlg-h"><h2>Songs that count for ${esc(st.name)}</h2>
    <span class="r">${fmt(songs.length)} songs${ticks}${picked ? ` · <button class="o-link" type="button" data-pickreset>use the best estimated</button>` : ""}</span></div>
    ${picked && !picked.size ? `<p class="o-rt-note">No song ticked: tick the songs to search, or use the best estimated.</p>` : ""}`;
  // "Only songs you own" filters only with the account's owned songs read; without them
  // (`ownership` unknown or empty) every song of hers is listed, and the page says so
  const owns = S.rowned && st.ownership && st.ownership !== "known"
    ? `<p class="o-rt-note">Your owned songs are not on this PC${st.ownership === "empty" ? " (the records list none)" : ""}: Only songs you own cannot filter, so every song of hers is listed. Refresh reads them.</p>` : "";
  if (!songs.length) return `<div class="dlg o-rt-songs">${hdr}${owns}<p class="o-rt-empty">No song of hers is owned and within your level. Raise the level, or turn off Only songs you own in Options.</p></div>`;
  const rows = songs.map((s, i) => {
    const r = res.get(s.music_id);
    const cur = s.current;
    const on = chosen.has(s.music_id);
    const best = r && r.rows && r.rows[0];
    const val = best ? (byMax ? best.max : best.expected) : null;
    const has = !!(r && r.rows && r.rows.length);
    const isSel = has && selSong === s.music_id;
    return `<div class="o-rt-row${on || !ids ? " on" : ""}${top3.has(s.music_id) ? " top3" : ""}${has ? " pick" : ""}"${has ? ` data-rtsong="${esc(s.music_id)}" aria-selected="${isSel}" title="Show this song's teams below"` : ""}>
      <label class="o-rt-chk" title="${!doc ? "Search this song" : on ? "Searched" : "Not searched"}"><input type="checkbox" data-pick="${esc(s.music_id)}"${on ? " checked" : ""}${running ? " disabled" : ""}></label>
      ${jacket(s.music_id)}
      <div class="o-rt-title"><b>${esc(s.title)}</b><span>${r ? diffBadge(r.difficulty, r.level) : diffBadge(s.difficulty, s.level)}${doc ? chartSwap(r) : ""}<span class="tag muted">${s.singer_type === "solo" ? "Solo" : "Unit"}</span>${s.owned == null ? `<span class="tag muted" title="Too new for your last Refresh to tell whether it is yours">New song</span>` : ""}${top3.has(s.music_id) ? doc ? `<span class="tag">top 3</span>` : `<span class="tag muted">in your top 3</span>` : ""}</span></div>
      <div class="o-rt-cell"><span class="lbl">Your record</span>${cur ? `<span class="num o-rt-r">${fmt(cur.rating)}</span><small>${fmt(cur.score)} · ${esc(cur.difficulty[0] + cur.difficulty.slice(1).toLowerCase())}</small>` : `<span class="num o-rt-r dim">—</span><small>not played with her leading</small>`}</div>
      <div class="o-rt-cell"><span class="lbl">${byMax ? "Max" : "Expected"}${i ? "" : ` ${info("ratingmax")}`}</span>${best ? `<span class="num">${score(val)}</span><small>${byMax ? `Expected ${fmt(best.expected)}` : `Max ${fmt(best.max)}`}</small>` : running && on ? `<span class="o-sk" style="width:140px;height:22px"></span>` : `<span class="dim">${on ? "press Find best teams" : ids ? "not searched" : "—"}</span>`}</div>
      <div class="o-rt-cell"><span class="lbl">Rating${i ? "" : ` ${info("ratinggain")}`}</span>${r ? `<span class="o-rt-to"><span class="num o-rt-r">${fmt(r.rating)}</span>${gainChip(reached(st, [r], byMax).gain)}</span>` : `<span class="dim">—</span>`}</div>
      <div class="o-rt-cell o-rt-teamcell">${best ? mini([best.leader, ...best.members], cardOf) : ""}${has ? `<span class="o-rt-see">${isSel ? "Shown below" : `${r.rows.length} team${r.rows.length > 1 ? "s" : ""}`}<svg class="i s"><use href="#i-chev"/></svg></span>` : ""}</div>
    </div>`;
  }).join("");
  return `<div class="dlg o-rt-songs">${hdr}${owns}<div class="o-rt-list">${rows}</div></div>`;
}

function oneTeam(ctx, doc, cardOf) {
  if (!(doc.rows || []).length) return `<div class="o-error">The search returned no team.</div>`;
  return `<div id="o-rt-onebox">${oneTeamInner(ctx, doc, cardOf)}</div>`;
}
function oneTeamInner(ctx, doc, cardOf) {
  const rows = doc.rows || [];
  const sel = Math.min(teamSel, rows.length - 1);
  const T = rows[sel];
  const byMax = doc.ranked_by === "max";
  // the strip holds the five members; the leader is named in the title (and drawn in the team detail
  // below, which holds the page's one Live2D figure)
  const L = cardOf(T.leader) || { id: T.leader, member: T.leader };
  const faces = T.members.map(id => {
    const c = cardOf(id) || { id, member: id };
    return `<figure class="o-perf" ${cardHook(c)}>${window.HBCard.face(c, { w: 400 })}
      <figcaption title="${esc([cardTitle(c), c.member].filter(Boolean).join(" · "))}"><b>${esc(cardTitle(c))}</b><span class="mb">${esc(c.member || "")}</span></figcaption></figure>`;
  }).join("");
  const songs = [...T.charts].sort(byRating(byMax));
  const mine = new Map([...(status.songs || []), ...(status.skipped || [])].filter(s => s.current).map(s => [s.music_id, s.current.rating]));
  const charts = songs.map((c, i) => `<div class="o-rt-row on pick" data-rtsong="${esc(c.music_id)}" aria-selected="${selSong === c.music_id}" title="Show this team on this song below">
      <span></span>${jacket(c.music_id)}
      <div class="o-rt-title"><b>${esc(c.title || c.music_id)}</b><span>${diffBadge(c.difficulty, c.level)}${chartTag(c)}</span></div>
      <div class="o-rt-cell"><span class="lbl">Your record</span><span class="num o-rt-r${mine.has(c.music_id) ? "" : " dim"}">${mine.has(c.music_id) ? fmt(mine.get(c.music_id)) : "—"}</span></div>
      <div class="o-rt-cell"><span class="lbl">${byMax ? "Max" : "Expected"}${i ? "" : ` ${info("ratingmax")}`}</span><span class="num">${score(byMax ? c.max : c.expected)}</span><small>${byMax ? `Expected ${fmt(c.expected)}` : `Max ${fmt(c.max)}`}</small></div>
      <div class="o-rt-cell"><span class="lbl">Rating</span><span class="o-rt-to"><span class="num o-rt-r">${fmt(c.rating)}</span>${gainChip(reached(status, [c], byMax).gain)}</span></div>
      <div class="o-rt-cell o-rt-teamcell"><span class="o-rt-see">${selSong === c.music_id ? "Shown below" : "Details"}<svg class="i s"><use href="#i-chev"/></svg></span></div>
    </div>`).join("");
  // hers that this answer did not search, as the list of a team per song shows them
  const had = new Set(T.charts.map(c => c.music_id));
  const rest = (status.songs || []).filter(s => !had.has(s.music_id)).map(s => `<div class="o-rt-row">
      <span></span>${jacket(s.music_id)}
      <div class="o-rt-title"><b>${esc(s.title || s.music_id)}</b><span>${diffBadge(s.difficulty, s.level)}</span></div>
      <div class="o-rt-cell"><span class="lbl">Your record</span><span class="num o-rt-r${mine.has(s.music_id) ? "" : " dim"}">${mine.has(s.music_id) ? fmt(mine.get(s.music_id)) : "—"}</span></div>
      <div class="o-rt-cell"><span class="lbl">${byMax ? "Max" : "Expected"}</span><span class="dim">not searched</span></div>
      <div class="o-rt-cell"><span class="lbl">Rating</span><span class="dim">—</span></div>
      <span></span>
    </div>`).join("");
  const boards = doc.one_board ? "one Holomem Board setup for every song" : "each song on its own Holomem Boards";
  return `${summary(status, doc, T.charts, byMax)}
    <div class="dlg o-rt-songs"><div class="dlg-h"><h2>${rows.length > 1 ? `Team #${sel + 1} of ${rows.length}` : "One team"} for ${fmt(T.charts.length)} songs <small class="o-rt-lead">${esc(L.member || T.leader)} leads${L.costume_name ? " · " + esc(L.costume_name) : ""}</small></h2><span class="r">${esc(boards)} · ranked by ${byMax ? "Max" : "Expected"}${rows.length > 1 ? " · the others in the list below" : ""}</span></div>
      <div class="o-rt-one"><div class="team-strip o-members">${faces}</div></div>
      <div class="o-rt-list">${charts}${rest}</div></div>`;
}

function skippedList(st, doc) {
  const searched = new Set(((doc && doc.songs) || []).map(s => s.music_id));
  const sk = (st.skipped || []).filter(s => !searched.has(s.music_id));
  if (!sk.length) return "";
  return `<details class="o-rt-skip"><summary>${fmt(sk.length)} more song${sk.length > 1 ? "s" : ""} of hers not searched</summary>
    <ul>${sk.map(s => `<li>${jacket(s.music_id)}<span>${esc(s.title)}</span><span class="dim">${esc(s.why)}</span>${s.current ? `<span class="num">${fmt(s.current.rating)}</span>` : ""}</li>`).join("")}</ul></details>`;
}
