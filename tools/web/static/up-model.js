// The Upgrades page's model: what the page asks for and how a kept result reads, with no DOM, so
// node can load it on its own (tools/web/test_upgrades_page.py). up-app.js draws it.
//
// The page asks for one objective at a time (a song, In general or a holomem's Holomem Rating).
// A result's row (one action on that objective) is the engine's figures: `gain_points` and
// `before_points` -> `after_points` in the row's `unit` (score or rating), `gain_pct` (team and
// Connect), `connect_pct`, `power_up_pct` (the common Member Power-Up of one more new 5-star),
// `gain_with_power_up_pct` (the three together), its `status` (provisional until the board plan
// confirms it), the card's `role` in the team after, what it `replaces`, `before` and `after`.
// A result can end with estimates: a row still `provisional` with `checked: "opening"` is one the
// run leaves to be confirmed alone, when the player opens it.
// A row without the newer fields reads from the older ones.

export const SHOWN = 0.005;  // % below which a gain reads as none at two decimals
export const LISTED = 0.1;   // % an action gains (team and Connect) in some objective to be listed
export const MAX_TILES = 6;  // the objectives kept on the page, one of them active
export const RANKS = ["mine", "reachable", "all50"];
export const FOCI = ["performance", "sense", "tech"];
// the stat of a focus, by the name the cards and the icons use
export const statOf = focus => (focus === "tech" ? "technique" : focus);
export const LEVEL_ANY = 40;  // the Optimizer's "Any" of Up to level
// a leader gain the board plan confirmed (or needs no plan for)
const CONFIRMED = ["confirmed", "common_setup", "unlimited"];
// the list's groups, in order: what the player can act on first, the small gains last and folded
// how the card of a row is obtained, the nearest first
export const GROUPS = ["now", "banner", "blooms", "lucky", "later"];

export const chrOf = id => "chr-" + String(id || "").split("-")[1];

// ------------------------------------------------------------------ the request
// An objective of the page: "every" (In general: every song up to the Optimizer's level),
// "song:<music id>" or "rating:<chr id>" (that holomem's Holomem Rating).
export function targetOf(spec) {
  const s = String(spec || "every");
  if (s.startsWith("song:") && s.length > 5) return { kind: "song", id: s.slice(5), spec: s };
  if (s.startsWith("rating:") && s.length > 7) return { kind: "rating", id: s.slice(7), spec: s };
  return { kind: "every", id: "", spec: "every" };
}
// the objectives on the page: no repeats, In general always among them, at most MAX_TILES (the
// newest stay)
export function tilesOf(list, active) {
  const out = [];
  for (const x of ["every", ...(Array.isArray(list) ? list : []), active]) {
    const spec = targetOf(x).spec;
    if (!out.includes(spec)) out.push(spec);
  }
  while (out.length > MAX_TILES) out.splice(out.findIndex(x => x !== "every" && x !== targetOf(active).spec), 1);
  return out;
}

// The page's choice as the engine is asked for it: the same object makes the GET query and the
// POST body, so a page finds the result its own Run kept. One objective: the active one. A default
// (rank "mine", no focus, no team) is left out. Holomem Rating is asked alone, by Max, from the
// best team: it takes no team of the player's.
export function selection(S) {
  const t = targetOf(S.active);
  const objectives = t.kind === "song" ? `${t.id}:${S.difficulty}:${S.order}`
    : t.kind === "rating" ? `rating:${t.id}:max` : `every:EXPERT:${S.order}`;
  const sel = { objectives, base: S.base === "maxed" ? "maxed" : "account" };
  // on the maxed base every holomem is at rank 50 already: the engine takes no rank there
  if (sel.base === "account" && RANKS.includes(S.rank) && S.rank !== "mine") sel.rank = S.rank;
  if (FOCI.includes(S.focus)) sel.focus = S.focus;
  const team = S.start === "team" && t.kind !== "rating" ? S.team : null;
  if (team && team.leader && Array.isArray(team.members) && team.members.length === 5) {
    sel.team = { leader: team.leader, members: team.members.slice(), locked: (team.locked || []).filter(i => i >= 0 && i <= 5).sort((a, b) => a - b) };
  }
  // In general is each song at its best chart up to the Optimizer's level
  sel.max_level = Math.max(1, Math.min(LEVEL_ANY, Math.round(+S.maxLevel || 30)));
  return sel;
}

export function query(sel) {
  const q = new URLSearchParams({ objectives: sel.objectives, base: sel.base });
  if (sel.rank) q.set("rank", sel.rank);
  if (sel.focus) q.set("focus", sel.focus);
  if (sel.team) q.set("team", JSON.stringify(sel.team));
  if (sel.max_level != null) q.set("max_level", String(sel.max_level));
  return q.toString();
}

