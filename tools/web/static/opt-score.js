// Optimizer page, goal "Score": the on-demand search (POST /api/search + SSE), and the results
// laid out as the Night Deck setlist (hb-rank.js, left) and the selected team (right).
// Scores are the server's.
import { byId, esc, fmt, sgn, gap, info, thumb, postJSON, toast, reveal, outfitText, NOTES, when, stash, unstash, withState, loadStates, cardHook, failedHTML, effective, diffBadge, chartGain, chartChips, cardTitle, powerUpBody, partialNote, accountIs, accountMoved, accountNote, askOn, ACCOUNT_MOVED } from "/opt-util.js";
import { score } from "/hb-grade.js";
import { list as rankList, shownRows } from "/hb-rank.js";
import { progressCard, countLine } from "/opt-progress.js";
import { unitPanel, runPanel, timelinePanel, wireTimeline, boardPanel, matchLine, deckUnit, leaderColumn, wakeFigure, wirePlan } from "/opt-detail.js";

let cache = null;     // {key, doc, rows, cards, account}: `account`, the one it was searched on
let open = new Set([0]);   // always {sel}: the one team shown on the right
let sel = 0, diffMode = true, onePer = false;
// the render the page shows. A detail that answers after a newer render paints into it only
// when it is the same row of the same answer (the page renders again when the card states
// arrive); another song's or another answer's row never paints into this one's panel
let shown = null;
const details = new Map();   // a row under its options (`detKey`) -> detail {account, cur, fig, tl, doc, err…}
let wallet = null;           // the materials held, on the account of the answer shown

const basisOf = S => S.cards === "maxed" ? "maxed" : "account";
// "Max Holomem Board Pt" is an option of planned boards: hidden (and inert) with boards as they are
const maxPt = S => S.boards === "develop" && !!S.maxpoints;
// the server basis of a team's numbers (leaf_inputs.BASES); null = a what-if the
// on-demand search does not cover (upgraded cards at a level other than Max, or a bloom)
const tsBasis = S => {
  if (basisOf(S) !== "account") return "maxed";
  if (S.cards === "whatif") {
    if (S.alevel !== "max" || S.abloom !== "account") return null;
    return maxPt(S) ? "account-levelmax-max" : "account-levelmax";
  }
  return maxPt(S) ? "account-max" : "account";
};
// Multi Live (FEVER) is a Score-goal option: no other goal's request carries it
const multiOn = S => S.goal === "score" && !!S.multi;
// In general "From a level": [lowest, highest] = each song at its hardest chart up to the level the
// player clears (Up to level; "Any" = 40), kept when it is the lowest level or harder
const lvRange = S => {
  const top = Math.max(1, Math.min(+S.rlevel || 40, 40));
  return [Math.max(1, Math.min(+S.lvlo, top)), top];
};
// Every song "From a level" with a lowest level above 1; from level 1 it is "Up to level", the
// same charts, sent the same way (one engine, one answer)
const fromLevel = S => !S.song && S.lvmode === "range" && lvRange(S)[0] > 1;
// Every song: each on its own setup (boards as they are have one state)
const songSetups = S => !S.song && (basisOf(S) === "maxed" || S.boards === "develop");
function optsKey(S) {
  // Sort by Max is a Max search (its teams, its boards and a song's other-chart check by Max), so
  // Max and Expected are two searches
  return JSON.stringify([S.song, S.difficulty, S.song ? 0 : S.rlevel, S.cards, S.boards, S.maxpoints, S.infmats, effective(S).pool, S.platform, S.auto, multiOn(S),
    S.sort === "max", songSetups(S),
    S.cards === "whatif" ? [S.alevel, S.abloom, S.aspt, !!S.keephigher] : 0, S.maxresets, S.resetgain,
    S.allinvited, S.norefund, S.branches, JSON.stringify(S.targets), fromLevel(S) ? lvRange(S) : 0, S.lmember, S.loutfit, S.nooverlap, S.require, S.exclude, powerUpBody(S)]);
}
const teamKey = (leader, members) => leader + "|" + [...members].sort().join(",");
// a row's refinement level as its detail asks for it: 2 (every frequency count tried) and
// "common" (In general: one setup for every song, sent with the row's common_board) as they
// are, else a boolean
export const refineOf = level => (level === 2 || typeof level === "string" ? level : !!level);
export const leaderOpts = S => {
  const o = {};
  if (S.lmember) o.leader_member = S.lmember;
  if (S.lmember && S.loutfit) o.leader_card = S.loutfit;
  if (S.nooverlap) o.no_leader_overlap = true;
  return o;
};

/* ------------------------------------------------------------------ the answer kept across pages */
// the last on-demand search comes back when the page is opened again
// (cards travel as the response's own subset and are merged onto the catalogue again)
let restored = false;
function remember(ctx) {
  const bare = r => r && { ...r, cards: undefined };
  stash("score", ctx, { cache: cache && String(cache.url).startsWith("search:") ? bare(cache) : null, sel }, cache && cache.account);
}
function restore(ctx) {
  restored = true;
  const k = unstash("score", ctx); if (!k) return;
  if (k.cache) cache = { ...k.cache, cards: new Map(ctx.D.cards) };
  // a check that was running when the page closed is not followed any more: its stream is gone
  if (cache && cache.check && cache.check.state === "checking") cache.check = null;
  sel = k.sel || 0; open = new Set([sel]);
}

/* ------------------------------------------------------------------ idle */
export async function showScoreIdle(ctx, keepLive) {
  if (!restored) { restore(ctx); keepLive = true; }
  const S = ctx.S, key = optsKey(S);
  if (!keepLive) { sel = 0; open = new Set([0]); }
  // the optimiser ON DEMAND (POST /api/search) -- searched for this request, no cache.
  // A search starts ONLY from Find best team -- never on load or on an option change
  idleOnDemand(ctx, key);
}

/* ------------------------------------------------------------------ on demand: POST /api/search */
let od = null;        // {key, job, es} — the on-demand search in flight
// the account levers of the on-demand search (ondemand.Assumptions), or null for a
// basis that is not the user's account (every card maxed / a maxed account)
export function assumptionsOf(S) {
  if (basisOf(S) !== "account") return null;
  const whatif = S.cards === "whatif";
  const plan = S.boards === "develop";
  return {
    level: whatif ? S.alevel : "account", bloom: whatif ? S.abloom : "account", keep_higher: whatif && !!S.keephigher,
    sp_training: whatif ? S.aspt : "account",
    all_invited: plan && !!S.allinvited, no_refund: plan && !S.infmats && !!S.norefund,
    branches: plan ? S.branches : "GBRY", targets: plan ? S.targets : [],
    boards: plan ? "plan" : "as_is", max_points: plan && !!S.maxpoints, infinite: plan && !!S.infmats,
    max_resets: plan && !S.infmats && S.maxresets !== "-1" ? +S.maxresets : null,
    reset_min_gain: plan && !S.infmats ? +S.resetgain : 0,
  };
}
function odBody(S) {
  const a = assumptionsOf(S);
  // how the run is played: Platform and Auto must reach the on-demand search, or every
  // request is scored as a manual run on mobile
  const b = { song: S.song, basis: tsBasis(S) || "account", difficulty: S.difficulty, platform: S.platform,
    auto: !!S.auto, multi: multiOn(S), ...powerUpBody(S), ...leaderOpts(S) };
  if (a) b.assumptions = a;
  if (fromLevel(S)) b.levels = lvRange(S);
  // Every song: each song at its hardest chart up to the level; one song: its chart is
  // S.difficulty and the level bounds the other chart the server also tries (`chart_check`),
  // compared on what the search ranks by (Max, a Multi Live contribution, an AUTO run's score)
  else b.max_level = S.rlevel;
  // Sort by Max: the search ranks by Max and serves each team on its best-Max board (Every song:
  // by the average Max); a change of Sort by is a new search
  if (S.sort === "max") b.objective = "max";
  if (songSetups(S)) b.setup = "song";
  if (S.require.length) b.require = S.require;
  if (S.exclude.length) b.exclude = S.exclude;
  // Card pool "5★ only": the five members; the leader slot stays any rarity (not with a Maxed
  // account, whose pool is five-star already: `effective`)
  if (effective(S).pool === "5star") b.pool = "5star";
  return b;
}
// idle with on-demand options: the last result when it is for these options, else a
// prompt; a search still running for OTHER options no longer applies and is cancelled
function idleOnDemand(ctx, key) {
  if (cache && cache.url === "search:" + key) { setView(ctx); render(ctx, cache); return; }
  if (od && od.key === key) return;                 // already searching these options
  cancelOnDemand();
  if (ctx.D.view) { ctx.D.view = null; if (ctx.onChart) ctx.onChart(); }
  ctx.out().innerHTML = `<section class="o-empty"><h2>Ready to search</h2><p>Press <b>Find best team</b>. ${ctx.S.song ? "One song takes about 15-40 seconds." : "Every song takes about 30-75 seconds."}</p></section>`;
}
// the other-chart check that follows a song's answer on the same stream (`gotChart`)
let chk = null;
function cancelCheck() {
  if (!chk) return;
  const { ctx } = chk;
  chk.es.close();
  fetch("/cancel/" + chk.job, { method: "POST" }).catch(() => {});
  chk = null;
  if (cache && cache.check && cache.check.state === "checking") { cache.check = null; remember(ctx); }
}
function cancelOnDemand() {
  cancelCheck();
  if (!od) return;
  if (od.es) od.es.close();
  if (od.job) fetch("/cancel/" + od.job, { method: "POST" }).catch(() => {});
  const ctx = od.ctx;
  od = null;
  markBusy(ctx);
}
// a search that ends without an answer takes the place of the one shown, and with it its
// provenance line (the bar under the header)
const failOut = (ctx, html) => { ctx.out().innerHTML = html; const p = byId("prov"); if (p) p.innerHTML = ""; };
// the page's Find button follows the search in flight ("Searching…", disabled), as on the other goals
const markBusy = ctx => { if (ctx && ctx.setBusy) ctx.setBusy(!!od); };
async function searchNow(ctx, key, again = false) {
  const url = "search:" + key;
  if (!again && cache && cache.url === url) { render(ctx, cache); return; }
  if (od && od.key === key) return;                 // already searching these options
  cancelOnDemand();
  const mine = od = { key, ctx, t0: performance.now(), req: JSON.parse(JSON.stringify(ctx.S)) };
  markBusy(ctx);
  newCard();
  // the third stage as the server runs it (`ondemand.Assumptions.replan` / `Engine.search`)
  const A = assumptionsOf(ctx.S);
  const replan = !!A && A.boards === "plan";
  const asIs = !!A && A.boards === "as_is";
  const third = !ctx.S.song ? "Scoring the best teams on every song"
    : replan ? (A.infinite ? "Planning the best teams' boards" : "Planning the best teams within your cubes and hexas")
    : asIs ? "Scoring the best teams on your boards as they are"
    : "Choosing the activation nodes for this song";
  const steps = ["Loading your account",
    ctx.S.song ? "Searching every leader and team" : "Searching every leader and team on a sample of songs", third];
  const kind = `search3:${ctx.S.song ? "song" : "general"}:${replan ? "materials" : asIs ? "asis" : "plain"}`;
  const show = (i, ev) => { if (od === mine) progress(ctx, kind, steps, i, "", ev); };
  show(0, null);
  let started;
  try { started = await postJSON("/api/search", odBody(ctx.S)); }
  catch (e) { if (od === mine) { od = null; markBusy(ctx); endCard(); failOut(ctx, `<div class="o-error">The search could not start: ${esc(e.message)}</div>`); } return; }
  if (od !== mine) { fetch("/cancel/" + started.job_id, { method: "POST" }).catch(() => {}); return; }
  mine.job = started.job_id;
  accountIs(started.account);
  const es = mine.es = new EventSource("/events/" + started.job_id);
  // one song: after the answer the server checks the song's other chart (HARD against EXPERT,
  // `jobs._check_chart`) on the same stream; the page shows the answer at once and keeps
  // listening, and switches to the other chart's teams if they score enough more
  const contender = (started.opts && started.opts.contender) || null;
  let doc = null, failed = null;
  const answer = () => {
    od = null;
    markBusy(ctx);
    endCard(true);
    if (optsKey(ctx.S) !== key) { es.close(); return; }
    const rows = rowsOf(ctx, doc);
    // the request this answer is for (`req`): its rows' details, Now, compare and export are
    // asked with it, not with options changed since (the list stays on screen, C01)
    forgetDetails();
    cache = { url, doc, rows, cards: new Map(ctx.D.cards), cached: true, req: mine.req, account: started.account,
      check: contender ? { state: "checking", others: contender.others, other: contender.other, other_level: (contender.levels || {})[contender.other] } : null };
    if (contender) chk = { es, job: mine.job, url, ctx };
    else es.close();
    sel = 0; open = new Set([0]);
    showView(ctx);
    render(ctx, cache);
  };
  const checkOver = () => {
    if (!chk || chk.job !== mine.job) return;
    chk = null;
    if (cache && cache.check && cache.check.state === "checking") { cache.check = null; remember(ctx); paintChartNote(ctx); }
  };
  es.onmessage = m => {
    let ev; try { ev = JSON.parse(m.data); } catch (_) { return; }
    // build (the account; instant when the engine is warm) -> search -> refine / materials
    if (ev.type === "stage" && ev.state === "active") { if (od === mine) show({ build: 0, search: 1, refine: 2 }[ev.stage] ?? 1, null); }
    else if (ev.type === "progress") { if (od === mine) show(ev.stage === "refine" ? 2 : 1, ev); }
    else if (ev.type === "result") { doc = ev.payload; if (od === mine) answer(); }
    else if (ev.type === "chart") { if (chk && chk.job === mine.job) gotChart(ctx, ev); }
    else if (ev.type === "error") failed = ev.message || "the search failed";
    else if (ev.type === "end") {
      es.close();
      checkOver();
      if (od !== mine) return;
      od = null;
      markBusy(ctx);
      endCard(false);
      failOut(ctx, failedHTML(failed, mine.req, id => ctx.D.cards.get(id) || null));
    }
  };
  es.onerror = () => {
    es.close();
    checkOver();
    if (od === mine && !doc) { od = null; markBusy(ctx); endCard(); failOut(ctx, `<div class="o-error">Lost the search's event stream.</div>`); }
  };
}

