// Challenge Live page: what stands behind a team found, on request: the boards it plays on (what to
// unlock, reset and socket) and when its skills can fire on the song. The panels are the Optimizer's
// (opt-detail.js); the figures come from the route that rebuilds the row's own board
// (/api/row-detail), played with the stage's bonus.
import { accountMoved, accountNote, askOn, esc, reveal, powerUpBody } from "/opt-util.js";
import { boardPanel, matchLine, timelinePanel, wirePlan, wireTimeline } from "/opt-detail.js";
import { assumptionsOf, boardDocs, exportFile, fromRowDetail, refineOf } from "/opt-score.js";

// a team on the boards as they are: there is no plan to draw
const SAME = `<section class="o-sect"><h3>Holomem Boards</h3><p class="cl-same">No changes. This team plays on your boards as they are.</p></section>`;
const details = new Map();     // a request and one of its rows -> what was asked for it
const wallets = new Map();     // an answer's account -> the materials held on it
let open = false;

// one answer may hold teams on the boards as they are and teams with a plan: each row says its own
const assumed = (r, a) => r.assumptions || a.payload.assumptions || assumptionsOf(a.req);
const teamOf = (key, r, a) => ({ key, leader: r.leader, members: r.members, kind: "song", boards: a.req.cards === "maxed" || (assumed(r, a) || {}).boards === "plan" ? "plan" : "current",
  expected: r.tower.score.expected, plan: null, api: "/api/tower/run", route: "the stage's search" });

/** The closed section under a team; `wireDetail` fills it once it is open. `timing`: of a route's step,
 *  whose boards are told against the step before it and not here. */
export const detailHTML = timing => `<details class="cl-more cl-deep"${open ? " open" : ""}><summary>${timing ? "Skill timing" : "Boards and skill timing"}<svg class="i s" aria-hidden="true"><use href="#i-chev"/></svg></summary><div class="cl-more-b"></div></details>`;

/** `root`: the element `detailHTML` was drawn in. `key`: the row's name inside its answer
 *  (`{payload, key, req, account}`), `stage`: the served stage it plays, `find`: the button that searches again. */
export function wireDetail(root, key, r, { answer: a, stage, rank, cardOf, songOf, timing, find = "Find teams" }) {
  // the row as a file another install can open: what its detail asks for, with the figures on screen
  const save = btn => {
    const s = r.tower.score, det = details.get(id), song = songOf(r.song);
    exportFile(det.body, { song: song ? song.title : r.song, label: `Challenge Live, stage ${stage.number}`, rank, expected: s.expected, max: s.max, p10: s.p10, p50: s.p50, p90: s.p90 }, null, btn, a.account);
  };
  const el = root.querySelector("details.cl-deep"), box = el.querySelector(".cl-more-b");
  const T = teamOf(key, r, a);
  const A = assumed(r, a), id = `${a.account} ${a.key} ${key} ${A ? A.boards : ""}`;
  const paint = () => {
    const det = details.get(id);
    if (!det || !el.isConnected || !el.open) return;
    const plan = box.querySelector("details.o-plan"), shut = plan && !plan.open;
    box.innerHTML = (det.fig && !timing ? `<button class="btn small cl-export" type="button" title="Save this team, with the account data its score uses, as a .hbteam file">Export</button>` : "") + matchLine(T, det) + (timing ? "" : T.boards === "current" ? SAME : boardPanel(T, det, wallets.get(a.account), !shut, cardOf)) + timelinePanel(T, det, cardOf);
    reveal(box);
    const out = box.querySelector(".cl-export"); if (out) out.onclick = () => save(out);
    wireTimeline(box, det, cardOf);
    wirePlan(box, T, det, [T.leader, ...T.members].map(id => "chr-" + String(id).split("-")[1]));
  };
  const fail = text => { if (el.isConnected) box.innerHTML = `<div class="error" role="alert">${esc(text)}</div>`; };
  async function load() {
    // an answer is drawn where the row is when it comes: the page may have been drawn again meanwhile
    if (details.has(id)) { Object.assign(details.get(id), { paint, fail }); return paint(); }
    // the boards and figures of another account are not this answer's
    if (accountMoved(a.account)) { box.innerHTML = accountNote(a.account, find); return; }
    const S = { ...a.req, song: r.song, difficulty: r.difficulty }, cards = [r.leader, ...(r.assembly || r.members)];
    const det = { account: a.account, find, unlimited: a.req.cards === "maxed", noRefund: !!(A && A.no_refund), infinite: !!(A && A.infinite), paint, fail };
    details.set(id, det); paint();
    if (!wallets.has(a.account) && !timing) askOn(a.account, "/api/resources").then(w => { wallets.set(a.account, w); det.paint(); }).catch(() => { /* the plan is shown without what is held */ });
    const bonus = (a.payload.play || {}).formation || { permil: stage.bonus_permil, chr_ids: stage.bonus_members.map(m => m.chr_id) };
    det.body = { song: r.song, difficulty: r.difficulty, basis: a.req.cards === "maxed" ? "maxed" : "account", cards, member_order: r.member_order || r.members,
      platform: a.req.platform, auto: !!a.req.auto, ...powerUpBody(a.req), refine: refineOf(r.refined), formation: bonus,
      ...(A ? { assumptions: A } : {}), ...(r.objective ? { objective: r.objective } : {}),
      ...(r.common_board ? { common_board: r.common_board } : {}), ...(r.fixed_order || r.plan_id ? { fixed_order: true } : {}) };
    try {
      const d = await askOn(det.account, "/api/row-detail", { ...det.body, timeline: true });
      det.fig = fromRowDetail(d);
      if (d.timeline) det.tl = { timeline: d.timeline }; else det.tlErr = "not served";
      det.paint();
      if (!timing) await boardDocs(S, det, d.board_state, cards, () => det.paint(), r.common_board, A);
      det.paint();
    } catch (e) {
      // a failure is not an answer: opening it again asks again
      details.delete(id);
      det.fail(e.message);
    }
  }
  el.addEventListener("toggle", () => { open = el.open; if (open) load(); });
  if (open) load();
}