// The Optimizer's team detail opens this page on its team and objective:
// /upgrades?leader=<card>&members=<5 cards>&song=<id or empty = In general>&difficulty=EXPERT|HARD
// &sort=avg|max&level=<Up to level>&cards=asis|maxed[&locked=<slots>][&rank=...][&focus=...]
// [&resetgain=<%>][&setup=song]. Null when the link names no team. Its rank is Mine and its focus
// Any unless it names another: the Optimizer's team was found on the account's own ranks, with no
// focus. `from` is how the Optimizer's figures were made where they differ from this page's: a
// minimum gain per board reset, Every song on boards planned per song.
export function deepLink(search) {
  const q = new URLSearchParams(search || "");
  const leader = q.get("leader");
  const members = (q.get("members") || "").split(",").filter(Boolean);
  if (!leader || members.length !== 5) return null;
  // the page runs a song at Expert or Hard only: a link to another chart is not taken (it would
  // read as the same song at the page's own chart)
  const d = (q.get("difficulty") || "").toUpperCase();
  if (d && d !== "EXPERT" && d !== "HARD") return null;
  const out = { team: { leader, members, locked: (q.get("locked") || "").split(",").filter(x => x !== "").map(Number).filter(i => i >= 0 && i <= 5) } };
  if (q.has("song")) out.active = q.get("song") ? `song:${q.get("song")}` : "every";
  if (d) out.difficulty = d;
  const s = q.get("sort");
  if (s === "avg" || s === "expected") out.order = "expected";
  else if (s === "max") out.order = "max";
  if (q.has("level")) out.maxLevel = Math.max(1, Math.min(LEVEL_ANY, Math.round(+q.get("level") || 30)));
  const c = q.get("cards") || q.get("base");
  if (c === "maxed") out.base = "maxed";
  else if (c === "asis" || c === "account") out.base = "account";
  out.rank = RANKS.includes(q.get("rank")) ? q.get("rank") : "mine";
  out.focus = FOCI.includes(q.get("focus")) ? q.get("focus") : null;
  const from = {};
  const gain = +q.get("resetgain");
  if (gain > 0) from.resetgain = gain;
  if (q.get("setup") === "song" && out.active === "every") from.perSong = true;
  if (Object.keys(from).length) out.from = from;
  return out;
}

// The options a link sets for its visit only: the player's stored choice stays theirs. The
// objective and the team are what the link opens, and stay.
export const LINK_HELD = ["base", "rank", "focus", "difficulty", "order"];
// The page's choice `S` opened on a link (`deepLink`): the team as My team, its objective the
// active one, every option the link sets. Returns the held options, each with the player's value
// before the link (`kept`).
export function openLink(S, link) {
  const held = {};
  for (const [k, v] of Object.entries(link)) {
    if (k === "team" || k === "from" || k === "maxLevel") continue;
    if (LINK_HELD.includes(k)) held[k] = { stored: S[k], link: v };
    S[k] = Array.isArray(v) ? v.slice() : v;
  }
  S.tiles = tilesOf(S.tiles, S.active);
  S.start = "team";
  S.team = { leader: link.team.leader, members: link.team.members.slice(), locked: link.team.locked.slice() };
  return held;
}
// What the page stores of option `k`: the player's own value while the option still holds a link's
// value; one the player has changed since is theirs (and no longer held).
export function kept(S, held, k) {
  if (k in held && JSON.stringify(S[k]) !== JSON.stringify(held[k].link)) delete held[k];
  return k in held ? held[k].stored : S[k];
}
// One line on how the Optimizer's figures differ from this page's, or "".
export function linkNote(from) {
  if (!from) return "";
  const there = [];
  if (from.resetgain) there.push(`a board reset had to gain ${from.resetgain} % of the score`);
  if (from.perSong) there.push("each song had its own Holomem Boards");
  const here = [];
  if (from.resetgain) here.push("any gain is enough");
  if (from.perSong) here.push("one setup serves every song");
  return there.length ? `In the Optimizer ${there.join(" and ")}; here ${here.join(" and ")}.` : "";
}

// ------------------------------------------------------------------ a cell
// The parts of the big figure, on one scale: the team (leader, member or bloom), the Connect, the
// common Power-Up (a new 5-star only; a bloom adds no card). The total is the engine's.
export function parts(p, kind) {
  if (!p || p.error) return null;
  const gain = +p.gain_pct || 0;
  const connect = Math.max(0, +p.connect_pct || 0);
  // the points a higher Holomem Rank adds to the boards (Reachable / All 50); a result kept
  // before ranks were projected has none
  const rank = Math.max(0, +p.rank_pct || 0);
  const pu = kind === "bloom" ? 0 : Math.max(0, +p.power_up_pct || 0);
  const total = p.gain_with_power_up_pct != null ? +p.gain_with_power_up_pct : gain + pu;
  const lead = p.where === "leader" || p.where === "leader_member";
  return { gain, total, team: Math.max(0, gain - connect - rank), connect, rank, power_up: pu, lead };
}

