// Challenge Live page: a search's answer. The chance of clearing is what is read first: a crowd of a
// hundred lightsticks, as many lit as runs out of a hundred clear the stage. Then the score's range
// against the target, the Unit Score against what is asked, the unit (the leader is her figure, as on
// the Optimizer, and the five members their cards) and what the plan costs.
// Every figure is the server's, of the score with the stage's bonus.
import { esc, fmt, dec, chance, chrOf, cardHook, thumb, outfitText, cardTitle } from "/opt-util.js";
import { leaderColumn } from "/opt-detail.js";
import { badge } from "/hb-grade.js";
import { chipsOf, classOf, floorText, lights, margin, onAxis, percent, shortOf } from "/cl-math.js";

const CLASS = {
  certain: ["Certain", "Its worst run clears the stage"],
  likely: ["Likely", "As safe as you asked, or safer"],
  possible: ["Possible", "Less safe than you asked"],
  impossible: ["Impossible", "Its best run misses the target"],
  ineligible: ["Can’t start", "Under the Unit Score the stage asks for"],
};
const DIFF = d => d.charAt(0) + d.slice(1).toLowerCase();
const chart = r => `<span class="diff ${esc(String(r.difficulty).toLowerCase())}"><b>${r.level ?? "?"}</b>${esc(DIFF(String(r.difficulty)))}</span>`;
const jacket = (id, w) => `<img src="/jacket/${encodeURIComponent(id)}?w=${w}" alt="" draggable="false" onerror="this.style.visibility='hidden'">`;
const over = n => `<em class="${n >= 0 ? "up" : "dn"}">${n >= 0 ? "+" : "−"}${fmt(Math.abs(n))}</em>`;

/* a hundred lightsticks in five rows, lit from the left: the share is read by how far the light goes */
const COLS = 20, ROWS = 5;
function crowd(p) {
  const lit = lights(p);
  let out = "";
  for (let r = 0; r < ROWS; r++) {
    let row = "";
    for (let c = 0; c < COLS; c++) {
      const k = c * ROWS + (ROWS - 1 - r), tilt = ((c * 37 + r * 53) % 23) - 11, x = 10 + c * 19 + (r % 2) * 9, y = 10 + r * 17 + ((c * 29 + r * 17) % 7);
      row += `<g class="${k < lit ? "on" : ""}" transform="translate(${x} ${y}) rotate(${tilt})" style="--k:${k}"><rect x="-2.6" y="-8" width="5.2" height="15" rx="2.6"/><path d="M0 8.5v6"/></g>`;
    }
    out += `<g class="cl-fans" style="--r:${r}">${row}</g>`;
  }
  return `<svg class="cl-crowd" viewBox="0 0 400 102" aria-hidden="true">${out}</svg>`;
}

/* floor to max, the middle runs, the expected one, and the target across them */
function rail(s, target) {
  const at = onAxis({ floor: s.floor, p10: s.p10, p90: s.p90, expected: s.expected, max: s.max, target });
  const v = Object.entries(at).map(([k, x]) => `--${k}:${x.toFixed(2)}%`).join(";");
  const label = `Scores ${fmt(s.floor)} to ${fmt(s.max)}, expected ${fmt(s.expected)}, target ${fmt(target)}`;
  return `<div class="cl-rail" style="${v}" role="img" aria-label="${label}">
      <i class="rng" title="Every run: ${fmt(s.floor)} to ${fmt(s.max)}"></i><i class="mid" title="8 of 10 runs: ${fmt(s.p10)} to ${fmt(s.p90)}"></i><i class="exp"></i>
      <i class="tgt"></i><b class="${at.target > 50 ? "l" : "r"}">Target</b></div>
    <dl class="cl-fig">${[["Floor", s.floor], ["Expected", s.expected], ["Max", s.max]].map(([k, x]) =>
      `<div><dt>${k}</dt><dd class="n">${fmt(x)}</dd>${over(x - target)}</div>`).join("")}</dl>`;
}
function unit(t) {
  if (!(t.unit.need > 0)) return "";
  const u = t.unit;
  const hi = Math.max(u.total, u.need) * 1.04, w = x => `${(x / hi * 100).toFixed(2)}%`;
  return `<div class="cl-unit${u.total < u.need ? " short" : ""}">
    <h3>Unit Score${u.grade ? badge(u.grade, { size: 22 }) : ""}</h3>
    <div class="cl-ubar" role="img" aria-label="Unit Score ${fmt(u.total)}, ${fmt(u.need)} needed"><i style="width:${w(u.base)}"></i><i class="b" style="width:${w(u.bonus)}"></i><u style="left:${w(u.need)}"></u></div>
    <p><b class="n">${fmt(u.total)}</b>${u.bonus ? ` <span class="n eb" title="From the bonus members">+${fmt(u.bonus)}</span>` : ""}</p>
    <p>${fmt(u.need)} needed</p></div>`;
}
/** What a plan takes, as a list: a row's cost (`materials` by item id, net of what its resets give
 *  back) or a route's (`materials` listed with their names). A part not stated is not shown as free.
 *  `left`: what the player keeps of each thing it spends, when the server says. */
