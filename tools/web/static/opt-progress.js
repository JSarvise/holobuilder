// The Optimizer's search progress, one look for Score and Event: the stage
// and what it is doing, elapsed (+ the step's time left when the server counts it), Cancel, the running chibi on the bar
// (hb-runner.js), the provisional best, and the stages as chips (blue = now, green = done).
// Built ONCE per search and then only its texts change: re-rendering it every tick would swallow
// Cancel clicks (a press and a release landing on two different buttons) and jolt the bar.
import { esc, fmt } from "/opt-util.js";
import { score } from "/hb-grade.js";
import { runner, pace } from "/hb-runner.js";

const secs = s => {
  if (s == null) return "—";
  const r = Math.round(s);
  return r >= 60 ? `${Math.floor(r / 60)}m ${String(r % 60).padStart(2, "0")}s` : `${r} s`;
};

const elapsed = s => s == null ? "—" : s >= 60 ? `${Math.floor(s / 60)}m ${String(Math.round(s % 60)).padStart(2, "0")}s` : `${Math.round(s)} s`;

// kind: what the pace history is kept under (searches of one kind take alike); steps: labels;
// best: false for a search that sends no provisional best (the Event search); measured: the
// server sends the time left as it measures it (`update({eta})`, seconds, null while unknown):
// then the bar and the time left follow it, never the viewer's past searches; since: the seconds
// the search had been going when the page came to it
export function progressCard(kind, steps, { best: withBest = true, measured = false, since = 0 } = {}) {
  const p = pace(kind, steps.length), rn = runner(), at = () => since + p.elapsed();
  const el = document.createElement("div");
  el.className = "o-progress";
  el.setAttribute("role", "status");
  el.innerHTML = `
    <div class="row"><span><b class="pc-title"></b> <span class="num pc-detail"></span></span>
      <span class="num pc-time"></span>
      <button class="btn small" type="button" data-cancel>Cancel</button></div>
    <div class="pc-run"></div>
    ${withBest ? `<div class="pc-best"></div>` : ""}
    <ol class="o-steps">${steps.map(s => `<li><i></i>${esc(s)}</li>`).join("")}</ol>`;
  el.querySelector(".pc-run").replaceWith(rn.el);
  if (!measured) rn.follow(p);
  const $ = c => el.querySelector(c);
  let active = -1, live = true, stageT = 0, count = null, first = null;
  let eta = null, frac = 0;   // measured: {left, at} the server's time left when it came; the bar
  // a time left is shown only when the server sends a real count (done / total) for the
  // stage: the rate since the stage began, extrapolated. The searches' rounds have no total,
  // and an ETA from past searches is unreliable, so then: elapsed only. A measured search's stage
  // starts with work no count shows (or was half done when the page opened): its rate is taken
  // from the first count seen
  const tick = () => {
    if (!live) return;
    let left = "";
    if (eta) {
      // the server's measured time left, counted down until its next figure; the bar never goes back
      const rest = Math.max(0, eta.left - (at() - eta.at)), t = at();
      frac = Math.max(frac, Math.min(0.97, t / (t + rest)));
      rn.set(frac);
      left = ` · ~${secs(rest)} left`;
    } else if (count && first && count.done > first.done && count.total > count.done) {
      const t = at() - first.at;
      left = ` · this step ~${(measured ? secs : elapsed)(t * (count.total - count.done) / (count.done - first.done))} left`;
    }
    $(".pc-time").textContent = (measured ? secs : elapsed)(at()) + left;
  };
  const timer = setInterval(tick, 500);
  const card = {
    el,
    // active: the stage index; detail: a short live line; best: provisional best score or null
    update({ active: a = active, detail, best, note, done, total, eta: secsLeft } = {}) {
      if (a !== active && a >= 0) {
        active = a;
        p.step(a);
        stageT = at(); count = first = null;
        $(".pc-title").textContent = steps[a] || "Searching";
        el.querySelectorAll(".o-steps li").forEach((li, i) => { li.className = i < a ? "done" : i === a ? "on" : ""; });
      }
      if (total > 0 && done != null) {
        count = { done, total };
        if (!measured) first = { done: 0, at: stageT };
        else if (done > 0 && !first) first = { done, at: at() };
      }
      if (measured && secsLeft !== undefined) {
        eta = secsLeft == null ? null : { left: +secsLeft, at: at() };
        // no estimate yet (a first run): the bar goes by the stages done and this stage's own count
        if (!eta) {
          const part = count ? Math.min(1, count.done / count.total) : 0;
          frac = Math.max(frac, Math.min(0.97, (Math.max(0, active) + part) / steps.length));
          rn.set(frac);
        }
      }
      if (detail !== undefined) $(".pc-detail").textContent = detail || "";
      if (withBest && (best !== undefined || note !== undefined)) {
        $(".pc-best").innerHTML = (best != null ? `Provisional best ${score(best)}` : "No provisional best yet")
          + (note ? ` <span class="sub">${esc(note)}</span>` : "");
      }
      tick();
    },
    // the search answered: remember how long each stage took (the next ETA learns from it)
    done() { if (live && !measured) p.done(); card.stop(); },
    stop() { live = false; clearInterval(timer); rn.stop(); },
  };
  card.update({ active: 0, best: null });
  return card;
}

// "12,345 teams scored · round 3"; an answer merged from several searches (every song on a
// maxed account runs two, each from its own seed) says which one is running first -- "search
// 2 of 2 · ..." -- since each numbers its rounds from 1 again
export const countLine = ev => {
  const e = ev || {};
  const n = e.done ?? e.evaluated ?? e.scored;
  return [e.starts > 1 && e.start ? `search ${e.start} of ${e.starts}` : "",
    n ? `${fmt(n)}${e.total ? ` / ${fmt(e.total)}` : ""} teams scored` : "",
    e.round ? `round ${e.round}` : ""].filter(Boolean).join(" · ");
};
