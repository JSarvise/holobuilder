// Challenge Live page: the stretch to plan, from a stage to a stage. Two figures to type or step, and
// under them the stages themselves as bars, each as high as its target score, with a frame whose two
// ends are dragged. The same bars show how far a search has got and, after it, what each play is worth.
import { clamp, stripOf } from "/cl-math.js";
import { fmt } from "/opt-util.js";

const GRAB = 14;                      // px around an end of the frame that take it
const LABEL = 25, TEXT = 33;          // px a bar needs for its number, and for what it is worth

/** `onEnds({from, to})`: the player moved an end, the other one with it if it was in the way.
 *  `onStage(number)`: they chose a stage inside a planned stretch. `onPlan()`: Enter on a figure. */
export function mountRange(root, { onEnds, onStage, onPlan }) {
  root.innerHTML = `<div class="cl-ends">
      ${[["from", "From"], ["to", "To"]].map(([k, t]) => `<div class="cl-end"><label for="r-${k}">${t}</label>
        <div><button type="button" data-step="${k}" data-by="-1" aria-label="${t} one stage lower">−</button><input class="n" id="r-${k}" type="number" inputmode="numeric"><button type="button" data-step="${k}" data-by="1" aria-label="${t} one stage higher">+</button></div>
        <button type="button" class="cl-link" data-quick="${k}" hidden></button></div>`).join(`<i class="ico" style="--ico:url(/ui/nav/ui_999_ico_arrow.png)" aria-hidden="true"></i>`)}
      <div class="cl-goes" id="goes"></div></div>
    <div class="cl-strip"><div class="cl-rb"></div><i class="cl-span" aria-hidden="true"><b></b><b></b></i></div>`;
  const $ = s => root.querySelector(s), box = $(".cl-strip"), bars = $(".cl-rb"), span = $(".cl-span");
  let V = null, win = [0, 0], drawn = "", drag = null;
  const index = n => V.stages.findIndex(s => s.number === n);
  const num = i => V.stages[i].number;

  function ends(from, to, moved) {
    const top = V.stages.length - 1;
    from = clamp(from, 0, top); to = clamp(to, 0, top);
    if (from > to) { if (moved === "from") to = from; else from = to; }
    onEnds({ from: num(from), to: num(to) });
  }
  const move = (end, i) => ends(end === "from" ? i : index(V.from), end === "to" ? i : index(V.to), end);

  function paint(now) {
    V = now;
    const f = index(V.from), t = index(V.to), top = V.stages.length - 1;
    for (const [k, v] of [["from", V.from], ["to", V.to]]) {
      const el = $(`#r-${k}`); el.min = num(0); el.max = num(top); el.disabled = V.locked;
      if (document.activeElement !== el || +el.value !== v) el.value = v;
    }
    root.querySelectorAll("[data-step]").forEach(b => { const i = b.dataset.step === "from" ? f : t; b.disabled = V.locked || (+b.dataset.by < 0 ? i <= 0 : i >= top); });
    const back = $('[data-quick="from"]'), up = $('[data-quick="to"]');
    back.hidden = V.locked || !V.next || V.next === V.from; back.textContent = `Back to ${V.next}`; back.dataset.n = V.next;
    up.hidden = V.locked || t === top; up.textContent = `Up to ${num(top)}`; up.dataset.n = num(top);
    box.classList.toggle("locked", V.locked); box.classList.toggle("told", V.planned);
    if (!drag) win = stripOf(V.stages.length, f, t);
    place();
  }
  function place() {
    const [lo, hi] = win, list = V.stages.slice(lo, hi + 1), w = Math.min(64, box.clientWidth / list.length);
    if (!w) return;
    const scores = list.map(s => s.clear_score), high = Math.max(...scores), low = Math.min(...scores) - (high - Math.min(...scores)) * .4 - 1;
    const every = [1, 2, 5, 10, 20, 25, 50, 100].find(n => n * w >= LABEL) || 100;
    box.style.setProperty("--w", `${w}px`);
    const key = `${lo} ${hi} ${every} ${num(0)} ${V.stages.length} ${high}`;
    if (key !== drawn) {
      drawn = key;
      bars.innerHTML = list.map(s => `<span data-n="${s.number}" title="Stage ${s.number} · ${fmt(s.clear_score)}${s.must_play ? " · must be played" : ""}"><em class="n"></em><i style="--v:${((s.clear_score - low) / (high - low)).toFixed(3)}"></i><b class="n">${s.number % every ? "" : s.number}</b></span>`).join("");
    }
    const f = index(V.from) - lo, t = index(V.to) - lo;
    [...bars.children].forEach((el, i) => {
      const s = list[i], m = V.marks.get(s.number), inside = i >= f && i <= t;
      el.className = [s.must_play ? "must" : "", inside ? "in" : "", V.cleared != null && s.number <= V.cleared ? "done" : "", m ? m.cls : "", m && m.now ? "now" : "", V.planned && s.number === V.at ? "on" : ""].filter(Boolean).join(" ");
      el.firstElementChild.textContent = m && inside && w >= TEXT ? m.text : "";
    });
    span.style.transform = `translateX(${f * w}px)`; span.style.width = `${(t - f + 1) * w}px`;
  }

  /* -------------------------------------------------------------- input */
  root.addEventListener("click", e => {
    const b = e.target.closest("[data-step],[data-quick]");
    if (!b) return;
    if (b.dataset.step) move(b.dataset.step, index(b.dataset.step === "from" ? V.from : V.to) + +b.dataset.by);
    else move(b.dataset.quick, index(+b.dataset.n));
  });
  const typed = el => {
    const n = Math.round(+el.value), i = V.stages.findIndex(s => s.number >= n);
    if (el.value === "") el.value = V[el.id.slice(2)]; else move(el.id.slice(2), i < 0 ? V.stages.length - 1 : i);
    el.value = V[el.id.slice(2)];
  };
  root.addEventListener("change", e => { if (e.target.matches("input")) typed(e.target); });
  root.addEventListener("keydown", e => { if (e.key === "Enter" && e.target.matches("input")) { e.preventDefault(); typed(e.target); onPlan(); } });
  const at = e => { const r = box.getBoundingClientRect(), w = parseFloat(box.style.getPropertyValue("--w")); return { x: e.clientX - r.left, i: clamp(Math.floor((e.clientX - r.left) / w) + win[0], win[0], win[1]), w }; };
  // the end of the frame under the pointer
  const endAt = p => { const l = (index(V.from) - win[0]) * p.w, r = (index(V.to) + 1 - win[0]) * p.w, a = Math.abs(p.x - l), b = Math.abs(p.x - r); return Math.min(a, b) > GRAB ? "" : b <= a ? "to" : "from"; };
  box.addEventListener("pointerdown", e => {
    if (e.button || !V || V.locked) return;
    const p = at(e), end = endAt(p), inside = p.i >= index(V.from) && p.i <= index(V.to);
    if (!end && inside && V.planned) { onStage(num(p.i)); return; }
    drag = { end: end || (p.i < index(V.from) ? "from" : "to"), i: -1 };
    box.setPointerCapture(e.pointerId); box.classList.add("grab");
    if (!end) { drag.i = p.i; move(drag.end, p.i); }
  });
  box.addEventListener("pointermove", e => {
    if (!V || V.locked) return;
    const p = at(e);
    if (!drag) { box.classList.toggle("edge", !!endAt(p)); return; }
    if (p.i !== drag.i) { drag.i = p.i; move(drag.end, p.i); }
  });
  const drop = () => { if (!drag) return; drag = null; box.classList.remove("grab"); paint(V); };
  box.addEventListener("pointerup", drop);
  box.addEventListener("pointercancel", drop);
  new ResizeObserver(() => { if (V) place(); }).observe(box);

  return { paint };
}
