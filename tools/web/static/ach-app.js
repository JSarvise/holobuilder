// Achievements page: every holomem's Holomem Rank and the achievements that raise it.
// Every number comes from GET /api/achievements (the account snapshot the last Refresh wrote,
// joined to the master's achievement tables); this file only lays it out. Texts are the
// game's own LangMission_Eng strings.

const $ = s => document.querySelector(s);
const QUOTE = String.fromCharCode(34);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", [QUOTE]: "&quot;" };
const ESC_RE = new RegExp("[&<>" + QUOTE + "]", "g");
const esc = s => String(s ?? "").replace(ESC_RE, c => ESC[c]);
const F = window.HBFmt;
const num = n => F.num(n);

// The player action each achievement waits on, in the order the page lists them.
const ACTIONS = [
  ["live", "Live"], ["score", "Score"], ["members", "Members"],
  ["pulls", "Pulls"], ["park", "Park"], ["songs", "Songs"], ["rank", "Holomem Rank"],
];
const hue = a => `var(--a-${a})`;
const face = (h, cls = "face") =>
  `<img class="${cls}" src="/chricon/${encodeURIComponent(h.id)}" alt="" loading="lazy" style="--c:${esc(h.color)}" onerror="this.style.visibility='hidden'">`;

let D = null, sel = null, sortKey = "near";

function stat(label, value, extra = "") {
  return `<div class="stat-tile"><div><span class="lbl">${esc(label)}</span><span class="n">${value}</span>${extra}</div></div>`;
}

function head() {
  const when = D.refreshed_at ? new Date(D.refreshed_at) : null;
  $("#achmeta").innerHTML = when
    ? `<span>Read from your account ${esc(F.date(when))}, ${esc(F.ago(when))}</span><span>${D.holomems.length} holomems</span>`
    : `<span>${D.holomems.length} holomems</span>`;
  const known = D.progress_known !== false;
  // `lives` is the most a holomem needs; `lives_low` the least, when a reward it reached may or
  // may not be claimed: one that may need two or fewer makes the count a minimum
  const soon = D.holomems.filter(h => h.lives != null && h.lives <= 2).length;
  const maybe = D.holomems.some(h => h.lives_low != null && h.lives_low <= 2 && !(h.lives <= 2));
  const later = `<small title="Refresh again to read which rewards are still to claim">after the next Refresh</small>`;
  // reached tiers whose reward may or may not be received: the count to claim is a minimum
  const toClaim = !known ? "—" : D.claims_unknown ? (D.claim ? `≥ ${num(D.claim)}` : "—") : num(D.claim);
  $("#achstats").innerHTML =
    stat("Holomem Rank total", num(D.rank_total)) +
    stat("Achievements", known ? `${num(D.done + D.claim + D.unknown)} <small style="display:inline">/ ${num(D.total)}</small>` : "—", known ? "" : later) +
    stat("To claim", toClaim, known && !D.claims_unknown ? "" : later) +
    stat("Rank up in ≤ 2 Lives", !known ? "—" : maybe ? `≥ ${num(soon)}` : num(soon));
}

function how(h) {
  const bound = h.lives_low != null && h.lives_low !== h.lives;
  if (h.lives === 0) return `<b>Claim</b> <span class="tag muted" title="EXP of the rewards to claim">+${h.claim_exp} EXP</span>`;
  const claim = h.claim_exp ? ` <span class="tag muted" title="EXP of the rewards to claim, counted">+${h.claim_exp} EXP to claim</span>` : "";
  const most = bound ? `<span title="A reward reached may still be to claim: perhaps fewer">≤ </span>` : "";
  return `<b>${most}${h.lives} Live${h.lives > 1 ? "s" : ""}</b>${h.lives_need_clear ? ` <span class="tag muted" title="Clear the song at its highest level">clear</span>` : ""}${h.song ? ` · ${esc(h.song)}${h.song_lv ? ` <span class="tag muted">Lv ${h.song_lv}</span>` : ""}` : ""}${claim}`;
}

function nextRank() {
  const rows = D.holomems.filter(h => h.lives != null)
    .sort((a, b) => a.lives - b.lives || b.points_next - a.points_next || a.rank - b.rank).slice(0, 10);
  $("#next").innerHTML = rows.length ? rows.map(h => `
    <div class="nr">${face(h)}
      <span class="nm">${esc(h.name)}</span>
      <span class="rk">Rank <span class="n">${h.rank}</span>→ ${h.rank + 1}</span>
      <span class="how">${how(h)}</span>
      <span class="tag" title="Holomem Board points">+${h.points_next} pts</span>
    </div>`).join("") : `<p class="ach-empty">${D.progress_known === false ? "Achievement progress not read yet: press Refresh." : "No holomem ranks up with Lives alone."}</p>`;
}

function units() {
  const rows = D.units.filter(u => u.next);
  $("#units").innerHTML = rows.length ? rows.map(u => `
    <div class="un"><span class="nm">${esc(u.name)}</span>
      <div class="pg-bar"><i style="width:${Math.min(100, Math.round(100 * u.sum / u.next))}%"></i></div>
      <span class="v"><span class="n">${u.sum}</span> / ${u.next}</span>
      <span class="v">${u.gems ? `<span class="tag muted" title="Gems">+${u.gems}</span>` : ""}</span></div>`).join("")
    : `<p class="ach-empty">Every unit holds its last reward.</p>`;
}