// a leader gain the board plan did not confirm: its team is shown apart and not counted
export const unconfirmed = p => !!(p && p.leader && !CONFIRMED.includes(p.leader));

// ------------------------------------------------------------------ the list
// A run streams its rows as it goes: an estimate first (`progress.provisional`), then each one
// once its board plan confirms it (`progress.confirmed`), both in the shape of `evaluation` and
// limited to the rows of the event. `absorb` gathers them by objective and action: a confirmed row
// replaces its whole row, an estimate never replaces a confirmed one, and an action a confirmed
// event names without a row (the focus left it out) leaves the list. The base of an objective is
// an estimate (`base_est`) until a confirmed event states it, or an estimate that starts from the
// planned base (`checked` "opening"); an estimate that comes after does not change it. The server gathers the same way for a page that opens mid-run.
export function absorb(live, part, provisional = false) {
  const out = live || { objectives: {}, actions: {} };
  const objs = Object.entries((part && part.objectives) || {});
  for (const [k, o] of objs) {
    let have = out.objectives[k];
    if (!have) have = out.objectives[k] = { ...o, actions: {}, base_est: provisional };
    else if (!provisional || have.base_est) for (const f of ["base", "base_served", "base_team", "free_pct"]) if (o[f] != null) have[f] = o[f];
    if (o.base != null && (!provisional || Object.values(o.actions || {}).some(row => row.checked === "opening"))) have.base_est = false;
    for (const [name, row] of Object.entries(o.actions || {})) {
      const status = row.status || (provisional ? "provisional" : "confirmed");
      if (status === "provisional" && (have.actions[name] || {}).status === "confirmed") continue;
      have.actions[name] = { ...row, status };
    }
  }
  for (const [name, act] of Object.entries((part && part.actions) || {})) {
    out.actions[name] = act;
    if (provisional) continue;
    for (const [k, o] of objs) if (!(name in (o.actions || {}))) delete out.objectives[k].actions[name];
    if (objs.length && !Object.values(out.objectives).some(o => name in o.actions)) delete out.actions[name];
  }
  return out;
}
// the cards of the gathered rows (their own, their teams', a Connect's, a rating row's songs')
// without a face yet
export function facesWanted(gathered, cards) {
  if (!gathered) return [];
  const have = cards || {}, want = new Set();
  const add = id => { if (id && !have[id]) want.add(id); };
  const team = t => { if (t) [t.leader, ...(t.members || [])].forEach(add); };
  for (const a of Object.values(gathered.actions)) add(a.card);
  for (const o of Object.values(gathered.objectives)) {
    for (const p of Object.values(o.actions || {})) {
      for (const x of [p, ...(p.songs || [])]) {
        team(x.before); team(x.after);
        if (x.connect) { add(x.connect.board_card); add(x.connect.displaced); }
      }
    }
  }
  return [...want].sort();
}
export function live(gathered, objectives) {
  if (!gathered || !Object.keys(gathered.actions).length) return null;
  return { objectives: objectives || [], evaluation: gathered, live: true };
}

// What a run that failed in part leaves (`error.payload`, `incomplete`): its confirmed rows, in
// the shape of a result, and the cards whose rows failed (`status: "unconfirmed"`: no points,
// never drawn as a row). Null when no row was confirmed: such a run leaves nothing to show.
export function partialOf(payload) {
  const ev = (payload && payload.evaluation) || {};
  const failed = new Set(), kept = new Set(), objectives = {};
  for (const [k, o] of Object.entries(ev.objectives || {})) {
    const actions = {};
    for (const [name, row] of Object.entries(o.actions || {})) {
      if (row.status === "unconfirmed" || row.error) failed.add(row.card || ((ev.actions || {})[name] || {}).card || name);
      else if (row.status !== "provisional") { actions[name] = row; kept.add(name); }
    }
    objectives[k] = { ...o, actions };
  }
  if (!kept.size) return null;
  const actions = Object.fromEntries(Object.entries(ev.actions || {}).filter(([name]) => kept.has(name)));
  return { result: { ...payload, partial: true, evaluation: { objectives, actions } }, failed: [...failed].sort() };
}

// The result the list draws for the page's request (`doc`, GET /api/upgrades and its `key`): the
// confirmed rows of a run only when that run answers this very request (`run.key`: its whole
// request, team, rank, focus, base, level and objectives), else the request's kept result, else the
// newest one kept (stale) when it answers the same objective: an older result of another song is
// no answer for this one. A run of another request never lends its rows to this one.
export function shownOf(doc, run) {
  const d = doc || {};
  const own = !!(run && run.key && d.key && run.key === d.key);
  const keys = r => ((r && r.objectives) || []).map(o => o.key).join(",");
  const stale = d.stale && (!d.objectives || !d.stale.objectives || keys(d.stale) === keys(d)) ? d.stale : null;
  return (own && live(run.gathered, d.objectives)) || d.result || stale || null;
}

