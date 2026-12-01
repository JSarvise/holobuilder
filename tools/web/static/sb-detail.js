// Sandbox figures: the hero Expected with its Floor / Expected / Max band, the side tiles, the
// member strip with its edit fields, the order panel and the per-song strip. The tile and
// strip markup copies the Optimizer's (opt-score.js block/perf) so the two pages read alike.
// Every number is the server's (POST /api/sandbox): the focused song first (mode "song"), then
// every song (mode "across"); an answer older than the latest edit is never drawn.
import { byId, esc, fmt, gap, postJSON } from "/opt-util.js";
import { score } from "/hb-grade.js";

let X = null;   // the page (sb-app.js init): state, catalogue, edit actions
// the answers on screen. gen counts edits: an answer is kept only while its gen is current.
// song / across: the last answers that landed (kept, greyed, while a newer one is asked or failed);
// base: the loaded team at account values, the deltas' reference
export const R = { gen: 0, song: null, across: null, songErr: null, acrossErr: null, songBusy: false, acrossBusy: false,
  base: { key: "", song: null, across: null }, drag: null };
const painted = new Set();
/** fn(R) after every paint: the place a later panel (timeline, proc ranking, summary) hooks in. */
export const onPaint = fn => painted.add(fn);

export function init(ctx) {
  X = ctx;
  byId("sbout").innerHTML = `
    <section class="sb-figs" id="sbfigs" aria-label="Headline figures"></section>
    <section class="sb-team" id="sbteam" aria-label="Team"></section>
    <section class="o-sect sb-order" id="sborder" aria-label="Slot order"></section>
    <section class="o-sect sb-songs" id="sbsongs" aria-label="Expected on each song"></section>
    <section class="o-sect sb-reserve" id="sbtimeline" aria-label="Skill timeline and score distribution"></section>
    <section class="o-sect sb-reserve" id="sbprocs" aria-label="Proc ranking"></section>
    <section class="sb-sum" id="sbsum" aria-label="Summary card"></section>`;
  wire();
  const sw = byId("summary");
  sw.disabled = false;
  sw.onclick = () => {
    const on = sw.getAttribute("aria-pressed") !== "true";
    sw.setAttribute("aria-pressed", String(on));
    document.body.classList.toggle("sb-sumon", on);
    draw();
  };
}

/* ------------------------------------------------------------------ requests */
// the same body twice is one request: the baseline and an untouched team share theirs
const memo = new Map();
function ask(body) {
  const k = JSON.stringify(body);
  if (!memo.has(k)) {
    const p = postJSON("/api/sandbox", body);
    memo.set(k, p);
    p.catch(() => memo.delete(k));
    if (memo.size > 16) memo.delete(memo.keys().next().value);
  }
  return memo.get(k);
}
export function common(team, overrides) {
  const S = X.S;
  const b = { team, overrides, song: S.song, difficulty: X.difficulty(), basis: "account", platform: S.platform,
    uptime_model: "finite", auto: !!S.auto, multi: !!S.multi, max_level: S.rlevel };
  if (S.lvmode === "range" && X.lvFrom() > 1) b.min_level = X.lvFrom();
  return b;
}
function baseline() {
  const S = X.S;
  if (!X.complete(S.base) || !S.song) { R.base = { key: "", song: null, across: null }; return; }
  const b = common(S.base.slice(), X.accountOv(S.base));
  const key = JSON.stringify(b);
  if (key === R.base.key) return;
  const B = R.base = { key, song: null, across: null };
  for (const mode of ["song", "across"]) {
    ask({ mode, ...b, follow: "song" }).then(d => { if (R.base === B) { B[mode] = d; paint(); } }, () => {});
  }
}
// edits within this long of each other send one request: an across answer takes seconds
const SETTLE_MS = 300;
let settle = 0;
/** Ask again for the scenario as it stands (after any change to S; sb-app's changed() calls it). */
export function refresh() {
  const S = X.S, g = ++R.gen;
  clearTimeout(settle);
  if (!X.complete(S.team) || !S.song) { R.songBusy = R.acrossBusy = false; paint(); return; }
  R.songBusy = R.acrossBusy = true; R.songErr = R.acrossErr = null;
  paint();
  settle = setTimeout(() => send(g), SETTLE_MS);
}
function send(g) {
  const S = X.S;
  baseline();
  const b = common(S.team.slice(), S.ov.slice());
  const how = S.follow ? { follow: S.target } : { order: S.order.slice() };
  const pins = S.pins.length ? { pins: S.pins } : {};
  const land = (kind, p) => p.then(
    d => { if (g === R.gen) { R[kind] = d; R[kind + "Err"] = null; } },
    e => { if (g === R.gen) R[kind + "Err"] = e.message; },
  ).finally(() => { if (g === R.gen) { R[kind + "Busy"] = false; paint(); } });
  if (S.follow && S.target === "all") {
    // the all-songs best comes from the across answer; the song is then scored at that order
    // (a song request following "all" would compute it again, slowly)
    const a = ask({ mode: "across", ...b, follow: "all" });
    land("across", a);
    land("song", a.then(d => ask({ mode: "song", ...b, ...pins, order: d.order })));
  } else {
    land("song", ask({ mode: "song", ...b, ...pins, ...how }));
    land("across", ask({ mode: "across", ...b, ...how }));
  }
}

