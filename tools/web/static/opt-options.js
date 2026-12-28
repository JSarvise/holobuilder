// The Optimizer's options sheet (the <dialog id="more"> of optimizer.html) as a piece of its own:
// cards, boards, leader, pinned cards and how the run is played, bound to a page's choices `S`. The
// Optimizer page has it in its markup and Challenge Live borrows it (`sheetFrom`); what only one
// of them offers is wired by that page.
import { byId, esc, toast, postJSON, effective, cardTitle, assumedBonuses, powerUpOf, powerUpText, POWER_UP_CAP, RESET_GAIN } from "/opt-util.js";
import { initTargets, targetHolomems, paintLists as paintTargets } from "/opt-targets.js";
import { leaderOpts } from "/opt-score.js";
import * as pickers from "/opt-pickers.js";

export function setPressed(group, value) {
  group.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === String(value))));
}

/** A click on the backdrop closes a dialog -- only when the press began there too: a press inside
 *  that ends elsewhere (a dropdown opening under the pointer) would otherwise be attributed to the
 *  backdrop and close "More options" from its leader dropdown. */
export function closeOnBackdrop(root = document) {
  root.querySelectorAll("dialog").forEach(d => {
    let fromBackdrop = false;
    d.addEventListener("pointerdown", e => { fromBackdrop = e.target === d; });
    d.addEventListener("click", e => { if (e.target === d && fromBackdrop) d.close(); });
  });
}

/** The sheet and its board dialog for another page, taken from optimizer.html (one markup for both)
 *  without the groups and rows named in `drop`. */
export async function sheetFrom(drop) {
  const page = new DOMParser().parseFromString(await (await fetch("/optimizer")).text(), "text/html");
  const more = page.getElementById("more"), board = page.getElementById("tgboard");
  if (!more || !board) throw new Error("the options sheet is not in the Optimizer page");
  more.querySelectorAll(drop).forEach(el => el.remove());
  more.querySelectorAll("[data-goal]").forEach(el => el.removeAttribute("data-goal"));
  document.body.append(document.importNode(page.querySelector("body > svg"), true), document.importNode(more, true), document.importNode(board, true));
}

/** The sheet bound to `S`. `D.cards`: the catalogue by id. `changed(key)`: a choice moved.
 *  `filtered()`: what the filters allow changed (`blocked`). `ledBy()`: the holomem who leads
 *  whatever the sheet says, "" when the sheet decides. */