/* ------------------------------------------------------------------ the song's other chart */
// the rows of one search's answer; a row of the other chart carries it in its key, so its
// details are its own
function rowsOf(ctx, doc, other = false) {
  // the board mode of THIS search: with "As they are" the rows are scored on the account's
  // boards (no plan to show, and "Now" would be the same team on the same boards); planned
  // boards (and every card maxed, whose boards are complete) carry a plan
  const A = assumptionsOf(ctx.S);
  const boards = A && A.boards === "as_is" ? "current" : "develop";
  // a search ranked by Max makes its boards for the Max: the row's detail asks for that plan, and
  // reads each chart at the slot order best for it
  const objective = doc.ranked_by === "max" ? "max" : null;
  return (doc.ranking || []).map(r => ({
    key: teamKey(r.leader, r.members) + (other ? "@" + doc.difficulty : "") + (objective ? "|" + objective : ""), source: "cached", od: true, route: "the search", api: "/api/search", boards,
    objective,
    leader: r.leader, leaderName: r.leader_name, members: r.member_order || r.members, ordered: !!r.member_order,
    expected: r.best, kind: doc.scope === "general" ? "across" : "song", sings: r.sings, status: r.status, refinedLeaf: r.refined,
    // an In general row's one setup for every song: its detail and export score it as it is
    commonBoard: r.common_board || null,
    // ... and its figures on every chart its averages are taken over
    // (a song the row is worth more on at its other chart is at that one, `played`)
    perChart: r.per_chart || null, chartKeys: r.per_chart && doc.chart_keys ? doc.chart_keys.map((key, k) => (r.played || {})[k] || key) : null,
    moved: Object.values(r.played || {}),
    // each of those songs: the level of the chart it is played at and its own chart's figures (`moved`)
    movedOn: r.moved || null, ownKeys: r.per_chart && doc.chart_keys ? doc.chart_keys : null,
    // each song on the better of the row's one setup and its own (the row's averages on the one, `common`,
    // and the charts it plays them on)
    setup: r.setup || null, common: r.common || null,
    commonKeys: r.common && doc.chart_keys ? doc.chart_keys.map((key, k) => (r.common.played || {})[k] || key) : null,
    // the list keeps one purchase and moves cards, and with unlimited materials it leaves the boards of a
    // song's singers off the team as they are; a song opened below is planned on its own,
    // and scores that or more: the average the rows are ranked by is the least each song gives. Not with
    // nodes asked for: the plan buys those first, whatever they score
    plansSong: !!r.setup && !!A, atLeast: !!r.setup && !!A && !A.targets.length && !A.sockets?.length,
    p10: r.p10, p50: r.p50, p90: r.p90, max: r.song_max ?? null, multi: !!(doc.play && doc.play.multi),
    difficulty: doc.scope === "general" ? null : doc.difficulty,
  }));
}
// the other chart's check runs after the answer: made on another account than the answer's, it is no comparison
export const checkedOn = (ev, of) => ev.account && ev.account !== of ? { check: { other: (ev.check || {}).other, error: true } } : ev;
function gotChart(ctx, ev) {
  if (!cache || !chk || cache.url !== chk.url) return;
  ev = checkedOn(ev, cache.account);
  const cc = ev.check || {};
  if (ev.payload) {
    // the other chart's best team scores more: shown by itself from the server's minimum gain
    // (`wins`), offered next to these teams below it
    cache.other = { doc: ev.payload, rows: rowsOf(ctx, ev.payload, true) };
    cache.check = { state: "found", ...cc };
    if (cc.wins) return swapChart(ctx);
  // the check failed (an error on the server): say so, it is not "the other chart loses"
  } else cache.check = cc.error ? { state: "failed", others: cache.check?.others, other: cc.other, other_level: cc.other_level ?? cache.check?.other_level ?? null } : { state: "kept", ...cc };
  remember(ctx);
  paintChartNote(ctx);
}
function swapChart(ctx) {
  if (!cache || !cache.other) return;
  const shown = { doc: cache.doc, rows: cache.rows };
  cache.doc = cache.other.doc; cache.rows = cache.other.rows; cache.other = shown;
  reselect(ctx, shown.rows, cache.rows, cache.doc.difficulty);
  showView(ctx);
  render(ctx, cache);
}
// the rows switch to the other chart's (or back): the selected team stays selected when it is in
// the new list too, else the list opens on #1 and says why
function reselect(ctx, before, after, difficulty) {
  const was = sorted(ctx, { rows: before })[sel];
  const now = sorted(ctx, { rows: after });
  // only a row the list shows ("Teams to show", "One per leader") can stay selected
  const visible = new Set(visibleRows(now, ctx.S));
  const i = was ? now.findIndex((r, k) => visible.has(k) && teamKey(r.leader, r.members) === teamKey(was.leader, was.members)) : -1;
  if (i < 0 && sel > 0) toast(`Your selected team is not among ${titleCase(difficulty)}'s best: showing its #1.`);
  sel = Math.max(0, i); open = new Set([sel]);
}
// what the page says about the chart the rows are on: the header names it
function setView(ctx) {
  const d = cache && cache.doc, S = ctx.S;
  const cc = (d && d.chart_check) || {};
  const song = S.song && d && d.scope !== "general";
  ctx.D.view = song && d.difficulty && d.difficulty !== S.difficulty
    ? { song: S.song, difficulty: d.difficulty, level: cc.other_level ?? null, gain: cc.gain ?? null, estimate: !!cc.estimate, over: cc.difficulty || S.difficulty }
    : null;
  if (ctx.onChart) ctx.onChart();
}
function showView(ctx) {
  setView(ctx);
  remember(ctx);
}
export const titleCase = d => d ? d.charAt(0) + d.slice(1).toLowerCase() : "";
// "Expert 26": the chart a song's rows are scored on; `T`, a row that names its own chart (Holomem
// Rating's One team tries the other chart team by team), is on that one
export function chartName(ctx, doc, T = null) {
  const d = (T && T.difficulty) || (doc && doc.difficulty) || ctx.S.difficulty, cc = (doc && doc.chart_check) || null;
  const song = ctx.song ? ctx.song() : null;
  const level = T && T.difficulty && T.level != null ? T.level
    : cc && d === cc.other ? cc.other_level
    : d === ctx.S.difficulty && song ? song.difficulty_level
    : cc && d === cc.difficulty ? cc.level : null;
  return `${titleCase(d)}${level != null ? ` ${level}` : ""}`;
}
// the chart a setlist's figures are on: the search's, or each team's own when its rows differ
function setlistChart(ctx, res, rows) {
  const own = rows.filter(T => T.difficulty);
  return new Set(own.map(T => T.difficulty)).size > 1 ? "each team's own chart" : chartName(ctx, res.doc, own[0] || null);
}
// the line about a song's other chart (`jobs._check_chart`), the same on every goal that checks
// it: `c` the check, `on` the chart the rows shown are on, `what` the figure the gain is in
export function chartNote(c, on, what) {
  if (!c) return "";
  const name = (d, level) => esc(`${titleCase(d)}${level != null ? ` ${level}` : ""}`);
  const other = name(c.other, c.other_level), picked = name(c.difficulty, c.level);
  // Multi Live tries every difficulty that comes near, and tells the best
  const tried = c.others ? "the other difficulties" : other;
  if (c.state === "checking") return `<span class="o-chk-spin" aria-hidden="true"></span>Checking ${tried}… <button class="o-link" type="button" data-stopcheck>Stop</button>`;
  if (c.state === "failed") return `Couldn't check ${tried}.`;
  if (c.state === "kept") return keptNote(c, picked, other, what);
  if (c.state !== "found") return "";
  // no gain to state: a tie, or the answer shown was proved since, on other boards than the comparison's.
  // Below 0, the other chart gives more at other boosts than these
  const line = !c.gain ? `<b>${on === c.other ? `Showing ${other}` : other}</b>`
    : c.gain < 0 ? keptNote(c, picked, other, what)
    : `<b>${other}</b> beats ${picked}${beatsBy(c.gain * 100, what)}${sameTeam(c)}${estimate(c)}`;
  return `${line} <button class="o-link" type="button" data-chartswap>Show ${on === c.other ? picked : other}</button>`;
}
const beatsBy = (more, what) => ` by ${more < 0.01 ? "under 0.01%" : gap(more).slice(1)} ${esc(what)}`;
// without a full search of the other chart the two figures are one team's, and the line says so
const sameTeam = c => c.searched ? "" : " with this team";
// the chart picked gives more: by how much over the other one. A tie says nothing
function keptNote(c, picked, other, what) {
  if (c.gain == null ? c.searched || c.probe == null : !(c.gain < 0)) return "";
  const more = c.gain != null && c.gain > -1 ? (1 / (1 + c.gain) - 1) * 100 : null;
  return `<b>${picked}</b> beats ${other}${more == null ? "" : beatsBy(more, what)}${sameTeam(c)}`;
}
// a gain under the minimum (`chart_check.gained`) is within the model's error: said so
export const estimate = c => c.estimate ? " (estimate)" : "";
// the gain is on what the search ranks by: the Max with Sort by Max
const chartNoteHTML = (ctx, res = cache) => res && res === cache && res.doc
  ? chartNote(res.check, res.doc.difficulty, (m => multiOn(ctx.S) ? `MULTI SCORE contribution${m ? " (Max)" : ""}` : m ? "Max" : "score")(!!res.check && res.check.objective === "max")) : "";
