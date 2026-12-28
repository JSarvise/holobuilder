// Challenge Live page: what it works out from the served towers, with no DOM. Every rule of the
// mode comes from the server (/api/tower, tools/web/TOWER-API.md); nothing here knows how many
// stages, songs or bonus members there are.
export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/** The stage to play after clearing up to `cleared`, or null at the top (`live_tower.next_stage`). */
export const nextStage = (stages, cleared) => (stages || []).find(s => s.number > cleared) || null;

/** The last cleared stage: the account's, unless the player corrected it HERE. A correction is kept
 *  with the figure it corrected, so once the account reads another one, the account speaks again. */
export function clearedOf(account, fix) {
  if (fix && Number.isInteger(fix.cleared) && (fix.account ?? null) === (account ?? null)) {
    return { cleared: fix.cleared, corrected: fix.cleared !== account };
  }
  return { cleared: account ?? null, corrected: false };
}

/** The indices of the stages to draw around position `p`, at most `below` under it and `above` over it. */
export const drawn = (p, count, below, above) =>
  [clamp(Math.floor(p) - below, 0, count - 1), clamp(Math.ceil(p) + above, 0, count - 1)];

/** Where a flight from `p` to `to` starts: a far target is flown over its last `near` stages only,
 *  so a jump across hundreds of stages draws no more of them than a short one. */
export const takeOff = (p, to, near) => (Math.abs(to - p) > near ? to + Math.sign(p - to) * near : p);

/** The stretch from the next stage to `goal`, both included: what is known without any search.
 *  null when the goal is already cleared. */
export function stretch(stages, cleared, goal) {
  const list = (stages || []).filter(s => s.number > (cleared ?? 0) && s.number <= goal);
  if (!list.length) return null;
  const rewards = new Map();
  for (const s of list) {
    for (const r of s.rewards || []) {
      const key = `${r.kind}|${r.id}`, had = rewards.get(key);
      if (had) had.quantity += r.quantity; else rewards.set(key, { ...r });
    }
  }
  return {
    stages: list,
    must: list.filter(s => s.must_play),
    target: list.reduce((a, s) => (s.clear_score > a.clear_score ? s : a)),
    unit: list.reduce((a, s) => ((s.unit || {}).b > (a.unit || {}).b ? s : a)),
    rewards: [...rewards.values()],
  };
}

/** The stretch to plan, both ends included: the player's own (`ends`) as far as it still makes sense,
 *  else from their next stage on, `span` stages up. null without stages. */
export function rangeOf(stages, next, ends, span) {
  if (!stages.length) return null;
  const top = stages.length - 1, find = n => stages.findIndex(s => s.number === n);
  const f = find(ends.from), start = f >= 0 ? f : next ? find(next.number) : top, t = find(ends.to);
  return { from: stages[start].number, to: stages[t >= start ? t : Math.min(top, start + span)].number };
}

/** The stages drawn around a stretch from index `f` to `t`, `[first, last]`: a little under it and
 *  room over it to pull its end further. */
export function stripOf(count, f, t) {
  const hi = Math.min(count - 1, Math.max(t + Math.max(3, Math.ceil((t - f) * .35)), f + 18));
  return [Math.max(0, Math.min(f - 2, hi - 17)), hi];
}

/** The hardest chart of a song up to `level` (null = any), and whether one is within it. */
export function hardest(song, level) {
  const within = ((song && song.charts) || []).filter(c => level == null || c.level <= level);
  return within.length ? within.reduce((a, c) => (c.level > a.level ? c : a)) : null;
}

/** The signed distance from `at` to item `i` around a ring of `n` covers, in (-n/2, n/2]. */
export function around(i, at, n) {
  let d = (i - at) % n;
  if (d > n / 2) d -= n;
  if (d <= -n / 2) d += n;
  return d;
}

/* ------------------------------------------------------------------ a search's answer */
/** A row's class at the chance the player accepts NOW: that chance only tells `likely` from
 *  `possible`, so moving it needs no new search. */
export const classOf = (t, min) => (t.class === "likely" || t.class === "possible" ? (t.chance >= min ? "likely" : "possible") : t.class);

/** What the closest team lacks of the Unit Score when none can start, or null: of the searches made for
 *  it (`unit_search`, its teams with planned boards included) and of the teams listed. */
export function shortOf(payload, rows) {
  const u = payload.unit_search, best = [...(u && !u.able && u.best != null ? [u, ...(u.planned || [])].map(b => u.need - b.best) : []), ...rows.filter(r => r.tower.class === "ineligible").map(r => r.tower.unit.need - r.tower.unit.total)].filter(n => n > 0);
  return best.length ? Math.min(...best) : null;
}

const sum = o => Object.values(o || {}).reduce((a, b) => a + b, 0);
/** What a row's plan costs, as it is compared: resets first, then materials, then Connect cards. */
export const costKey = row => { const c = row.cost || {}; return [c.resets || 0, sum(c.materials), c.connect || 0]; };
const cmp = (a, b) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] - b[i]; return 0; };