// What the header says a result lacks: the actions without a figure, each with its reason, and
// apart from them whatever else went wrong in the run.
export function noticesOf(r) {
  const left = Object.entries((r && r.not_scored) || {}).map(([name, why]) => `${name}: not scored: ${why}`);
  const other = ((r && r.warnings) || []).filter(w => !left.some(line => w.endsWith(line)));
  const out = [];
  if (left.length) out.push({ text: `${left.length} not scored`, title: left.join("\n") });
  if (other.length) out.push({ text: `${other.length} warning${other.length > 1 ? "s" : ""}`, title: other.join("\n") });
  return out;
}

// What a result was computed with: a kept one's own settings, a run's rows the request's (they are
// shown only for it). The rank on the maxed base is 50; a result kept before ranks were asked for
// is on the account's own.
export function basisOf(r, doc) {
  const st = (r && !r.live ? r.settings : doc) || {};
  const base = st.base === "maxed" ? "maxed" : "account";
  return {
    base,
    rank: base === "maxed" ? "all50" : RANKS.includes(st.rank) ? st.rank : "mine",
    focus: FOCI.includes(st.focus) ? st.focus : null,
    max_level: st.max_level ?? null,
    team: st.team || null,
  };
}

export function objectivesOf(r) {
  return ((r && r.objectives) || []).map(o => ({ o, rec: ((r.evaluation || {}).objectives || {})[o.key] })).filter(x => x.rec);
}

// What a row gains, in its own unit: points of score or of Holomem Rating, the figures before and
// after, the share of the figure before. An estimate (`est`) is a row the board plan has not
// confirmed yet. A row without the absolute figures reads them from its percentages.
export function gainOf(p, rec, kind) {
  const x = parts(p, kind);
  if (!x) return null;
  const unit = p.unit === "rating" ? "rating" : "score";
  const before = p.before_points != null ? +p.before_points : +((rec || {}).base) || 0;
  const points = p.gain_points != null ? +p.gain_points
    : p.after_points != null ? +p.after_points - before : before * x.total / 100;
  const after = p.after_points != null ? +p.after_points : before + points;
  return { unit, before, after, points: Math.max(0, points), pct: x.total, est: p.status === "provisional" };
}

// the card's place after the action: the engine's `role`, or the older `where`
export const roleOf = p => (p && (p.role || (p.where === "first_team" ? "member" : p.where))) || "none";

// The way a row's card is pulled on the banners open now, or null: a new card's best way, a
// bloom's way to another copy.
const wayOf = (act, o) => (act.kind === "bloom" && o && o.bloom ? o.bloom.copy : o && o.best) || null;

// Where a row is listed, by how its card is obtained. banner: featured on a banner open now, or
// one of the cards to choose there (a new card, or a bloom by another copy); blooms: a bloom of a
// 5-star that another copy on an open banner or a Bloom Stone gives; lucky: in the pool of an open
// banner that does not feature it (the standard pool, another banner's); later: no open banner
// has it. "now" is a bloom the account can pay today: no row goes there while what a bloom takes
// in Bloom Stones is not known.
export function groupOf(act, ctx) {
  const o = ctx.obtain(act.card), way = wayOf(act, o);
  if (way && (way.pick || (way.featured && !way.standard))) return "banner";
  if (act.kind === "bloom" && (way || stoneOf(act, o)) && starOf(act) === 5) return "blooms";
  return way ? "lucky" : "later";
}
const starOf = act => +String(act.card).split("-")[2] || 0;
// whether a Bloom Stone serves the bloom: the result's own word, else any 5-star
const stoneOf = (act, o) => (o && o.bloom ? !!o.bloom.stone : starOf(act) === 5);