function paintChartNote(ctx) {
  const el = ctx.out().querySelector("[data-chartnote]");
  if (!el) return;
  const html = chartNoteHTML(ctx);
  el.innerHTML = html; el.hidden = !html;  // its button is wired by render's click handler
}

/* ------------------------------------------------------------------ cancel and progress */
// Cancel answers at once: the page drops the search and shows what it showed before; the
// server is told too and stops at its next check (between batches of teams)
export function cancelScore(quiet = false) {
  if (od) {
    const ctx = od.ctx;
    cancelOnDemand();
    endCard();
    const pw = ctx.out().querySelector(":scope > .o-progwrap"); if (pw) pw.remove();
    if (!quiet) toast("Search cancelled.");
    if (!ctx.out().querySelector(".o-split")) showScoreIdle(ctx, true);
  }
}
// this search's progress card (opt-progress.js): made once per search, then only updated
let pc = null;
function newCard() { if (pc) pc.stop(); pc = null; }
function endCard(answered) { if (pc) { if (answered) pc.done(); else pc.stop(); } pc = null; }
function progress(ctx, kind, steps, active, detail, ev) {
  const out = ctx.out();
  let wrap = out.querySelector(":scope > .o-progwrap");
  if (!pc || !wrap || !wrap.contains(pc.el)) {
    if (pc) pc.stop();
    if (!out.querySelector(".o-split")) out.innerHTML = "";        // keep an answer on screen below
    if (!wrap) { wrap = document.createElement("div"); wrap.className = "o-progwrap"; out.prepend(wrap); }
    pc = progressCard(kind, steps);
    wrap.replaceChildren(pc.el);
  }
  const e = ev || {}, shown = cache;
  const cached = out.querySelector(".o-split") && shown && shown.rows && shown.rows[0] ? shown.rows[0].expected : null;
  const upd = { active, detail: countLine(e) || detail, done: e.done, total: e.total };
  if (e.best_so_far && e.best_so_far.value != null) upd.best = e.best_so_far.value;
  if (cached != null) upd.note = "the answer below stays until this one finishes";
  pc.update(upd);
}
// "Find best team" searches again now (never on load or on an option change)
// a team's details and the wallet belong to one answer: the next one starts without them, and a
// refresh leaves them as they were served
export function forgetDetails() { details.clear(); wallet = null; }
// the answer on screen (and its cache: Show Expert, Sort by Max) stays until the new one
// arrives, so a cancelled re-Find leaves it working
// (the same search already running is left alone: its answer's details stay)
export async function runScore(ctx) {
  const key = optsKey(ctx.S);
  if (od && od.key === key) return;
  searchNow(ctx, key, true);
}
// the search in flight, for the page's one running-job record (opt-app.js `runningJob`)
export const scoreJob = () => od ? { key: od.key, keyNow: S => S.goal === "score" ? optsKey(S) : null, cancel: quiet => cancelScore(quiet) } : null;
// the other chart's check of an answer no longer on screen (another goal)
export function stopScoreCheck() { cancelCheck(); }

// Another goal's answer laid out as this goal's setlist and team detail (the Holomem Rating
// goal, opt-rating.js): `ctx` carries that song's options (S.song, S.difficulty, S.sort) and an
// `out()` of its own; `doc` is the answer's search document and `ranking` its rows in the
// on-demand search's shape. Each team's detail is the row's own board, as for a search here.
export function renderTeams(ctx, doc, ranking, { selected = 0, onSelect = null, account = null, cards = ctx.D.cards } = {}) {
  const A = assumptionsOf(ctx.S);
  const boards = A && A.boards === "as_is" ? "current" : "develop";
  const rows = ranking.map(r => ({
    // the detail cache is per team AND per answer kind: the same team served by another search
    // (its board refined or not) has another detail
    key: `${teamKey(r.leader, r.members)}|${doc.variant || ""}|${r.refined}${r.difficulty ? "@" + r.difficulty : ""}`,
    source: "cached", od: true, route: "the search", api: "/api/rating/run", boards,
    leader: r.leader, leaderName: r.leader_name, members: r.member_order || r.members, ordered: !!r.member_order,
    expected: r.best, kind: "song", sings: true, status: "searched", refinedLeaf: r.refined,
    p10: null, p50: null, p90: null, max: r.song_max ?? null,
    // a Holomem Rating team on ONE board for every song: its detail is on that board, the
    // setup the row is rated on (`common_board`), on the search's leaf (`shared`)
    shared: r.shared || null,
    commonBoard: r.common_board || null,
    // the objective the row's boards were planned for (`doc.plan_objective`), sent to its detail
    objective: doc.plan_objective || null,
    // who bought the row's plan, sent to its detail: it opens on that plan
    planner: r.planner || null,
    // the chart this team plays the song on (One team: per team), else the answer's (`ctx.S`)
    difficulty: r.difficulty || null,
    level: r.level ?? null,
  }));
  const res = { url: "rating:" + optsKey(ctx.S), doc, rows, cards, cached: true, onSelect, account, find: "Find best teams" };
  sel = Math.max(0, Math.min(selected, rows.length - 1)); open = new Set([sel]);
  render(ctx, res);
}