/* ------------------------------------------------------------------ helpers */
const same = (a, b) => a && b && a.length === b.length && a.every((x, i) => x === b[i]);
const sameSet = (a, b) => a && b && a.length === b.length && a.every(x => b.includes(x));
// the slot order on screen: the pinned one, else the last answer's when it is this team's
function shownOrder() {
  const S = X.S, members = S.team.slice(1);
  if (!S.follow) return S.order;
  return R.song && sameSet(R.song.order, members) ? R.song.order : members;
}
const unitOf = d => { const u = d && d.unit_score; if (!u) return null;
  return u.score_bonus && u.score_bonus.unit_score != null ? u.score_bonus.unit_score : u.panel && u.panel.unit_score != null ? Math.ceil(u.panel.unit_score) : null; };
const powerOf = d => (d && d.unit_score && d.unit_score.panel ? d.unit_score.panel.overall_power : null);
const songTitle = id => { const s = X.D.songs.find(x => x.music_id === id); return s ? s.title : id; };
function delta(now, then, label = "vs loaded team") {
  if (now == null || then == null) return "";
  const d = now - then;
  if (Math.abs(d) < 0.5) return `<span class="sb-d">±0 ${label}</span>`;
  return `<span class="sb-d ${d > 0 ? "up" : "down"}">${d > 0 ? "+" : "−"}${fmt(Math.abs(d))}${then ? ` (${gap(d / then * 100)})` : ""} ${label}</span>`;
}
const pend = w => `<span class="o-sk" style="width:${w}px;height:26px;margin-top:6px"></span>`;
const retry = msg => `<span class="sb-err">${esc(msg)} <button class="btn small" type="button" data-retry>Retry</button></span>`;
// put html into el only when it changed, and keep the focused field focused
export function put(el, html) {
  if (!el || el._html === html) return;
  const a = document.activeElement;
  const key = a && el.contains(a) ? a.dataset.focus : null;
  el.innerHTML = html; el._html = html;
  if (key) { const f = el.querySelector(`[data-focus="${CSS.escape(key)}"]`); if (f) f.focus(); }
}

/* ------------------------------------------------------------------ paint */
let raf = 0;
// one paint per frame, after a field's change has let the focus move on
function paint() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); }
function draw() {
  const S = X.S;
  if (!X.complete(S.team)) {
    put(byId("sbfigs"), `<p class="sb-empty">Choose six cards (a leader and five members) to score the team. <button class="btn small" type="button" data-pick="${S.team.findIndex(x => !x)}">Choose a card</button></p>`);
  } else put(byId("sbfigs"), figures());
  put(byId("sbteam"), strip());
  put(byId("sborder"), X.complete(S.team) ? orderPanel() : "");
  put(byId("sbsongs"), X.complete(S.team) ? perSong() : "");
  put(byId("sbsum"), document.body.classList.contains("sb-sumon") ? summary() : "");
  for (const fn of painted) fn(R);
}

