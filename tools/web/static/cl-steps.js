// Challenge Live page: the boards along a route, with no DOM. Each step of a served route says what it
// changes from the step before it (TOWER-API.md, `change`); the first one, from the account. Here
// those changes are followed from the account's boards up, so a step's boards can be drawn against
// the ones the player has when they get there.

/** A change with every part: `{buy, reset}` by holomem and `connect`, the cards moved. */
export const changeOf = s => ({ buy: {}, reset: {}, connect: [], ...((s && s.change) || {}) });
/** How much a step changes: the holomems whose board it touches, nodes to unlock and to reset, sockets.
 *  `of(chr)`: only the boards of these. */
export function changeCount(s, of = () => true) {
  const c = changeOf(s), on = o => Object.keys(o).filter(k => o[k].length && of(k)), n = o => on(o).reduce((a, k) => a + o[k].length, 0);
  const moved = c.connect.filter(m => of(m.chr_id));
  return { chrs: [...new Set([...on(c.buy), ...on(c.reset), ...moved.map(m => m.chr_id)])], buy: n(c.buy), reset: n(c.reset), connect: moved.length };
}
/** The same told apart: the boards of the holomems in `team`, and the others'. */
export const changeSplit = (s, team) => ({ team: changeCount(s, c => team.includes(c)), bench: changeCount(s, c => !team.includes(c)) });

/** The boards before and after every step: `[{before, after}]`, each `{chr: {nodes, slots}}` of the
 *  holomems the route has touched by then. `account`: the same of the whole account, as it is now. */
export function boardsAlong(account, steps) {
  let now = {};
  return steps.map(s => {
    const c = changeOf(s), before = { ...now }, after = { ...now };
    const open = chr => {
      if (!before[chr]) { const b = account[chr] || {}; before[chr] = { nodes: b.nodes || [], slots: b.slots || {} }; }
      if (!after[chr] || after[chr] === now[chr]) after[chr] = { nodes: [...before[chr].nodes], slots: { ...before[chr].slots } };
      return after[chr];
    };
    for (const chr of changeCount(s).chrs) {
      const b = open(chr), out = new Set(c.reset[chr] || []);
      b.nodes = [...new Set([...b.nodes.filter(n => !out.has(n)), ...(c.buy[chr] || [])])];
    }
    for (const m of c.connect) { const b = open(m.chr_id); if (m.to) b.slots[m.node_id] = m.to; else delete b.slots[m.node_id]; }
    now = after;
    return { before, after };
  });
}

/** The server's document of those boards (`/api/board-doc`, against the account) told again against
 *  the step before: what is unlocked, what to unlock and reset, and which card goes where.
 *  `nameOf(card id)`: `{title, member}`. */
export function againstStep(doc, { before, after }, step, nameOf) {
  const c = changeOf(step);
  const named = (key, id) => { const w = id ? nameOf(id) || {} : {}; return { [key]: id || null, [`${key}_name`]: id ? w.title || id : null, [`${key}_member`]: w.member || "" }; };
  return { ...doc, characters: doc.characters.filter(ch => after[ch.chr]).map(ch => {
    const was = before[ch.chr], is = after[ch.chr], held = new Set(was.nodes);
    return { ...ch, owned_count: was.nodes.length,
      nodes: (ch.nodes || []).map(n => (held.has(n.id) === (n.state === "owned") ? n : { ...n, state: held.has(n.id) ? "owned" : "locked" })),
      sockets: (ch.sockets || []).map(s => {
        const { change: _, ...rest } = s, from = was.slots[s.socket] || null, to = is.slots[s.socket] || null;
        return { ...rest, ...named("placed_card", from), ...named("recommended_card", to), ...(from === to ? {} : { change: !from ? "add" : !to ? "remove" : "swap" }) };
      }),
      plan: { ...ch.plan, to_buy: c.buy[ch.chr] || [], to_sell: c.reset[ch.chr] || [], optimised_nodes: is.nodes } };
  }) };
}

/** Who comes in and who leaves from one step's team to the next: card ids, and the new leader if it is
 *  another. null when the two teams are the same. */
export function teamChange(was, is) {
  if (!was || !is) return null;
  const come = is.members.filter(id => !was.members.includes(id)), go = was.members.filter(id => !is.members.includes(id));
  const leader = is.leader === was.leader ? null : is.leader;
  return come.length || go.length || leader ? { come, go, leader } : null;
}