/* ------------------------------------------------------------------ rendering */
function sorted(ctx, res) {
  const rows = [...res.rows];
  // Rating one selects by index in the merged ranking, even on a chart where another team wins.
  if (!res.onSelect && byMax(ctx, rows)) rows.sort((a, b) => b.max - a.max);
  return rows;           // every row: "One per leader" picks from all of them; the list shows S.top
}
// the rows the setlist draws: "Teams to show" of them, after the optional one per leader
const listOpts = S => ({ onePerLeader: onePer, limit: S.top });
const visibleRows = (rows, S) => shownRows(rows.map(T => ({ leader: { id: T.leader } })), listOpts(S)).map(([, k]) => k);
const shownLine = (rows, S) => `${visibleRows(rows, S).length} teams`;
// the row to show: the chosen one while the list shows it, else its leader's best that it does, else the first
function rowToShow(rows, S) {
  const on = visibleRows(rows, S), T = rows[sel];
  return on.includes(sel) ? sel : on.find(k => T && rows[k].leader === T.leader) ?? on[0] ?? 0;
}
function render(ctx, res) {
  // a search's answer is drawn, and its teams' details asked, with its own request; only the
  // view options (Sort, Teams to show) are the page's
  const live = ctx.S;
  if (res && res.req) ctx = { ...ctx, S: { ...res.req, sort: live.sort, top: live.top } };
  const rows = sorted(ctx, res);
  const cardOf = id => withState(res.cards.get(id) || ctx.D.cards.get(id) || null);
  const S = ctx.S;
  // the cards at the levels the search assumed (a maxed basis: every card maxed)
  const levers = basisOf(S) === "maxed" ? { level: "max", bloom: 5, sp_training: 4 } : assumptionsOf(S);
  loadStates(rows.flatMap(T => [T.leader, ...T.members]), levers, res.account).then(changed => { if (changed && cache === res) render(ctx, res); });
  if (!rows.length) {
    ctx.out().innerHTML = res.cached
      ? `<section class="o-empty"><h2>No team for this search</h2><p>${cacheLine(res.doc)} Change the options, then press Find best team.</p></section>`
      : `<div class="o-error">The search returned no team.</div>`;
    return;
  }
  setProv(res, staleOf(live, res));
  const ctxT = shown = { ctx, res, rows, cardOf, goal: ctx.S.goal };
  const at = rowToShow(rows, S), moved = at !== sel;
  if (moved) { sel = at; open = new Set([at]); }
  ctx.out().innerHTML = `<div class="o-split">
    <aside class="dlg o-setlist" aria-label="Ranked teams">
      <div class="dlg-h"><h2>${res.cached ? "Setlist of best teams" : "Search results"}</h2><span class="r"><span data-shown>${shownLine(rows, S)}</span> · ${res.cached ? (res.doc.scope === "general" ? "average over every chart" : byMax(ctx, rows) ? `Max on ${esc(setlistChart(ctx, res, rows))}` : `expected score on ${esc(setlistChart(ctx, res, rows))}`) : "this search"}</span></div>
      <p class="o-chartnote" data-chartnote${chartNoteHTML(ctx, res) ? "" : " hidden"}>${chartNoteHTML(ctx, res)}</p>
      ${partialNote(res.doc) ? `<p class="o-chartnote">${partialNote(res.doc)}</p>` : ""}
      ${isRating(res) ? "" : accountNote(res.account)}
      <p class="o-chartnote" data-stale${staleOf(live, res) ? "" : " hidden"}>These teams are for the previous options. Press <b>Find best team</b> to search with the new ones.</p>
      <div class="o-listctl" role="group" aria-label="List view">
        <button class="chip" type="button" data-diffmode aria-pressed="${diffMode}" title="Outline the cards that differ from #1">Diff vs #1</button>
        <button class="chip" type="button" data-oneper aria-pressed="${onePer}" title="Each leader once, with the best of its teams among these ${rows.length}; other leaders are not listed">Unique leaders in results</button></div>
      <div class="o-list" id="o-list">${listHTML(ctxT)}</div>
      ${(info => info ? `<p class="o-runinfo">${info}</p>` : "")(runLine(res, S))}
    </aside>
    <section class="o-sel" aria-label="Selected team"><article class="o-team" data-open="true" id="team${sel}">${block(ctxT, rows[sel], sel)}</article></section>
  </div>`;
  ctxT.root = ctx.out().querySelector(":scope > .o-split");
  if (moved && res.onSelect) res.onSelect(at);
  ctx.out().onclick = e => {
    const r = e.target.closest(".rk-row[data-i]"); if (r) return select(ctxT, +r.dataset.i);
    if (e.target.closest("[data-stopcheck]")) { cancelCheck(); return paintChartNote(ctx); }
    if (e.target.closest("[data-diffmode]")) { diffMode = !diffMode; return relist(ctxT); }
    if (e.target.closest("[data-oneper]")) {
      onePer = !onePer; relist(ctxT);
      const at = rowToShow(rows, S);
      return at === sel ? undefined : select(ctxT, at);
    }
    if (e.target.closest("[data-chartswap]")) return swapChart(ctx);
    const tg = e.target.closest("[data-toggle]"); if (tg) return select(ctxT, +tg.dataset.toggle);
    const ex = e.target.closest("[data-export]"); if (ex) return exportTeam(ctxT, +ex.dataset.export, ex);
  };
  wakeFigure(ctx.out());
  after(ctxT, rows[sel], sel);
}
// the page's options no longer those of the answer on screen
// (a song's rows carry both figures and are sorted again by the other; Every song's are not: each
// Sort by is served on a setup of its own)
const isRating = res => String(res.url).startsWith("rating:");
const staleOf = (S, res) => !!(res && res.req) && optsKey(S) !== optsKey({ ...res.req, sort: S.song ? S.sort : res.req.sort });
// an option changed, or the account was read again, with the answer on screen (the list stays): say so on it
export function scoreOptionsMoved(S) {
  const el = shown && shown.root && shown.root.isConnected && shown.root.querySelector("[data-stale]");
  if (!el) return;
  const stale = staleOf(S, shown.res);
  el.hidden = !stale;
  provState(shown.res, stale);
}
// the account was read again with an answer on screen: its tag follows, and a row still waiting for its
// figures stops waiting if they are no longer the answer's
export function scoreAccountRead(S) {
  scoreOptionsMoved(S);
  const c = shown, det = c ? shownDetail(c.ctx.S, c.rows[sel]) : {};
  if (c && c.root && c.root.isConnected && accountMoved(c.res.account) && (!det.fig || det.docErr)) repaint(c, c.rows[sel], sel);
}
// the state tag of the provenance line: an on-demand answer is "Searched now" while the account and
// the page's options are still the ones it ran with
const PROV_STALE = ["stale", "Options changed"], PROV_MOVED = ["stale", "Account changed"];
function provTag(d, stale, moved) {
  return d.on_demand ? (moved ? PROV_MOVED : stale ? PROV_STALE : ["fresh", "Searched now"]) : d.state === "fresh" ? ["fresh", "Up to date"] : d.state === "missing" ? ["missing", "Not computed yet"] : ["stale", "Older data"];
}
function provState(res, stale) {
  const tag = byId("prov") && byId("prov").querySelector(".o-state");
  if (!tag || !res || !res.cached) return;
  const st = provTag(res.doc, stale, accountMoved(res.account));
  tag.className = `o-state ${st[0]}`; tag.textContent = st[1];
}
// an In general row whose search ranked by its average Max, on the setup made for it
const avgMax = T => T.kind === "across" && T.objective === "max";
// ranked by Max: asked for, and every row has one; In general only when the search itself was (the
// average Max of a row made for the expectation is its second figure, never its order)
const byMax = (ctx, rows) => (rows.length && rows[0].kind === "across" ? avgMax(rows[0]) : ctx.S.sort === "max") && rows.every(r => typeof r.max === "number");
function listHTML({ ctx, rows, cardOf }) {
  return rankList(rows.map(T => {
    const L = cardOf(T.leader) || {}, [nm, of] = String(T.leaderName || "").split(" / ");
    // sorted by Max: the row reads its Max (every Active fires), the number it is ranked by
    return { score: byMax(ctx, rows) ? T.max : T.expected, p10: T.p10 ?? null, p50: T.p50 ?? null, p90: T.p90 ?? null, max: T.max ?? null,
      leader: { id: T.leader, name: L.member || nm || T.leader, outfit: L.costume_name || of || "" },
      cards: [T.leader, ...T.members], sings: T.sings, chip: movedChips(ctx, T) };
  }), { selected: sel, diff: diffMode, ...listOpts(ctx.S), thumb: id => thumb(id) });
}
function relist(ctxT) {
  const l = byId("o-list"); if (l) l.innerHTML = listHTML(ctxT);
  const n = ctxT.ctx.out().querySelector("[data-shown]"); if (n) n.textContent = shownLine(ctxT.rows, ctxT.ctx.S);
  ctxT.ctx.out().querySelectorAll("[data-diffmode]").forEach(b => b.setAttribute("aria-pressed", diffMode));
  ctxT.ctx.out().querySelectorAll("[data-oneper]").forEach(b => b.setAttribute("aria-pressed", onePer));
}
function select(ctxT, i) {
  if (!ctxT.rows[i]) return;
  sel = i; open = new Set([i]);
  if (ctxT.res.onSelect) ctxT.res.onSelect(i);
  if (ctxT.res === cache) remember(ctxT.ctx);
  const el = ctxT.ctx.out().querySelector(".o-sel > .o-team"); if (!el) return;
  el.id = "team" + i; el.innerHTML = block(ctxT, ctxT.rows[i], i);
  wakeFigure(el);
  ctxT.ctx.out().querySelectorAll(".rk-row[data-i]").forEach(b => b.setAttribute("aria-selected", +b.dataset.i === i));
  if (el.getBoundingClientRect().top < 0) el.scrollIntoView({ block: "start", behavior: "smooth" });
  after(ctxT, ctxT.rows[i], i);
}
// one line: the search's state and when; what it assumed and how much it scored in the popover
function setProv(res, stale = false) {
  const el = byId("prov"); if (!el) return;
  if (!res.cached) { el.innerHTML = ""; return; }
  const d = res.doc, st = provTag(d, stale, accountMoved(res.account));
  NOTES.prov = cacheLine(d);
  // the worker processes failed during the search (the batches finished in one process)
  const warn = (d.warnings || []).length ? `<span class="o-provwarn" title="${esc(d.warnings.join("\n"))}">${esc(d.warnings[0])}</span>` : "";
  // Export search: the Holomem Rating goal has its own, at the head of its answer
  const xs = window.hbExportButton && !isRating(res) ? window.hbExportButton() : "";
  el.innerHTML = `<span class="o-state ${st[0]}">${st[1]}</span><span class="o-provtxt">${d.written ? esc(when(d.written)) : ""}</span>${warn}${info("prov")}${xs}`;
}
function cacheLine(doc) {
  const bits = [];
  if (doc.objective) bits.push(doc.objective);
  if (doc.basis) bits.push(doc.basis);
  if (doc.exact_evals && doc.legal_sets) bits.push(`${fmt(doc.exact_evals)} teams scored exactly out of ${fmt(doc.legal_sets)}`);
  if (doc.on_demand && doc.seconds != null) bits.push(`${Number(doc.seconds).toFixed(1)} s`);
  return esc(bits.join(" · ")) + (bits.length ? "." : "");
}
function runLine(res, S) {
  if (res.cached) return res.rows.length && avgMax(res.rows[0]) ? "Ranked by <b>Average Max</b>: every Active Skill fires on every song." : "";
  const k = res.info.kind;
  const what = k === "song" ? "expected score on this chart" : k === "across" ? "average score over every chart" : "Unit Score";
  const bits = [`Live search · ranked by ${what}`, `${res.rows.length} teams scored`, `${res.elapsed.toFixed(1)} s`];
  if (res.rows[0] && res.rows[0].cert && res.rows[0].cert.status === "EXACT") bits.push("#1 certified EXACT");
  return esc(bits.join(" · ")) + (res.warnings && res.warnings.length ? `<br><span class="w">${res.warnings.map(esc).join("<br>")}</span>` : "");
}
const lineup = (T, cardOf) => [{ c: cardOf(T.leader) || { id: T.leader, member: T.leader }, slot: 0, lead: true },
  ...T.members.map((id, k) => ({ c: cardOf(id) || { id, member: id }, slot: T.ordered ? k + 1 : 0, lead: false }))];