// the hero Expected and the side tiles (structure and classes as the Optimizer's detail block)
function figures() {
  const d = R.song, a = R.across, B = R.base;
  const tile = (lbl, val, small, none = false, cls = "") => `<div class="stat-tile${none ? " none" : ""}${cls}"><div><span class="lbl">${lbl}</span>${val}<small>${small}</small></div></div>`;
  const songDim = R.songErr || R.songBusy ? " sb-dim" : "";
  const acrossDim = R.acrossErr || R.acrossBusy ? " sb-dim" : "";
  const val = (v, w, err) => (v != null ? score(v) : err ? `<span class="n">—</span>` : pend(w));
  const exp = d ? d.expected : null;
  const band = d && d.max != null && d.floor != null ? (() => {
    const span = Math.max(1, d.max - d.floor), at = Math.max(0, Math.min(100, (d.expected - d.floor) / span * 100));
    return `<span class="sb-band" title="Floor: every Active skill misses · Max: every Active skill fires">
      <span class="sb-bar"><i style="left:${at.toFixed(1)}%"></i>${d.pins ? `<i class="pin" style="left:${Math.max(0, Math.min(100, (d.pins.mean - d.floor) / span * 100)).toFixed(1)}%" title="Under your proc pins: ${fmt(d.pins.mean)}"></i>` : ""}</span>
      <span class="sb-bl"><span>Floor <b class="num">${fmt(d.floor)}</b></span><span>Expected <b class="num">${fmt(d.expected)}</b></span><span>Max <b class="num">${fmt(d.max)}</b></span></span></span>`;
  })() : "";
  const songNote = R.songErr ? retry(R.songErr) : delta(exp, B.song && B.song.expected);
  const acrossSmall = R.acrossErr ? retry(R.acrossErr)
    : R.acrossBusy ? `<span class="sb-upd">updating…</span>` : delta(a && a.mean, B.across && B.across.mean);
  const side = [
    tile("Expected on all songs", val(a && a.mean, 150, R.acrossErr), acrossSmall, !a && !!R.acrossErr, acrossDim),
    tile("Unit Score", val(unitOf(d), 150, R.songErr), R.songErr ? "" : delta(unitOf(d), unitOf(B.song)), !d && !!R.songErr, songDim),
    tile("Overall Power", powerOf(d) != null ? `<span class="n o-num">${fmt(powerOf(d))}</span>` : R.songErr ? `<span class="n">—</span>` : pend(110),
      R.songErr ? "" : delta(powerOf(d), powerOf(B.song)), !d && !!R.songErr, songDim)];
  return `<div class="o-tiles">
      <div class="stat-tile prime${songDim}"><div><span class="lbl">${heroLabel()}</span>${val(exp, 300, R.songErr)}<small>${songNote}${band}</small></div></div>
      <div class="o-sidetiles sb-side">${side.join("")}</div>
    </div>`;
}
// the run law under the proc pins over the normal one, each histogram scaled to its own
// peak; the marker gives the pinned runs' mean and its percentile among normal runs
const short = v => (window.HBFmt ? window.HBFmt.compact(v) : fmt(v));
export function pinLaw(P, d, small = false) {
  const n = P.normal && P.normal.pmf, p = P.distribution && P.distribution.pmf;
  if (!n || !p || !n.mass || !p.mass || !n.mass.length || !p.mass.length) return "";
  const nw = n.width || p.width || 1, pw = p.width || nw;
  const lo = Math.min(n.start, p.start), hi = Math.max(n.start + n.mass.length * nw, p.start + p.mass.length * pw);
  const at = v => (v - lo) / (hi - lo || 1) * 100;
  const bars = (pm, w, cls) => { const peak = Math.max(...pm.mass) || 1;
    return pm.mass.map((m, k) => m ? `<i class="${cls}" style="left:${at(pm.start + k * w).toFixed(3)}%;width:${Math.max(.6, w / (hi - lo || 1) * 100).toFixed(3)}%;height:${Math.max(1, m / peak * 100).toFixed(1)}%"></i>` : "").join(""); };
  const eq = d && Math.abs(P.mean - d.max) < 0.5 ? "Max · " : d && Math.abs(P.mean - d.floor) < 0.5 ? "Floor · " : "";
  const label = `${eq}${short(P.mean)} · p${Math.round(P.percentile)}`;
  const exp = P.normal.mean ?? (d && d.expected);
  return `<div class="o-law sb-law${small ? " small" : ""}" role="img" aria-label="Runs under the pins: mean ${fmt(P.mean)}, at or above ${Math.round(P.percentile)} % of normal runs">
      <div class="bars">${bars(n, nw, "n")}${bars(p, pw, "p")}
        ${exp != null ? `<span class="mk n" style="left:${at(exp).toFixed(2)}%" title="Expected (normal runs): ${fmt(exp)}"><span>Expected</span></span>` : ""}
        <span class="mk" style="left:${at(P.mean).toFixed(2)}%" title="Under the pins: ${fmt(P.mean)}; ${P.percentile} % of normal runs score this or less"><span>${label}</span></span></div>
      <div class="ax"><span class="num">${fmt(lo)}</span><span><i class="sb-key n"></i>Normal runs <i class="sb-key p"></i>Under the pins</span><span class="num">${fmt(hi)}</span></div>
    </div>`;
}

