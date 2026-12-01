// Proc sandbox: the focused song's skill timeline, where any Active window can be pinned to
// always fire or always miss, the run law under the pins over the normal one, and the proc
// ranking (each window's chance x what its miss costs), asked for only when its button is
// pressed. A pin is a card and a window number (1-based, the scorer's count of that card's
// windows on the song): it stays across edits, order and song changes, and is dropped only
// when the answer says that window no longer exists.
import { byId, esc, fmt, mmss, postJSON, thumb } from "/opt-util.js";
import { render as renderTimeline } from "/hb-timeline.js";
import { R, onPaint, common, pinLaw } from "/sb-detail.js";

let X = null;
// what the timeline was last drawn from, the answer whose dropped pins were handled, the note
const K = { song: null, pins: "", seen: null, note: "" };
// the ranking, and the edit counter it was asked at (stale once R.gen moves on)
const RK = { rows: null, gen: -1, busy: false, err: null };

export function init(ctx) {
  X = ctx;
  byId("sbtimeline").addEventListener("click", e => {
    const b = e.target.closest("[data-pinall]"); if (!b) return;
    pinAll(byId("sbtimeline").querySelector("[data-pinwho]").value || null, b.dataset.pinall);
  });
  byId("sbprocs").addEventListener("click", e => {
    if (e.target.closest("[data-rank]")) { rank(); return; }
    const r = e.target.closest("[data-rankpin]");
    if (r && RK.rows) { const row = RK.rows[+r.dataset.rankpin]; setPin(row.card, row.window, "miss"); }
  });
  onPaint(paint);
}

const name = id => { const c = X.card(id); return c ? c.member || id : id; };
const label = id => { const c = X.card(id); return c ? `${c.member || ""}${c.costume_name ? " · " + c.costume_name : ""}` : id; };
const pinAt = (card, w) => X.S.pins.find(p => p.card === card && p.window === w);
// put html into el only when it changed
function put(el, html) { if (el._html !== html) { el.innerHTML = html; el._html = html; } }

/* ------------------------------------------------------------------ pins */
// the same choice again clears the pin; the other choice replaces it
function setPin(card, w, state) {
  const S = X.S, p = pinAt(card, w), rest = S.pins.filter(x => x !== p);
  S.pins = p && p.state === state ? rest : [...rest, { card, window: w, state }];
  K.note = "";
  X.changed();
}
// the Active windows on the song as drawn (one card's, or every card's)
function windows(card) {
  const T = R.song && R.song.timeline; if (!T) return [];
  const dur = T.song_seconds || 1;
  return T.lanes.filter(ln => !card || ln.card_id === card)
    .flatMap(ln => ln.active.map((a, i) => ({ card: ln.card_id, window: i + 1, start: a.start })).filter(x => x.start < dur));
}
// every target window to that state; when they all already are, they go back to normal
function pinAll(card, state) {
  const S = X.S, ws = windows(card); if (!ws.length) return;
  const hit = x => ws.some(w => w.card === x.card && w.window === x.window);
  const rest = S.pins.filter(x => !hit(x));
  const all = ws.every(w => (pinAt(w.card, w.window) || {}).state === state);
  S.pins = all ? rest : [...rest, ...ws.map(w => ({ card: w.card, window: w.window, state }))];
  K.note = "";
  X.changed();
}