export function costItems(c, items, left = null) {
  const kept = left && new Map((Array.isArray(left.materials) ? left.materials : []).map(m => [m.id, m.quantity]));
  const rest = n => (n == null ? "" : `<small>${fmt(n)} left</small>`);
  const listed = Array.isArray(c.materials) ? c.materials.map(m => [m.id, m.quantity, m.name]) : Object.entries(c.materials || {});
  const mats = listed.filter(([, n]) => n > 0).map(([id, n, name]) => [id, n, name || items.get(id) || id]), connect = c.connect ?? c.connect_changes;
  return [
    c.resets > 0 ? `<li title="Board nodes to reset"><i class="ico" style="--ico:url(/ui/nav/ui_999_ico_sync.png)"></i><b class="n">${fmt(c.resets)}</b> reset${c.resets === 1 ? "" : "s"}</li>` : "",
    c.hologold > 0 ? `<li><img src="/itemicon/item-gold" alt="Hologold"><b class="n">${fmt(c.hologold)}</b>${rest(left && left.hologold)}</li>` : "",
    connect > 0 ? `<li title="Sockets whose card changes"><img src="/ui/board/ui_710_img_connect_star.png" alt=""><b class="n">${fmt(connect)}</b> Connect card${connect === 1 ? "" : "s"}</li>` : "",
    ...mats.map(([id, n, name]) => `<li title="${esc(name)}"><img src="/itemicon/${encodeURIComponent(id)}" alt="${esc(name)}" onerror="this.style.visibility='hidden'"><b class="n">${fmt(n)}</b>${rest(kept && kept.get(id))}</li>`),
  ].filter(Boolean).join("");
}
function cost(c, items, free) {
  if (!c) return "";
  const list = costItems(c, items);
  return `<div class="cl-cost"><h3>Cost</h3>${list ? `<ul>${list}</ul>` : `<p>${free}</p>`}</div>`;
}
/* the same run against the next targets: what it reaches, not what the game skips */
const ahead = list => (!(list || []).some(a => a.chance > 0) ? "" : `<div class="cl-ahead"><h3>The same run reaches the target of</h3><ul>${list.map(a =>
  `<li class="${a.must_play ? "must" : ""}" title="Stage ${a.number}: ${fmt(a.clear_score)}"><b class="n">${a.number}</b><span>${chance(a.chance, 0)}</span></li>`).join("")}</ul></div>`);

/** The chosen row. `stage`: the served stage; `cardOf(id)`, `songOf(id)`: the catalogue; `spent` and
 *  `free`: the cost to show instead of the row's own, and what to say when it is nothing. */