// an In general row (`across`) is the average over its songs, on demand too
const scoreLabel = T => T.kind === "across" ? (T.multi ? "Average MULTI SCORE contribution" : "Average score") + (T.atLeast && !avgMax(T) ? ", at least" : "") : T.multi ? "MULTI SCORE contribution" : T.od ? "Expected Score" : T.source === "cached" ? "Score (cached search)" : T.boards === "current" ? "Score" : T.kind === "song" ? "Expected Score" : "Unit Score";
const scoreNote = T => T.multi ? "multi" : T.kind === "across" ? "across" : T.boards === "current" ? "expected_cur" : T.kind === "song" ? "expected" : "unitscore";

function perf({ c, slot, lead }, k) {
  // a member by her card's name, the leader by her outfit
  const nm = lead ? c.costume_name || c.title || c.id : cardTitle(c);
  return `<figure class="o-perf" style="--i:${k}" ${cardHook(c)}>
    ${window.HBCard.face(c, { lead, roleText: "Leader", w: 400 })}
    <figcaption title="${esc([nm, c.member].filter(Boolean).join(" · "))}">
      <span class="slot" aria-label="${slot ? "Slot " + slot : ""}">${slot || ""}</span>
      <b>${esc(nm)}</b>
      <span class="mb">${esc(c.member || "")}</span>
      <span class="xb">${c.level != null ? `Lv ${c.level}` : ""}${c.bloom ? ` · Bloom ${c.bloom}` : ""}</span>
    </figcaption>
  </figure>`;
}
// a row with a setup per song also opens on the one setup for all of them, first in its "On" list
// (in place of a music id)
const ONE_SETUP = "one";
// the songs an every-song row opens on: those its average is taken over (a range leaves the easier out)
const songsOf = (ctx, T) => { const on = T.chartKeys && new Set(T.chartKeys.map(key => key.split("/")[0]));
  return (ctx.D.songs || []).filter(s => !on || on.has(s.music_id)); };