/** The rows in an order: `cheapest` (by `costKey`, the teams that reach the accepted chance ahead, the ones
 *  that cannot clear at the end), `safest` (their chance), `expected` or `max`. Two chances that read the
 *  same are told apart by how low the run falls when it goes badly. Teams that cannot start come last, by
 *  how little Unit Score they lack. */
export function ranked(rows, sort, min) {
  const alike = r => Math.round(r.tower.chance * 1e4), score = r => r.tower.score, unable = r => r.tower.class === "ineligible";
  const last = (a, b) => alike(b) - alike(a) || score(b).p10 - score(a).p10 || score(b).floor - score(a).floor || cmp(costKey(a), costKey(b)) || score(b).expected - score(a).expected;
  const lacks = (a, b) => (unable(a) && unable(b) ? b.tower.unit.total - a.tower.unit.total : unable(a) - unable(b));
  const clears = r => (r.tower.chance >= min) + (r.tower.chance > 0);
  const by = {
    cheapest: (a, b) => lacks(a, b) || clears(b) - clears(a) || cmp(costKey(a), costKey(b)),
    safest: lacks,
  }[sort] || ((a, b) => b.tower.score[sort] - a.tower.score[sort]);
  return [...rows].sort((a, b) => by(a, b) || last(a, b));
}

const LISTS = ["ranking", "other_charts", "other_orders", "chart_bests"];
const canStart = r => r.tower.class !== "ineligible";
/** Every row of an answer, with those of the charts searched alone after it (`withChart`): as in the
 *  search's own lists, those that cannot start only while none can. */
export function allRows(payload) {
  const rows = [...LISTS.flatMap(k => payload[k] || []), ...Object.values(payload.charted || {}).flat()];
  return rows.some(canStart) ? rows.filter(canStart) : rows;
}

/** An answer's rows in that order, each team once on its boards: the first of its slot orders. */
export function rowsOf(payload, sort, min) {
  const seen = new Set(), team = r => JSON.stringify([r.song, r.difficulty, r.leader, [...r.members].sort(), (r.assumptions || {}).boards || "", r.plan_id || ""]);
  return ranked(allRows(payload), sort, min).filter(r => !seen.has(team(r)) && seen.add(team(r)));
}

/** An answer as shown with the difficulties `diffs` alone: the search is the one on all of them, and
 *  the rows, charts and figures of the others leave what is drawn. The teams under the Unit Score
 *  (`blocked`) and the search for one that reaches it (`unit_search`, with the planned boards of
 *  every chart) are of every chart, so they are left out while some difficulty is hidden: what a
 *  team lacks of the Unit Score is then that of the rows shown (`shortOf`). */
export function visibleOf(payload, diffs, all = 4) {
  if (!payload || diffs.length >= all) return payload;
  const keep = d => diffs.includes(d), byKey = k => keep(k.slice(k.lastIndexOf("/") + 1));
  const out = { ...payload, blocked: 0, unit_search: null };
  for (const k of LISTS) if (payload[k]) out[k] = payload[k].filter(r => keep(r.difficulty));
  if (payload.charted) out.charted = Object.fromEntries(Object.entries(payload.charted).filter(([k]) => byKey(k)));
  if (payload.songs) out.songs = payload.songs.map(s => ({ ...s, charts: s.charts.filter(c => keep(c.difficulty)) })).filter(s => s.charts.length);
  return out;
}

/** Whether chart `key` ("<song>/<DIFFICULTY>") of an answer is one its search left without a plan
 *  (`planned: false`) and has not been searched alone since. */
export function unplanned(payload, key) {
  if (key in (payload.charted || {})) return false;
  const at = key.lastIndexOf("/"), song = (payload.songs || []).find(s => s.song === key.slice(0, at));
  const chart = song && song.charts.find(c => c.difficulty === key.slice(at + 1));
  return !!chart && chart.planned === false;
}

/** The answer with chart `key` searched alone, `got` its answer so far: its rows join the others, which
 *  stay as they were, and once `done` the chart is planned. Without `got`, or `done` with no row of the
 *  chart and a failure (`got.failed`), the chart is as it was, still to be searched. With rows and teams
 *  lost to a failure (`got.partial`) its rows stay and it can be searched again (status "failed"). */
export function withChart(payload, key, got, done) {
  const charted = { ...(payload.charted || {}) };
  const rows = got ? LISTS.flatMap(k => got[k] || []).filter(r => chartKey(r) === key) : [];
  const kept = rows.length > 0 || (!!got && done && !(got.failed || []).length);
  if (kept) charted[key] = rows;
  else delete charted[key];
  const songs = !(kept && done) ? payload.songs : (payload.songs || []).map(s => ({
    ...s, charts: s.charts.map(c => (`${s.song}/${c.difficulty}` === key ? { ...c, searched: true, planned: true, ...(got.partial ? { status: "failed" } : c.status ? { status: "complete" } : {}) } : c)),
  }));
  return { ...payload, songs, charted };
}