export function bindOptions(S, D, { changed, filtered = () => {}, ledBy = () => "" }) {
  const pinDraw = {};
  // Must include = a member of the pool: 5★ only with Card pool "5★ only" (a Score option) or with a
  // Maxed account (its pool is the five-star catalogue)
  const fiveOnly = () => effective(S).pool === "5star" || S.cards === "maxed";

  function bindSeg(id, key, cast = v => v) {
    const g = byId(id);
    setPressed(g, key === "holopass" ? (S[key] ? "1" : "0") : S[key]);
    g.addEventListener("click", e => {
      const b = e.target.closest("button[data-v]"); if (!b) return;
      S[key] = cast(b.dataset.v); setPressed(g, b.dataset.v); changed(key);
    });
  }
  function bindChecks(keys) {
    for (const key of keys) {
      byId(key).checked = !!S[key];
      byId(key).addEventListener("change", e => { S[key] = e.target.checked; changed(key); });
    }
  }
  function wire() {
    byId("optboards").checked = S.boards === "develop";
    byId("optboards").addEventListener("change", e => { S.boards = e.target.checked ? "develop" : "current"; changed("boards"); });
    bindChecks(["nooverlap", "maxpoints", "infmats", "keephigher", "allinvited", "norefund", "auto"]);
    for (const key of ["alevel", "abloom", "aspt", "maxresets", "resetgain"]) {
      byId(key).value = S[key];
      byId(key).onchange = e => { S[key] = e.target.value; changed(key); };
    }
    byId("powerup").onchange = e => {
      const el = e.target, bad = !!(el.validity && el.validity.badInput), v = Math.round(Number(el.value) * 100);
      if (bad || (el.value !== "" && !(v >= 0 && v <= POWER_UP_CAP))) { toast(`Member Power-Up goes from 0 to ${POWER_UP_CAP / 100}%.`); paintPowerUp(); return; }
      setPowerUp(el.value === "" ? null : v);
    };
    byId("powerreset").onclick = () => setPowerUp(null);
    // branches the plan may change: at least one stays on
    const paintBranches = () => byId("branches").querySelectorAll("[data-b]").forEach(b => b.setAttribute("aria-pressed", S.branches.includes(b.dataset.b)));
    paintBranches();
    byId("branches").addEventListener("click", e => {
      const b = e.target.closest("[data-b]"); if (!b) return;
      const has = S.branches.includes(b.dataset.b);
      const next = "GBRY".split("").filter(x => x === b.dataset.b ? !has : S.branches.includes(x)).join("");
      if (!next) { toast("Keep at least one branch."); return; }
      S.branches = next; paintBranches(); paintTargets(); changed("branches");
    });
    initTargets(S, D.cards.values(), () => changed("targets"));
    bindSeg("cards", "cards"); bindSeg("pool", "pool"); bindSeg("platform", "platform");
    fillLeaders(); prunePins();
  }

  // Card pool switched to 5★ only (or Maxed account): a member pinned below 5★ can no longer be in the team
  function prunePins() {
    if (!fiveOnly()) { if (pinDraw.require) pinDraw.require(); return; }
    const drop = S.require.filter(id => D.cards.has(id) && String(D.cards.get(id).rarity) !== "5");
    if (drop.length) {
      S.require = S.require.filter(id => !drop.includes(id));
      toast(`${S.cards === "maxed" ? "A Maxed account plays 5★ cards" : "Card pool is 5★ only"}: unpinned ${drop.map(id => (D.cards.get(id) || {}).member || id).join(", ")} from Must include.`);
    }
    if (pinDraw.require) pinDraw.require();
  }
  // the leader's outfits follow the Cards choice: a Maxed account plays her 5★ outfits only
  function outfitsMoved() {
    if (!pinDraw.outfits) return;
    const had = S.loutfit; pinDraw.outfits();
    if (had && !S.loutfit) toast("A Maxed account plays 5★ outfits: the leader's outfit is back to the best she has.");
  }
  function fillLeaders() {
    // every card the game has, the account's own first: a maxed basis (or a collection that adds
    // cards) plays cards the account does not hold, so the lists cannot stop at owned.json
    const owned = [...D.cards.values()].sort((a, b) => (b.owned ? 1 : 0) - (a.owned ? 1 : 0));
    const members = [...new Set(owned.map(c => c.member))].sort((a, b) => a.localeCompare(b));
    byId("lmember").querySelectorAll("option[data-m]").forEach(o => o.remove());
    byId("lmember").insertAdjacentHTML("beforeend", members.map(m => `<option data-m>${esc(m)}</option>`).join(""));
    const outfits = () => {
      const o = byId("loutfit");
      // a Maxed account plays her 5★ outfits only
      o.innerHTML = `<option value="">The best outfit she has</option>` + owned.filter(c => c.member === S.lmember && (S.cards !== "maxed" || String(c.rarity) === "5"))
        .map(c => `<option value="${esc(c.id)}">${esc(c.costume_name || c.id)} · ${c.rarity}★${c.owned ? "" : " · not owned"}</option>`).join("");
      o.disabled = !S.lmember; o.value = S.loutfit || "";
      if (o.value !== (S.loutfit || "")) S.loutfit = "";
      pickers.outfits(o, id => D.cards.get(id));
    };
    byId("lmember").value = S.lmember || ""; if (byId("lmember").value !== (S.lmember || "")) S.lmember = "";
    outfits();
    pinDraw.outfits = outfits;
    byId("lmember").onchange = e => { S.lmember = e.target.value; S.loutfit = ""; outfits(); changed("lmember"); };
    byId("loutfit").onchange = e => { S.loutfit = e.target.value; changed("loutfit"); };
    // the card pins: Must include / Ban (every card, the account's own first). The leader is chosen
    // above (holomem + outfit), so there is no separate "Leader card" pin
    // a pinned card by her card's name; the suggestion also names the outfit, so typing a
    // holomem, a card or an outfit finds it (the chip shows the card's name)
    const label = c => `${c.member} / ${cardTitle(c)} (${c.rarity}★)${c.owned ? "" : " · not owned"}`;
    const suggestion = c => label(c) + (c.costume_name && c.costume_name !== c.title ? ` · outfit ${c.costume_name}` : "");
    const option = c => `<option value="${esc(suggestion(c))}">`;
    const byLabel = new Map(owned.map(c => [suggestion(c), c.id]));
    byId("cardlist").innerHTML = owned.map(option).join("");
    // Must include = a MEMBER: with Card pool "5★ only" it offers 5★ cards only; the leader pin
    // and the ban list keep every card (outfits are not in the pool filter)
    if (!byId("cardlist5")) byId("cardlist").insertAdjacentHTML("afterend", `<datalist id="cardlist5"></datalist>`);
    byId("cardlist5").innerHTML = owned.filter(c => String(c.rarity) === "5").map(option).join("");
    const memberOK = id => !fiveOnly() || String((D.cards.get(id) || {}).rarity) === "5";
    for (const key of ["require", "exclude"]) {
      const box = byId("pin-" + key);
      const draw = () => {
        const list = key === "require" && fiveOnly() ? "cardlist5" : "cardlist";
        box.innerHTML = S[key].map(id => { const c = D.cards.get(id); const tip = c && c.costume_name ? `${label(c)} · outfit ${c.costume_name}` : ""; return `<span class="o-chip" title="${esc(tip)}" data-tip="${esc(tip)}">${esc(c ? label(c) : id)}<button type="button" data-unpin="${esc(id)}" aria-label="Remove">×</button></span>`; }).join("")
          + `<input list="${list}" placeholder="Type a holomem, card or outfit, pick a card${list === "cardlist5" ? " (5★ only)" : ""}" aria-label="Add a card">`;
        const add = id => {
          if (!id || S[key].includes(id) || (key === "require" && !memberOK(id))) return false;
          // a card is either required or banned: pinning it in one list takes it out of the other
          const other = key === "require" ? "exclude" : "require";
          if (S[other].includes(id)) { S[other] = S[other].filter(x => x !== id); pinDraw[other](); toast(`Taken out of ${other === "require" ? "Must include" : "Ban"}: a card cannot be both.`); }
          S[key] = [...S[key], id]; draw(); changed(key);
          return true;
        };
        box.querySelector("input").addEventListener("change", e => { if (!add(byLabel.get(e.target.value))) e.target.value = ""; });
        pickers.pins(box, { cards: list === "cardlist5" ? owned.filter(c => String(c.rarity) === "5") : owned, taken: new Set(S[key]), add });
      };
      pinDraw[key] = draw;
      box.onclick = e => { const b = e.target.closest("[data-unpin]"); if (b) { S[key] = S[key].filter(x => x !== b.dataset.unpin); draw(); changed(key); } };
      draw();
    }
  }

  // the cards were read again (`D.cards`): the lists built from them follow, and what is typed to
  // find a card stays typed
  function cardsMoved() {
    const boxes = ["pin-require", "pin-exclude"], find = id => byId(id).querySelector("input");
    const typed = boxes.map(find).map(el => el && { text: el.value, on: el === document.activeElement });
    targetHolomems(D.cards.values()); fillLeaders(); prunePins(); paintPowerUp(true);
    boxes.map(find).forEach((el, k) => { if (el && typed[k]) { el.value = typed[k].text; if (typed[k].on) el.focus(); } });
  }

  // Member Power-Up: the derived rate of the Cards choice shown, or the one typed for that choice
  function setPowerUp(v) {
    S["pu" + S.cards] = v; paintPowerUp(); changed("powerup");
  }
  let painted = "";
  function paintPowerUp(arrived = false) {
    const el = byId("powerup"), hand = powerUpOf(S);
    const from = S.cards === "asis" ? D.meta || {} : assumedBonuses(S, powerUpRead);
    const own = from && from.power_up_permyriad;
    // a figure that arrives late leaves alone what is being typed
    if (!arrived || el !== document.activeElement || el.value === painted)
      el.value = painted = (hand ?? own) == null ? "" : ((hand ?? own) / 100).toFixed(2);
    el.placeholder = from ? "" : "…";
    byId("powerrow").classList.toggle("set", hand != null);
    byId("powerreset").hidden = hand == null;
    byId("powernote").textContent = hand == null ? (from && own == null ? "Unavailable" : "Automatic")
      : "Set by hand" + (own == null ? "" : ` · automatic ${powerUpText(own)}`);
  }
  const powerUpRead = () => paintPowerUp(true);

  // the rows the choices make meaningless are not shown
  function show() {
    paintPowerUp();
    byId("assumerow").hidden = S.cards !== "whatif";
    // a Maxed account's pool is the five-star catalogue: Card pool has nothing to choose there
    if (S.cards === "maxed") byId("pool").closest(".o-sel").hidden = true;
    // every card maxed: the boards are complete by definition (nothing to choose)
    byId("boardgroup").hidden = S.cards === "maxed";
    byId("resetrow").hidden = !(S.boards === "develop" && !S.infmats);
    byId("resetgainrow").hidden = byId("resetrow").hidden;
    byId("planrows").hidden = S.boards !== "develop";
    byId("refundrow").hidden = !(S.boards === "develop" && !S.infmats);
  }
  // options set beyond Cards and Boards: only those the goal shows and acts on (`effective`);
  // Maxed account hides the board options
  function count() {
    const E = effective(S);
    const levers = E.targets.length || E.branches !== "GBRY" || E.maxresets !== "-1" || E.resetgain !== RESET_GAIN.resetgain || (!E.infmats && E.norefund);
    const shared = [E.lmember, E.nooverlap, E.require.length, E.exclude.length,
      E.cards !== "maxed" && E.boards === "develop" && (E.maxpoints || E.infmats || E.allinvited || levers)];
    return [...shared, E.pool !== "all", E.platform !== "mobile", E.auto, E.multi, powerUpOf(E) != null].filter(Boolean).length;
  }

  /* what the filters leave: the server says which of them no team can meet */
  let filterKey = "", pending = false, issues = [], failed = "", asked = 0;
  function paintFilters() {
    const reasons = issues.map(i => i.reason).join(" ") || failed;
    const off = S.cards !== "maxed" && S.boards === "develop"
      && S.targets.some(t => t.node && !S.branches.includes(t.node[0]));
    for (const [id, message] of [["filter-reasons", reasons], ["filter-summary", [reasons, off ? "Secondary target: branch off." : ""].filter(Boolean).join(" ")]]) {
      const el = byId(id); el.textContent = message; el.hidden = !message;
    }
    for (const b of document.querySelectorAll("[data-unpin]")) {
      const chip = b.closest(".o-chip"), reason = issues.filter(i => i.cards.includes(b.dataset.unpin)).map(i => i.reason).join(" ");
      chip.classList.toggle("invalid", !!reason); chip.title = reason || chip.dataset.tip || "";
    }
    const leader = issues.filter(i => i.leader).map(i => i.reason).join(" ");
    for (const id of ["lmember", "loutfit"]) {
      const el = byId(id); el.setAttribute("aria-invalid", String(!!leader)); el.title = leader;
    }
    filtered();
  }
  async function check(force = false) {
    const E = effective(S);
    const body = { ...leaderOpts(E), basis: E.cards === "maxed" ? "maxed" : "account", pool: E.pool, require: E.require, exclude: E.exclude };
    if (ledBy()) body.leader_member = ledBy();
    const key = JSON.stringify(body);
    if (!force && key === filterKey) { paintFilters(); return; }
    filterKey = key;
    // the last check ASKED wins, not the last to answer
    const mine = ++asked, current = () => mine === asked;
    issues = []; failed = "";
    pending = !!(body.leader_member || E.require.length || E.exclude.length || E.nooverlap || E.pool !== "all");
    paintFilters();
    if (!pending) return;
    try {
      const reply = await postJSON("/api/search/filters", body);
      if (current()) issues = reply.issues;
    } catch (_) { if (current()) { failed = "Filter check unavailable."; filterKey = ""; } }
    if (current()) { pending = false; paintFilters(); }
  }
  return { wire, bindSeg, bindChecks, prunePins, outfitsMoved, cardsMoved, show, count, check, blocked: () => pending || issues.length > 0 };
}
