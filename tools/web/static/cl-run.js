// Challenge Live page: one job, a stage's search (POST /api/tower/run) or a route to the goal
// (POST /api/tower/route), and its event stream (TOWER-API.md). What it finds reaches the page as it
// comes.
import { accountIs } from "/opt-util.js";

/** Start the job `name` ("run", "route"). `on`: `steps(labels)`, `at(index)`, `progress(event)`, `partial(payload, account)`, and
 *  one of `done(payload, account)` (`account`: the one the job was asked on), `missing()` (this server has no such job), `failed(message)`.
 *  Returns `{stop()}`: nothing is told after it, and the server stops too. */
export function startRun(name, body, on) {
  let job = "", es = null, over = false, stopping = false;
  const tell = (what, ...a) => { if (!over && on[what]) on[what](...a); };
  const end = (what, ...a) => { tell(what, ...a); over = true; if (es) es.close(); };
  const cancel = () => fetch("/cancel/" + encodeURIComponent(job), { method: "POST" }).catch(() => { /* it ends by itself */ });

  (async () => {
    let r, reply = {};
    try {
      r = await fetch("/api/tower/" + name, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    } catch (_) { return end("failed", "The app's local engine is not answering. Close and reopen the app."); }
    try { reply = await r.json(); } catch (_) { /* not every refusal is JSON */ }
    if (r.status === 404 || r.status === 405) return end("missing");
    if (!r.ok || !reply.job_id) return end("failed", reply.error || `HTTP ${r.status}`);
    job = reply.job_id;
    accountIs(reply.account);
    if (over) return cancel();
    if (stopping) cancel();
    let steps = [], answer = null, message = "";
    es = new EventSource("/events/" + encodeURIComponent(job));
    es.onmessage = m => {
      let ev; try { ev = JSON.parse(m.data); } catch (_) { return; }
      if (ev.type === "plan") { steps = (ev.stages || []).map(s => s.id); tell("steps", (ev.stages || []).map(s => s.label || s.id)); }
      else if (ev.type === "stage" && ev.state === "active") tell("at", Math.max(0, steps.indexOf(ev.stage)));
      else if (ev.type === "progress") tell("progress", ev);
      else if (ev.type === "partial") tell("partial", ev.payload, reply.account);
      else if (ev.type === "result") answer = ev.payload;
      else if (ev.type === "error") message = ev.message || "the search failed";
      else if (ev.type === "cancelled" && on.cancelled) end("cancelled");
      else if (ev.type === "end") { if (answer) end("done", answer, reply.account); else end("failed", message || "The search ended without an answer."); }
    };
    // a stream that drops after its answer lost nothing
    es.onerror = () => { if (answer) end("done", answer, reply.account); else end("failed", "The search's progress was lost. Search again."); };
  })();

  return {
    cancel() { if (over || stopping) return; stopping = true; if (job) cancel(); },
    stop() { if (over) return; over = true; if (es) es.close(); if (job) cancel(); }
  };
}