// the summary card: one fixed-width card for a screenshot, drawn only once every figure on it
// is final (never a figure that is still being asked for)
function summary() {
  const S = X.S, d = R.song, a = R.across;
  const ready = X.complete(S.team) && d && a && !R.songBusy && !R.acrossBusy && !R.songErr && !R.acrossErr;
  if (!ready) return `<div class="sb-sumcard sb-sumwait" role="status">${R.songErr || R.acrossErr ? retry(R.songErr || R.acrossErr)
    : X.complete(S.team) ? "Updating figures…" : "Choose six cards (a leader and five members) first."}</div>`;
  const sg = X.song() || {};
  const slots = [0, ...d.order.map(id => S.team.indexOf(id))];
  const faces = slots.map(s => {
    const id = S.team[s], c = X.card(id) || { id, member: id }, v = X.cur(s), ac = X.acct(id);
    const f = (k, lbl) => `<span${v[k] !== ac[k] ? ` class="ed" title="Edited (account: ${ac[k]})"` : ""}>${lbl} ${v[k]}</span>`;
    return `<figure class="sb-sface">${window.HBCard.face({ ...c, level: v.level, bloom: v.bloom }, { lead: s === 0, roleText: "Leader", w: 200 })}
      <figcaption><b>${esc(c.member || id)}</b>${c.owned ? "" : `<span class="sb-unowned">Not owned</span>`}
        <small>${f("level", "Lv")} ${f("bloom", "Bloom")} ${f("sp", "SP")}</small></figcaption></figure>`;
  }).join("");
  const fig = (lbl, v) => `<div><span>${lbl}</span><b class="num">${v != null ? fmt(v) : "—"}</b></div>`;
  const edited = S.ov.some((o, s) => o && S.team[s] && ["level", "bloom", "sp"].some(k => o[k] !== X.acct(S.team[s])[k]));
  return `<div class="sb-sumcard">
    <header><img src="/jacket/${encodeURIComponent(d.music_id)}" alt=""><div><b>${esc(sg.title || d.music_id)}</b>
      <small>${esc(d.difficulty)}${sg.difficulty_level != null ? " " + esc(sg.difficulty_level) : ""}${S.multi ? " · Multi Live" : ""}${S.auto ? " · AUTO" : ""}</small></div></header>
    <div class="sb-sfaces">${faces}</div>
    <div class="sb-sfigs">${fig(heroLabel(), d.expected)}${fig(`Expected on all songs (${fmt(a.songs.length)})`, a.mean)}${fig("Unit Score", unitOf(d))}${fig("Overall Power", powerOf(d))}</div>
    <p class="sb-sorder">Slot order ranks <b class="num">${fmt(d.rank)}</b> of 120 on this song, ${d.gap > 0.5 ? `<b class="num">${fmt(d.gap)}</b> (${gap(-d.gap / d.best.expected * 100)}) behind the best` : "the best"}.${edited ? ` <span class="ed">Underlined</span>: edited from the account.` : ""}</p>
    ${d.pins && S.pins.length ? `<div class="sb-spins"><span>${S.pins.length} proc pin${S.pins.length === 1 ? "" : "s"}</span>${pinLaw(d.pins, d, true)}</div>` : ""}
  </div>`;
}
const heroLabel = () => (X.S.multi ? "MULTI SCORE contribution · this song" : "Expected · this song");