// the figure a row leads with: its score, or the average Max it is ranked by
const maxLabel = T => (T.multi ? "Average Max MULTI SCORE contribution" : "Average Max") + (T.atLeast && avgMax(T) ? ", at least" : "");
const leadLabel = T => avgMax(T) ? maxLabel(T) : scoreLabel(T);
const leadValue = T => avgMax(T) ? T.max : T.expected;
NOTES.across_max = "<b>Average Max</b>: the mean, over every chart of the search, of this team's score when every Active Skill fires. It is not one run: each song is its own.";
NOTES.song_max = "<b>Max</b>: this team's score on this chart when every Active Skill fires, the figure the list is ranked by. The Expected Score beside it is an average run.";
// boards the server plans for each team (`Assumptions.replan`): not the boards as they are
const replans = S => { const A = assumptionsOf(S); return !!A && A.boards === "plan"; };
const plural = (n, what) => `${fmt(n)} ${what}${n === 1 ? "" : "s"}`;
// "3 on Hard": the songs this team is worth more on at their other chart, named on hover
function movedChips(ctx, T) {
  const title = id => ((ctx.D.songs || []).find(s => s.music_id === id) || {}).title || id;
  return chartChips((T.moved || []).map(key => { const [id, d] = key.split("/"); return [d, title(id)]; }));
}
// an In general row song by song: the figures its averages are the means of, best first by the one
// the row leads with; a song opens in the detail below
function songTable(ctx, T, det) {
  if (!T.perChart || !T.chartKeys) return "";
  // a song opened here on a plan of its own (`perSongDetail`) shows it beside the row's figure, which the
  // averages, the order and the gain over the other chart are of
  const { expected, max } = T.perChart;
  const cell = (which, key, k) => {
    const own = (det.opened && det.opened.get(key) || {})[which];
    return `${fmt(T.perChart[which][k])}${own != null && fmt(own) !== fmt(T.perChart[which][k]) ? ` <small>own plan ${fmt(own)}</small>` : ""}`;
  };
  const songs = new Map(ctx.D.songs.map(s => [s.music_id, s]));
  const by = avgMax(T) ? max : expected, lead = avgMax(T) ? "max" : "expected";
  const rows = T.chartKeys.map((key, k) => ({ key, k })).sort((a, b) => by[b.k] - by[a.k]).map(({ key, k }) => {
    const [id, difficulty] = key.split("/"), s = songs.get(id);
    // a song at its other chart: that chart's level, and what it gains over the song's own for this team
    const moved = T.movedOn && T.movedOn[k];
    const level = moved ? moved.level : s && s.difficulty === difficulty ? s.difficulty_level : null;
    const own = moved && T.ownKeys ? T.ownKeys[k].split("/")[1] : null;
    const gain = moved ? chartGain(T.perChart[lead][k], moved.own[lead === "max" ? 1 : 0], own) : "";
    return `<tr${id === det.song ? ` aria-current="true"` : ""}><td><button class="o-link" type="button" data-onsong="${esc(id)}">${esc((s && s.title) || id)}</button></td><td class="o-chart">${diffBadge(difficulty, level)}${gain}</td><td class="num">${cell("expected", key, k)}</td><td class="num">${cell("max", key, k)}</td></tr>`;
  }).join("");
  // what the averages can be played as: one setup for every song needs nothing between two songs
  const played = T.setup === "song" ? (replans(ctx.S) ? "One purchase, with the Connect cards moved for each song. Open a song to plan its own."
      : T.plansSong ? "Each song on its own Holomem Boards. Open a song to plan them in full."
      : "Each song on the Holomem Boards best for it: what these cards can reach, not one setup to keep.")
    : basisOf(ctx.S) === "maxed" ? "One Holomem Board setup for every song, with every card and board maxed: what these cards can reach."
    : T.commonBoard ? "One Holomem Board setup for every song: mount it once and play them all."
    : "Your Holomem Boards as they are: play them all now.";
  return `<details class="o-songs" data-songs${det.songsOpen ? " open" : ""}><summary>${T.chartKeys.length} songs${T.moved && T.moved.length ? ` ${movedChips(ctx, T)}` : ""}</summary><p>${played}</p>
    <div class="o-songs-scroll"><table><thead><tr><th>Song</th><th>Chart</th><th class="num">Expected</th><th class="num">Max</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}
// a row's detail as fetched under these options: the same team's detail fetched for another
// song (a Holomem Rating team found on several songs) or other options is not this row's, and
// until its own arrives the row shows its figures loading, never the other one's
const detKey = (S, T) => `${T.source}:${T.key}|${optsKey(S)}`;
const shownDetail = (S, T) => details.get(detKey(S, T)) || {};
// the Upgrades base these options are, or null: My cards on boards planned within the materials
// ("asis"), or "My cards, upgraded" at level and bloom Max on Max Holomem Board Pt with unlimited
// materials ("maxed", Upgrades' My cards maxed)
export function upgradesBase(S) {
  // Upgrades' boards: every branch, refunds, as many resets as gain anything
  const plain = S.boards === "develop" && !S.allinvited && S.branches === "GBRY" && !S.targets.length
    && S.maxresets === "-1" && !S.norefund;
  if (S.cards === "asis" && plain && !S.maxpoints && !S.infmats) return "asis";
  if (S.cards === "whatif" && plain && S.alevel === "max" && String(S.abloom) === "5" && S.aspt === "account"
    && !S.keephigher && S.maxpoints && S.infmats) return "maxed";
  return null;
}
// Upgrades on this team and objective (its entry link, `upgrades?leader=...`): Score only, on one
// of Upgrades' two bases (`upgradesBase`), one song or Every song up to the level, without Multi
// Live, "From a level", PC or AUTO (Upgrades scores a manual run on mobile), the six cards the
// account's own (Upgrades runs on the owned cards). The chart is the row's own (a song's other
// chart can be served); Upgrades runs a song at Expert or Hard only, so a team served on another
// chart has no link. A minimum gain per board reset is the Optimizer's own: the link is offered and
// Upgrades says the difference in one line
export function upgradesLink(S, T, cardOf) {
  const base = upgradesBase(S);
  if (S.goal !== "score" || !base || multiOn(S) || fromLevel(S) || S.platform !== "mobile" || S.auto) return null;
  const ids = [T.leader, ...(T.members || [])];
  if (!T.leader || ids.length !== 6 || !ids.every(id => (cardOf(id) || {}).owned)) return null;
  const difficulty = S.song ? (T.difficulty || S.difficulty) : "EXPERT";
  if (difficulty !== "EXPERT" && difficulty !== "HARD") return null;
  const q = new URLSearchParams({ leader: T.leader, members: T.members.join(","), song: S.song || "",
    difficulty, sort: S.sort === "max" ? "max" : "avg",
    level: String(S.rlevel), cards: base });
  // what Upgrades plans otherwise, for its note: resets there gain anything (a minimum gain per
  // reset counts only on the player's own materials), and Every song is one board setup
  if (base === "asis" && +S.resetgain > 0) q.set("resetgain", String(S.resetgain));
  if (!S.song && T.setup === "song") q.set("setup", "song");
  return "/upgrades?" + q.toString();
}
function block(ctxT, T, i) {
  const { ctx, rows, cardOf } = ctxT;
  const upLink = T.kind !== "unit" ? upgradesLink(ctx.S, T, id => ctx.D.cards.get(id)) : null;
  // a row (or a song of it) not opened before the account moved has nothing to show: the page says so
  // in place of its panels, and no figure is left waiting
  const served = shownDetail(ctx.S, T), gone = accountMoved(ctxT.res.account) && !served.fig;
  const det = gone ? { ...served, err: ACCOUNT_MOVED, curErr: ACCOUNT_MOVED } : served;
  const f = det.fig || null;
  const L = cardOf(T.leader) || {};
  const general = T.source === "cached" && T.kind === "across";   // boards (and slot order) rebuilt per song
  // a song row ranked by Max leads with its Max, the figure the list shows and ranks by: the
  // headline and its difference to #1 / #2 are of one magnitude, never Expected beside a Max order
  const byMaxSong = !general && T.kind !== "across" && byMax(ctx, rows);
  const leads = r => byMaxSong ? r.max : leadValue(r);
  const delta = rows.length < 2 ? "" : i === 0
    ? `${gap((leads(T) / leads(rows[1]) - 1) * 100)} over #2`
    : `${gap((leads(T) / leads(rows[0]) - 1) * 100)} vs #1`;
  // Now in the headline's magnitude: by Max the current boards' Max when the comparison has it,
  // else their Expected, said so
  const nowMax = byMaxSong && det.cur && det.cur.song_max != null;
  const now = det.cur && T.boards !== "current" ? (nowMax ? det.cur.song_max : det.cur.value) : null;
  const nowNote = general ? "average over every chart, boards as they are"
    : byMaxSong ? (nowMax || !det.cur ? "boards as they are, every Active fires" : "boards as they are, Expected") : "boards as they are";
  const max = general ? null : (f && f.song_max != null ? f.song_max : T.max);
  const dash = `<span class="n">—</span>`;
  const pend = w => gone ? dash : `<span class="o-sk" style="width:${w}px;height:26px;margin-top:6px"></span>`;
  // one fixed slot per figure, in one order (Max, Now / Unit Score, Overall Power): a figure this
  // row has none of keeps its slot with a dash and the reason, so the grid never reflows
  const tile = (lbl, val, small, none = false, wide = false) => `<div class="stat-tile${none ? " none" : ""}${wide ? " wide" : ""}"><div><span class="lbl">${lbl}</span>${val}<small${small && !small.includes("<") ? ` title="${esc(small)}"` : ""}>${small}</small></div></div>`;
  // a general row's Unit Score / Overall Power are the boards-as-they-are figures (song-free);
  // a song row's are its own board's, the same basis as its Expected Score
  const src = general ? det.cur : f;
  const srcErr = general ? det.curErr : det.err;
  const us = deckUnit(src), op = src && src.panel ? src.panel.overall_power : null;
  // the run spread on one line under the hero score: the row's own when served, else its
  // detail's run law once that has arrived (a general row's figure is an average: no spread)
  const law = !general && f && f.distribution && f.distribution.available !== false ? f.distribution : null;
  const q = T.p10 != null && T.p90 != null ? T : law && law.p10 != null ? law : null;
  const spread = q ? `p10 ${fmt(q.p10)} · p50 ${fmt(q.p50)} · p90 ${fmt(q.p90)}` : "";
  // a Multi row: the hero is score + 1.5 x fever; its split at the row's own order and board
  const feverLine = T.multi && !general && f && f.solo != null
    ? `without FEVER <b class="num">${fmt(f.solo)}</b><br>` : "";
  const side = [];
  // the other of an In general row's two averages, on the same setup and slot orders
  if (general && T.max != null) side.push(avgMax(T) ? tile(`${scoreLabel(T)} ${info("across")}`, score(T.expected), T.commonBoard ? "on the setup made for the Max" : "at the slot orders of the Max", false, true)
    : tile(`${maxLabel(T)} ${info("across_max")}`, score(T.max), "every Active fires", false, true));
  if (T.kind !== "unit") {
    // an every-song row is an average over the charts: it has no single best run, so no Max
    // slot; its Now takes the first row whole
    // a side tile holds two short lines: a Multi row's split, else the run spread's ends
    if (byMaxSong) side.push(tile(`${scoreLabel(T)} ${info(scoreNote(T))}`, T.expected != null ? score(T.expected) : pend(150),
      feverLine ? feverLine.replace("<br>", "") : q ? `p10 ${fmt(q.p10)} · p90 ${fmt(q.p90)}` : "an average run"));
    else if (!general) side.push(tile("Max", max != null ? score(max) : pend(150), "every Active fires"));
    side.push(T.boards === "current" ? tile("Now", dash, "the score above", true)
      : tile("Now", now != null ? score(now) : det.curErr ? dash : pend(150), nowNote, now == null && !!det.curErr, general));
    side.push(tile("Unit Score", us != null ? score(us) : srcErr ? dash : pend(150), general ? "boards as they are" : "this team's board", us == null && !!srcErr));
  }
  side.push(tile("Overall Power", op != null ? `<span class="n o-num">${fmt(op)}</span>` : srcErr ? dash : pend(110), general ? "boards as they are" : "this team's board", op == null && !!srcErr));
  // the expected score is never graded: the one grade of the view is the Unit Score below
  const head = `<div class="o-thead">
      <div class="o-who"><span class="rk-n">${i + 1}</span><h2>${esc(L.member || T.leader)} <small>leads${L.costume_name ? " · " + esc(L.costume_name) : ""}</small></h2></div>
      <div class="o-tact">
        ${T.cert && T.cert.status === "EXACT" ? `<span class="o-tag" style="color:var(--good);border-color:currentColor">EXACT</span>` : ""}
        ${upLink ? `<a class="btn small" href="${esc(upLink)}" title="Which new card or bloom improves this team most, on this objective"><i class="ico" style="--ico:url(/ui/nav/ui_999_ico_arrow.png);width:16px;height:16px" aria-hidden="true"></i>Upgrades</a>` : ""}
        ${T.source === "cached" && T.kind !== "unit" ? `<button class="btn small" type="button" data-export="${i}" title="Save this team, with the account data its score uses, as a .hbteam file"><svg class="i s"><use href="#i-down"/></svg>Export</button>` : ""}
      </div>
    </div>`;
  // what a setup per song adds to the same team on one setup
  const onOne = T.common ? T.common[avgMax(T) ? "max" : "expected"] : null;
  const oneNote = onOne ? `${gap((leadValue(T) / onOne - 1) * 100)} over one setup (${fmt(onOne)})${spread || delta ? " · " : ""}` : "";
  const tiles = `<div class="o-tiles">
      ${byMaxSong
        ? `<div class="stat-tile prime"><div><span class="lbl">${T.multi ? "Max MULTI SCORE contribution" : "Max"} ${info("song_max")}</span>${max != null ? score(max) : pend(150)}<small>every Active fires${delta ? " · " + delta : ""}</small></div></div>`
        : `<div class="stat-tile prime"><div><span class="lbl">${leadLabel(T)} ${info(avgMax(T) ? "across_max" : scoreNote(T))}</span>${score(leadValue(T))}<small>${general && T.moved && T.moved.length ? `<span class="rk-chip">${movedChips(ctx, T)}</span>` : ""}${feverLine}${oneNote}${spread}${spread && delta ? " · " : ""}${delta}</small></div></div>`}
      <div class="o-sidetiles">${side.join("")}</div>
    </div>`;
  // the one setup for every song, in place of a song
  const onOneSetup = general && det.song === ONE_SETUP;
  // the slot order is the detail's (the row's own board); a general row has none: it differs per song
  const order = onOneSetup ? null : f && f.member_order && f.member_order.length === 5 ? f.member_order : T.ordered ? T.members : null;
  const shown = { ...T, members: order || T.members, ordered: !!order };
  const songName = id => { const s = ctx.D.songs.find(x => x.music_id === id); return s ? s.title : id; };
  const orderNote = general
    ? (order ? `Slot order on ${esc(songName(det.song))}; it varies by song.` : "Slot order varies by song.")
    : !order ? (det.fig || det.err ? "Slot order not served for this team." : "Reading the slot order…")
    : T.orderShare != null && !f ? `Slot order best on ${Math.round(T.orderShare * 100)}% of the charts.` : "";
  // the leader is the figure on the left (leaderColumn); the strip holds the five members
  const cards = `<div class="o-stage team-strip o-members">${lineup(shown, cardOf).slice(1).map(perf).join("")}</div>
    ${orderNote ? `<p class="o-ordernote">${orderNote}</p>` : ""}
    ${T.refined && T.refined.length ? `<p class="o-ordernote">Refined: ${T.refined.map(r => `${esc((cardOf(r.out) || {}).member || r.out)} → ${esc((cardOf(r.in) || {}).member || r.in)}`).join(" · ")}</p>` : ""}`;
  const outfit = L.costume_skill || L.costume_name ? `<div class="o-outfit"><svg class="i s"><use href="#i-shirt"/></svg>
      <span>Outfit Skill · <b>${esc(L.costume_name || "")}</b></span>${L.costume_skill || L.costume_text ? `<span aria-hidden="true">·</span><span class="fx">${esc(outfitText(L.costume_skill, L.costume_text))}</span>` : ""}</div>` : "";
  // a general row: the detail is the team on ONE song, chosen here, on the row's one setup for
  // every song (its `common_board`), on boards rebuilt for that song, or on the boards as they are
  const own = f && f.own;   // this song's own setup, when the row has one per song (`song_setup`)
  const averages = onOneSetup ? [`${scoreLabel({ ...T, atLeast: false })} <b class="num">${fmt(T.common.expected)}</b>`, `${maxLabel({ ...T, atLeast: false })} <b class="num">${fmt(T.common.max)}</b>`] : [];
  const onBoards = onOneSetup ? `${(avgMax(T) ? averages.reverse() : averages).join(" · ")}. Mount it once and play them all.`
    : gone ? "" : T.setup === "song" && !f ? (T.plansSong && !det.err ? "Planning the Holomem Boards and Connect cards for this song…" : "")
    : own && own.planned && !replans(ctx.S) ? "Planned for this song."
    : own && own.planned ? `Planned for this song: ${own.cost && own.cost.resets != null ? `${plural(own.cost.resets, "reset")} (${fmt(own.cost.hologold)} Hologold), ${plural(own.cost.buys, "node")} bought.` : "its own nodes and Connect cards."}`
    : own ? (own.own ? `On its own setup: ${own.moved.length} Connect card${own.moved.length === 1 ? "" : "s"} placed elsewhere${own.nodes ? ", and other nodes" : ""} than on the one for every song.` : "On the one setup for every song: none is better for this one.")
    : T.commonBoard ? "On the one Holomem Board setup it uses for every song." : T.boards === "current" ? "" : "On Holomem Boards rebuilt for this song.";
  const perSong = general ? `<div class="o-sect o-persong">
      <h3><label for="persong${i}">On</label> <select id="persong${i}" data-persong="${i}">${T.setup === "song" ? `<option value="${ONE_SETUP}"${onOneSetup ? " selected" : ""}>Every song, one setup</option>` : ""}${songsOf(ctx, T).map(s => `<option value="${esc(s.music_id)}"${s.music_id === det.song ? " selected" : ""}>${esc(s.title || s.music_id)}</option>`).join("")}</select></h3>
      ${onBoards ? `<p>${onBoards}</p>` : ""}</div>` : "";
  const T2 = { ...T, kind: general ? "song" : T.kind, expected: general ? (f ? f.value : null) : T.expected, max };
  // a general row's "Now" is an average over every chart: it never enters the per-song panels
  const dS = general ? { ...det, cur: null, curErr: null } : det;
  // (the one setup is not a run of any song: its boards alone)
  const body = gone ? accountNote(ctxT.res.account, ctxT.res.find) : (onOneSetup ? (det.err ? `<div class="o-error">${esc(det.err)}</div>` : "")
    : `<div class="o-sect"><div class="o-duo">${unitPanel(T2, dS)}${runPanel(T2, dS)}</div></div>` +
      ((ctx.S.song && T.kind !== "across") || general ? timelinePanel(T2, dS, cardOf) : "")) +
    (T.boards === "current" ? "" : boardPanel(T2, dS, wallet, i === 0, cardOf));
  const unitBlock = `<div class="o-unit">${leaderColumn({ ...L, id: T.leader }, { outfit })}
    <div class="o-unit-main">${tiles}${general ? "" : matchLine(T, det)}${cards}</div></div>`;
  return head + unitBlock + (general ? `${songTable(ctx, T, det)}<section class="o-onsong">${perSong}${body}</section>` : body);
}

