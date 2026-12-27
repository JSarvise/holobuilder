// The account refresh behind every Refresh button: one POST /api/refresh, what its answer means
// in words, and the wait for a refresh already running (started from another page, or before
// this one loaded), which GET /api/meta reports as `refresh_running`. The server runs one at a
// time; a second press while one runs joins the wait instead of starting another.
//
//   runRefresh(onChange, say) -> { ran, ok, text, note }   POST /api/refresh, or the wait when one runs
//   waitRefresh(onChange)     -> { ran, ok, text, meta }
//   refreshRunning()          -> whether the server is running one now (GET /api/meta)
//   isRefreshing()            -> whether this page is waiting for one
// `onChange` is called when the page starts and stops waiting (to redraw its button), `say` with
// the server's word when a refresh is already running; `ran` says the account was refreshed,
// wholly or partly, and the page should read it again; `ok` that it was refreshed in full. `note`
// is the server's word on what a clone's full refresh has to bring (new cards, a new event); it is
// already in `text`.

import { getJSON, postJSON } from "/opt-util.js";

export const REFRESH_START = "Refreshing your account: cards, boards, songs. This takes a few minutes.";

let running = false;
export const isRefreshing = () => running;

function set(on, onChange) {
  if (running === on) return;
  running = on;
  if (onChange) onChange(on);
}

// the game refuses the account (DATE_CHANGED) until the game itself is opened once on the new
// game day; the project never does that daily login for you
function said(r) {
  return r.returncode === 0 ? "Refresh finished."
    : r.returncode === 3 ? "hololive Dreams is in maintenance: nothing was refreshed. Refresh again once it ends."
    : r.returncode === 4 ? "This PC does not have the game's build constants yet: run refresh.cmd (refresh.sh on Linux) once (it finds them in your game install). Nothing was refreshed."
    : /DATE_CHANGED/.test(r.stdout || "") ? "The game refused your account for today: open hololive Dreams once, then refresh again."
    : `Refresh exited ${r.returncode}: partial (see the server log).`;
}

export async function runRefresh(onChange, say) {
  set(true, onChange);
  let out;
  try {
    const r = await postJSON("/api/refresh", {});
    out = { ran: true, ok: r.returncode === 0, text: [said(r), r.note].filter(Boolean).join(" "), note: r.note };
  } catch (e) {
    if (/already running/.test(e.message)) {
      if (say) say(e.message);
      return waitRefresh(onChange);
    }
    out = { ran: false, ok: false, text: "Refresh failed: " + e.message };
  }
  set(false, onChange);
  return out;
}

export const refreshRunning = () => getJSON("/api/meta").then(m => Boolean(m && m.refresh_running), () => false);

export async function waitRefresh(onChange) {
  set(true, onChange);
  let meta;
  for (;;) {
    await new Promise(ok => setTimeout(ok, 10000));
    meta = await getJSON("/api/meta").catch(() => null);
    if (meta && !meta.refresh_running) break;
  }
  set(false, onChange);
  return { ran: true, ok: true, text: "Refresh finished.", meta };
}