// The rows of the active objective, the largest first. A row of score is listed from LISTED % of
// gain without the Member Power-Up (the Power-Up is the same for any new 5-star: `powerUpOf` says
// it once); a card that only gives a Connect is listed like any other. A Holomem Rating row is
// listed for any point: one point can move the ranking. `ctx`: bonus(card) ‰ of the open event,
// obtain (card -> how), base. On the maxed base every card has its every bloom: no bloom is an
// action. A row under the bar is listed only for the open event's bonus, or while it is the open
// one (`ctx.keep`: a row confirmed under the player's eyes does not vanish). `chk`: an estimate the
// run in progress is still to confirm; a kept estimate, or one the run leaves for later, is not.
export function rowsOf(r, ctx) {
  if (!r) return [];
  const obj = objectivesOf(r)[0];
  if (!obj) return [];
  const out = [];
  for (const [name, p] of Object.entries(obj.rec.actions || {})) {
    const act = ((r.evaluation || {}).actions || {})[name];
    if (!act || p.error || (act.kind === "bloom" && ctx.base === "maxed")) continue;
    const x = gainOf(p, obj.rec, act.kind);
    const nothing = x.unit === "rating" ? x.points <= 0 : (+p.gain_pct || 0) < LISTED;
    if (nothing && !ctx.bonus(act.card) && name !== ctx.keep) continue;
    out.push({ name, act, p, x, group: groupOf(act, ctx), chk: !!r.live && x.est && p.checked !== "opening" });
  }
  out.sort((a, b) => b.x.points - a.x.points || b.x.pct - a.x.pct
    || a.act.card.localeCompare(b.act.card) || a.act.kind.localeCompare(b.act.kind));
  return out;
}
// how many actions of the objective the list leaves out
export function leftOut(r, rows) {
  const obj = objectivesOf(r)[0];
  return obj ? Math.max(0, Object.keys(obj.rec.actions || {}).length - rows.length) : 0;
}
// What any new 5-star adds through the Member Power-Up alone, in % of the objective's score; 0
// when the result does not say it.
export const powerUpOf = rec => Math.max(0, +((rec || {}).power_up_common_pct) || 0);
// What planning the Holomem Boards gives by itself: the best score on the boards as they are and
// the base every row counts from. Null when the result does not carry the first.
export function boardsOf(r, rec) {
  const today = +(((r || {}).base || {}).today_points) || 0, planned = +((rec || {}).base) || 0;
  return today > 0 && planned > today ? { before: today, after: planned, points: planned - today, pct: 100 * (planned - today) / today } : null;
}

// The rows in the order the list keeps: `prev` (the names as drawn last) holds while the list is
// frozen (a row is open, or the pointer is over it), new rows after the ones already there; else
// the rows' own order.
export function ordered(rows, prev, frozen) {
  if (!frozen || !prev || !prev.length) return rows;
  const at = new Map(prev.map((name, i) => [name, i]));
  return rows.map((row, i) => ({ row, k: at.has(row.name) ? at.get(row.name) : prev.length + i }))
    .sort((a, b) => a.k - b.k).map(x => x.row);
}

// The one answer: the largest gain the player can get today (any group but "later"). `top`: the
// largest of all when no open banner has it, named in one line above the list. `groups`: the
// rest, per group, in order. Of a whole result (`opts.whole`) the answer is a confirmed row, never
// an estimate. `opts.hold` (the answer as drawn last, or null for none; undefined: no hold) keeps
// the answer while the list is frozen: a row confirmed while open does not jump up to be it.
export function layoutOf(rows, opts = {}) {
  const can = row => row.group !== "later" && !(opts.whole && row.x.est);
  const held = opts.hold ? rows.find(row => row.name === opts.hold && can(row)) : null;
  const hero = held || (opts.hold === null ? null : rows.find(can)) || null;
  const top = hero && rows[0] && rows[0].group === "later" ? rows[0] : null;
  const groups = GROUPS.map(g => ({ group: g, rows: rows.filter(row => row.group === g && row !== hero) })).filter(g => g.rows.length);
  return { hero, top, groups };
}
export const HERO_LABEL = { now: "Best now", banner: "Best on a banner", blooms: "Best bloom", lucky: "Best lucky pull" };
// an estimate the run is to confirm itself: not one it leaves to be confirmed when opened
const awaited = x => x.status === "provisional" && !x.error && x.checked !== "opening";
// How many rows of the objective a run has still to confirm, listed or not: a row the screening
// leaves under the bar can come out of its board plan as the largest of all. While the plans run
// it is their own count (`progress`, the run's last event: `plan_total` over `plan_done`, which
// starts again for a verification pass); else the estimates the run is to confirm, plus what the
// screening has not reached.
export function toCheck(r, progress) {
  const obj = r && r.live ? objectivesOf(r)[0] : null;
  if (!obj) return 0;
  const p = progress || {};
  if (p.stage === "plan" && +p.plan_total > 0) return Math.max(0, +p.plan_total - (+p.plan_done || 0));
  const unseen = p.stage === "screen" ? Math.max(0, (+p.total || 0) - (+p.done || 0)) : 0;
  return unseen + Object.values(obj.rec.actions || {}).filter(awaited).length;
}
// Whether the result is the whole answer: a run in progress, or one that failed in part, is not.
export const settled = r => !!r && !r.live && !r.partial;
// How far a run's rows are: the confirmed ones over all the rows it has sent and is to confirm.
export function tally(gathered) {
  const rec = Object.values((gathered || {}).objectives || {})[0];
  const rows = Object.values((rec || {}).actions || {}).filter(p => !p.error && (p.status !== "provisional" || awaited(p)));
  return { confirmed: rows.filter(p => p.status !== "provisional").length, total: rows.length };
}
// The seconds left at the pace the rows are confirmed at, from the first count seen (`first`:
// {t, n}, t in seconds) to this one. Null until two counts tell a pace.
export function paceLeft(first, now, total) {
  if (!first || !now || now.n <= first.n || now.t <= first.t || total <= now.n) return null;
  return (total - now.n) * (now.t - first.t) / (now.n - first.n);
}
// What the one answer is called: its group's name once the result is whole; until then it is only
// the best so far, with how many rows are still to check.
export function heroLabelOf(group, r, progress) {
  if (settled(r)) return HERO_LABEL[group];
  const n = toCheck(r, progress);
  return "Best so far" + (n ? ` · ${n} to check` : "");
}