function repaint(ctxT, T, i) {
  const el = byId("team" + i);
  if (ctxT !== shown) {
    const now = shown && shown.rows[i];
    if (!now || shown.res.url !== ctxT.res.url || now.source !== T.source || now.key !== T.key) return;
    ctxT = shown; T = now;
  }
  // another view (Event, another goal's answer) took the page: its "team0" is not this row's
  if (!el || !ctxT.root || !ctxT.root.isConnected || !ctxT.root.contains(el)) return;
  if (!open.has(i) || ctxT.rows[i] !== T) return;
  const planOpen = el.querySelector("details.o-plan");
  const keepPlan = planOpen ? planOpen.open : i === 0;
  const openRows = [...el.querySelectorAll("details.o-pr")].map(d => d.open);
  el.innerHTML = block(ctxT, T, i);
  wakeFigure(el);
  const p = el.querySelector("details.o-plan"); if (p) p.open = keepPlan;
  el.querySelectorAll("details.o-pr").forEach((d, k) => { if (openRows[k]) d.open = true; });
  el.querySelectorAll(".o-reveal").forEach(x => x.classList.add("in"));
  wireTimeline(el, shownDetail(ctxT.ctx.S, T), ctxT.cardOf);
  wirePlan(el, T, shownDetail(ctxT.ctx.S, T), [T.leader, ...T.members].map(id => "chr-" + String(id).split("-")[1]));
  const rp = el.querySelector("[data-rp]");
  if (rp) rp.onclick = () => resetPrice(ctxT, T, i);
  const ps = el.querySelector("[data-persong]");
  const onSong = song => { const det = details.get(detKey(ctxT.ctx.S, T)); if (det) { det.song = song; perSongDetail(ctxT, T, i, det); } };
  if (ps) ps.onchange = () => onSong(ps.value);
  const list = el.querySelector("[data-songs]");
  if (list) {
    const scroll = list.querySelector(".o-songs-scroll"), det = shownDetail(ctxT.ctx.S, T);
    scroll.scrollTop = det.songsTop || 0;
    list.ontoggle = () => { det.songsOpen = list.open; };
    scroll.onscroll = () => { det.songsTop = scroll.scrollTop; };
    list.onclick = e => { const b = e.target.closest("[data-onsong]"); if (b) onSong(b.dataset.onsong); };
  }
}

/* what the row's resets buy: the same team re-planned with fewer (/api/row-detail "reset_price") */
async function resetPrice(ctxT, T, i) {
  const det = details.get(detKey(ctxT.ctx.S, T));
  if (!det || !det.rpBody || det.rpLoading) return;
  det.rpLoading = true; det.rpErr = null; repaint(ctxT, T, i);
  try {
    const d = await askOn(det.account, "/api/row-detail", { ...det.rpBody, reset_price: true });
    det.rp = d.reset_price || { points: [] };
  } catch (e) { det.rpErr = e.message; }
  det.rpLoading = false; repaint(ctxT, T, i);
}

/* one detail's figures from a /api/compare team row */
function fromCompare(d, route, api = "/api/compare") {
  const t = d.teams[0], s = t.score || {};
  return { route, api, value: s.song_est ?? s.across_mean ?? s.unit_score, song_max: s.song_max ?? null, member_order: s.member_order || null,
    solo: s.song_est_solo ?? null, fever: s.fever_score ?? null,
    deck_power: s.deck_power ?? null, deck_power_basis: s.deck_power_basis, panel: t.panel, score_bonus: t.score_bonus,
    distribution: t.distribution || null, board_state: t.board_state, unit_off: s.unit_score_board_off };
}
/* how the run is played, as the search was asked: a detail scored otherwise is not the row's */
function playOf(S) { return { platform: S.platform, auto: !!S.auto, multi: multiOn(S), ...powerUpBody(S) }; }

/* one detail's figures from /api/row-detail */
export function fromRowDetail(d) {
  return { route: "the team's own board", api: "/api/row-detail", value: d.song_est, song_max: d.song_max, member_order: d.member_order, deck_power: d.deck_power,
    solo: d.song_est_solo ?? null, fever: d.fever_score ?? null,
    deck_power_basis: d.deck_power_basis, panel: d.panel, score_bonus: d.score_bonus, distribution: d.distribution || null,
    board_state: d.board_state, bench_sockets: d.bench_sockets || null, bench_slots: d.bench_slots || null, bench_nodes: d.bench_nodes || null, plan_optimal: d.plan_optimal ?? null, unit_off: null,
    // the chart the row's board was planned for when it is not the song's EXPERT one (a HARD row, a shared board)
    plan_song: d.plan_song || null, own: d.song_setup ? { ...d.song_setup, cost: d.plan_cost && d.plan_cost.available !== false ? d.plan_cost : null } : null };
}
function baseOf(S) {
  const b = { basis: basisOf(S), song: S.song, across: !S.song, platform: S.platform, uptime_model: "finite", auto: !!S.auto, multi: multiOn(S), ...powerUpBody(S),
    assume_level: S.cards === "whatif" ? S.alevel : null, assume_bloom: S.cards === "whatif" ? S.abloom : null, difficulty: S.difficulty };
  // Every song under a level cap: the charts the search averaged (each song at its pick)
  if (!S.song) b.max_level = S.rlevel;
  if (!S.song && S.lvmode === "range") b.min_level = lvRange(S)[0];
  if (S.maxpoints) b.budget = "max";
  return b;
}
// the plan of the whole account a row's detail scored: the boards it states off the team, with whether
// their solves ended by themselves. No other plan of the team stands for it: a plan made apart has other
// boards than the ones the score counts
export const rowPlan = fig => (fig && fig.bench_nodes ? { bench_nodes: fig.bench_nodes, plan_optimal: fig.plan_optimal ?? null } : null);
const boardDoc = (ctxT, T, i, det, bs, cards) => boardDocs(ctxT.ctx.S, det, bs, cards, () => repaint(ctxT, T, i), T.commonBoard);
/** Ask for the boards a detail shows: `det.doc` the team's, `det.acct` the whole account's. `bs`: the
 *  detail's own board state; `paint`: draw again, for the plan that comes later. `A`: the assumptions the row was
 *  scored with, when they are not the options' own. */
export function boardDocs(S, det, bs, cards, paint, common = null, A = assumptionsOf(S)) {
  if (!bs || !Object.keys(bs).length) return Promise.resolve();
  // the whole account's plan (every holomem's target board), as holodori.best shows it: the team's
  // six boards are this row's own; it takes seconds, so it fills in after the rest. Only a row on planned
  // boards has one: its detail states its boards off the team (`rowPlan`)
  const own = rowPlan(det.fig);
  if (own && !det.acct && !det.acctLoading) {
    // a general row's detail is ON one song (det.song): the plan is that song's, as its figures are
    const song = det.song || S.song || null;
    const ask = det.ask, last = () => det.ask === ask;
    // a board shared by several songs was planned for one of them (`plan_song`): that plan
    // (an every-song row's is the song its detail was asked on: the one setup's boards are read on one too)
    const planSong = (det.fig || {}).plan_song || (det.song && det.body ? det.body.song : song);
    const planned = !!((det.fig || {}).own || {}).planned;
    det.acctLoading = true;
    // a row on one setup is shown on that setup's boards; a row planned for itself on ITS plan: the
    // row's own detail request goes along (`row`)
    askOn(det.account, "/api/board-plan-account", { cards, song: planSong, assumptions: A, board_state: bs, bench_slots: (det.fig || {}).bench_slots || null, ...powerUpBody(S),
      // (a song opened on a plan of its own is on that one, not on the row's setup)
      ...(common && !planned ? { common_board: own } : { row: det.body }) })
      .then(d => { if (last()) { det.acct = d; det.acctErr = null; } })
      .catch(e => { if (last()) det.acctErr = e.message; })
      .finally(() => { if (last()) { det.acctLoading = false; paint(); } });
  }
  // a maxed account: EVERY holomem's target is its complete board (the team's sockets its row's,
  // the bench's the exact assignment the score used, or the row's own deal of them), shown against
  // the account's REAL boards -- what the user would have to unlock; measured against a max-level
  // holomem's points
  // a general row's detail moves from song to song ("On"): an answer for a song no longer shown
  // is dropped, whichever arrives last
  const asked = det.ask, still = () => det.ask === asked;
  if (basisOf(S) === "maxed") {
    det.acctLoading = true;
    return askOn(det.account, "/api/board-doc", { board_state: bs, cards, basis: "maxed", budget: "max", complete: true, bench_slots: (det.fig || {}).bench_slots || null })
      .then(d => { if (still()) { det.acct = det.doc = d; det.acctErr = det.docErr = null; } })
      .catch(e => { if (still()) det.acctErr = det.docErr = e.message; })
      .finally(() => { if (still()) det.acctLoading = false; });
  }
  return askOn(det.account, "/api/board-doc", { board_state: bs, cards, basis: basisOf(S), budget: baseOf(S).budget, assumptions: A || undefined })
    .then(d => { if (still()) { det.doc = d; det.docErr = null; } }).catch(e => { if (still()) det.docErr = e.message; });
}