export function teamHTML(r, { stage, min, cardOf, songOf, items, rank, spent = r.cost, free = "Nothing: your boards stay as they are." }) {
  const t = r.tower, cls = classOf(t, min), song = songOf(r.song) || { title: r.song, singer: "" };
  const bonus = new Set(stage.bonus_members.map(m => m.chr_id));
  const card = (id, k) => {
    const c = cardOf(id) || { id, member: id, rarity: 3 };
    return `<figure class="o-perf" style="--i:${k + 1}" ${cardHook(c)}><div class="cl-card">${window.HBCard.face(c, { w: 400 })}
      ${bonus.has(chrOf(id)) ? `<b class="eb">+${dec(stage.bonus_permil / 10, stage.bonus_permil % 10 ? 1 : 0)}%</b>` : ""}</div>
      <figcaption title="${esc([cardTitle(c), c.member].filter(Boolean).join(" · "))}"><span class="slot" aria-label="Slot ${k + 1}">${k + 1}</span><b>${esc(cardTitle(c))}</b><span class="mb">${esc(c.member || "")}</span>
        <span class="xb">${c.level != null ? `Lv ${c.level}` : ""}${c.bloom ? ` · Bloom ${c.bloom}` : ""}</span></figcaption></figure>`;
  };
  const L = cardOf(r.leader) || { id: r.leader, member: r.leader }, fx = outfitText(L.costume_skill, L.costume_text);
  const outfit = fx || L.costume_name ? `<div class="o-outfit"><svg class="i s"><use href="#i-shirt"/></svg><span>Outfit Skill · <b>${esc(L.costume_name || "")}</b></span>${fx ? `<span class="fx">${esc(fx)}</span>` : ""}</div>` : "";
  return `<article class="cl-team ${cls}" aria-label="${rank ? `Team ${rank}` : `Team for stage ${stage.number}`}">
    <header>
      <div class="cl-on">${jacket(r.song, 320)}<div><h2>${esc(song.title)}</h2><p>${esc(song.singer || "")}</p>${chart(r)}</div></div>
      <div class="cl-chance" title="${esc(CLASS[cls][1])}"><b class="n">${percent(t.chance)}</b><span>${CLASS[cls][0]}</span></div>
      ${crowd(t.chance)}
    </header>
    <div class="o-unit">${leaderColumn(L, { outfit })}
      <div class="o-unit-main">
        <div class="cl-bars"><div>${rail(t.score, stage.clear_score)}</div>${unit(t)}</div>
        <div class="cl-five">${r.members.map(card).join("")}</div>
        <footer>${cost(spent, items, free)}${ahead(t.ahead)}</footer>
      </div></div>
  </article>`;
}

/** One line about the teams the Unit Score leaves out, or "". `rows`: every row of the answer. */
export function leftOut(payload, rows) {
  const short = shortOf(payload, rows), n = payload.blocked || 0;
  if (rows.every(r => r.tower.class === "ineligible")) return `No team found reaches the Unit Score${short ? `. The closest is <b class="n">${fmt(short)}</b> short` : ""}.`;
  return n ? `<b class="n">${fmt(n)}</b> team${n === 1 ? "" : "s"} that could clear it can’t start: under the Unit Score.` : "";
}

/* how far a chart's likeliest team is: its chance, or how the expected score stands when it has none */
const far = (r, target) => (r.tower.chance > 0 ? percent(r.tower.chance) : `−${Math.abs(margin(Math.min(r.tower.score.expected, target), target) || 0)}%`);
/** The charts with a team, each with the chance of its likeliest one (`chipsOf`): an easier chart that
 *  clears as well is seen without reading the list. `rows`: by their chance. `on`: the only one listed, or
 *  null. A chart the search left without a plan (`payload`'s, `unplanned`) says so and is pressed to be
 *  searched: with no figure, or "≥" the chance its rows on the boards as they are already give, cut down
 *  (`floorText`); its search adds rows and keeps those, so its figure after is not under it;
 *  `busy` is the one being searched alone. A chart searched alone with no team found is shown, not
 *  chosen. Nothing to choose, no strip. */