// ------------------------------------------------------------------ one estimate, confirmed
// The row `name` of a whole result when it is an estimate still: the one a page asks to be
// confirmed alone (POST /api/upgrades/run with the result's `key` and `confirm`: the action).
export function estimateOf(r, name) {
  const obj = settled(r) ? objectivesOf(r)[0] : null;
  const p = obj && name ? (obj.rec.actions || {})[name] : null;
  return p && p.status === "provisional" && !p.error ? p : null;
}
// A kept result with the rows of a confirmation's event (`part`, as `absorb` reads it) over its
// own: a new result, the kept one is left as it is.
export function overlay(result, part) {
  const ev = JSON.parse(JSON.stringify((result || {}).evaluation || { objectives: {}, actions: {} }));
  return { ...result, evaluation: absorb(ev, part) };
}
// Whether the run the server reports (`running` of GET /api/upgrades) is the confirmation of one
// row, which leaves the kept result and the page as they are: one this page started (`mine`, its
// job ids) or one the server names (`confirm`: the action).
export const isConfirm = (run, mine) => !!run && (!!run.confirm || !!(mine && mine.has(run.job_id)));

// A Holomem Rating run scores the base team on each song of hers before any row (`progress.chart`:
// {song, difficulty, points}): the songs so far, in the order they came, each chart once.
export function chartsWith(list, chart) {
  const out = (list || []).slice();
  if (!chart || !chart.song) return out;
  const i = out.findIndex(c => c.song === chart.song && c.difficulty === chart.difficulty);
  if (i < 0) out.push(chart); else out[i] = chart;
  return out;
}

// Where a Connect goes: the board and its socket, the first one the centre of the board.
export function socketOf(con, name) {
  if (!con) return "";
  const n = +con.socket || +String(con.node || "").replace(/\D/g, "") || 0;
  const socket = n === 1 ? "center socket" : n ? `socket ${n}` : "";
  const board = con.board_card ? `${name(con.board_card)}'s board` : "";
  return [board, socket].filter(Boolean).join(", ");
}

// What the action does to the team, in words, from the row's own `role`, `replaces`, `before`
// and `after` (never from a place in a list). `name(id)`: how a card is called. The figure of a
// row is for the whole change: every other card that joins is named too.
const listed = names => (names.length > 2 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : names.join(" and "));
export function sentence(act, p, name) {
  const role = roleOf(p);
  const before = flat(p.before) || [], after = flat(p.after) || before;
  const rep = p.replaces || {
    leader: before.length && after[0] !== before[0] ? before[0] : null,
    members: before.slice(1).filter(id => !after.slice(1).includes(id)),
  };
  const out = [];
  const bloom = act.kind === "bloom";
  if (bloom) out.push(`Bloom ${(act.bloom || []).join(" → ")}`);
  const con = p.connect || {};
  const board = ["Connect", socketOf(con, name)].filter(Boolean).join(" · ");
  const held = before.includes(act.card);
  // a holomem who leaves with one card and joins with another changes card: said once
  const joins = after.filter(id => id !== act.card && !before.includes(id));
  const left = [rep.leader, ...(rep.members || [])].filter(id => id && id !== act.card && !after.includes(id));
  const swaps = joins.filter(id => left.some(g => name(g) === name(id)));
  const gone = left.filter(g => !swaps.some(id => name(id) === name(g)));
  const lead = role === "leader" || role === "leader_member";
  if (!after.includes(act.card)) {
    out.push(bloom ? "not in the team" : "Not in the team");
    if (role === "connect") out.push(board);
    else if (role === "power_up") out.push("Member Power-Up");
    else if (role === "rank") out.push("Holomem Rank");
  } else if (bloom && held) {
    out.push(lead && before[0] === act.card ? "already your leader" : lead ? "already in your team, now leader" : "already in your team");
  } else {
    const what = role === "leader_member" ? "leader and member" : lead ? "leader" : "member";
    const who = gone.length ? `, replaces ${listed(gone.map(name))}` : "";
    out.push(bloom ? `joins as ${what}${who}` : `New ${what}${who.replace(", ", " · ")}`);
  }
  // the rest of the change: the other cards that join, a leader that changes hands
  const fresh = joins.filter(id => !swaps.includes(id));
  if (fresh.length) out.push(`${listed(fresh.map(name))} also ${fresh.length > 1 ? "join" : "joins"}`);
  if (swaps.length) out.push(`${listed(swaps.map(name))} ${swaps.length > 1 ? "change" : "changes"} card`);
  if (!lead && before.length && after[0] !== before[0] && before.includes(after[0])) out.push(`${name(after[0])} becomes leader`);
  if (lead && before.length && after.slice(1).includes(before[0]) && !before.slice(1).includes(before[0])) out.push(`${name(before[0])} stays as member`);
  return out.join(" · ");
}