// the member strip: the leader, then the five members in slot order, each with its edit fields
function strip() {
  const S = X.S;
  const order = shownOrder() || [];
  const slots = [0, ...order.filter(Boolean).map(id => S.team.indexOf(id)).filter(s => s > 0)];
  for (let s = 1; s < 6; s++) if (!slots.includes(s)) slots.push(s);   // empty member slots last
  return `<div class="o-stage team-strip sb-strip">${slots.map((s, k) => perf(s, k)).join("")}</div>
    <p class="o-ordernote">${S.follow ? `Slot order: the best ${S.target === "all" ? "on average over all songs" : "on this song"}.` : "Slot order: yours (pinned)."}
      Drag a member, or focus it and press ← →, to change the order.</p>`;
}
function perf(s, k) {
  const S = X.S, id = S.team[s];
  if (!id) return `<figure class="o-perf sb-card sb-emptyslot" style="--i:${k}"><button class="btn small" type="button" data-pick="${s}">Choose ${s ? "member" : "leader"}</button></figure>`;
  const c = X.card(id) || { id, member: id };
  const v = X.cur(s), a = X.acct(id), lim = X.caps(id, v.sp);
  const field = (f, lbl, max, min) => {
    const edited = v[f] !== a[f];
    return `<label class="sb-f${edited ? " on" : ""}"><span>${lbl}</span><input type="number" min="${min}" max="${max}" value="${v[f]}"
        data-f="${f}" data-s="${s}" data-focus="${f}-${s}" aria-label="${esc(c.member || id)} ${lbl}">${edited
        ? `<button class="sb-reset" type="button" data-reset="${f}" data-s="${s}" data-focus="reset-${f}-${s}" title="Back to your account's ${a[f]}">account ${a[f]} ↺</button>` : ""}</label>`;
  };
  const member = s > 0;
  return `<figure class="o-perf sb-card" style="--i:${k}" data-s="${s}"${member ? ` data-member="${esc(id)}" draggable="true" tabindex="0" data-focus="card-${esc(id)}"
      aria-label="${esc(c.member || id)}, slot ${k}. Arrow keys move it one slot."` : ""}>
    ${window.HBCard.face({ ...c, level: v.level, bloom: v.bloom }, { lead: !member, roleText: "Leader", w: 400 })}
    <figcaption>
      <span class="slot">${member ? k : ""}</span>
      <b>${esc(c.costume_name || c.title || id)}</b>
      <span class="mb">${esc(c.member || "")}${c.owned ? "" : ` <span class="sb-unowned">Not owned</span>`}</span>
    </figcaption>
    <div class="sb-edit">${field("level", "Lv", lim.level, 1)}${field("bloom", "Bloom", lim.bloom, 0)}${field("sp", "SP", lim.sp, 0)}</div>
    <button class="btn small sb-swap" type="button" data-pick="${s}"><svg class="i s"><use href="#i-swap"/></svg>Swap</button>
  </figure>`;
}