/* ------------------------------------------------------------------ paint */
function paint() {
  const S = X.S, d = R.song, box = byId("sbtimeline");
  procs();
  if (!X.complete(S.team) || !d || !d.timeline) { put(box, ""); K.song = null; return; }
  // a pin whose window no longer exists (or whose card left the team) is dropped, with a note;
  // the answer stays valid, since a dropped pin changed nothing in it
  if (d.pins && K.seen !== d && !R.songBusy && !R.songErr) {
    K.seen = d;
    const gone = d.pins.dropped || [];
    if (gone.length) {
      S.pins = S.pins.filter(p => !gone.some(g => g.card === p.card && g.window === p.window));
      K.note = `Dropped ${gone.length === 1 ? "a pin" : gone.length + " pins"}: ${gone.map(g => `${name(g.card)} window ${g.window} (${g.reason})`).join("; ")}.`;
      X.save();
    }
  }
  if (!box.querySelector(".sb-tl")) {
    box._html = null;
    box.innerHTML = `<div class="o-sh"><h3>Skill timeline</h3><span class="sub">Click a window: it always fires · right-click: it always misses · the same again: back to its chance</span></div>
      <div class="sb-pinbar"></div><p class="sb-pinlist"></p><div class="sb-tl"></div><div class="sb-lawbox"></div>`;
  }
  const lanes = d.timeline.lanes;
  put(box.querySelector(".sb-pinbar"), `<label class="sb-pinwho"><span>Pin</span><select data-pinwho aria-label="Windows to pin">
      <option value="">every window</option>${lanes.map(ln => `<option value="${esc(ln.card_id)}">windows of ${esc(name(ln.card_id))}</option>`).join("")}</select></label>
    <button class="btn small" type="button" data-pinall="fire">▲ Always fire</button>
    <button class="btn small" type="button" data-pinall="miss">▼ Always miss</button>
    <span class="sub">Press again to clear them.</span>`);
  // each pin with its window's time now; one that scores nothing says so
  const fresh = !R.songBusy && !R.songErr && d.pins;
  const inert = fresh ? d.pins.inert || [] : [];
  const start = p => { const ln = lanes.find(l => l.card_id === p.card), a = ln && ln.active[p.window - 1]; return a ? a.start : null; };
  const items = S.pins.map(p => {
    const t = start(p), dead = inert.some(x => x.card === p.card && x.window === p.window);
    return `<span class="sb-pin ${p.state}">${p.state === "fire" ? "▲" : "▼"} ${esc(name(p.card))} window ${p.window}${t != null ? ` at ${mmss(Math.floor(t))}` : ""}${dead ? ` <em>no effect</em>` : ""}</span>`;
  }).join("");
  put(box.querySelector(".sb-pinlist"), (K.note ? `<span class="sb-upd">${esc(K.note)}</span> ` : "") + (items ? `Pinned: ${items}` : ""));
  const key = JSON.stringify(S.pins);
  if (K.song !== d || K.pins !== key) {
    K.song = d; K.pins = key;
    const el = box.querySelector(".sb-tl"), a = document.activeElement;
    const back = a && el.contains(a) && a.dataset.w ? `[data-tlcard="${CSS.escape(a.dataset.tlcard)}"][data-w="${a.dataset.w}"]` : null;
    const L = X.card(S.team[0]);
    renderTimeline(el, d.timeline, {
      name: label, pins: S.pins, onPin: setPin,
      leader: L ? { name: L.member || L.id, text: L.costume_name ? `Leader · ${L.costume_name}` : "Leader" } : undefined,
    });
    if (back) { const f = el.querySelector(back); if (f) f.focus(); }
  }
  box.querySelector(".sb-tl").classList.toggle("sb-dim", !!(R.songBusy || R.songErr));
  put(box.querySelector(".sb-lawbox"), !S.pins.length ? ""
    : d.pins ? `<div class="o-sh"><h3>Score distribution under the pins</h3>${R.songBusy ? `<span class="sub sb-upd">updating…</span>` : ""}</div><div class="${R.songBusy ? "sb-dim" : ""}">${pinLaw(d.pins, d)}</div>`
    : `<p class="o-pending">Scoring the runs under the pins…</p>`);
}

/* ------------------------------------------------------------------ the proc ranking */
async function rank() {
  const S = X.S, d = R.song, g = R.gen;
  if (!X.complete(S.team) || !S.song || RK.busy) return;
  RK.busy = true; RK.err = null; procs();
  // the order the song figures use: the all-songs best comes from the song answer's order
  const how = !S.follow ? { order: S.order.slice() }
    : S.target === "all" ? (d && !R.songBusy ? { order: d.order } : { follow: "all" }) : { follow: "song" };
  try {
    const a = await postJSON("/api/sandbox", { mode: "rank", ...common(S.team.slice(), S.ov.slice()), ...how });
    RK.rows = a.rows || []; RK.gen = g;
  } catch (e) { RK.err = e.message; }
  RK.busy = false; procs();
}
function procs() {
  const S = X.S, box = byId("sbprocs");
  if (!X.complete(S.team) || !S.song) { put(box, ""); return; }
  const stale = RK.rows && RK.gen !== R.gen;
  const head = `<div class="o-sh"><h3>Proc ranking</h3><span class="sub">Each Active window by what its miss costs: its chance × (Expected when it fires − when it misses)</span>
    <span class="right"><button class="btn small" type="button" data-rank${RK.busy ? " disabled" : ""}>${RK.rows ? "Re-run" : "Rank procs"}</button></span></div>`;
  let body = "";
  if (RK.busy) body = `<p class="o-pending">Ranking every window…</p>`;
  else if (RK.err) body = `<p class="sb-err">${esc(RK.err)}</p>`;
  if (RK.rows) {
    const rows = RK.rows.map((r, i) => {
      const on = (pinAt(r.card, r.window) || {}).state === "miss";
      return `<li><button type="button" class="sb-rrow${on ? " on" : ""}" data-rankpin="${i}" aria-pressed="${on}"
          title="${on ? "Pinned to always miss: click to clear" : "Click: pin this window to always miss"}">
        <img src="${thumb(r.card)}" alt="" loading="lazy"><span class="nm"><b>${esc(name(r.card))}</b><small>${esc((X.card(r.card) || {}).costume_name || "")}</small></span>
        <span>Window ${r.window} · ${mmss(Math.floor(r.start))}</span><span class="num">${(r.chance * 100).toFixed(1)}%</span>
        <span class="num">−${fmt(r.cost)}</span><span class="tag">${on ? "▼ Pinned: miss" : ""}</span></button></li>`;
    }).join("");
    body += (stale ? `<p class="sb-upd">Out of date: the team, a pin or the song changed since it ran. Re-run to update it.</p>` : "")
      + (rows ? `<ol class="sb-ranks${stale ? " sb-dim" : ""}">${rows}</ol>` : `<p>No Active window on this song.</p>`);
  }
  put(box, head + body);
}