// How the card is obtained. Its way on the banners open now: featured, to choose (`pick`: no
// chance is said, the player takes it), or on luck in a pool; else the last banner that had it,
// else none yet. A bloom takes another copy of that card, or a Bloom Stone where the card admits
// one: how many is not known, and is not said.
export function sourceOf(act, o) {
  const way = wayOf(act, o);
  const out = { kind: act.kind === "bloom" ? "bloom" : "new", open: !!way, standard: !!(way && way.standard), pick: !!(way && way.pick),
    featured: !!(way && (way.pick || (way.featured && !way.standard))),
    banner: way ? (way.standard ? "Standard pool" : shortBanner(way.banner)) : null, p10: way ? way.p_10 ?? null : null, end: way ? way.end || null : null,
    last: !way && o && o.last ? { banner: shortBanner(o.last.banner), end: o.last.end || null } : null };
  if (out.kind === "bloom") {
    const stone = stoneOf(act, o);
    out.needs = !stone ? "Another copy" : way ? "Another copy or Bloom Stone" : "Bloom Stone";
  }
  return out;
}
const shortBanner = s => String(s || "").split("\n").pop().replace(/ Gacha$/, "");

// A Holomem Rating row's songs: each one's rating points before and after (a song counts
// ceil(score / 5000)), the featured one first. The row's total is the engine's: the songs' steps
// do not add up to it (the rating keeps records and counts only the three best songs). `mark`: "≥" on
// a figure that is only the least it gives, as the song cannot count and its boards were not planned
// for more; "≈" on those of a row still an estimate. `same`: worked out, and nothing changes.
export const songRating = score => Math.ceil(Math.max(0, +score || 0) / 5000);
export function ratingSongs(p) {
  const rows = ((p && p.songs) || []).map(s => ({ song: s.song, difficulty: s.difficulty, before: songRating(s.before_points), after: songRating(s.after_points),
    mark: p.status === "provisional" ? "≈" : s.least ? "≥" : "" })).map(s => ({ ...s, same: !s.mark && s.after <= s.before }));
  return rows.sort((a, b) => (b.song === p.featured_song) - (a.song === p.featured_song) || (b.after - b.before) - (a.after - a.before) || String(a.song).localeCompare(String(b.song)));
}

// «My team»: what the given team gains by itself, its own cards reordered (`free_pct`, the best
// formation of them, `base_team`, over the team as given), per objective that says so; an action's
// gain is counted from that best formation
export function freeOf(r) {
  return objectivesOf(r).map(({ o, rec }, i) => ({ i, o, pct: +rec.free_pct || 0, team: flat(rec.base_team) }))
    .filter(x => x.pct >= SHOWN && x.team);
}

// ------------------------------------------------------------------ before -> after
const flat = t => t ? (Array.isArray(t) ? [t[0], ...t[1]] : [t.leader, ...(t.members || [])]) : null;

// The objective's team before the action and after it (leader first), and where the card goes.
// A newer engine says it (`before`, `after`); an older one gives the base team and the action's
// own team, or none when the team stays. A leader team the plan did not confirm is `proposed`.
export function teamsOf(p, rec) {
  if (!p || p.error) return null;
  const before = flat(p.before) || flat(rec && rec.base_team);
  if (p.after) {
    const after = flat(p.after);
    const same = !!before && after.length === before.length && !entering(after, before).some(Boolean);
    const slot = p.after.slot || null;
    if (!same || p.where === "first_team") return { before, after, slot, proposed: false };
    // the roster stays; a leader team the board plan did not confirm is still shown apart
    if (p.leader_team && unconfirmed(p)) return { before, after: flat(p.leader_team), slot, proposed: true };
    return { before, after: null, slot, proposed: false };
  }
  // a bloom of a card the base team plays: that team, the card bloomed
  const own = p.team || (p.where === "first_team" ? rec && rec.base_team : null);
  if (own) return { before, after: flat(own), slot: null, proposed: false };
  if (p.leader_team) return { before, after: flat(p.leader_team), slot: null, proposed: true };
  return { before, after: null, slot: null, proposed: false };
}

// which places of `after` hold a card the base team does not play there (the leader by place,
// the members as a set: the order of a team's members is no change)
export function entering(after, before) {
  const b = before || [];
  return after.map((id, i) => i === 0 ? id !== b[0] : !b.slice(1).includes(id));
}
// which places of `before` hold a card `after` no longer plays there
export function leaving(after, before) {
  const a = after || [];
  return before.map((id, i) => i === 0 ? id !== a[0] : !a.slice(1).includes(id));
}

