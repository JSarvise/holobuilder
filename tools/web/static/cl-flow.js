// Challenge Live page: the stage's songs as a ring of covers in light perspective, the one in front
// being the song shown. Drag, wheel sideways, arrows and a click turn it; one spring moves it and
// stops. The ring closes on itself from three covers up, so both sides are always filled.
import { around, clamp } from "/cl-math.js";
import { esc } from "/opt-util.js";

const still = matchMedia("(prefers-reduced-motion: reduce)");

/** `root`: the box to draw in. `onSong(id)`: the song in front changed. */
export function mountFlow(root, { onSong }) {
  root.tabIndex = 0;
  root.setAttribute("role", "listbox");
  root.setAttribute("aria-orientation", "horizontal");
  root.setAttribute("aria-label", "Songs of this stage");
  let ids = [], items = [], at = 0, to = 0, v = 0, raf = 0, last = 0, told = "";
  const ring = () => ids.length > 2;
  const front = () => ((Math.round(to) % ids.length) + ids.length) % ids.length;

  function draw() {
    const n = ids.length, w = root.clientWidth, size = items[0] ? items[0].offsetWidth : 0;
    const reach = Math.min(ring() ? n / 2 : n, 2.7);
    // how far the first side cover stands, and how much closer the next ones pack
    const first = Math.min(size * .86, w / 2 - size * .42), more = Math.min(size * .5, Math.max(0, (w / 2 - first - size * .36)));
    items.forEach((el, i) => {
      const d = ring() ? around(i, at, n) : i - at, a = Math.abs(d), side = Math.sign(d), near = Math.min(a, 1);
      const x = side * (near * first + Math.max(0, a - 1) * more);
      el.style.transform = `translate3d(${x.toFixed(2)}px,0,${(-near * size * .62 - Math.max(0, a - 1) * size * .3).toFixed(2)}px) rotateY(${(-side * near * 52).toFixed(2)}deg)`;
      el.style.opacity = clamp((reach - a) / .3 + (ring() ? 0 : 1), 0, 1).toFixed(3);
      el.style.zIndex = 100 - Math.round(a * 10);
      el.style.visibility = ring() && a >= reach ? "hidden" : "";
    });
  }
  function tell() {
    const i = front(), id = ids[i];
    items.forEach((el, k) => el.setAttribute("aria-selected", k === i));
    root.setAttribute("aria-activedescendant", items[i].id);
    if (id !== told) { told = id; onSong(id); }
  }
  function frame(t) {
    const dt = Math.min(.032, (t - last) / 1000 || .016); last = t;
    v += ((to - at) * 130 - v * 22.8) * dt; at += v * dt;
    if (Math.abs(to - at) < .002 && Math.abs(v) < .01) {
      at = to = ring() ? front() : to; v = 0; raf = 0; draw(); return;
    }
    draw(); raf = requestAnimationFrame(frame);
  }
  function turn(x) {
    if (ids.length < 2) return;
    to = ring() ? Math.round(x) : clamp(Math.round(x), 0, ids.length - 1);
    if (still.matches) { at = to = ring() ? front() : to; v = 0; draw(); }
    else if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); }
    tell();
  }

  let drag = null;
  root.addEventListener("pointerdown", e => {
    if (e.button || !ids.length) return;
    cancelAnimationFrame(raf); raf = 0;
    drag = { x: e.clientX, at, lx: e.clientX, t: e.timeStamp, vx: 0, moved: false, hit: e.target.closest(".cl-cover") };
    root.setPointerCapture(e.pointerId);
  });
  root.addEventListener("pointermove", e => {
    if (!drag) return;
    const dx = e.clientX - drag.x;
    if (Math.abs(dx) > 5) { drag.moved = true; root.classList.add("grab"); }
    if (!drag.moved || ids.length < 2) return;
    drag.vx = .7 * drag.vx + .3 * (e.clientX - drag.lx) / Math.max(1, e.timeStamp - drag.t);
    drag.lx = e.clientX; drag.t = e.timeStamp;
    const unit = (items[0].offsetWidth || 200) * .9;
    at = to = ring() ? drag.at - dx / unit : clamp(drag.at - dx / unit, -.3, ids.length - .7);
    v = 0; draw();
  });
  const drop = e => {
    if (!drag) return;
    const d = drag; drag = null; root.classList.remove("grab");
    if (d.moved) { turn(at - (e.timeStamp - d.t < 60 ? d.vx * .9 : 0)); return; }
    const i = items.indexOf(d.hit);
    if (i >= 0) turn(at + (ring() ? around(i, at, ids.length) : i - at)); else turn(to);
  };
  root.addEventListener("pointerup", drop);
  root.addEventListener("pointercancel", drop);
  let side = 0;
  root.addEventListener("wheel", e => {
    // only a sideways wheel: an ordinary one scrolls the page
    if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
    e.preventDefault(); side += e.deltaX;
    if (Math.abs(side) > 60) { turn(to + Math.sign(side)); side = 0; }
  }, { passive: false });
  root.addEventListener("keydown", e => {
    const K = { ArrowRight: () => turn(to + 1), ArrowLeft: () => turn(to - 1), Home: () => turn(0), End: () => turn(ids.length - 1) }[e.key];
    if (K && !e.ctrlKey && !e.altKey && !e.metaKey) { e.preventDefault(); K(); }
  });
  new ResizeObserver(() => { if (items.length) draw(); }).observe(root);

  return {
    /** The covers of `list` (served songs), with `id` in front. */
    load(list, id) {
      cancelAnimationFrame(raf); raf = 0; v = 0; told = "";
      ids = list.map(s => s.music_id);
      root.innerHTML = list.map((s, i) => `<div class="cl-cover" id="cl-cover-${i}" role="option" aria-selected="false" aria-label="${esc(`${s.title}, ${s.singer}`)}">
        <span>${esc(s.title)}</span><img src="${esc(s.jacket)}" alt="" draggable="false" decoding="async" fetchpriority="high" onerror="this.remove()"></div>`).join("");
      items = [...root.querySelectorAll(".cl-cover")];
      at = to = Math.max(0, ids.indexOf(id));
      if (items.length) { draw(); tell(); }
    },
    turn: by => turn(to + by),
  };
}