export function chartsHTML(rows, { stage, min, songOf, on, payload = {}, busy = null }) {
  const list = chipsOf(payload, rows, stage.songs);
  if (list.length < 2 && !list.some(c => c.unplanned) && !(payload.songs || []).some(s => s.charts.some(c => c.status))) return "";
  return `<div class="cl-charts" role="group" aria-label="Only the teams of one chart">${[...new Set(list.map(c => c.song))].map(id => {
    const title = (songOf(id) || { title: id }).title;
    return `<div title="${esc(title)}">${jacket(id, 128)}<p>${list.filter(c => c.song === id).map(c => {
      const r = c.row, name = `${DIFF(String(c.difficulty))} ${c.level ?? ""}`, floor = c.unplanned && r ? floorText(r.tower.chance) : null;
      const said = c.unplanned ? `${title}, ${name}: boards not planned for it yet${floor ? `, at least ${floor} on your boards as they are` : ""}. Press to plan them`
        : !r ? `${title}, ${name}: no team found${Number.isFinite(c.bestUnit) && stage.unit?.b > 0 ? ` · Unit Score ${fmt(c.bestUnit)} / ${fmt(stage.unit.b)}` : ""}` : `${title}, ${name}${r.tower.chance > 0 ? "" : ": expected score against the target"}`;
      const cls = c.unplanned ? "est" : r ? classOf(r.tower, min) : "none";
      const text = c.unplanned ? (floor ? `≥ ${floor}` : "?") : r ? far(r, stage.clear_score) : "—";
      const state = { cancelled: "Search cancelled. ", failed: "Search incomplete. " }[c.status] || "";
      return `<button type="button" class="${cls}" data-chart="${esc(c.key)}"${state ? ' data-incomplete="true"' : ""} aria-pressed="${c.key === on}" aria-busy="${c.key === busy}"${!c.unplanned && !c.searchable && !r ? " disabled" : ""} title="${esc(state + said)}" aria-label="${esc(state + (c.unplanned || !r ? said : `${title}, ${name}, ${percent(r.tower.chance)}`))}">
        <span class="diff ${esc(String(c.difficulty).toLowerCase())}"><b>${c.level ?? "?"}</b></span><b class="n">${text}</b></button>`;
    }).join("")}</p></div>`;
  }).join("")}</div>`;
}

/** What a row changes on the player's boards, in two words: its resets, else what else it changes. */
export function spends(r) {
  const c = r.cost || {}, n = c.resets || 0, k = c.connect || 0;
  if (n) return `${fmt(n)} reset${n === 1 ? "" : "s"}`;
  if ((c.buys || 0) > 0 || Object.values(c.materials || {}).some(m => m > 0)) return "No resets";
  return k ? `${fmt(k)} Connect card${k === 1 ? "" : "s"}` : "No board changes";
}
/** Every row, the chosen one marked. `sort`: the score shown is the one they are ordered by. `priced`:
 *  the account pays for them, so each says what it takes. */
export function listHTML(rows, { stage, sel, min, cardOf, songOf, sort, priced }) {
  const by = sort === "max" ? "max" : "expected", said = by === "max" ? "Max score" : "Expected score";
  return rows.map((r, i) => {
    const t = r.tower, cls = classOf(t, min), song = songOf(r.song) || { title: r.song }, score = t.score[by], room = margin(score, stage.clear_score), under = score < stage.clear_score;
    const source = { current: "Current boards", song_plan: "Stage search · planned boards", chart_search: "Full chart search · planned boards" }[t.source];
    return `<button type="button" class="cl-row ${cls}" data-row="${i}" aria-pressed="${i === sel}"${source ? ` title="${source}"` : ""}>
      <b class="n cl-row-n">${i + 1}</b>${jacket(r.song, 96)}
      <span class="cl-row-s"><b>${esc(song.title)}</b>${chart(r)}${priced ? `<i class="n">${spends(r)}</i>` : ""}</span>
      <span class="cl-row-t">${[r.leader, ...r.members].map((id, k) => `<img class="${k ? "" : "lead"}" src="${thumb(id)}" alt="${esc((cardOf(id) || {}).member || id)}" loading="lazy" onerror="this.style.visibility='hidden'">`).join("")}</span>
      <span class="cl-row-e"><b class="n">${fmt(score)}</b>${room == null ? "" : `<small class="${under ? "dn" : "up"}" title="${said} against the target">${under ? "−" : "+"}${Math.abs(room)}%</small>`}</span>
      <span class="cl-row-c"><b class="n">${percent(t.chance)}</b><small>${CLASS[cls][0]}</small><small class="n by" title="${said}">${fmt(score)}</small></span></button>`;
  }).join("");
}