// the order panel: the follow switch, the ladder summary, the all-songs best order
function orderPanel() {
  const S = X.S, d = R.song, a = R.across;
  const head = `<div class="o-sh"><h3>Slot order</h3>
      <label class="sb-follow"><input class="o-switch" type="checkbox" data-follow${S.follow ? " checked" : ""}><span>Follow best order</span></label>
      <div class="seg" role="group" aria-label="Follow the best order of">
        <button type="button" data-target="song" aria-pressed="${S.target === "song"}">This song</button>
        <button type="button" data-target="all" aria-pressed="${S.target === "all"}">All songs</button></div></div>`;
  let ladder = "";
  if (R.songErr && !d) ladder = `<p>${retry(R.songErr)}</p>`;
  else if (!d || !d.ladder) ladder = `<p class="o-pending">Reading the 120 orders…</p>`;
  else {
    const mine = d.ladder.find(e => same(e.order, d.order)) || {};
    const groups = [];
    for (const e of d.ladder) { const g = groups[e.group] || (groups[e.group] = { n: 0, top: e.gap, low: e.gap, ranks: [e.rank, e.rank] }); g.n++; g.low = e.gap; g.ranks[1] = e.rank; }
    const shown = groups.slice(0, Math.max(3, (mine.group ?? 0) + 1)).slice(0, 8);
    ladder = `<p class="${R.songBusy ? "sb-dim" : ""}">Your order ranks <b class="num">${fmt(d.rank)}</b> of 120,
        ${d.gap > 0.5 ? `<b class="num">${fmt(d.gap)}</b> (${gap(-d.gap / d.best.expected * 100)}) behind the best` : "the best on this song"}.</p>
      <ol class="sb-groups${R.songBusy ? " sb-dim" : ""}" aria-label="Orders within 0.1 % of each other">${shown.map((g, i) => `<li${i === mine.group ? ' class="on"' : ""}>
        <span>Ranks ${g.ranks[0]}${g.ranks[1] > g.ranks[0] ? "–" + g.ranks[1] : ""}</span><span>${g.n} order${g.n === 1 ? "" : "s"}</span>
        <span class="num">${g.top < 0.5 ? "best" : "−" + fmt(g.top)}${g.low > g.top + 0.5 ? " to −" + fmt(g.low) : ""}</span>${i === mine.group ? "<b>yours</b>" : ""}</li>`).join("")}</ol>`;
  }
  let best = "";
  if (R.acrossErr && !a) best = `<p>${retry(R.acrossErr)}</p>`;
  else if (!a) best = `<p class="o-pending">All songs: <span class="sb-upd">updating…</span></p>`;
  else {
    const bo = a.best_order, name = id => esc((X.card(id) || {}).member || id);
    const isMine = same(bo.order, shownOrder());
    const costs = bo.songs.filter(s => s.cost > 0.5).sort((x, y) => y.cost - x.cost);
    best = `<div class="sb-best${R.acrossBusy || R.acrossErr ? " sb-dim" : ""}">
        <p>Best on average over ${fmt(bo.songs.length)} songs: <b>${bo.order.map(name).join(" · ")}</b>, mean <b class="num">${fmt(bo.mean)}</b>${R.acrossBusy ? ` <span class="sb-upd">updating…</span>` : ""}.
          ${isMine ? "That is the order shown." : `<button class="btn small" type="button" data-apply>Use this order</button>`}</p>
        <details><summary>What it costs on each song (${costs.length} song${costs.length === 1 ? "" : "s"} lose${costs.length === 1 ? "s" : ""} against their own best)</summary>
          <ol class="sb-costs">${costs.map(s => `<li><span>${esc(songTitle(s.music_id))}</span><span class="num">−${fmt(s.cost)}</span></li>`).join("") || "<li>Best on every song.</li>"}</ol></details>
      </div>`;
  }
  return head + ladder + best;
}

// every song's Expected at the order shown, best first, with its change against the baseline
function perSong() {
  const a = R.across;
  const head = `<div class="o-sh"><h3>Expected on each song</h3><span class="sub">${R.acrossBusy ? `<span class="sb-upd">updating…</span>` : a ? `${fmt(a.songs.length)} songs` : ""}</span></div>`;
  if (!a) return head + (R.acrossErr ? `<p>${retry(R.acrossErr)}</p>` : `<p class="o-pending">Scoring every song…</p>`);
  const base = new Map(((R.base.across || {}).songs || []).map(s => [s.music_id + s.difficulty, s.expected]));
  const rows = a.songs.slice().sort((x, y) => y.expected - x.expected).map(s => `<li>
      <span class="t">${esc(songTitle(s.music_id))} <small>${esc(s.difficulty)}</small></span>
      <span class="num">${fmt(s.expected)}</span>${delta(s.expected, base.get(s.music_id + s.difficulty), "")}</li>`).join("");
  return head + (R.acrossErr ? `<p>${retry(R.acrossErr)}</p>` : "") + `<ol class="sb-persong${R.acrossBusy || R.acrossErr ? " sb-dim" : ""}">${rows}</ol>`;
}

