// Card filters shared by the Collection page and the Holomem Board's Connect picker: the
// card type (its main stat), the Connect shape glyph, toggle-chip groups and the row of
// active filters. Markup only; each page keeps its own state and wiring.
//
//   chipGroup({ key, label, opts: [{ v, html, n, title }], sel: Set })  -> HTML
//     buttons are `.hbf-chip[data-f=key][data-v=v][aria-pressed]`; `n` prints a count
//   activeRow([{ f, v, text }])  -> HTML; each chip `.hbf-act[data-f][data-v]` removes one
//   toggle(set, v)  -> adds or removes v

const QUOTE = String.fromCharCode(34);
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", [QUOTE]: "&quot;" };
const ESC_RE = new RegExp("[&<>" + QUOTE + "]", "g");
export const esc = s => String(s ?? "").replace(ESC_RE, c => ESC[c]);

// The stat trio in the game's colours (hb.css --st-pf / --st-te / --st-se).
export const STATS3 = [["performance", "Performance", "pf"], ["technique", "Technique", "te"], ["sense", "Sense", "se"]];
export const STAT_LABEL = Object.fromEntries(STATS3.map(([k, l]) => [k, l]));

// A card's type: the stat it is strongest in. Every card in the catalogue has one clear
// leader (at least 25 % above the second), so there is no tie to break.
export function mainStat(card) {
  const s = (card && card.stats) || null;
  if (!s) return null;
  let best = null;
  for (const [k] of STATS3) if (s[k] != null && (best === null || s[k] > s[best])) best = k;
  return best;
}

// The game's own stat icon (dumps/ui_official/stat/, extracted by the refresh), tinted in
// the stat's colour. Until all three load, the mark is the stat's initial on a disc of its
// colour: one probe per stat at startup flips a class on <html>, so no tile requests a
// missing file.
const statIcon = k => `/ui/stat/ui_999_ico_${k}.png`;
if (typeof document !== "undefined" && typeof Image !== "undefined") {
  let left = STATS3.length;
  for (const [k] of STATS3) {
    const im = new Image();
    im.onload = () => { if (--left === 0) document.documentElement.classList.add("hb-sticons"); };
    im.src = statIcon(k);
  }
}
export const statMark = k => {
  const s = STATS3.find(x => x[0] === k);
  return s ? `<i class="stico st-${s[2]}" style="--ico:url(${statIcon(k)})" aria-hidden="true">${s[1][0]}</i>` : "";
};

// The board branches a Connect range can reach, in the board's own colours (hbf-dot br-*).
export const REACH = [["R", "Leader"], ["B", "Member"], ["G", "Overall"], ["Y", "Song"]];

// The nodes a Connect range covers from a socket, by branch: {R, B, G, Y, all}. `at` maps a
// cell "x,y" to the branch of the node there (sockets left out), `pos` is the socket's cell
// and `cells` the range's offsets from it. Board geometry only: no score.
export function reachFrom(at, pos, cells) {
  const out = { R: 0, B: 0, G: 0, Y: 0, all: 0 };
  if (!at || !pos) return out;
  for (const [dx, dy] of cells || []) {
    const b = at.get(`${pos[0] + dx},${pos[1] + dy}`);
    if (b && out[b] != null) { out[b]++; out.all++; }
  }
  return out;
}

// The order the Connect shapes are listed in: fewest cells first, then by name.
export const byShape = cellsOf => (a, b) => (cellsOf(a) || []).length - (cellsOf(b) || []).length || a.localeCompare(b);

// A Connect range as the game draws it: the socket (white) and each boosted cell.
export function shapeSVG(cells, cls = "hbf-shape") {
  const all = [[0, 0], ...(cells || [])];
  const xs = all.map(c => c[0]), ys = all.map(c => c[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys), w = Math.max(...xs) - x0 + 1, h = Math.max(...ys) - y0 + 1;
  const sq = ([x, y], c) => `<rect class="${c}" x="${x - x0 + 0.1}" y="${y - y0 + 0.1}" width=".8" height=".8" rx=".2"/>`;
  return `<svg class="${cls}" viewBox="0 0 ${w} ${h}" aria-hidden="true">${(cells || []).map(c => sq(c, "c")).join("")}${sq([0, 0], "s")}</svg>`;
}

export function chipGroup({ key, label, opts, sel, cls = "" }) {
  if (!opts || !opts.length) return "";
  const chips = opts.map(o => `<button type="button" class="hbf-chip${o.n === 0 ? " zero" : ""}" data-f="${esc(key)}" data-v="${esc(o.v)}" aria-pressed="${sel && sel.has(o.v) ? "true" : "false"}"${
    o.title ? ` title="${esc(o.title)}"` : ""}>${o.html}${o.n != null ? `<small>${o.n}</small>` : ""}</button>`).join("");
  return `<div class="hbf-g${cls ? " " + cls : ""}">${label ? `<p>${esc(label)}</p>` : ""}<div class="hbf-chips">${chips}</div></div>`;
}

export function activeRow(items, clearLabel = "Clear all") {
  if (!items.length) return "";
  return items.map(i => `<button type="button" class="hbf-act" data-f="${esc(i.f)}" data-v="${esc(i.v)}" title="Remove">${i.text}<i class="ico" style="--ico:url(/ui/nav/ui_999_ico_cancel.png)" aria-hidden="true"></i></button>`).join("")
    + `<button type="button" class="hbf-clear" data-clear>${esc(clearLabel)}</button>`;
}

export function toggle(set, v) { if (set.has(v)) set.delete(v); else set.add(v); return set; }