/** The charts of ranked rows, each with its first row: songs in the order of `songs` (ids), the
 *  hardest chart of a song first. */
export function chartsOf(rows, songs) {
  const first = new Map();
  for (const r of rows) { const k = chartKey(r); if (!first.has(k)) first.set(k, r); }
  return [...first.values()].sort((a, b) => songs.indexOf(a.song) - songs.indexOf(b.song) || b.level - a.level);
}
export const chartKey = r => `${r.song}/${r.difficulty}`;

/** The charts of an answer to choose among, `{key, song, difficulty, level, row, unplanned}`: those of
 *  ranked `rows` (`row`, the likeliest of each, the first in `rows` among equals), those its search left
 *  without a plan (`unplanned`, with or without rows) and those searched alone since (`row` null when
 *  none was found); in `chartsOf`'s order. A chart's figure is its likeliest row's, whatever the order of
 *  the rows: rows added to a chart never lower it. */
export function chipsOf(payload, rows, songs) {
  const best = new Map();
  for (const r of [...rows, ...allRows(payload)]) { const k = chartKey(r), b = best.get(k); if (canStart(r) && (!b || r.tower.chance > b.tower.chance)) best.set(k, r); }
  const chips = chartsOf(rows, songs).map(r => ({ key: chartKey(r), song: r.song, difficulty: r.difficulty, level: r.level, row: best.get(chartKey(r)) || null }));
  const have = new Set(chips.map(c => c.key)), charted = payload.charted || {}, statuses = new Map();
  for (const s of payload.songs || []) for (const c of s.charts) {
    const key = `${s.song}/${c.difficulty}`;
    if (c.status) statuses.set(key, c);
    if (!have.has(key) && (c.status || unplanned(payload, key) || key in charted)) chips.push({ key, song: s.song, difficulty: c.difficulty, level: c.level, row: null });
  }
  return chips.map(c => ({ ...c, status: statuses.get(c.key)?.status, bestUnit: statuses.get(c.key)?.best_unit,
    unplanned: unplanned(payload, c.key), searchable: statuses.has(c.key) && (!(c.key in charted) || statuses.get(c.key).status === "failed") }))
    .sort((a, b) => songs.indexOf(a.song) - songs.indexOf(b.song) || b.level - a.level);
}

/** A chance as a floor, the figure after "≥": cut down to the tenth of a percent, so never above it;
 *  null when nothing is left (under 0.1 %). */
export function floorText(p) {
  if (p >= 1) return "100%";
  const tenths = Math.floor(p * 1000);
  return tenths > 0 ? `${(tenths / 10).toFixed(1).replace(/\.0$/, "")}%` : null;
}

/** A score against the target, in whole percent of it: how far over or under it stands. */
export const margin = (score, target) => (target > 0 ? Math.trunc((score / target - 1) * 100) : null);

/** How many of a hundred lights a chance turns on: all only when it cannot fail, none only when it
 *  cannot happen. */
export const lights = p => (p >= 1 ? 100 : p <= 0 ? 0 : clamp(Math.round(p * 100), 1, 99));

/** A chance as the big figure: short, never a 0 or a 100 that is not one. */
export function percent(p) {
  if (p >= 1) return "100%";
  if (p <= 0) return "0%";
  if (p >= .9995) return ">99.9%";
  if (p < .0005) return "<0.1%";
  return `${(p * 100).toFixed(1).replace(/\.0$/, "")}%`;
}

/** Figures placed on one axis (0..100) that holds them all, with air at both ends. */
export function onAxis(values) {
  const all = Object.values(values), lo = Math.min(...all), hi = Math.max(...all), pad = (hi - lo || Math.abs(hi) || 1) * .06;
  return Object.fromEntries(Object.entries(values).map(([k, v]) => [k, (v - lo + pad) / (hi - lo + 2 * pad) * 100]));
}

/* ------------------------------------------------------------------ a route's answer */
/** An answer's routes, and after them the one that only reaches the goal by accepting less than was
 *  asked (`risk_alternative`), which says so (`under`). */
export const routesOf = p => [...(p.routes || []), ...(p.risk_alternative ? [{ ...p.risk_alternative, names: ["Lower chance"], under: true }] : [])];

/** The fewest plays that reach the goal in at least `share` of the cases, from a route's
 *  `finish_by`; null when the list ends before it. */
export function playsFor(finish, share) {
  const n = (finish || []).findIndex(p => p >= share);
  return n < 0 ? null : n;
}

/** The step that clears stage `number`, by playing it or by skipping it; -1 without one. */
export const stepOf = (steps, number) => steps.findIndex(s => s.stage === number || (s.clears || []).includes(number));

/** Which of the routes have the best of one figure, `least` or most: none when they all tie. */
export function bestOf(values, least = true) {
  const known = values.filter(v => v != null), top = least ? Math.min(...known) : Math.max(...known);
  return values.map(v => v != null && v === top && known.some(x => x !== top));
}