// ------------------------------------------------------------------ Holomem Rank
// A holomem's rank under a card: the action's own figures when the result has them (the rank the
// chosen basis gives her, `after` with the action), else the account's rank now. On the maxed
// base and on All 50 every holomem is at 50. `estimate`: a rule the engine projects (≈).
export function rankFor(chr, p, mode, base, ctx) {
  const top = ctx.topPoints || 361;
  if (base === "maxed") return { rank: 50, points: top, top, up: 0, estimate: false };
  const own = p && p.rank && p.rank[chr];
  if (own) {
    const from = mode === "reachable" ? own.reachable : mode === "all50" ? 50 : own.mine;
    const rank = own.after != null ? own.after : from;
    const points = own.points_after != null ? own.points_after : own.points_before;
    return { rank, points, top, up: from != null && rank != null ? rank - from : 0, estimate: !!own.estimate };
  }
  if (mode === "all50") return { rank: 50, points: top, top, up: 0, estimate: false };
  const now = (ctx.ranks || {})[chr];
  return now ? { rank: now.rank, points: now.points, top, up: 0, estimate: false } : null;
}

// the action's own holomem: her rank before and after (the row's chip), from the first objective
// that carries it. On the maxed base every holomem is at 50 from the start: no change to show.
export function ownRank(row, mode, base) {
  if (base === "maxed") return null;
  const chr = chrOf(row.act.card);
  for (const p of row.per || [row.p]) {
    const r = p && p.rank && p.rank[chr];
    if (!r) continue;
    const from = mode === "reachable" ? r.reachable : mode === "all50" ? 50 : r.mine;
    return { from, to: r.after != null ? r.after : from, estimate: !!r.estimate };
  }
  return null;
}

// the options not at their default: the count on the Options button
export function moved(S) {
  let n = 0;
  if (S.base === "maxed") n++;
  if (S.base !== "maxed" && S.rank && S.rank !== "mine") n++;
  if (S.focus) n++;
  if (S.difficulty === "HARD") n++;
  if (S.order === "max") n++;
  return n;
}

// ------------------------------------------------------------------ the Optimizer
// The Optimizer on one objective: a holomem's Holomem Rating; the song at its chart of this difficulty (the level cap picks
// each song's hardest chart up to it), Expected (`avg`) or Max; Every song at the result's Up to
// level. No link where the Optimizer would score something else: a kept result of the other
// difficulty than the page's song list (no level here), a song whose harder chart the level would
// pick instead (`ctx.above`: the next chart's level), and Reachable ranks, which the Optimizer does
// not project. All 50 on My cards is its Max Holomem Board Pt (`rank=all50`). `team` (leader first)
// and `trial` (a new card the account does not own, to try as owned) show that team in the
// Optimizer; `bloom`, the card of a bloom action, which the Optimizer scores at its present bloom
// and marks as not applied.
export function optimizerLink(o, ctx, team, trial, bloom) {
  const sort = o.objective === "max" ? "max" : "avg";
  if (ctx.base !== "maxed" && ctx.rank === "reachable") return null;
  let url;
  if (o.holomem || o.difficulty === "RATING") {
    return o.holomem && ctx.base !== "maxed" && ctx.rank === "mine" ? `/optimizer?goal=rating&holomem=${encodeURIComponent(o.holomem)}` : null;
  }
  if (!o.song) {
    // an older result's In general was every song at its Expert chart, with no level cap
    const general = String(o.key || "").startsWith("general");
    if (general && o.difficulty !== "EXPERT") return null;
    url = `/optimizer?goal=score&song=&level=${general ? LEVEL_ANY : ctx.maxLevel || 30}&sort=${sort}`;
  } else {
    if (o.difficulty !== "EXPERT" && o.difficulty !== "HARD") return null;
    if (ctx.songsOf && ctx.songsOf !== o.difficulty) return null;
    const s = (ctx.songs || []).find(x => x.music_id === o.song);
    const level = s && s.difficulty_level;
    if (!level) return null;
    const above = (ctx.above || {})[o.song];
    if (above != null && above <= level) return null;
    url = `/optimizer?goal=score&song=${encodeURIComponent(o.song)}&level=${level}&sort=${sort}`;
  }
  if (ctx.base === "maxed") url += "&cards=maxed";
  else if (ctx.rank === "all50") url += "&rank=all50";
  if (team && team.length === 6) url += `&leader=${encodeURIComponent(team[0])}&members=${team.slice(1).map(encodeURIComponent).join(",")}`;
  if (trial) url += `&trial=${encodeURIComponent(trial)}`;
  if (bloom) url += `&bloom=${encodeURIComponent(bloom)}`;
  return url;
}
