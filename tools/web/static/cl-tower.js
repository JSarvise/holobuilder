// Challenge Live page: the tower. An eight-sided building whose every storey is one stage, its
// walls the stage's own song jackets, each storey turned a little from the one under it. Climbing
// moves and turns the whole building with ONE transform (the compositor's work), and only the
// storeys near the eye are in the document, so thirty stages or four hundred cost the same.
//
// The stage at the eye line is the chosen one: wheel, drag, keys, a click on a storey, typed digits
// and the map beside it all move the same position. For a screen reader it is one vertical slider.
import { around, clamp, drawn, nextStage, takeOff } from "/cl-math.js";
import { esc, fmt } from "/opt-util.js";

const SIDES = 8, TWIST = 11;          // degrees from one storey to the next
const BELOW = 6, ABOVE = 7, NEAR = 14;  // storeys drawn around the eye, and the longest flight
const PERSPECTIVE = 1500;
const still = matchMedia("(prefers-reduced-motion: reduce)");

export function mountTower(root, { onStage, onGoal }) {
  root.innerHTML = `
    <div class="cl-map" data-map title="Jump"><canvas></canvas><i class="cl-map-eye"></i><b class="cl-map-n n" hidden></b></div>
    <div class="cl-view" tabindex="0" role="slider" aria-orientation="vertical" aria-label="Stage">
      <i class="cl-probe" aria-hidden="true"></i>
      <i class="cl-sky" aria-hidden="true"></i>
      <div class="cl-cam" aria-hidden="true"><div class="cl-body"></div></div>
      <i class="cl-shade" aria-hidden="true"></i>
      <div class="cl-plates" aria-hidden="true"></div>
    </div>`;
  const $ = s => root.querySelector(s);
  const view = $(".cl-view"), body = $(".cl-body"), plates = $(".cl-plates"), sky = $(".cl-sky");
  const probe = $(".cl-probe");   // a wall's size and the eye line, laid out by the stylesheet
  const map = $(".cl-map"), canvas = $("canvas"), eye = $(".cl-map-eye"), tip = $(".cl-map-n");

  let stages = [], cleared = null, goal = null, from = null, next = null;
  let way = null;                                   // stage number -> {play, text, cls}, the route drawn on it
  let p = 0, to = 0, v = 0, raf = 0, last = 0, focus = -1, told = -1, wheelT = 0;
  let h = 100, pitch = 100;                         // a storey's height, and as it is seen at the front
  const live = new Map();                           // index -> {storey, plate}

  /* -------------------------------------------------------------- drawing */
  function state(s) {
    const c = [];
    if (s.must_play) c.push("must");
    if (cleared != null && s.number <= cleared) c.push("done");
    else if (next && s.number === next.number) c.push("next");
    else if (goal != null && s.number >= from && s.number <= goal) c.push("leg");
    if (s.number === goal) c.push("goal");
    const w = way && way.get(s.number);
    if (w) c.push(w.play ? "r-play" : "r-skip", w.cls);
    return c.join(" ");
  }
  function storey(i) {
    const s = stages[i], el = document.createElement("div");
    el.className = `cl-st ${state(s)}`;
    el.style.transform = `translateY(${-i * h}px) rotateY(${i * TWIST}deg)`;
    const art = s.songs.length ? s.songs : [null];
    let faces = "";
    for (let k = 0; k < SIDES; k++) {
      const id = art[k % art.length];
      // the walls turned away are asked for last
      const turned = Math.abs(around(k * 360 / SIDES + (i - p) * TWIST, 0, 360)) > 70;
      faces += `<div class="cl-face" style="--k:${k}">${id ? `<img src="/jacket/${encodeURIComponent(id)}?w=160" alt="" draggable="false" decoding="async"${turned ? ` fetchpriority="low"` : ""}>` : ""}<i></i></div>`;
    }
    el.innerHTML = `${faces}<i class="cl-slab"></i>${i === stages.length - 1 ? roof() : ""}${i === 0 ? `<i class="cl-ground"></i>` : ""}`;
    return el;
  }
  const roof = () => `<i class="cl-slab top"></i>` + Array.from({ length: SIDES }, (_, k) => `<i class="cl-roof" style="--k:${k}"></i>`).join("");
  const ico = path => `<i class="ico" style="--ico:url(/ui/${path})"></i>`;
  function plate(i) {
    const s = stages[i], el = document.createElement("div");
    const r = s.rewards && s.rewards[0];
    el.className = `cl-pl ${state(s)}${i === focus ? " on" : ""}`;
    el.style.transform = `translateY(${-i * pitch}px)`;
    el.innerHTML = `<span class="cl-pl-l"><b class="n">${s.number}</b></span>
      <span class="cl-pl-r">${r && r.icon ? `<img src="${esc(r.icon)}" alt="" draggable="false" decoding="async" fetchpriority="high" onerror="this.remove()"><b class="n">${esc(window.HBFmt.compact(r.quantity))}</b>` : ""}</span>
      <i class="cl-pl-w"></i><b class="cl-pl-c n"></b><span class="cl-pl-next">Next</span><span class="cl-pl-goal">${ico("nav/ui_999_ico_map_marker.png")}</span>`;
    step(el, s);
    return el;
  }
  // the route at a stage: what the play there is worth, and the line up to the next one
  function step(el, s) {
    const w = way && way.get(s.number), up = way && way.get(s.number + 1);
    el.querySelector(".cl-pl-c").textContent = w ? w.text : "";
    el.querySelector(".cl-pl-w").className = `cl-pl-w${w && up ? (w.play && up.play ? " on" : " over") : ""}`;
  }
  function draw() {
    const n = stages.length;
    if (!n) return;
    const [lo, hi] = drawn(p, n, BELOW, ABOVE);
    for (const [i, it] of live) if (i < lo || i > hi) { it.storey.remove(); it.plate.remove(); live.delete(i); }
    // from the eye outwards: the walls in sight are asked for before the ones beyond the edges
    const mid = clamp(Math.round(p), lo, hi);
    for (let k = 0; k <= 2 * (hi - lo); k++) {
      const i = mid + (k % 2 ? -(k + 1) / 2 : k / 2);
      if (i < lo || i > hi || live.has(i)) continue;
      const it = { storey: storey(i), plate: plate(i) };
      // bottom to top in the document whatever the order they come in: pieces that touch are painted by it
      const over = [...live.keys()].filter(x => x > i), above = over.length ? live.get(Math.min(...over)) : null;
      live.set(i, it); body.insertBefore(it.storey, above && above.storey); plates.insertBefore(it.plate, above && above.plate);
    }
    body.style.transform = `translateY(${p * h}px) rotateY(${-p * TWIST}deg)`;
    plates.style.transform = `translateY(${p * pitch}px)`;
    sky.style.transform = `translateY(${(p * 7) % 480}px)`;
    eye.style.transform = `translateY(${mapY(p)}px)`;
    const f = clamp(Math.round(p), 0, n - 1);
    if (f !== focus) {
      const was = live.get(focus); if (was) was.plate.classList.remove("on");
      focus = f;
      const now = live.get(f); if (now) now.plate.classList.add("on");
    }
  }
  function say(i) {
    const s = stages[i];
    const w = way && way.get(s.number);
    const bits = [`Stage ${s.number}`, w ? (w.play ? `play it, ${w.text}` : "skipped") : "", s.must_play ? "must be played" : "", cleared != null && s.number <= cleared ? "cleared" : next && next.number === s.number ? "next" : "",
      s.number === goal ? "goal" : "", `target ${fmt(s.clear_score)}`];
    view.setAttribute("aria-valuenow", s.number);
    view.setAttribute("aria-valuetext", bits.filter(Boolean).join(", "));
  }

  /* -------------------------------------------------------------- the map: the whole tower at once */
  const mapY = i => { const H = map.clientHeight - 16; return 8 + H - (i + .5) / Math.max(1, stages.length) * H; };
  function paintMap() {
    const w = map.clientWidth, H = map.clientHeight, dpr = devicePixelRatio || 1;
    if (!w || !stages.length) return;
    canvas.width = w * dpr; canvas.height = H * dpr;
    const x = canvas.getContext("2d"), css = getComputedStyle(root), n = stages.length;
    x.scale(dpr, dpr);
    const step = (H - 16) / n, bar = Math.max(.8, step - Math.min(2, step * .3));
    const rainbow = x.createLinearGradient(0, 0, w, 0);
    css.getPropertyValue("--cl-rainbow-stops").split(",").forEach((c, k, a) => rainbow.addColorStop(k / (a.length - 1), c.trim()));
    stages.forEach((s, i) => {
      const done = cleared != null && s.number <= cleared, leg = goal != null && s.number >= from && s.number <= goal;
      const at = way && way.get(s.number), len = at && !at.play ? w * .2 : s.must_play ? w : w * .55;
      x.globalAlpha = done ? 1 : leg ? .85 : .34;
      x.fillStyle = s.must_play ? rainbow : leg ? css.getPropertyValue("--sky") : done ? "#fff" : css.getPropertyValue("--ink-3");
      x.fillRect((w - len) / 2, mapY(i) - bar / 2, len, bar);
    });
  }

  /* -------------------------------------------------------------- motion */
  function frame(t) {
    const dt = Math.min(.032, (t - last) / 1000 || .016); last = t;
    v += ((to - p) * 150 - v * 24.5) * dt;          // critically damped: it arrives, it does not bounce
    p += v * dt;
    if (Math.abs(to - p) < .002 && Math.abs(v) < .01) { p = to; v = 0; raf = 0; draw(); return; }
    draw();
    raf = requestAnimationFrame(frame);
  }
  function fly() {
    if (still.matches) { p = to; v = 0; draw(); return; }
    if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); }
  }
  function halt() { cancelAnimationFrame(raf); raf = 0; }
  const tell = () => { const i = clamp(Math.round(to), 0, stages.length - 1); if (i !== told) { told = i; say(i); onStage(stages[i]); } };
  /** Climb to stage index `i`. `now`: without the flight. */
  function go(i, { now = false } = {}) {
    if (!stages.length) return;
    to = clamp(Math.round(i), 0, stages.length - 1);
    if (now) { halt(); p = to; v = 0; draw(); } else { p = takeOff(p, to, NEAR); fly(); }
    tell();
  }
  const top = () => stages.length - 1;
  const mustFrom = dir => {
    for (let i = Math.round(to) + dir; i >= 0 && i <= top(); i += dir) if (stages[i].must_play) return i;
    return dir > 0 ? top() : 0;
  };

  /* -------------------------------------------------------------- input */
  // at either end the wheel is the page's again
  view.addEventListener("wheel", e => {
    if (e.ctrlKey || !stages.length) return;
    const d = -e.deltaY * (e.deltaMode === 1 ? 33 : 1) / 110;
    const want = clamp(to + d, 0, top());
    if (want === to && Math.abs(p - to) < .01) return;
    e.preventDefault();
    to = want; fly();
    clearTimeout(wheelT);
    wheelT = setTimeout(() => go(to), 130);
  }, { passive: false });

  let drag = null;
  view.addEventListener("pointerdown", e => {
    if (e.button) return;
    halt(); drag = { y: e.clientY, p, t: e.timeStamp, ly: e.clientY, vy: 0, moved: false };
    view.setPointerCapture(e.pointerId);
  });
  view.addEventListener("pointermove", e => {
    if (!drag) return;
    const dy = e.clientY - drag.y;
    if (Math.abs(dy) > 5) { drag.moved = true; view.classList.add("grab"); }
    if (!drag.moved) return;
    const dt = Math.max(1, e.timeStamp - drag.t);
    drag.vy = .7 * drag.vy + .3 * (e.clientY - drag.ly) / dt; drag.ly = e.clientY; drag.t = e.timeStamp;
    p = to = clamp(drag.p + dy / pitch, -.4, top() + .4); v = 0; draw();
  });
  const drop = e => {
    if (!drag) return;
    const d = drag; drag = null; view.classList.remove("grab");
    if (d.moved) { v = e.timeStamp - d.t < 60 ? d.vy * 1000 / pitch : 0; go(p + v * .22); return; }
    // a click on a storey climbs to it
    const r = view.getBoundingClientRect();
    go(p + (r.top + eyeY() - e.clientY) / pitch);
  };
  view.addEventListener("pointerup", drop);
  view.addEventListener("pointercancel", drop);
  view.addEventListener("dblclick", () => onGoal(stages[Math.round(to)]));

  let typed = "", typedT = 0;
  view.addEventListener("keydown", e => {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    const K = { ArrowUp: () => go(to + 1), ArrowRight: () => go(to + 1), ArrowDown: () => go(to - 1), ArrowLeft: () => go(to - 1),
      PageUp: () => go(mustFrom(1)), PageDown: () => go(mustFrom(-1)), Home: () => go(0), End: () => go(top()),
      Enter: () => onGoal(stages[Math.round(to)]) }[e.key];
    if (K) { e.preventDefault(); K(); return; }
    if (/^\d$/.test(e.key)) {
      // a number typed on the tower is a stage: the digits typed in a row
      clearTimeout(typedT); typed += e.key;
      const i = stages.findIndex(s => s.number === +typed);
      if (i >= 0) go(i); else if (!stages.some(s => String(s.number).startsWith(typed))) typed = "";
      typedT = setTimeout(() => { typed = ""; }, 900);
    }
  });

  let onMap = false;
  const atMap = e => { const r = map.getBoundingClientRect(), H = r.height - 16;
    return clamp(Math.floor((1 - (e.clientY - r.top - 8) / H) * stages.length), 0, top()); };
  const hint = e => { const i = atMap(e); tip.hidden = false; tip.textContent = stages[i].number; tip.style.transform = `translateY(${mapY(i)}px)`; return i; };
  map.addEventListener("pointerdown", e => { if (!stages.length) return; onMap = true; map.setPointerCapture(e.pointerId); go(hint(e)); });
  map.addEventListener("pointermove", e => {
    if (!stages.length) return;
    const i = hint(e);
    // following the pointer: the tower keeps up, the stage beside it is told when it is let go
    if (onMap && i !== to) { to = i; p = takeOff(p, to, NEAR); fly(); }
  });
  map.addEventListener("pointerup", () => { if (onMap) { onMap = false; tell(); } });
  map.addEventListener("pointercancel", () => { onMap = false; tell(); });
  map.addEventListener("pointerleave", () => { tip.hidden = true; });

  /* -------------------------------------------------------------- size */
  const eyeY = () => probe.offsetTop;
  function measure() {
    h = probe.offsetHeight || 100;
    const apothem = (probe.offsetWidth || 90) / (2 * Math.tan(Math.PI / SIDES));
    pitch = h * PERSPECTIVE / (PERSPECTIVE - apothem);
    plates.style.setProperty("--pitch", `${pitch.toFixed(2)}px`);
    for (const it of live.values()) { it.storey.remove(); it.plate.remove(); }
    live.clear();
    draw(); paintMap();
  }
  const sized = new ResizeObserver(measure);
  sized.observe(view); sized.observe(probe);
  still.addEventListener("change", () => { if (still.matches) { halt(); p = to; v = 0; draw(); } });

  function restate() {
    next = nextStage(stages, cleared ?? 0);
    for (const [i, it] of live) {
      it.storey.className = `cl-st ${state(stages[i])}`;
      it.plate.className = `cl-pl ${state(stages[i])}${i === focus ? " on" : ""}`;
      step(it.plate, stages[i]);
    }
    paintMap();
    if (told >= 0) say(told);
  }
  return {
    /** Draw a route on the tower: `Map` of stage number to `{play, text, cls}`; null takes it off. */
    route(steps) {
      if (!steps && !way) return;
      way = steps;
      view.classList.toggle("way", !!way);
      restate();
    },
    /** Another tower: its stages, the progress and the stage to open on. */
    load(tower, progress, number) {
      halt();
      for (const it of live.values()) { it.storey.remove(); it.plate.remove(); }
      live.clear();
      stages = tower.stages; cleared = progress.cleared; goal = progress.goal; from = progress.from;
      focus = told = -1; v = 0;
      view.setAttribute("aria-valuemin", stages[0].number);
      view.setAttribute("aria-valuemax", stages[top()].number);
      restate(); measure();
      const i = stages.findIndex(s => s.number === number);
      go(i < 0 ? 0 : i, { now: true });
    },
    progress(now) { cleared = now.cleared; goal = now.goal; from = now.from; restate(); },
    climb(number) { const i = stages.findIndex(s => s.number === number); if (i >= 0) go(i); },
    focus: () => view.focus({ preventScroll: true }),
  };
}