const barPct = h => h.next_exp == null ? 100 : Math.round(100 * (h.exp - h.rank_exp) / Math.max(1, h.next_exp - h.rank_exp));

function mix(h) {
  const pending = h.pending || {};
  const all = Object.values(pending).reduce((a, b) => a + b, 0) + h.blocked_exp || 1;
  return ACTIONS.filter(([k]) => pending[k]).map(([k]) => `<i style="width:${100 * pending[k] / all}%;background:${hue(k)}"></i>`).join("") +
    (h.blocked_exp ? `<i style="width:${100 * h.blocked_exp / all}%;background:var(--hatch)"></i>` : "");
}

function grid() {
  const by = {
    rank: (a, b) => b.rank - a.rank || a.order - b.order,
    name: (a, b) => a.name.localeCompare(b.name),
    near: (a, b) => (a.lives ?? 9999) - (b.lives ?? 9999) || (a.next_exp - a.exp) - (b.next_exp - b.exp) || a.order - b.order,
  }[sortKey];
  $("#grid").innerHTML = [...D.holomems].sort(by).map(h => `
    <button type="button" class="ht" data-id="${esc(h.id)}" aria-pressed="${h.id === sel}">
      ${h.claim ? `<span class="tag">${h.claim} to claim</span>` : ""}
      <span class="top">${face(h)}<span class="nm">${esc(h.name)}</span><span class="rk">Rank<span class="n">${h.rank}</span></span></span>
      <div class="pg-bar"><i style="width:${barPct(h)}%"></i></div>
      <span class="meta"><span>EXP ${h.exp} / ${h.next_exp ?? "—"}</span><span title="Highest rank the game's content allows today">max ${h.ceiling_rank}</span></span>
      <div class="mix">${mix(h)}</div>
    </button>`).join("");
}

function pips(a) {
  const note = { claim: " · to claim", blocked: " · not in the game yet", unknown: " · not known: Refresh" };
  return a.tiers.map(t => `<i class="${{ done: "d", claim: "c", blocked: "b" }[t.state] || ""}" title="${num(t.t)}${note[t.state] || ""}"></i>`).join("");
}

function detail() {
  const h = D.holomems.find(x => x.id === sel);
  if (!h) return;
  $("#dname").innerHTML = `<span class="det-h">${face(h)}<span>${esc(h.name)}</span></span>`;
  $("#dsub").innerHTML = `<span class="rk">Rank <span class="n">${h.rank}</span></span><span>EXP ${h.exp} / ${h.next_exp ?? "—"}</span>` +
    `<a class="btn small" href="/optimizer?goal=rating&amp;holomem=${encodeURIComponent(h.id)}">Find team</a>`;
  $("#detail").innerHTML = ACTIONS.map(([k, label]) => {
    const list = h.achievements.filter(a => a.action === k);
    if (!list.length) return "";
    return `<div class="grp"><h3><i style="background:${hue(k)}"></i>${esc(label)}</h3>${list.map(a => {
      const next = a.tiers.find(t => t.state === "open" || t.state === "blocked");
      const shown = next || a.tiers[a.tiers.length - 1];
      const claim = a.tiers.filter(t => t.state === "claim").length;
      const text = (a.text || a.id).replace("{0}", shown ? num(shown.t) : "");
      const dim = !next || next.state === "blocked";
      return `<div class="mr"><span class="t${dim ? " dim" : ""}">${esc(text)}</span><span class="pips">${pips(a)}</span>
        <span class="p"><span class="n">${a.progress == null ? "—" : num(a.progress)}</span>${next ? ` / ${num(next.t)}` : ""}</span>
        <span class="e">${claim ? `<span class="tag">Claim</span>` : next && next.state === "open" ? `<span class="tag muted">+${next.exp}</span>` : ""}</span></div>`;
    }).join("")}</div>`;
  }).join("");
}

function legend() {
  $("#legend").innerHTML = ACTIONS.slice(0, 6).map(([k, l]) => `<span><i style="background:${hue(k)}"></i>${esc(l)}</span>`).join("") +
    `<span><i style="background:var(--hatch)"></i>Not in the game yet</span>`;
}

$("#grid").addEventListener("click", e => {
  const t = e.target.closest(".ht");
  if (!t) return;
  sel = t.dataset.id;
  grid(); detail();
});
$("#sort").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  sortKey = b.dataset.k;
  for (const x of e.currentTarget.children) x.setAttribute("aria-pressed", String(x === b));
  grid();
});

const read = () => fetch("/api/achievements").then(r => r.json());
// the account was read again outside this page (hb-shell.js): in place, on the holomem and the order chosen
document.addEventListener?.("hb:data", e => {
  if (!D) return;
  e.preventDefault();
  read().then(d => {
    if (!d.available) throw new Error(d.reason);
    D = d;
    head(); nextRank(); units(); grid(); detail();
  }).catch(() => window.HBShell.again());
});
read().then(d => {
  if (!d.available) {
    $("#achmeta").innerHTML = `<span>${esc(d.reason || d.error || "Not available")}</span>`;
    $("#achbody").hidden = true;
    return;
  }
  D = d;
  const first = d.holomems.filter(h => h.lives != null).sort((a, b) => a.lives - b.lives)[0] || d.holomems[0];
  sel = first ? first.id : null;
  head(); nextRank(); units(); legend(); grid(); detail();
}).catch(err => {
  $("#achmeta").innerHTML = `<span>${esc(String(err))}</span>`;
  $("#achbody").hidden = true;
});