/* ------------------------------------------------------------------ wiring */
function pinOrder(order) {
  const S = X.S;
  S.order = order.slice(); S.follow = false;
  X.changed();
}
const swapAt = (order, i, j) => { const o = order.slice(); [o[i], o[j]] = [o[j], o[i]]; return o; };
// while dragging: each other slot shows what dropping there would change, read from the ladder
function dropHints(from) {
  const d = R.song, order = shownOrder();
  if (!d || !d.ladder || R.songBusy || !same(d.order, order)) return;
  const mine = d.ladder.find(e => same(e.order, order));
  byId("sbteam").querySelectorAll("[data-member]").forEach(el => {
    const to = order.indexOf(el.dataset.member);
    if (to === from || to < 0) return;
    const e = d.ladder.find(x => same(x.order, swapAt(order, from, to)));
    if (!e || !mine) return;
    const v = e.total - mine.total;
    el.insertAdjacentHTML("beforeend", `<span class="sb-dd ${v > 0.5 ? "up" : v < -0.5 ? "down" : ""}">${Math.abs(v) < 0.5 ? "±0" : (v > 0 ? "+" : "−") + fmt(Math.abs(v))}</span>`);
  });
}
function wire() {
  const out = byId("sbout");
  out.addEventListener("click", e => {
    const t = e.target;
    if (t.closest("[data-retry]")) { refresh(); return; }
    const p = t.closest("[data-pick]"); if (p) { X.openCardPicker(+p.dataset.pick); return; }
    const r = t.closest("[data-reset]"); if (r) { X.resetField(+r.dataset.s, r.dataset.reset); return; }
    const tg = t.closest("[data-target]");
    if (tg) { X.S.target = tg.dataset.target; X.followBest(); X.changed(); return; }
    if (t.closest("[data-apply]") && R.across) { pinOrder(R.across.best_order.order); return; }
  });
  out.addEventListener("change", e => {
    const t = e.target;
    if (t.matches("[data-f]")) X.setField(+t.dataset.s, t.dataset.f, t.value);
    else if (t.matches("[data-follow]")) {
      const S = X.S;
      if (t.checked) X.followBest(); else { S.order = shownOrder().slice(); S.follow = false; }
      X.changed();
    }
  });
  out.addEventListener("keydown", e => {
    const el = e.target.closest && e.target.closest("[data-member]");
    if (!el || e.target !== el || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
    const order = shownOrder(), i = order.indexOf(el.dataset.member), j = i + (e.key === "ArrowLeft" ? -1 : 1);
    if (j < 0 || j > 4) return;
    e.preventDefault();
    pinOrder(swapAt(order, i, j));
  });
  out.addEventListener("dragstart", e => {
    const el = e.target.closest && e.target.closest("[data-member]"); if (!el) return;
    R.drag = shownOrder().indexOf(el.dataset.member);
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", el.dataset.member);
    el.classList.add("sb-dragging");
    dropHints(R.drag);
  });
  out.addEventListener("dragover", e => { if (R.drag != null && e.target.closest("[data-member]")) e.preventDefault(); });
  out.addEventListener("drop", e => {
    const el = e.target.closest("[data-member]"); if (R.drag == null || !el) return;
    e.preventDefault();
    const order = shownOrder(), to = order.indexOf(el.dataset.member), from = R.drag;
    R.drag = null;
    if (to >= 0 && to !== from) pinOrder(swapAt(order, from, to));
  });
  out.addEventListener("dragend", () => {
    R.drag = null;
    out.querySelectorAll(".sb-dd").forEach(x => x.remove());
    out.querySelectorAll(".sb-dragging").forEach(x => x.classList.remove("sb-dragging"));
  });
}
