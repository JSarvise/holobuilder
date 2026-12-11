// More options' card pickers with the cards' art.
//   Must include / Ban: a list under the field, each row the card's square icon, its name and
//     "holomem · rarity · outfit"; every word typed filters it (holomem, card or outfit).
//   Leader → Outfit: the type-to-search list (hb-combo) draws each outfit's square icon, the one
//     the game's outfit selector shows (/cardart/outfit); an outfit without one shows the card's
//     portrait instead.
// Every image loads lazily: only the rows on screen are fetched, and only once a list opens.
import { esc } from "/opt-util.js";

// The lists' styles travel with the module: every page that draws the options sheet gets the same
// ones, whether or not its HTML links the sheet.
if (!document.querySelector('link[href="/opt-pickers.css"]')) {
  const css = document.createElement("link");
  css.rel = "stylesheet"; css.href = "/opt-pickers.css";
  document.head.appendChild(css);
}

export const icon = (id, w = 96) => `/cardart/thumb/${encodeURIComponent(id)}?w=${w}`;
export const outfitIcon = (id, w = 128) => `/cardart/outfit/${encodeURIComponent(id)}?w=${w}`;
export const portrait = (id, w = 128) => `/cardart/vert/${encodeURIComponent(id)}?w=${w}`;
const img = (src, cls, w, h) => `<img class="${cls}" src="${src}" alt="" width="${w}" height="${h}" loading="lazy" decoding="async" onerror="this.onerror=null;this.style.visibility='hidden'">`;
const titleOf = c => c.title || c.costume_name || c.id;
const words = q => q.toLowerCase().split(/\s+/).filter(Boolean);
const hay = c => `${c.member} ${c.title || ""} ${c.costume_name || ""}`.toLowerCase();
const sub = c => `${c.member} · ${c.rarity}★${c.costume_name && c.costume_name !== c.title ? ` · ${c.costume_name}` : ""}${c.owned ? "" : " · not owned"}`;

/* ------------------------------------------------------------------ the pins */
/** Turns one pin box's input (drawn by the page) into a listbox under it. `cards`: the cards it
 *  may offer (the account's first), `taken`: ids already pinned, `add(id)`: pins one. */
export function pins(box, { cards, taken, add }) {
  const input = box.querySelector("input");
  if (!input) return;
  box.classList.add("pk-pins");
  input.removeAttribute("list");
  input.setAttribute("role", "combobox"); input.setAttribute("aria-expanded", "false"); input.setAttribute("aria-autocomplete", "list");
  input.autocomplete = "off";
  const list = document.createElement("ul");
  list.className = "pk-list"; list.setAttribute("role", "listbox"); list.setAttribute("popover", "manual");
  list.id = `pk-${box.id || Math.random().toString(36).slice(2)}`;
  input.setAttribute("aria-controls", list.id);
  (box.closest("dialog") || document.body).appendChild(list);
  let shown = [], active = 0;
  const place = () => {
    const r = input.getBoundingClientRect(), below = innerHeight - r.bottom - 12, up = below < 260 && r.top > below;
    Object.assign(list.style, { left: r.left + "px", width: Math.max(r.width, 360) + "px", maxHeight: Math.min(380, up ? r.top - 12 : below) + "px",
      top: up ? "" : r.bottom + 4 + "px", bottom: up ? innerHeight - r.top + 4 + "px" : "" });
  };
  const draw = () => {
    const w = words(input.value);
    shown = cards.filter(c => !taken.has(c.id) && w.every(x => hay(c).includes(x))).slice(0, 80);
    if (active >= shown.length) active = 0;
    list.innerHTML = shown.map((c, k) => `<li role="option" id="${list.id}-${k}" data-k="${k}" aria-selected="${k === active}" class="${k === active ? "on" : ""}${c.owned ? "" : " un"}">
      ${img(icon(c.id), "pk-li", 40, 40)}<span><b>${esc(titleOf(c))}</b><small>${esc(sub(c))}</small></span></li>`).join("")
      || `<li class="pk-none" role="presentation">No card matches “${esc(input.value)}”</li>`;
    input.setAttribute("aria-activedescendant", shown.length ? `${list.id}-${active}` : "");
    list.querySelector("li.on")?.scrollIntoView({ block: "nearest" });
  };
  const open = () => { if (!list.matches(":popover-open")) list.showPopover(); input.setAttribute("aria-expanded", "true"); place(); draw(); };
  const close = () => { if (list.matches(":popover-open")) list.hidePopover(); input.setAttribute("aria-expanded", "false"); };
  input.addEventListener("focus", open);
  input.addEventListener("input", () => { active = 0; open(); });
  input.addEventListener("blur", () => setTimeout(close, 120));
  input.addEventListener("keydown", e => {
    // with the list closed the keys choose nothing: the arrows open it
    if (!list.matches(":popover-open")) { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); open(); } return; }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); active = (active + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % Math.max(1, shown.length); draw(); }
    else if (e.key === "Enter" && shown[active]) { e.preventDefault(); close(); add(shown[active].id); }
    else if (e.key === "Escape" && list.matches(":popover-open")) { e.preventDefault(); e.stopPropagation(); close(); }
  });
  // the list picks; the page's own `change` handler (a datalist label → a card) would clear
  // half-typed text on blur
  input.addEventListener("change", e => e.stopImmediatePropagation(), true);
  list.addEventListener("mousedown", e => e.preventDefault());
  list.addEventListener("click", e => { const li = e.target.closest("li[data-k]"); if (li) { close(); add(shown[+li.dataset.k].id); } });
  // the page redraws the box on every pin: its list goes with the input it belonged to
  new MutationObserver((_, obs) => { if (!input.isConnected) { list.remove(); obs.disconnect(); } }).observe(box, { childList: true });
}

/* ------------------------------------------------------------------ the leader's outfit */
/** After the page filled the Outfit select: each option's square outfit icon, its portrait as
 *  the fallback, and the card's name under it (read by hb-combo's list). "The best outfit she
 *  has" shows the holomem's round icon. */
export function outfits(select, cardOf) {
  select.dataset.imgShape = "square";
  const opts = [...select.options];
  const first = opts.find(o => o.value), chr = first ? "chr-" + first.value.split("-")[1] : "";
  for (const o of opts) {
    if (o.value) {
      o.dataset.img = outfitIcon(o.value);
      o.dataset.imgAlt = portrait(o.value);
      o.dataset.sub = (cardOf(o.value) || {}).title || "";
    } else if (chr) {
      o.dataset.img = `/chricon/${encodeURIComponent(chr)}`;
      o.dataset.sub = "chosen per team";
    }
  }
}