/* the row's run distribution, asked on its own after the figures (it takes seconds more, so
   the figures are not held back for it); then, on its own again, the score pace of each bar's
   runs (as long again or longer), so the distribution is not held back for the pace */
export async function withDistribution(det, body, paint) {
  const fig = det.fig;
  if (!fig) return;
  det.distLoading = true; paint();
  try { fig.distribution = (await askOn(det.account, "/api/row-detail", { ...body, distribution: true })).distribution || null; }
  catch (e) { fig.distribution = { available: false, reason: e.message }; }
  det.distLoading = false;
  if (!fig.distribution || fig.distribution.available === false) return;
  paint();
  try {
    const d = (await askOn(det.account, "/api/row-detail", { ...body, distribution: true, pace: true })).distribution;
    // the same law (the request differs only in "pace"): its pmf is the one on screen
    if (d && d.pace && det.fig === fig && fig.distribution.pmf && d.pmf && d.pmf.start === fig.distribution.pmf.start) fig.distribution.pace = d.pace;
  } catch (_) { /* no pace: the lane stays away, the distribution stays */ }
}

/* a general (across) cached row on ONE song: /api/row-detail for that song */
async function perSongDetail(ctxT, T, i, det) {
  const S = ctxT.ctx.S, cards = [T.leader, ...T.members], song = det.song;
  // only the last request of the row speaks: a song left and opened again has two under way
  const ask = det.ask = {}, last = () => det.ask === ask;
  // the song shown until now is kept whole, and shown again as it was when it is opened again
  const was = det.fig, kept = det.songs || (det.songs = new Map());
  if (was && was.song && !det.err) kept.set(was.song, Object.fromEntries(SONG_FIELDS.map(k => [k, det[k]])));
  // the whole-account plan is per song too: the previous song's is dropped, and one still
  // planning for it no longer applies (boardDoc ignores its answer)
  Object.assign(det, { fig: null, tl: null, tlErr: null, doc: null, docErr: null, err: null,
    acct: null, acctErr: null, acctLoading: false, distLoading: false }, kept.get(song) || {});
  repaint(ctxT, T, i);
  if (det.fig) return finishSong(ctxT, T, i, det, cards);
  try {
    // an on-demand row carries the search's levers, as the song rows do, so an "In general"
    // search's detail does not fall back to boards and cards as they are
    // the song's own chart under the level (Every song averages each song at its pick)
    const one = song === ONE_SETUP, id = one ? T.commonKeys[0].split("/")[0] : song;   // any song shows the one setup's boards
    const own = (ctxT.ctx.D.songs || []).find(s => s.music_id === id);
    const key = ((one ? T.commonKeys : T.chartKeys) || []).find(k => k.split("/")[0] === id);   // the chart the row was averaged on
    const body = { song: id, difficulty: (key && key.split("/")[1]) || (own && own.difficulty) || S.difficulty, basis: tsBasis(S) || "account", cards, ...playOf(S),
      ...(T.od ? { refine: refineOf(T.refinedLeaf), ...(assumptionsOf(S) ? { assumptions: assumptionsOf(S) } : {}) } : {}),
      ...(T.commonBoard ? { common_board: T.commonBoard } : {}),
      ...(T.objective ? { objective: T.objective } : {}),
      ...(T.setup === "song" && !one ? { setup: "song" } : {}) };
    det.body = body;
    const d = await askOn(det.account, "/api/row-detail", { ...body, timeline: !one });
    if (!last()) return;
    det.fig = fromRowDetail(d); det.fig.song = song;
    if (T.plansSong && !one && key) (det.opened || (det.opened = new Map())).set(key, { expected: d.song_est, max: d.song_max });
    det.tl = d.timeline ? { timeline: d.timeline } : null;
    if (!d.timeline && !one) det.tlErr = "not served";
    repaint(ctxT, T, i);
    await finishSong(ctxT, T, i, det, cards);
  } catch (e) { if (last()) det.err = e.message; }
  if (last()) repaint(ctxT, T, i);
}
// what a song's detail holds, and what of it comes after its figures
const SONG_FIELDS = ["fig", "tl", "tlErr", "doc", "acct", "body"];
async function finishSong(ctxT, T, i, det, cards) {
  const ask = det.ask, last = () => det.ask === ask, song = det.song, body = det.body;
  // (once the account moved, a plan that was served stays as it was)
  if (!det.doc || (!det.acct && !accountMoved(det.account))) await boardDoc(ctxT, T, i, det, det.fig.board_state, cards);
  if (last() && song !== ONE_SETUP && !det.fig.distribution) await withDistribution(det, body, () => repaint(ctxT, T, i));
  if (last()) repaint(ctxT, T, i);
}

/* the detail fetches for an open team — every figure from the route that rebuilds the ROW's board:
   /api/row-detail (the search's own leaf); "Now" is always /api/compare captured. */
async function after(ctxT, T, i) {
  const { ctx, cardOf } = ctxT;
  const el = byId("team" + i);
  reveal(el);
  const S = ctx.S;
  let det = details.get(detKey(S, T));
  if (accountMoved(ctxT.res.account)) { if (det) repaint(ctxT, T, i); return; }
  // a cached failure is not an answer: opening the row again retries (see opt-event.js after)
  if (det && !det.err) { repaint(ctxT, T, i); return; }
  const of = ctxT.res.account;
  det = { account: of, find: ctxT.res.find, unlimited: basisOf(S) === "maxed" }; details.set(detKey(S, T), det);
  const cards = [T.leader, ...T.members];
  // Now on the very charts the row's averages are on
  const base = { ...baseOf(S), ...(T.difficulty ? { difficulty: T.difficulty } : {}), ...(T.chartKeys ? { charts: T.chartKeys } : {}) };
  const cmp = (board, extra = {}) => askOn(of, "/api/compare", { ...base, board, ...extra });
  const jobs = [];
  if (!wallet) jobs.push(askOn(of, "/api/resources").then(w => { if (shown && shown.res.account === of) wallet = w; }).catch(() => {}));
  const song = S.song && T.kind === "song";
  if (T.boards !== "current" && T.kind !== "unit") {
    // a general row: base.across is set (no song), so this is the average over every chart
    jobs.push(cmp("captured", { teams: [{ cards }, { cards }] }).then(d => { det.cur = fromCompare(d, "your boards as they are"); })
      .catch(e => { det.curErr = e.message; }).then(() => repaint(ctxT, T, i)));
  }
  if (T.source === "cached" && T.kind === "across") {
    det.song = (songsOf(ctx, T)[0] || {}).music_id;
    if (det.song) jobs.push(perSongDetail(ctxT, T, i, det));
  } else if (T.source === "cached") {
    jobs.push((async () => {
      try {
        const body = { song: S.song, difficulty: T.difficulty || S.difficulty, basis: tsBasis(S) || "account", cards, ...playOf(S),
          member_order: T.ordered ? T.members : undefined,
          ...(T.od ? { refine: refineOf(T.refinedLeaf), ...(assumptionsOf(S) ? { assumptions: assumptionsOf(S) } : {}) } : {}),
          ...(T.shared ? { shared_board: T.shared } : {}),
          ...(T.commonBoard ? { common_board: T.commonBoard } : {}),
          // a row ranked by Max: its plan within the materials is the one made for the Max
          ...(T.objective ? { objective: T.objective } : {}),
          ...(T.planner ? { planner: T.planner } : {}) };
        det.body = body;
        const d = await askOn(det.account, "/api/row-detail", { ...body, timeline: true });
        det.fig = fromRowDetail(d);
        // a row planned within the wallet can show what its resets buy (a few plans more: on request)
        const A = body.assumptions;
        if (A && A.boards === "plan" && !A.infinite && d.plan_cost && d.plan_cost.resets > 0) det.rpBody = body;
        det.noRefund = !!(A && A.no_refund);
        det.infinite = !!(A && A.infinite);
        if (d.timeline) det.tl = { timeline: d.timeline }; else det.tlErr = "not served";
        repaint(ctxT, T, i);
        await boardDoc(ctxT, T, i, det, d.board_state, cards);
        await withDistribution(det, body, () => repaint(ctxT, T, i));
      } catch (e) { det.err = e.message; }
      repaint(ctxT, T, i);
    })());
  }
  await Promise.all(jobs);
}

/* the row as a .hbteam file (/api/export-team, saved in Downloads): the detail's own request,
   the numbers on screen and the search that ranked it, with the account files its score reads */
export async function exportFile(body, shown, search, btn, of = null) {
  if (btn) btn.disabled = true;
  toast("Exporting the team…");
  try {
    const r = await askOn(of, "/api/export-team", { ...body, shown, ...(search ? { search } : {}) });
    const where = r.path.slice(0, r.path.length - r.name.length - 1);
    // what the file carries, in one line, every time: it is the user's account data
    toast(`Saved ${r.name}${r.csv ? " and its note-by-note .csv" : ""} in ${where}. It holds your card levels and blooms, Holomem Boards, materials and Board Points; no login or player ID.`, 9000);
  } catch (e) { toast("Couldn't export: " + e.message); }
  finally { if (btn) btn.disabled = false; }
}
function exportTeam({ ctx, rows, res }, i, btn) {
  const T = rows[i], S = ctx.S, det = details.get(detKey(S, T)), song = ctx.song();
  if (accountMoved(res.account)) return toast(ACCOUNT_MOVED, 6000);
  if (!det || !det.body) return toast("Wait for the team's details to load, then export");
  const one = det.song === ONE_SETUP;   // the row's one setup for every song, with its own averages
  const shown = { song: song ? song.title : one ? "Every song, one setup" : (det.song ? `Every song (detail on ${det.song})` : "Every song"),
    rank: i + 1, label: leadLabel(one ? { ...T, atLeast: false } : T), expected: one ? T.common.expected : T.expected, max: one ? T.common.max : T.max ?? null,
    p10: T.p10 ?? null, p50: T.p50 ?? null, p90: T.p90 ?? null };
  // the search it came from, on the chart this team is on (a Holomem Rating row names its own)
  // an In general row's charts go along: the file states its averages over them
  return exportFile({ ...det.body, ...(T.chartKeys ? { charts: one ? T.commonKeys : T.chartKeys } : {}) }, shown, T.od ? { ...odBody(S), ...(T.difficulty ? { difficulty: T.difficulty } : {}) } : null, btn, res.account);
}

