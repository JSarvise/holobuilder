"""The joint planner: a team's boards, Connect cards and cooldown counts bought together, for one chart.

`board_plan_fast` and the MILP of `board_plan_solver` buy nodes on values measured on bare boards and
leave the Connect cards to a deal afterwards; `exact_exchange.Polish` then moves nodes and cards by
the exact score, one step at a time. Here every step is ONE purchase of all of it at once:

* the exact score is measured around the plan as it is (`exact_exchange.revalue`, and every
  member's cooldown/rate table, `Polish.levels`);
* a MILP buys the nodes of every board, a card class for every open socket and every member's Act
  level together (`_purchases`): a node is worth its bare value times (1 + the permil of the cards
  that cover it), so a card and the nodes it multiplies are bought as one; the capped terms (song
  yellows, groupings) and the joint cooldown vectors are rows of the same model;
* the plan it buys is scored exactly, with the cards it names and with others searched from them
  (`Polish.value`), and stands only when its rank is higher: what the request asks to keep or buy
  first, then the score net of what each reset must earn (`Polish.rank`).

The purchases go round: the first one with the members' Act levels chosen by their joint
cooldown vectors, a quick one by the fast planner on the same inputs with the cards where they
are, and the full one; whatever the full one raises is checked by a purchase that moves only the
team's boards and every card (the bench may still buy what the team frees), with the members' levels read
with the cards on where one covers a rate node (`worn_rates`). Under a reset cap the fast planner
also buys at a price per reset (`_capped`). The work of each solve is bounded by its node, callback
and iteration counts, never by the clock, so the same inputs give the same plan on any machine.
The plan that comes out is checked against every rule of the request (`check`); a plan
that breaks one is an error of the row, never served.
"""

from __future__ import annotations

import copy
import itertools
import math
import time
import weakref
from array import array
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

import exact_exchange as ee
import tree_optimise as to

ROOT = to.ROOT

# The MILPs' options. `GAP` is the relative gap of the first purchase, below what two plans of one
# team differ by; `LEFT` that of the others, whose plan is bought again around what it reaches.
# `NODES` caps their branch-and-bound nodes, `WIDE_NODES` those of the wider purchase under a reset
# cap. `CALLS` interrupts a MILP after that many solver callbacks: a work count, so a slower
# machine runs the same MILP. `STEPS` caps the simplex iterations of a relaxation, over twice what
# the longest one takes: solved again from its last basis after its boards' cuts are added, HiGHS can
# go round without ending, and the same relaxation from nothing ends at once (`_Model.relax`).
GAP, LEFT = 2e-5, 2e-4
NODES, WIDE_NODES, CALLS = 100, 30, 2000
STEPS = 20_000
UNLIMITED = 2**31 - 1  # HiGHS's own default
# The root relaxation of a MILP can go round too, before any callback or node is counted. A solve that
# has taken `HUNG` seconds, several times the longest one, is given up and solved again from the next of
# `SEEDS`. The seconds are of its thread's own work: one the clock stops with less than that ran beside
# others, and is solved again as it was, with twice the clock, to the same plan. The second of `SEEDS` is
# solved without HiGHS's presolve: a model that goes round after it on several seeds ends without it on
# those too. The last has the clock of any other solve (`board_plan_solver.MILP_HANG`) and is the first
# try again: a processor several times slower still gets its plan, the same one unless the try between
# ends inside `HUNG`.
HUNG = 60.0
SEEDS = (0, 1, 0)
HIGHS_OPTIONS = {
    "presolve_rule_off": 32768,
    "mip_heuristic_run_root_reduced_cost": False,
    "mip_heuristic_run_rens": False,
    "mip_detect_symmetry": False,
    "mip_heuristic_run_feasibility_jump": False,
    # an interior-point solve at the root, about half of a purchase's time, that only seeds a
    # heuristic and fixings these models close without
    "mip_find_analytic_centre": False,
}
# The first purchase: the `VECTORS` joint cooldown vectors (or a member's levels) best by their
# relaxation, each bound by its own LP; the `BOUGHT` best of those bound are bought, each MILP with
# the columns fixed whose reduced cost passes `FIX` (then `DELTA` of the score, then nothing).
VECTORS, BOUGHT, FIX, DELTA, FIRST_NODES = 4, 1, 100.0, 5e-4, 30
# What a purchase may move (`_purchases`): the columns whose reduced cost at the relaxation with its
# boards' cuts is within `NEAR`, and those the plan already moves. Under a reset cap the relaxation
# is weaker, and a second purchase moves those within `SHARE` of what the bound still leaves.
NEAR, SHARE = 60.0, 0.5
# What the one purchase from a finished plan may move (`climb`'s `wider`): several boards change nodes at
# once where a cap they share is passed, and each such column alone costs more than `NEAR`. What it gains can be
# below `LEFT`, so it is bought to `WIDER_LEFT`; to `GAP` it takes half as long again and gains the same.
WIDER, WIDER_LEFT = 300.0, 1e-4
# A board's cut (`_relaxed`): the absolute gap its best plan is solved to, and the violation below
# which it is left out.
CUT_GAP, CUT_LEAST = 30.0, 30.0
# The rounds of purchases at most, the quick purchase's distinct plans scored, and the close of a
# climb: a rise below `CLIMB_GAP` of the score ends the team checks.
ROUNDS, QUICK_SEEN, CLIMB_GAP = 25, 3, 2e-5
# The rounds of a climb's opening (`climb`'s `opening`), by which a search orders its teams before it
# plans the best of them to the end: the first purchase alone, or the first that raises the plan when
# earlier ones do not (under a reset cap the first MILP can stop on its node limit with nothing bought,
# and the account's own boards, up to a fifth below the team's plan, say nothing of the team). Its plan
# is scored exactly, and a longer climb never ranks below it (the board targets met, then the value).
OPENING = 1
# The fast planner under a reset cap (`_capped`): price rounds, the account's Act drops tried, the
# hulls bisected by price, the boards kept of each search.
CAPPED: dict[str, Any] = {"rounds": 5, "drops": 4, "hulls": 2, "tries": 0, "top": 2, "zdepth": "one"}
CAPPED_KEEP = 8
# The coupling of the members' cooldown vectors with the cards on their rate nodes (`couplings`): it
# prices the `COUPLED` vectors best screened under any of those cards, and a change below
# `COUPLE_MIN` score units is no term.
COUPLED, COUPLE_MIN = 32, 1.0
# `vectors`' last joint vectors and their shortenings: the screens of one plan's rate cards
# (`couplings`) give every cooldown count the same shortening, and one tuple of variants is set up
# once for all of its screens (`song._variant_cooldowns`, the kernel's array of them).
_shortened: tuple = (None, (), ())


class IllegalPlan(RuntimeError):
    """A plan that breaks a rule of the request: the row's error, never a plan served."""


# ------------------------------------------------------------------ the fast planner under a cap
def _flagged(packed, fix0=(), fix1=(), cap=None):
    """`packed` (`planfast.Packed`) with the nodes `fix0` banned and `fix1` held, and `cap` resets."""
    import numpy as np  # noqa: PLC0415
    import planfast  # noqa: PLC0415

    new = copy.copy(packed)
    view = np.frombuffer(packed.node_views, dtype=planfast._NODE_VIEW).copy()
    for bit, group in ((planfast.FIX0, fix0), (planfast.FIX1, fix1)):
        for c, n in group:
            b = packed.cids.index(c)
            view["flags"][packed.first[b] + packed.local[b][n]] |= bit
    if fix0:
        for c, n in fix0:
            b = packed.cids.index(c)
            view["flags"][packed.first[b] + packed.local[b][n]] &= ~np.uint32(planfast.FIX1)
    new.node_views = view.tobytes()
    if cap is not None:
        new.max_resets = cap
    return new


class _Capped:
    """One purchase's measured inputs (`static`, a `board_plan_fast._Static`, and its compiled image
    `packed`) under the reset cap `cap`: the fast planner with no cap (`free`), with the account's
    nodes held (`held`), and at a price per reset."""

    def __init__(self, static, packed, cap: int) -> None:
        import planfast  # noqa: PLC0415

        self.st, self.cap, self.pf = static, cap, planfast
        self.capped = packed
        self.free = copy.copy(packed)
        self.free.max_resets = -1
        self.own = {c: {n for n in b["owned"] if n != ROOT} for c, b in static.boards.items()}
        self.total = sum(len(v) for v in self.own.values())
        self.held = _flagged(
            self.free, fix1=[(c, n) for c, b in static.boards.items() for n in b["owned"] - b["fix0"]]
        )
        self.priced: dict = {}
        self.memo: dict = {}
        self.last: tuple | None = None

    def at(self, price: float):
        """The free image with every node of the account worth `price` more."""
        got = self.priced.get(price)
        if got is None:
            st = copy.copy(self.st)
            st.boards = {}
            for c, b in self.st.boards.items():
                own = self.own[c]
                st.boards[c] = (
                    dict(b, coef={n: (v + price if n in own else v) for n, v in b["coef"].items()})
                    if own
                    else b
                )
            got = self.priced[price] = self.free.revalued(st)
        return got

    def run(self, packed, price: float, tables, warm=None, depth=None, tries: int = 0) -> list:
        """`[(objective net of the price, resets, how it was found, boards)]` of the fast planner."""
        got = self.pf.found(packed, tables, depth or "quick", warm, tries=tries) or []
        out = []
        for v, kind, board in got:
            kept = sum(len(own & set(board[c]["nodes"])) for c, own in self.own.items() if own)
            out.append((v - price * kept, self.total - kept, kind, board))
        return out

    def subsets(self, c: str) -> list:
        """The sets of the account's Act nodes board `c` can drop within the cap:
        `[(resets, (cooldown count, rate) left, what the other nodes lost are worth, lost, a rate lost)]`."""
        got = self.memo.get(c)
        if got is None:
            b = self.st.boards[c]
            own = b["owned"] | {ROOT}
            cds = set(b["cds"])
            probs = b["probs"]
            free = [n for n in sorted(own) if (n in cds or n in probs) and n not in b["fix1"]]
            found: dict = {}
            full = frozenset(own)

            def close(sel, x):
                keep = sel - {x}
                seen = {ROOT}
                stack = [ROOT]
                while stack:
                    for m in b["adj"][stack.pop()]:
                        if m in keep and m not in seen:
                            seen.add(m)
                            stack.append(m)
                return frozenset(seen)

            todo = [full]
            found[full] = None
            while todo:
                sel = todo.pop()
                for x in free:
                    if x in sel:
                        k = close(sel, x)
                        if k not in found and len(full) - len(k) <= self.cap and not (full - k) & b["fix1"]:
                            found[k] = None
                            todo.append(k)
            got = []
            for sel in found:
                lost = full - sel
                got.append(
                    (
                        len(lost),
                        (sum(1 for n in b["cds"] if n in sel), sum(v for n, v in probs.items() if n in sel)),
                        sum(max(0.0, b["coef"].get(n, 0.0)) for n in sorted(lost) if n not in cds),
                        tuple((c, n) for n in sorted(lost)),
                        any(n in probs for n in lost),
                    )
                )
            self.memo[c] = got
        return got

    def drops(self, tables) -> list | None:
        """The best Act levels to drop to within the cap, by resets: `[(worth, resets, lost)]`."""
        out = []
        for c, table in (tables or {}).items():
            if c not in self.st.boards:
                continue
            ref = min(table.values())
            opts: dict = {}
            single = len({s for _k, s in table}) == 1
            for r, (k, s), worth, lost, prob in self.subsets(c):
                if prob and not single:
                    continue
                v = table.get((k, s))
                hard = 0
                if v is None:
                    ups = [x for (kk, ss), x in table.items() if kk >= k and ss >= s]
                    if not ups:
                        continue
                    v = max(ups)
                    hard = 1
                v -= worth + ref
                if (r, hard) not in opts or v > opts[r, hard][1]:
                    opts[r, hard] = (r, v, lost)
            if not opts:
                return None
            out.append(sorted(opts.values()))
        best = {0: (0.0, ())}
        for board_opts in out:
            new: dict = {}
            for r0, (v0, l0) in best.items():
                for r, v, lost in board_opts:
                    if r0 + r <= self.cap and (r0 + r not in new or v0 + v > new[r0 + r][0]):
                        new[r0 + r] = (v0 + v, l0 + lost)
            best = new
        got = []
        top = float("-inf")
        for r in sorted(best):
            v, lost = best[r]
            if v > top + 1e-6:
                got.append((v, r, lost))
                top = v
        return got

    def search(self, tables) -> list:
        """The plans within the cap, `[(objective, -resets, how it was found, boards)]`, best first.
        Kept for the tables it was last made with: a round asks for it once per start."""
        if self.last is None or self.last[0] != tables:
            self.last = ({c: dict(t) for c, t in tables.items()}, self._search(tables))
        return self.last[1]

    def _search(self, tables) -> list:
        cap, opt, found = self.cap, CAPPED, []

        def add(tag, got):
            found.extend((g[0], -g[1], tag + ":" + g[2], g[3]) for g in got if g[1] <= cap)
            return got

        drops = self.drops(tables)
        if not drops:
            return []
        drops = sorted(drops, key=lambda d: -d[0])[: opt["drops"]]
        zeros = []
        for v, r, lost in drops:
            # what comes off, banned; the rest of the account, held
            packed = _flagged(self.held, fix0=lost) if lost else self.held
            got = add(f"Z{r}", self.run(packed, 0.0, tables, depth=opt["zdepth"]))
            q = copy.copy(packed)
            q.max_resets = r
            got = got + add(f"z{r}", self.run(q, 0.0, tables, depth=opt["zdepth"]))
            got = [g for g in got if g[1] <= cap]
            zeros.append((max((g[0] for g in got), default=float("-inf")), v, r, lost))
        if cap > 0:
            zeros.sort(key=lambda z: (-z[0], -z[1]))
            for z0, v, r, lost in zeros[: opt["hulls"]]:
                if r >= cap:
                    continue
                free = add(
                    f"F{r}", self.run(_flagged(self.free, fix0=lost) if lost else self.free, 0.0, tables)
                )
                if not free or free[0][1] <= cap:
                    continue
                lo = (z0, r) if z0 > float("-inf") else None
                hi = (free[0][0], free[0][1])
                seen: set = set()
                p = 0.0
                q = None
                for k in range(opt["rounds"]):
                    if lo is None:
                        p = max(4 * p, hi[0] / max(1, hi[1]) * 0.05)
                    else:
                        p = (hi[0] - lo[0]) / (hi[1] - lo[1]) if hi[1] > lo[1] else 0
                    if p <= 0 or p in seen:
                        break
                    seen.add(p)
                    q = _flagged(self.at(p), fix0=lost)
                    got = add(f"p{r}.{k}={p:.0f}", self.run(q, p, tables))
                    if not got:
                        break
                    best = max(got, key=lambda g: g[0] - p * g[1])
                    if lo is not None and best[0] - p * best[1] <= lo[0] - p * lo[1] + 1e-6:
                        break
                    if best[1] <= cap:
                        lo = (best[0], best[1])
                    else:
                        hi = (best[0], best[1])
                if q is not None:
                    q = copy.copy(q)
                    q.max_resets = cap
                    add(f"pcap{r}", self.run(q, p, tables))
                    add(f"cap{r}", self.run(_flagged(self.capped, fix0=lost), 0.0, tables))
        found.sort(key=lambda g: g[:2], reverse=True)
        return found


class JointPolish(ee.Polish):
    """`Polish` as the joint planner uses it: its exact score, ranks and measurements. Under a reset
    cap the fast planner also buys at a price per reset and from the account's Act levels dropped
    within the cap (`_Capped`). For the Max (every ACTIVE fires), a member's Act table is measured at
    the rates the plan holds and read for every rate it could reach: the rate does not move the Max."""

    def __init__(self, plan, exact, account, singers=(), flow: bool = True, *, by_max: bool = False) -> None:
        super().__init__(plan, exact, account, singers, flow)
        self.by_max = by_max

    # what a pool's climb sets apart (`pool_climb.PoolPolish`): `quick`, its rounds buy with the fast
    # planner alone; `ring`, the purchases its rounds take turns with after the first; `couple`,
    # whether a purchase prices the vectors' change with the rate cards (`couplings`); `calls`, the
    # callbacks a MILP is stopped after (None: `CALLS`)
    quick = False
    ring: tuple[str, ...] = ("fast", "all")
    couple = True
    calls: int | None = None
    near = NEAR  # the reduced cost within which a purchase moves a column

    def screened(self, chars: Sequence[str], worth: Mapping) -> Mapping:
        """`vectors`' estimates as this measure reads them."""
        return worth

    def common(self, whole: Mapping, deal: Mapping) -> tuple[float, dict] | None:
        """The plan with another deal to try once per round, or None."""
        return None

    def _solve(self, static, tables, warm=None, tries: int = 0, without=None) -> list:
        import board_plan_fast as fast  # noqa: PLC0415

        out = super()._solve(static, tables, warm, tries, without)
        cap = self.plan.max_resets
        if cap is None:
            return out
        t0 = time.perf_counter()
        packed = getattr(static, "_packed", None) if without is None else None
        if packed is None:
            packed = fast._packed(self.plan).revalued(static, without)
        memo = static.__dict__.setdefault("_inputs", {}) if without is None else {}
        ctx = memo.get(cap)
        if ctx is None:
            ctx = memo[cap] = _Capped(static, packed, cap)
        seen: list = []
        for v, _r, _tag, b in ctx.search(tables):
            if b not in seen:
                seen.append(b)
                out.append((v, b))
            if len(seen) >= CAPPED_KEEP:
                break
        out.sort(key=lambda g: -g[0])
        self.clock["solve"] += time.perf_counter() - t0
        return out

    def levels(self, cid: str) -> dict:
        if not self.by_max:
            return super().levels(cid)
        static = self.inputs[0].boards[cid]
        held = set(self.whole[cid]["nodes"])
        cds, probs, ex = sorted(static["cds"]), static["probs"], self.exact
        mine = [n for n in cds if n in held]
        order = [*mine, *(n for n in cds if n not in mine)]
        now = {n for n in (*cds, *probs) if n in held}
        cur = {n for n in probs if n in held}
        reach = ee._reachable(probs)
        table = {}
        handle = ex.handle(self.whole, self.deal)
        if handle is None:
            return {}
        with handle:
            if handle.state is None:
                return {}
            for k in range(len(cds) + 1):
                changed = sorted(now ^ ({*order[:k]} | cur))
                got = handle.measure(nodes=[(ex.index[cid, n], int(n not in now)) for n in changed])
                if got is None:
                    continue
                for p in reach:
                    table[k, p] = got
        return table


# ------------------------------------------------------------------ the inputs of a purchase
def _reach(exact) -> tuple[dict, list]:
    """`({(chr, node): [((chr, socket), shape)]}, [(shape, permil, cards)])`: the sockets whose card
    covers each node, and the classes of the cards that can move."""
    got = exact.__dict__.get("_joint_reach")
    if got is None:
        from board_score_input import _hits  # noqa: PLC0415

        tree = exact.leaf.skilltree
        members = {m["name"]: tree["models"][m["model"]] for m in tree["members"]}
        area = {c: tree["connect"][tree["card_connect"][c]]["area"] for c in exact.cards}
        shapes: dict = {}
        for c in sorted(exact.cards):
            shapes.setdefault(area[c], len(shapes))
        hits = _hits(tree, members, exact.atlas.sockets, shapes)
        back = {i: k for k, i in exact.socket.items()}
        r = {
            key: [
                (back[i], sh)
                for i, sh in hits.get((exact.names[key[0]], *members[exact.names[key[0]]][key[1]]), ())
                if i in back
            ]
            for key in exact.index
        }
        kinds = [
            (shapes[area[pool[0]]], int(exact.cards[pool[0]][1]), list(pool))
            for pool in (exact.by_kind[k] for k in exact.kinds)
            if pool
        ]
        exact._joint_shape = {c: shapes[area[c]] for c in exact.cards}  # the pinned cards too
        got = exact._joint_reach = (r, kinds)
    return got


class _Rows:
    """A model's rows one after another, as HiGHS reads them: row `r` holds the columns
    `index[start[r]:start[r + 1]]` at `value[...]`, between `low[r]` and `high[r]`."""

    def __init__(self) -> None:
        self.start, self.index, self.value = array("i", [0]), array("i"), array("d")
        self.low, self.high = array("d"), array("d")

    def __len__(self) -> int:
        return len(self.low)

    def add(self, index: Sequence[int], value: Sequence[float], low: float, high: float) -> None:
        self.index.extend(index)
        self.value.extend(value)
        self.start.append(len(self.index))
        self.low.append(low)
        self.high.append(high)

    def cells(self, cells: Sequence[tuple[int, float]], low: float, high: float) -> None:
        self.add([i for i, _a in cells], [a for _i, a in cells], low, high)

    def board(self, fixed: tuple, first: int) -> None:
        """`_board_rows` of the board whose nodes are the columns from `first` on."""
        _off, ends, index, value, high, _spent = fixed
        self.start.frombytes((ends + self.start[-1]).tobytes())
        self.index.frombytes((index + first).tobytes())
        self.value.frombytes(value.tobytes())
        self.low.extend([-math.inf] * len(high))
        self.high.frombytes(high.tobytes())

    def arrays(self) -> tuple:
        """`(start, index, value, low, high)`."""
        import numpy as np  # noqa: PLC0415

        kinds = (np.int32, np.int32, np.float64, np.float64, np.float64)
        held = (self.start, self.index, self.value, self.low, self.high)
        return tuple(np.array(a, kind) for a, kind in zip(held, kinds))


# `_joined` by the board's nodes and their neighbours: the plans of a search share their boards
_JOINED: dict = {}
_JOINED_HELD = 4096


def _joined(b: Mapping) -> tuple:
    """`(off, ends, index, value)` of the rows that keep a plan of the board `b` in one piece
    (`board_plan_solver._connectivity`), each at most 0, its nodes numbered as the board lists them;
    `off`: the nodes no plan reaches."""
    import board_plan_solver as bps  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    key = tuple((n, tuple(b["adj"][n])) for n in b["nodes"])
    got = _JOINED.get(key)
    if got is None:
        at = {n: i for i, n in enumerate(b["nodes"])}
        unreach, prec, sep = bps._connectivity(b["adj"], b["nodes"])
        rows = _Rows()
        for w, u in prec:
            rows.add((at[w], at[u]), (1.0, -1.0), -math.inf, 0.0)
        for v, s in sep:
            rows.add([at[v], *(at[t] for t in s)], [1.0] + [-1.0] * len(s), -math.inf, 0.0)
        start, index, value, _low, _high = rows.arrays()
        if len(_JOINED) >= _JOINED_HELD:
            _JOINED.clear()
        got = _JOINED[key] = (np.array([at[n] for n in unreach], np.int32), start[1:], index, value)
    return got


def _board_rows(b: Mapping) -> tuple:
    """`(off, ends, index, value, high, spent)`: the rows of the board `b` alone that no measure of its
    nodes moves, its points and those of `_joined`, with the nodes no plan reaches and what the nodes
    cost of each currency, `(currency, nodes, amounts)`."""
    import numpy as np  # noqa: PLC0415

    off, ends, index, value = _joined(b)
    paid = [(i, p) for i, n in enumerate(b["nodes"]) if (p := b["pts"][n])]
    spent: dict = {}
    for i, n in enumerate(b["nodes"]):
        for cur, amount in b["mats"][n].items():
            spent.setdefault(cur, []).append((i, amount))
    return (
        off,
        np.concatenate([[0], ends]).astype(np.int32) + np.int32(len(paid)),
        np.concatenate([np.array([i for i, _p in paid], np.int32), index]),
        np.concatenate([np.array([p for _i, p in paid], float), value]),
        np.concatenate([[float(b["budget"])], np.zeros(len(ends))]),
        [
            (cur, np.array([i for i, _a in cells], np.int32), np.array([a for _i, a in cells], float))
            for cur, cells in spent.items()
        ],
    )


def level(static, cid: str, nodes) -> tuple[int, float]:
    """`(cooldown count, rate sum)` of board `cid` holding `nodes`."""
    b = static.boards[cid]
    n = set(nodes)
    return (sum(x in n for x in b["cds"]), sum(v for x, v in b["probs"].items() if x in n))


def vectors(q, static, tables, mult=None):
    """`(members, {cooldown counts: estimated score})`: every joint vector of the members' cooldown
    counts screened on the plan as it stands (`ExactBoards.screen`), or with the nodes' Connect
    multipliers `mult`; None without the screen."""
    global _shortened
    ex, chars = q.exact, sorted(tables)
    given_mult = mult
    if mult is None:
        mult = ex.multipliers(q.deal)
    worth = {}
    for cid in chars:
        cds = sorted(static.boards[cid]["cds"])
        mine = [n for n in cds if n in q.whole[cid]["nodes"]]
        given = [
            mult[ex.index[cid, n]] * ex.amount((cid, n), "cooldown_shorten")
            for n in (*mine, *(n for n in cds if n not in mine))
        ]
        worth[cid] = [sum(given[:k]) for k in range(len(cds) + 1)]
    key = tuple((ex.names[c], tuple(worth[c])) for c in chars)
    held = _shortened
    if held[0] == key:
        vs, shorten = held[1], held[2]
    else:
        vs = list(itertools.product(*(range(len(worth[c])) for c in chars)))
        shorten = tuple({ex.names[c]: worth[c][k] for c, k in zip(chars, v)} for v in vs)
        _shortened = (key, vs, shorten)
    got = ex.screen(q.whole, q.deal, shorten, mult=given_mult)
    if not got:
        return None
    # a pool's measure adds what its other charts say of each vector (`pool_climb.PoolCounts`)
    worth_of = dict(zip(vs, got))
    return chars, q.screened(chars, worth_of)


def couplings(q, static, tables, vecs) -> tuple | None:
    """What each card a member's rate node can take (or none) changes in the value of every joint
    cooldown vector: `(the vectors priced, [(socket, the kinds that reach its rate nodes, the kind
    there now or None, {kind or None: {vector: change}}, {kind or None: {rate node held: the permil
    it gives there}})])`, the vectors priced being the `COUPLED` best screened under any of those
    cards, the plan's own vector among them. A vector is valued at the plan's cards; this is the
    whole of a card's rate share, the chance of each activation times how many there are and when,
    screened with the card's multiplier on every rate node it covers at once. The purchase prices
    those nodes' cards by it alone, each node its part of it (`parts`):
    a share measured node by node around the plan (`rates`) misses how the activations
    flatten as the chance grows. Only the rate nodes' multipliers move here (a card's other nodes
    are the purchase's own terms), and a card of a kind that reaches none of them is none for them.
    For the expectation only: by the Max every ACTIVE fires, whatever its rate. None where no card
    reaches a member's rate node."""
    import numpy as np  # noqa: PLC0415

    ex, deal = q.exact, q.deal
    reaches, kinds = _reach(ex)
    names, base = vecs
    now = tuple(level(static, c, q.whole[c]["nodes"])[0] for c in names)
    covers: dict = {}  # {socket: {rate node held: the shapes that reach it from there}}
    for c in names:
        held = set(q.whole[c]["nodes"])
        for n in sorted(static.boards[c]["probs"]):
            if n in held:
                for s, sh in reaches.get((c, n), ()):
                    if s not in ex.held:
                        covers.setdefault(s, {}).setdefault((c, n), set()).add(sh)
    if not covers:
        return None
    # the plan's permil on every node, as `hb_place` adds them
    permil = np.rint(np.array(ex.multipliers(deal), float) * 1000.0 - 1000.0)
    screened: dict = {}  # the same permils on the same rate nodes are the same screen
    sockets = []
    for s, nodes in sorted(covers.items()):
        rate_kinds = [j for j, (sh, _p, _c) in enumerate(kinds) if any(sh in shs for shs in nodes.values())]
        sitting = deal.get(s)
        here = next((j for j in rate_kinds if sitting in kinds[j][2]), None)

        def gives(j, shapes):
            return kinds[j][1] if j is not None and kinds[j][0] in shapes else 0

        values = {}
        for j in (None, *rate_kinds):
            if j == here:
                continue
            key = tuple(
                (ex.index[k], gives(j, shapes) - gives(here, shapes)) for k, shapes in sorted(nodes.items())
            )
            if key not in screened:
                m = permil.copy()
                for i, d in key:
                    m[i] += d
                got = vectors(q, static, tables, (1000.0 + m) / 1000.0)
                screened[key] = None if got is None else got[1]
            if screened[key] is not None:
                values[j] = screened[key]
        if values:
            given = {
                j: {k: gives(j, shapes) for k, shapes in sorted(nodes.items())} for j in (None, *rate_kinds)
            }
            sockets.append((s, rate_kinds, here, values, given))
    if not sockets:
        return None
    best = {
        v: max([w] + [got[v] for _s, _k, _h, values, _n in sockets for got in values.values()])
        for v, w in base.items()
    }
    coupled = sorted(best, key=lambda v: (-best[v], v))[:COUPLED]
    if now not in coupled:
        coupled.append(now)
    out = []
    for s, rate_kinds, here, values, given in sockets:
        change = {j: {v: got[v] - base[v] for v in coupled} for j, got in values.items()}
        if any(abs(d) >= COUPLE_MIN for ch in change.values() for d in ch.values()):
            out.append((s, rate_kinds, here, change, given))
    return (coupled, out) if out else None


def rates(q, static, held):
    """The members' Act tables, `q.levels(cid) or held[cid]`, at their rates without a card on the
    rate nodes, and what a card adds to each rate node per unit of its multiplier. A member with a
    card on a socket that covers a rate node is measured without it, and with the cards where
    they are only when that table comes out empty: each member's table is measured once. By the Max
    no chance is worth anything: the table is the plan's, and the cards add nothing to a rate."""
    if q.by_max:
        return {c: (q.levels(c) or held[c]) for c in held}, {}
    ex, deal = q.exact, q.deal
    mult = ex.multipliers(deal)
    extra = {}
    reaches = _reach(ex)[0]
    out = {}
    for cid in held:
        probs = static.boards[cid]["probs"]
        socks = {s for n in probs for s, _sh in reaches.get((cid, n), ())}
        bare = None
        if any(s in deal for s in socks):
            q.deal = {k: v for k, v in deal.items() if k not in socks}
            try:
                bare = q.levels(cid)
            finally:
                q.deal = deal
        out[cid] = bare or q.levels(cid) or held[cid]
        if not socks:
            continue
        cover = [n for n in sorted(probs) if reaches.get((cid, n))]
        mine = set(q.whole[cid]["nodes"])
        with ex.handle(q.whole, deal) as h:
            if h.state is None:
                continue
            here = h.measure()
            for n in cover:
                m = mult[ex.index[cid, n]] or 1.0
                i = ex.index[cid, n]
                got = h.measure(nodes=[(i, 0 if n in mine else 1)])
                if got is None or here is None:
                    continue
                d = (here - got) if n in mine else (got - here)
                if m > 1.0:  # the card's share: what the node moves with it less what it moves without
                    k, p = level(static, cid, mine)
                    t = out[cid]
                    o = (k, p - probs[n]) if n in mine else (k, p + probs[n])
                    plain = (t[k, p] - t[o]) * (1 if n in mine else -1) if o in t and (k, p) in t else d / m
                    extra[cid, n] = max(0.0, d - plain) / (m - 1.0)
                else:
                    extra[cid, n] = max(0.0, d)
    return out, extra


def by_count(tables, levels) -> tuple[dict, dict]:
    """The members' Act tables and levels with one entry for each cooldown count, at the rate 0: by
    the Max every rate is worth the same, and equal columns are only ties for the MILP to search."""
    return (
        {c: {(k, 0): t.get((k, levels[c][1]), v) for (k, _p), v in t.items()} for c, t in tables.items()},
        {c: (k, 0) for c, (k, _p) in levels.items()},
    )


def worn_rates(q, static, held):
    """The inputs of a purchase that leaves the cards on the members' rate nodes where they are:
    `(static, the members' Act tables, the sockets whose card reaches a rate node)`, every rate node
    at the chance its card gives it and every table measured with the cards on. None when no card is
    on one or a table cannot be measured. `rates` measures the levels on bare nodes and adds each
    card's share to them: the sum of chances a level is read by is then not the one the plan plays
    with."""
    ex = q.exact
    mult = ex.multipliers(q.deal)
    reaches = _reach(ex)[0]
    if not any(
        n in q.whole[c]["nodes"] and mult[ex.index[c, n]] > 1 for c in held for n in static.boards[c]["probs"]
    ):
        return None
    worn = copy.copy(static)
    worn.boards = dict(static.boards)
    still = set()
    for c in held:
        probs = static.boards[c]["probs"]
        worn.boards[c] = dict(
            static.boards[c],
            probs={n: round(v * (mult[ex.index[c, n]] or 1.0)) for n, v in probs.items()},
        )
        still.update(s for n in probs for s, _sh in reaches.get((c, n), ()))
    inputs, q.inputs = q.inputs, (worn, held)
    tables = {c: q.levels(c) for c in held}
    if not all(tables.values()):
        q.inputs = inputs
        return None
    return worn, tables, still


# ------------------------------------------------------------------ the MILPs
class _Model:
    """One purchase's HiGHS model and the solves of it: `beat` interrupts a MILP after `most`
    callbacks (None: `CALLS`), and `relax` a relaxation after `STEPS` iterations."""

    def __init__(self, highspy, most: int | None = None) -> None:
        self.limit = CALLS if most is None else most
        self.h = h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        h.setOptionValue("threads", 1)
        h.setOptionValue("mip_allow_restart", False)
        h.setOptionValue("mip_max_nodes", NODES)
        h.setOptionValue("mip_rel_gap", GAP)
        # the work limits above stop every solve that advances; the clock, one that goes round (`HUNG`)
        self.calls = 0
        self.milps = 0
        self.stopped = 0
        self.stuck = 0
        # HiGHS holds the callback, and this object holds HiGHS: held outright, the two are a cycle
        # that only the cyclic collector frees, and a search worker keeps what it has loaded away
        # from that collector. Held weakly, the solver's memory goes with the purchase
        me = weakref.ref(self)
        h.cbMipInterrupt += lambda e: me().beat(e)  # type: ignore[union-attr]

    def beat(self, e) -> None:
        # HiGHS keeps the last solve's interrupt: left set, it stops this one at its first callback
        e.interrupt(False)
        self.calls += 1
        if self.calls >= self.limit:
            e.interrupt()

    def run(self) -> None:
        """One MILP, its callbacks counted from zero: no solve spends another's `most`. One the clock
        stops (`HUNG`) is solved again from the start the first try had, not from what that try reached."""
        import board_plan_solver as bps  # noqa: PLC0415

        h = self.h
        start = h.getSolution()
        seeds, clock = list(SEEDS), HUNG
        while True:
            self.calls = 0
            h.setOptionValue("random_seed", seeds[0])
            h.setOptionValue("presolve", "off" if len(seeds) == len(SEEDS) - 1 else "choose")
            began = time.thread_time()
            try:
                _run(h, clock if seeds[1:] else bps.MILP_HANG)
                break
            except bps.SolverHung:
                if not seeds[1:] or clock > bps.MILP_HANG:
                    raise
            if time.thread_time() - began >= 0.75 * HUNG:
                seeds, clock = seeds[1:], HUNG
            else:
                clock *= 2
            h.clearSolver()
            if start.value_valid:
                h.setSolution(start)
        h.setOptionValue("random_seed", SEEDS[0])
        h.setOptionValue("presolve", "choose")  # HiGHS's own default
        self.milps += 1
        self.stopped += self.calls >= self.limit

    def relax(self):
        """The model's relaxation, its columns set continuous: HiGHS's solution, or None without an
        optimal one. One past `STEPS` iterations is solved again from nothing, once."""
        h = self.h
        h.setOptionValue("simplex_iteration_limit", STEPS)
        for again in (False, True):
            _run(h, relaxed=True)
            if h.getModelStatus().name != "kIterationLimit":
                break
            self.stuck += 1
            if not again:
                h.clearSolver()
        h.setOptionValue("simplex_iteration_limit", UNLIMITED)  # a MILP has its own limits
        s = h.getSolution()
        return s if h.getModelStatus().name == "kOptimal" and s.value_valid and s.dual_valid else None


def _run(h, clock: float | None = None, *, relaxed: bool = False) -> None:
    """`h.run()`; `SolverHung` for a solve without an end in `clock` seconds (None: `MILP_HANG`).
    `relaxed`: the model has no integer column."""
    import board_plan_solver as bps  # noqa: PLC0415

    clock = clock or bps.MILP_HANG
    # HiGHS counts a MILP's limit from the start of its run, and holds a relaxation's against the time of
    # every run of the model (`getRunTime`)
    h.setOptionValue("time_limit", clock + (h.getRunTime() if relaxed else 0.0))
    h.run()
    if h.getModelStatus().name == "kTimeLimit":
        raise bps.SolverHung(f"a board plan's solve did not finish in {clock:.0f} s")


def _pass(highspy, h, cost, low, high, rows, isint) -> None:
    """The model to maximise, given to HiGHS as the arrays it copies (`_Rows.arrays`): a `HighsLp`'s
    vectors take an array number by number."""
    import numpy as np  # noqa: PLC0415

    start, index, value, lower, upper = rows
    form, sense = int(highspy.MatrixFormat.kRowwise), int(highspy.ObjSense.kMaximize)
    size = (len(cost), len(lower), len(index), form, sense, 0.0)
    h.passModel(*size, cost, low, high, lower, upper, start, index, value, isint.astype(np.int32))


class _Board:
    """One board of a purchase alone: its nodes with its own cards and levels, under the rows that
    hold nothing of another board."""

    def __init__(self, highspy, rows_of, take, cols, low, high, isint) -> None:
        import numpy as np  # noqa: PLC0415

        st, ix, va, lower, upper = rows_of
        self.cols = cols
        self.every = np.arange(len(cols), dtype=np.int32)
        at = np.full(len(low), -1, dtype=np.int32)
        at[cols] = self.every
        cells = np.concatenate([np.arange(st[r], st[r + 1]) for r in take])
        ends = np.concatenate([[0], np.cumsum(st[take + 1] - st[take])]).astype(np.int32)
        rows = (ends, at[ix[cells]], va[cells], lower[take], upper[take])
        self.h = h = highspy.Highs()
        for k, v in {
            "output_flag": False,
            "threads": 1,
            "mip_allow_restart": False,
            "mip_max_nodes": NODES,
            "mip_rel_gap": 0.0,
            "mip_abs_gap": CUT_GAP,
            **HIGHS_OPTIONS,
        }.items():
            h.setOptionValue(k, v)
        _pass(highspy, h, np.zeros(len(cols)), low[cols], high[cols], rows, isint[cols])

    def most(self, worth) -> float:
        """No plan of the board is worth more than this at the prices `worth` of its columns."""
        self.h.changeColsCost(len(worth), self.every, worth)
        _run(self.h)
        return self.h.getInfo().mip_dual_bound


def _relaxed(highspy, model, rows_of, cost, owner, low, high, isint, boards):
    """The relaxation with its boards' cuts: `(objective, solution, reduced costs)`, or None without
    an optimal one. The rows left at `model` are the cuts': where the relaxation holds a board in
    fractions, the board's columns, at the prices the rows it shares put on them, are worth at most
    its best plan alone (`_Board.most`). Every plan of the purchase meets a cut; `boards` keeps the
    boards' models between calls."""
    import numpy as np  # noqa: PLC0415

    h = model.h
    st, ix, va = rows_of[:3]
    m, n = len(st) - 1, len(cost)
    row = np.repeat(np.arange(m), np.diff(st))
    least, most = np.full(m, n), np.full(m, -1)
    np.minimum.at(least, row, owner[ix])
    np.maximum.at(most, row, owner[ix])
    inside = np.where(least == most, least, -1)  # the board whose columns alone a row holds
    shared = inside[row] < 0

    def solved():
        s = model.relax()
        if s is None:
            return None
        z = h.getInfo().objective_function_value
        return z, np.array(s.col_value), np.array(s.col_dual), np.array(s.row_dual)

    got = solved()
    if got is None:
        return None
    _z, x, _rc, dual = got
    net = cost - np.bincount(ix[shared], weights=(va * dual[row])[shared], minlength=n)
    cuts = 0
    for b in np.unique(owner[isint & (np.abs(x - np.round(x)) > 1e-6) & (owner >= 0)]):
        if b not in boards:
            take, cols = np.nonzero(inside == b)[0], np.nonzero(owner == b)[0]
            boards[b] = _Board(highspy, rows_of, take, cols, low, high, isint)
        cols = boards[b].cols
        worth = np.round(net[cols], 2)
        worth[np.abs(worth) < 0.02] = 0.0  # the cut stays valid at any prices: these are noise
        top = boards[b].most(worth)
        if worth @ x[cols] - top > CUT_LEAST:
            k = np.nonzero(worth)[0]
            size = max(1.0, np.abs(worth).max() / 100)
            h.addRow(-np.inf, (top + 1e-3) / size, len(k), cols[k].astype(np.int32), worth[k] / size)
            cuts += 1
    if cuts:
        got = solved()
    return got and got[:3]


def _purchases(
    q, plan, exact, static, tables, whole, deal, cap, levels, vecs, extra, mode, couple=None, still=()
):
    """The purchases of one step around the plan `whole` with the cards `deal`: a generator of
    `(boards, cards)` (or None where nothing was bought), best first. `mode`: "first" (the members'
    Act levels by their joint cooldown vectors), "all" (everything) or "team" (the team's boards and
    every card; the bench may buy, never drop). A "team" purchase is sent how many members may leave
    their level, and buys again. `couple`: `couplings`, the vectors' change with the rate cards.
    `still`: the sockets whose card stays (`worn_rates`)."""
    import board_plan_solver as bps  # noqa: PLC0415
    import highspy  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    reaches, kinds = _reach(exact)
    mult = exact.multipliers(deal)
    chrs = set(static.boards)
    model = _Model(highspy, getattr(q, "calls", None))
    around = getattr(q, "near", NEAR)
    left = LEFT if around == NEAR else WIDER_LEFT
    h = model.h
    rows = _Rows()
    # the rows no measure moves, kept with the plan's boards: its purchases share them
    fixed = static.fixed_rows
    lo, up, obj, integ, start = [], [], [], [], []
    owner: list = []  # each column's board, -1 for those of none
    number = {c: i for i, c in enumerate(sorted(static.boards))}

    def col(lower, upper, c, i, s=0.0, of=None):
        owner.append(number.get(of, -1))
        lo.append(lower)
        up.append(upper)
        obj.append(c)
        integ.append(i)
        start.append(s)
        return len(lo) - 1

    held = {c: set(v["nodes"]) for c, v in whole.items()}
    x: dict = {}
    drop = []
    wal: dict = {c: (array("i"), array("d")) for c in static.currencies}
    capr: list = [[] for _ in static.caps]
    keep = bps.TIE_BREAK + plan.reset_penalty
    # the nodes asked for are a row, not a prize: `want` those the plan must hold
    want = {
        (c, n)
        for c, ns in plan.targets.items()
        if c in chrs
        for n, how in ns.items()
        if n in static.boards[c]["coef"] and (how == "buy" or n in set(plan.owned.get(c) or ()))
    }

    # each board's coefficients, with no prize for the nodes asked for
    coefs = {cid: b["coef"] for cid, b in static.boards.items()}
    for cid, n in want:
        if coefs[cid] is static.boards[cid]["coef"]:
            coefs[cid] = dict(coefs[cid])
        coefs[cid][n] -= bps.TARGET_BONUS

    # what each node is worth per unit of its multiplier
    unit = {}
    for cid, b in sorted(static.boards.items()):
        coef, owned, cds, probs = coefs[cid], b["owned"], set(b["cds"]), b["probs"]
        for n in b["nodes"]:
            i = exact.index.get((cid, n))
            if i is None or n.startswith("S-"):
                continue
            m = mult[i] or 1.0
            if n in cds or n in probs:
                d = (extra or {}).get(
                    (cid, n), 0.0
                )  # the card's share alone: the rate without it is in the table
                if d > 1:
                    unit[cid, n] = (d, True)
            else:
                c0 = coef.get(n, 0.0) - (keep if n in owned else -bps.TIE_BREAK)
                if c0 > 1:
                    unit[cid, n] = (c0 / m, False)
    for cid, b in sorted(static.boards.items()):
        own = held.get(cid, ())
        first = len(lo)
        coef, owned, capn, fix0, fix1 = coefs[cid], b["owned"], b["capn"], b["fix0"], b["fix1"]
        for n in b["nodes"]:
            lower, upper = (1, 1) if n == static.root else (0, 1)
            if n in fix0:
                lower, upper = 0, 0
            if n in fix1:
                lower, upper = 1, 1
            c = coef.get(n, 0.0)
            g = unit.get((cid, n))
            if n.startswith("S-"):
                c = keep if n in owned else -bps.TIE_BREAK  # its worth is the cards'
            elif g and not g[1]:
                c -= g[0] * ((mult[exact.index[cid, n]] or 1.0) - 1.0)
            x[cid, n] = here = col(lower, upper, c, 1, float(n in own or n == static.root), cid)
            if n in owned and n != static.root:
                drop.append(here)
            for i, a in capn.get(n, ()):
                capr[i].append(
                    (here, a / (mult[exact.index[cid, n]] or 1.0) if (cid, n) in exact.index else a)
                )
        alone = fixed.get(cid)
        if alone is None:
            alone = fixed[cid] = _board_rows(b)
        for i in alone[0].tolist():
            up[first + i] = 0
        rows.board(alone, first)
        for cur, index, amounts in alone[-1]:
            wal[cur][0].frombytes((index + first).tobytes())
            wal[cur][1].frombytes(amounts.tobytes())
    # cards: only in sockets that cover a node worth something
    cover: dict = {}
    for key in set(unit) | {(c, n) for c, b in static.boards.items() for n in b["capn"]}:
        if key not in x:
            continue
        for s, sh in reaches.get(key, ()):
            if s[0] in chrs and s in x and s not in exact.held:
                cover.setdefault((key, s), set()).add(sh)
    socks = sorted({s for _k, s in cover})
    use: dict = {}
    pool: dict = {j: [] for j in range(len(kinds))}
    seen = {s: {sh for (_k, t), v in cover.items() if t == s for sh in v} for s in socks}
    for s in socks:
        row = []
        for j, (sh, _pm, _cards) in enumerate(kinds):
            if sh not in seen[s]:
                continue
            use[s, j] = col(0, 1, 0.0, 1, float(deal.get(s) in kinds[j][2]), s[0])
            row.append((use[s, j], 1))
            pool[j].append((use[s, j], 1))
        rows.cells([*row, (x[s], -1)], -np.inf, 0)
    for j, r in pool.items():
        if len(r) > len(kinds[j][2]):
            rows.cells(r, -np.inf, len(kinds[j][2]))
    now_at = {s: next((j for j, k in enumerate(kinds) if c in k[2]), None) for s, c in deal.items()}
    # a rate node's card where `couple` prices it is the coupling's term, not the node's share
    priced = set()
    for s, rate_kinds, here, _change, given in couple[1] if vecs and couple else ():
        rated = [k for k in rate_kinds if (s, k) in use]
        if rated and (here is None or here in rated):
            priced.update((k, s) for k in given[None])
    for (key, s), shp in sorted(cover.items(), key=lambda t: (t[0][0], t[0][1])):
        have = [
            (use[s, j], kinds[j][1] / 1000.0)
            for j in range(len(kinds))
            if (s, j) in use and kinds[j][0] in shp
        ]
        if not have:
            continue
        top = max(a for _i, a in have)
        g = unit.get(key)
        j = now_at.get(s)
        val = (
            kinds[j][1] / 1000.0
            if j is not None and kinds[j][0] in shp and key[1] in held.get(key[0], ())
            else 0.0
        )
        p = col(0, top, g[0] if g and (key, s) not in priced else 0.0, 0, val, key[0])
        rows.add((p, x[key]), (1, -top), -np.inf, 0)
        rows.cells([(p, 1), *((i, -a) for i, a in have)], -np.inf, 0)
        b = static.boards[key[0]]
        for i, a in b["capn"].get(key[1], ()):
            capr[i].append((p, a / (mult[exact.index[key]] or 1.0)))
    # a pinned card has no column (its socket is not dealt), but it still multiplies the nodes it
    # covers while the node and its socket are in the plan: p <= a*x[node], p <= a*x[socket]
    for key in sorted(set(unit) | {(c, n) for c, b in static.boards.items() for n in b["capn"]}):
        g = unit.get(key)
        if key not in x:
            continue
        for s, sh in reaches.get(key, ()):
            card = exact.held.get(s)
            if card is None or s not in x or exact._joint_shape.get(card) != sh:
                continue
            a = int(exact.cards[card][1]) / 1000.0
            on = float(key[1] in held.get(key[0], ()) and (s[1] == static.root or s[1] in held.get(s[0], ())))
            p = col(0, a, g[0] if g else 0.0, 0, a * on, key[0])
            rows.add((p, x[key]), (1, -a), -np.inf, 0)
            rows.add((p, x[s]), (1, -a), -np.inf, 0)
            for i, a2 in static.boards[key[0]]["capn"].get(key[1], ()):
                capr[i].append((p, a2 / (mult[exact.index[key]] or 1.0) if key in exact.index else a2))
    if plan.wallet is not None:
        for cur, (index, amounts) in wal.items():
            if index:
                rows.add(index, amounts, -np.inf, plan.wallet[cur])
    for (slope, c), t in zip(static.caps, capr):
        if t and slope > 0:
            y = col(0, c, slope, 0, min(c, sum(start[i] * a for i, a in t)))
            rows.cells([(y, 1), *((i, -a) for i, a in t)], -np.inf, 0)
    if cap is not None and drop:
        rows.add(drop, [1] * len(drop), len(drop) - cap, np.inf)
    allz = {}
    stay = []
    for cid, table in sorted((tables or {}).items()):
        b = static.boards.get(cid)
        if b is None or not table:
            continue
        lv0 = levels[cid]
        if vecs:
            z = {
                (k, p): col(0, 1, v - table.get((k, lv0[1]), v), 1, float((k, p) == lv0), cid)
                for (k, p), v in table.items()
            }
        else:
            ref = min(table.values())
            z = {lv: col(0, 1, v - ref, 1, float(lv == lv0), cid) for lv, v in table.items()}
        allz[cid] = z
        if lv0 in z:
            stay.append((z[lv0], 1))
        rows.add(list(z.values()), [1] * len(z), 1, 1)
        rows.cells([(x[cid, n], 1) for n in b["cds"]] + [(i, -k) for (k, _s), i in z.items() if k], 0, 0)
        if any(p for _k, p in z):  # tables of one rate (`by_count`) go with any rate nodes
            rows.cells(
                [(x[cid, n], v) for n, v in b["probs"].items()] + [(i, -s) for (_k, s), i in z.items() if s],
                0,
                0,
            )
    y = {}
    if vecs:
        names, values = vecs
        ref = min(values.values())
        cur = tuple(levels[c][0] for c in names)
        y = {v: col(0, 1, w - ref, 0, float(v == cur)) for v, w in values.items()}
        rows.add(list(y.values()), [1] * len(y), 1, 1)
        for j, cid in enumerate(names):
            for k in sorted({v[j] for v in values}):
                rows.cells(
                    [(i, 1) for v, i in y.items() if v[j] == k]
                    + [(i, -1) for (kk, _p), i in allz[cid].items() if kk == k],
                    0,
                    0,
                )
        # each rate socket's card (or none) with the vector bought, as one distribution over both:
        # w[card, vector] sums to the card's choice over the vectors and to the vector's over the
        # cards (the vectors not priced, one bucket), priced at the card's change on that vector
        # past its change on the plan's vector; that one is the card's own term, against no card
        if couple:
            coupled, terms = couple

            def held_for(d, on, rate, warm):
                # the change holds node by node while the plan keeps the rate nodes it comes from,
                # each worth its part: a gain is earned at most where `on` and the node are bought,
                # a loss is paid at least there; a node sold takes its part alone with it
                for node, part in rate.items():
                    t = col(0, 1, part * d, 0, warm)
                    if d > 0:
                        rows.add((t, on), (1, -1), -np.inf, 0)
                        rows.add((t, node), (1, -1), -np.inf, 0)
                    else:
                        rows.add((t, on, node), (1, -1, -1), -1, np.inf)

            def parts(given, one, other):
                # the rate nodes where two cards (or none) differ, each with its part of what
                # changes between them: its rate by the difference of the multipliers. A node
                # neither covers, or both alike, has no part
                by = {
                    k: abs(m - given[other][k]) * static.boards[k[0]]["probs"][k[1]]
                    for k, m in given[one].items()
                }
                whole = sum(by.values())
                return {x[k]: d / whole for k, d in by.items() if d}

            for s, rate_kinds, here, change, given in terms:
                rated = [k for k in rate_kinds if (s, k) in use]
                if not rated or (here is not None and here not in rated):
                    continue  # the card there cannot leave, or none can come: the rate stays
                at = [*coupled, None]  # None: every vector not priced
                none = change.get(None, {}).get(cur, 0.0)
                for o in rated:
                    own = change.get(o, {}).get(cur, 0.0)
                    if abs(own - none) >= COUPLE_MIN:
                        held_for(own - none, use[s, o], parts(given, o, None), float(o == here))
                past = {
                    o: {v: d - ch.get(cur, 0.0) for v, d in ch.items()}
                    for o, ch in change.items()
                    if o is None or o in rated
                }
                if all(abs(d) < COUPLE_MIN for ch in past.values() for d in ch.values()):
                    continue  # every vector moves with the card as the plan's own does
                w = {}
                for o in (None, *rated):
                    moved = None  # what changes from the card there now to `o`, node by node
                    for v in at:
                        d = past.get(o, {}).get(v, 0.0) if v is not None else 0.0
                        on = o == here and (v == cur or (v is None and cur not in coupled))
                        w[o, v] = col(0, 1, 0.0, 0, float(on))
                        if abs(d) >= COUPLE_MIN:
                            if moved is None:
                                moved = parts(given, o, here)
                            held_for(d, w[o, v], moved, float(on))
                    if o is None:  # no such card: 1 - the cards that reach the rate nodes
                        rows.cells([(w[o, v], 1) for v in at] + [(use[s, k], 1) for k in rated], 1, 1)
                    else:
                        rows.cells([(w[o, v], 1) for v in at] + [(use[s, o], -1)], 0, 0)
                for v in coupled:
                    if v in y:
                        rows.cells([(w[o, v], 1) for o in (None, *rated)] + [(y[v], -1)], 0, 0)
    goal = len(rows)
    asked = [(x[k], 1) for k in sorted(want)]
    if asked:
        rows.cells(asked, 0, np.inf)
    trust = len(rows)
    if stay:
        rows.cells(stay, 0, np.inf)
    for (s, _j), i in use.items():
        if s in still:
            lo[i] = up[i] = start[i]
    n = len(lo)
    rows_of = rows.arrays()
    cost, low, high = np.array(obj, float), np.array(lo, float), np.array(up, float)
    isint = np.array(integ, bool)
    for k, v in HIGHS_OPTIONS.items():
        h.setOptionValue(k, v)
    _pass(highspy, h, cost, low, high, rows_of, isint)
    vals = np.array(start, float)
    idx = np.arange(n, dtype=np.int32)
    base = float(np.dot(vals, cost))
    every = np.arange(n, dtype=np.int32)
    # `HighsVarType`: 0 continuous, 1 integer
    real, kind = np.zeros(n, np.uint8), isint.astype(np.uint8)
    shown = max(levels and [abs(v) for t in (tables or {}).values() for v in t.values()] or [3e6])
    if mode == "team":
        # the team's boards and every card move; the bench drops nothing, but may buy what the
        # team's change frees in the wallet
        for (c, _k), i in x.items():
            if c not in (tables or {}):
                low[i] = vals[i]
                if vals[i] >= 0.5:
                    high[i] = vals[i]
        h.changeColsBounds(n, every, low, high)
    raised = False  # the purchase holds more of the nodes asked for than the start
    if asked:  # how many fit at once; from then on, that count is a row
        only = np.zeros(n)
        only[[i for i, _ in asked]] = 1.0
        h.changeColsCost(n, every, only)
        h.setSolution(n, idx, vals)
        model.run()
        # counted on the solution itself; without one (the count stopped the solve first), the
        # start's own count: a row every plan the start can reach meets
        got = h.getSolution()
        held_x = got.col_value if h.getInfo().primal_solution_status == 2 and got.value_valid else vals
        met = sum(held_x[i] > 0.5 for i, _ in asked)
        h.changeColsCost(n, every, cost)
        h.changeRowBounds(goal, met, np.inf)
        if met > sum(vals[i] > 0.5 for i, _ in asked):
            # the start breaks that row: the plan to improve on is the count's
            raised = True
            vals = np.array(held_x)
            vals[isint] = np.rint(vals[isint])
            base = float(np.dot(vals, cost))

    def plan_of(sol):
        w = {
            cid: {"nodes": sorted(k for k in b["nodes"] if sol[x[cid, k]] > 0.5), "slots": {}}
            for cid, b in static.boards.items()
        }
        took: dict = {}
        new: dict = {}
        for (s, j), i in use.items():
            if sol[i] > 0.5:
                took.setdefault(j, []).append(s)
        for j, ss in took.items():  # a card already there stays; the rest in order
            left = list(kinds[j][2])
            rest = []
            for s in ss:
                if deal.get(s) in left:
                    new[s] = deal[s]
                    left.remove(deal[s])
                else:
                    rest.append(s)
            for s in rest:
                new[s] = left.pop(0)
        used = set(new.values())
        for s, c in deal.items():  # a socket nothing of worth needs keeps its card while it is free
            if (
                s not in new
                and c not in used
                and s not in seen
                and (s[1] == "S-001" or s[1] in set(w.get(s[0], {"nodes": ()})["nodes"]))
            ):
                new[s] = c
                used.add(c)
        return w, new

    if mode == "first":
        # the members' cooldown vectors decide the purchase together: the best by their bound,
        # each bought with what its relaxation leaves integral
        h.changeColsIntegrality(n, every, real)
        s0 = model.relax()
        if s0 is None:
            # no relaxation to rank the vectors by: this purchase buys nothing
            h.changeColsIntegrality(n, every, kind)
            _count(plan, model)
            return
        rc0 = np.array(s0.col_dual)
        x0 = np.array(s0.col_value)
        pick = (
            {tuple(v): i for v, i in y.items()}
            if vecs
            else {lv: i for z in list(allz.values())[:1] for lv, i in z.items()}
        )
        order = sorted(pick.items(), key=lambda t: (-x0[t[1]], -rc0[t[1]], t[0]))[:VECTORS]
        bounds = []
        for v, i in order:
            one = np.array([i], dtype=np.int32)
            h.changeColsBounds(1, one, np.array([1.0]), np.array([1.0]))
            g = model.relax()
            if g is not None:
                bounds.append(
                    (
                        h.getInfo().objective_function_value,
                        v,
                        i,
                        np.array(g.col_value),
                        np.abs(np.array(g.col_dual)),
                    )
                )
            h.changeColsBounds(1, one, np.array([low[i]]), np.array([high[i]]))
        bounds.sort(key=lambda t: (-t[0], t[1]))
        done: list = []
        for z, v, i, xs, rc in bounds[:BOUGHT]:
            if done and z <= max(o for o, _s in done) + 1.0:
                continue  # its bound does not reach what is already bought
            sol = None
            for cut in (FIX, DELTA * shown, None):
                f0 = isint & (xs < low + 1e-7) & (rc > (np.inf if cut is None else cut))
                f1 = isint & (xs > high - 1e-7) & (rc > (np.inf if cut is None else cut))
                lower, upper = low.copy(), high.copy()
                upper[f0] = low[f0]
                lower[f1] = high[f1]
                lower[i] = upper[i] = 1.0
                h.changeColsBounds(n, every, lower, upper)
                h.changeColsIntegrality(n, every, kind)
                h.setOptionValue("mip_max_nodes", FIRST_NODES)
                h.setOptionValue("mip_rel_gap", GAP)
                if ((vals >= lower - 1e-6) & (vals <= upper + 1e-6)).all():
                    h.setSolution(n, idx, vals)
                model.run()
                if h.getInfo().primal_solution_status == 2 and h.getSolution().value_valid:
                    sol = list(h.getSolution().col_value)
                    break
            if sol is None:
                continue
            done.append((h.getInfo().objective_function_value, sol))
        _count(plan, model)
        done.sort(key=lambda t: -t[0])
        for _o, sol in done:
            yield plan_of(sol)
        return
    of = np.array(owner)
    boards: dict = {}
    m = None
    while True:
        h.changeColsIntegrality(n, every, real)
        got = _relaxed(highspy, model, rows_of, cost, of, low, high, isint, boards)
        h.changeColsIntegrality(n, every, kind)
        h.setOptionValue("mip_rel_gap", left)
        sol, best, worth = None, vals, base
        if raised:
            if m is None or sum(vals[i] > 0.5 for i, _ in stay) >= len(stay) - m:
                sol = list(vals)
            else:
                worth = -np.inf  # it moves more members than this purchase may: none to start from
        for wide in (False, True) if cap is not None and mode == "all" and around == NEAR else (False,):
            lower, upper = low.copy(), high.copy()
            if got is not None:
                z, xs, rc = got
                if np.isfinite(worth) and z - worth <= left * abs(worth):
                    break  # the bound leaves nothing to buy
                near = max(NEAR, SHARE * (z - worth)) if wide else around
                if raised:  # a plan made for its count alone is no neighbour: only what cannot pay stays out
                    near = max(NEAR, z - worth)
                f0 = isint & (xs < low + 1e-7) & (rc < -near) & (best < low + 0.5)
                f1 = isint & (xs > high - 1e-7) & (rc > near) & (best > high - 0.5)
                upper[f0] = low[f0]
                lower[f1] = high[f1]
            h.changeColsBounds(n, every, lower, upper)
            h.setOptionValue("mip_max_nodes", WIDE_NODES if wide else NODES)
            if np.isfinite(worth):
                h.setSolution(n, idx, best)
            model.run()
            if (
                h.getInfo().primal_solution_status == 2
                and h.getSolution().value_valid
                and h.getInfo().objective_function_value > worth - 1e-6
            ):
                sol = list(h.getSolution().col_value)
                best, worth = np.array(sol), h.getInfo().objective_function_value
            if got is None or raised:
                break  # nothing that could pay was fixed: that was the whole purchase
        _count(plan, model)
        out = plan_of(sol) if sol else None
        h.changeColsBounds(n, every, low, high)
        m = yield out
        if not stay:
            return
        h.changeRowBounds(trust, max(0, len(stay) - m), np.inf)


def _count(plan, model) -> None:
    """The plan's tally of MILPs, of those the callback count stopped and of the relaxations stopped
    at `STEPS` (`plan.clock["joint"]`)."""
    tally = plan.clock.setdefault("joint", {"milps": 0, "stopped": 0, "stuck": 0})
    tally["milps"] += model.milps
    tally["stopped"] += model.stopped
    tally["stuck"] += model.stuck
    model.milps = model.stopped = model.stuck = 0


# ------------------------------------------------------------------ the rules of the request
def check(q, plan, cap, asked, whole, deal) -> None:
    """Every rule of the request, checked on the plan that comes out; `IllegalPlan` on any broken.
    The wallet counts every node of the plan: with refunds it is the inventory plus what the owned
    nodes cost (`tree_optimise.respec_budget`), without them `_static` already prices the owned at 0."""
    import board_plan_fast as fast  # noqa: PLC0415

    static = fast._static(plan)
    root = static.root
    bad = []
    used: dict = {}
    drops = 0
    for c, b in static.boards.items():
        n = set(whole.get(c, {"nodes": ()})["nodes"]) | {root}
        if n - set(b["nodes"]):
            bad.append(f"{c} foreign node {sorted(n - set(b['nodes']))[:3]}")
            n &= set(b["nodes"])
        seen = {root}
        todo = [root]
        while todo:
            for m in b["adj"][todo.pop()]:
                if m in n and m not in seen:
                    seen.add(m)
                    todo.append(m)
        if n - seen:
            bad.append(f"{c} disconnected")
        if sum(b["pts"][x] for x in n) > b["budget"]:
            bad.append(f"{c} points")
        if n & set(b["fix0"]) or set(b["fix1"]) - n:
            bad.append(f"{c} a banned node bought or a held one dropped")
        for x in sorted(n):
            for cur, k in b["mats"][x].items():
                used[cur] = used.get(cur, 0) + k
        drops += len((set(b["owned"]) & set(b["nodes"])) - n)
    # `whole` comes from `plan.graphs`, and `_static` makes a board only for the characters with a
    # graph in the team or on the bench: one outside it keeps the account's nodes. Its cards are the
    # closed-socket rule's (a card in an open socket is legal)
    for c, v in sorted(whole.items()):
        if c in static.boards:
            continue
        mine, now = set(plan.owned.get(c) or ()) - {root}, set(v["nodes"]) - {root}
        if now != mine:
            bad.append(f"{c} a board off the plan changed (+{sorted(now - mine)} -{sorted(mine - now)})")
    for (c, s), card in sorted(deal.items()):
        if card not in q.exact.cards:
            bad.append(f"foreign card {card}")
        if c not in whole and c not in static.boards:
            bad.append(f"a card on a board off the plan {c}:{s}")
        if s != root and s not in set(whole.get(c, {"nodes": ()})["nodes"]):
            bad.append(f"a card in a closed socket {c}:{s}")
    if plan.wallet is not None:
        bad += [f"material {cur}" for cur, k in used.items() if k > plan.wallet[cur] + 1e-9]
    if cap is not None and drops > cap:
        bad.append(f"resets {drops} > {cap}")
    # the nodes asked for, to buy or to keep, weigh the same (`board_plan_solver.targets_met`): one
    # may make room for more of them, never for score
    met = sum(n in whole.get(c, {"nodes": ()})["nodes"] for c, n in asked)
    if met < sum(n in (plan.owned.get(c) or ()) for c, n in asked):
        bad.append("a node to keep was dropped")
    if not ee._keeps_pins(q.exact.cards, whole, deal):
        bad.append("a pinned card moved")
    if len(set(deal.values())) != len(deal):
        bad.append("a card twice")
    if bad:
        raise IllegalPlan(", ".join(bad))


class Stated:
    """A whole plan made somewhere else (`served`: its `whole`, `{chr: {nodes, slots}}`, and `optimal`), as
    `board_plan_solver.solve_team_board`'s `joint`: called with the plan's inputs it answers that plan, or
    raises `IllegalPlan` when it is not one of this request. `leaf`: the plan's (`Planner`); `deal`: its cards."""

    def __init__(self, leaf, served) -> None:
        self.leaf = leaf
        whole = served.get("whole") if isinstance(served, Mapping) else None
        if not (isinstance(whole, Mapping) and isinstance(served.get("optimal"), bool)):
            raise IllegalPlan("not a plan")
        self.optimal: bool = served["optimal"]
        self.whole: dict = {}
        for c, b in whole.items():
            nodes, slots = (b.get("nodes"), b.get("slots")) if isinstance(b, Mapping) else (None, None)
            if not (isinstance(nodes, list) and isinstance(slots, Mapping)):
                raise IllegalPlan(f"{c} is not a board")
            if not all(isinstance(x, str) for x in (*nodes, *slots, *slots.values())):
                raise IllegalPlan(f"{c} is not a board")
            if len(set(nodes)) != len(nodes) or ROOT not in nodes:
                raise IllegalPlan(f"{c} has a node twice or no root")
            if not all(s.startswith("S-") for s in slots):
                raise IllegalPlan(f"{c} has a card outside a socket")
            self.whole[c] = {"nodes": list(nodes), "slots": dict(slots)}
        self.deal = {(c, s): card for c, b in self.whole.items() for s, card in b["slots"].items()}

    def __call__(self, plan) -> dict:
        if set(self.whole) != set(plan.graphs):
            raise IllegalPlan(
                f"other boards than the account's: {sorted(set(self.whole) ^ set(plan.graphs))[:3]}"
            )
        asked = [(c, n) for c, ns in plan.targets.items() for n in ns]
        # `check` reads the account's cards alone of a purchase
        q = SimpleNamespace(exact=SimpleNamespace(cards=self.leaf.connect_cards or {}))
        check(q, plan, plan.max_resets, asked, self.whole, self.deal)
        return self.whole


# ------------------------------------------------------------------ the climb
# The joint cooldown vectors a fast round pins and buys again, and how many it tries for them, the
# best screened first (`_pinned_buys`)
PINNED, PINNED_TRIED = 2, 12
# The restarts of a fast round's second purchase, with the plan's own cooldown counts
# (`_held_buys`), and the part of the score a round must rise by to do without them
HELD_TRIES, FAST_GAP = 32, 3e-5


def _pinned_buys(q, static, full) -> list:
    """`[(estimate, boards)]`: for each of the `PINNED` joint cooldown vectors best screened on the
    plan (`vectors`) other than its own, the fast planner's best construction with every member's
    cooldown count pinned there."""
    if len(full) < 2:
        return []
    got = vectors(q, static, full)
    if got is None:
        return []
    names, worth = got
    now = tuple(level(static, c, q.whole[c]["nodes"])[0] for c in names)
    out: list = []
    # a vector with no construction takes no place
    for v in sorted((v for v in worth if v != now), key=lambda v: (-worth[v], v))[:PINNED_TRIED]:
        if len(out) >= PINNED:
            break
        tables = {c: {lv: x for lv, x in full[c].items() if lv[0] == k} for c, k in zip(names, v)}
        if not all(tables.values()):
            continue
        # from the plan, or from nothing when no pass from the plan reaches these counts
        pinned = {**full, **tables}
        built = q._solve(static, pinned, q.whole) or q._solve(static, pinned, None)
        if built:
            out.append(max(built, key=lambda x: x[0]))
    return out


def _held_buys(q, static, full) -> list:
    """`[(estimate, boards)]`: the fast planner's constructions from the plan with every member's
    cooldown count held and `HELD_TRIES` restarts. A local pass trades one node or path at a time, so
    several Act nodes given up for one ordinary node are out of its reach, and its restarts find them.
    They run only with the counts held: the levels' table is separable and errs most across counts, so
    a longer search over all of them returns what the table overrates."""
    now = {c: level(static, c, q.whole[c]["nodes"])[0] for c in full}
    tables = {c: {lv: x for lv, x in t.items() if lv[0] == now[c]} or t for c, t in full.items()}
    return sorted(q._solve(static, tables, q.whole, HELD_TRIES), key=lambda x: -x[0])[:QUICK_SEEN]


def climb(q, plan, exact, whole, deal, cap, *, opening: bool = False, wider: float | None = None):
    """`(rank, exact value, boards, cards)` of the best plan the purchases reach from `whole` with
    the cards `deal`, or None when the start cannot be scored. `q`: the team's `JointPolish`.
    `opening`: stop after the first `OPENING` rounds, or the first after them that raises the plan, for
    a plan that is compared and never served (its spare cards are not put back, nor its rules checked).
    `wider`: `whole` is a finished plan, and one whole purchase from it moves the columns within that reduced
    cost (`WIDER`)."""
    import board_plan_fast as bfast  # noqa: PLC0415

    asked = [(c, n) for c, ns in plan.targets.items() for n in ns]

    def rank(value, w, d):
        return (sum(c in w and n in w[c]["nodes"] for c, n in asked), *q.rank(value, w, d))

    def dealt_again(won):
        """The round's best plan with the pool's one deal of it, when that is worth more."""
        g = q.common(won[2], won[3]) if won else None
        if g:
            x = (rank(g[0], won[2], g[1]), g[0], won[2], g[1])
            if x[0] > won[0]:
                return x
        return won

    def little(won):
        """Whether `won` rises over the climb's best too little to go on for."""
        return won[0][0] == top[0][0] and won[1] - top[1] < FAST_GAP * top[1]

    q.whole = {c: {"nodes": sorted(v["nodes"])} for c, v in whole.items()}
    # with the cards in the same purchase, a yellow past the cap is worth nothing
    q.spares = frozenset()
    g = q.value(q.whole, deal)
    if g is None:
        return None
    q.best, q.deal = g
    top = (rank(q.best, q.whole, q.deal), q.best, q.whole, q.deal)
    # what the rounds buy with: the joint MILP and the fast planner, or the fast planner's alone
    ring = q.ring
    mode, at, quiet = ("fast" if q.quick else "first"), 0, 0
    if wider:
        mode, q.near = "all", wider
    last = None
    started = False  # a purchase of this climb has been scored
    unbought = top
    for turn in range(1 if wider else ROUNDS):
        if opening and turn >= OPENING and top is not unbought:
            break
        q.check_stop()
        if mode == "all" and last == (q.whole, q.deal):
            break  # the last full purchase was measured around this very plan
        around = (q.whole, q.deal)
        # every round reads the members' whole tables (`levels`, `rates`)
        q.inputs = q.measured(q.whole, q.deal, rates=False)
        if q.inputs is None:
            break
        static, held = q.inputs
        if mode == "fast":  # the nodes with the cards where they are: the compiled planner on the same values
            full = {c: (q.levels(c) or held[c]) for c in held}
            won = None
            tried = set()
            count = 0
            found = [x for warm in (1, 0) for x in q._solve(static, full, q.whole if warm else None, 0)]
            found.sort(key=lambda x: -x[0])
            if q.quick:
                # the joint cooldown counts the fast planner does not search: the `PINNED` vectors
                # best screened on the plan, each bought again with the members' counts pinned, and
                # each one's best construction scored beside the quick ones
                found = found[:QUICK_SEEN] + _pinned_buys(q, static, full)
            again = q.quick  # the second purchase is still to be made
            while found or again:
                if not found:
                    again = False
                    if won is None or won[0] <= top[0] or little(won):
                        found = _held_buys(q, static, full)
                    continue
                _est, bb = found.pop(0)
                w2 = {c: {"nodes": bb[c]["nodes"] if c in bb else v["nodes"]} for c, v in q.whole.items()}
                key = tuple((c, tuple(v["nodes"])) for c, v in sorted(w2.items()))
                if key in tried or w2 == q.whole or bfast.violations(ee._on(q.plan, static), full, bb):
                    continue
                tried.add(key)
                count += 1
                if count > QUICK_SEEN and not q.quick:
                    break
                g = q.value(w2, q.deal)
                if g:
                    x = (rank(g[0], w2, g[1]), g[0], w2, g[1])
                    if won is None or x[0] > won[0]:
                        won = x
            won = dealt_again(won)
            started = True
            up = bool(won and won[0] > top[0])
            small = q.quick and up and little(won)
            if up:
                assert won is not None
                top = won
                q.best, q.whole, q.deal = won[1:]
            quiet = 0 if up and not small else quiet + 1
            if quiet >= len(ring):
                break
            mode = ring[at % len(ring)]
            at += 1
            continue
        # the check of the team's boards reads the levels at the chances the plan plays with; the
        # Max has every ACTIVE fire, whatever its chance
        worn = worn_rates(q, static, held) if mode == "team" and not q.by_max else None
        extra: dict = {}
        still: set = set()
        if worn is not None:
            static, full, still = worn
        else:
            full, extra = rates(q, static, held)
        lv = {c: level(static, c, q.whole[c]["nodes"]) for c in held}
        if q.by_max:
            full, lv = by_count(full, lv)
        vecs = vectors(q, static, full) if len(full) > 1 else None
        priced = vecs and worn is None and q.couple and not q.by_max
        couple = couplings(q, static, full, vecs) if priced else None
        buy = _purchases(
            q, plan, exact, static, full, q.whole, q.deal, cap, lv, vecs, extra, mode, couple, still
        )
        won = None
        tried_buys: list = []
        for m in (None, 2, 1) if mode == "team" else (None,):
            try:
                got = next(buy) if m is None else buy.send(m)
            except StopIteration:
                break
            if got is None:
                continue
            bb, cards = got
            w2 = {c: {"nodes": bb[c]["nodes"] if c in bb else v["nodes"]} for c, v in q.whole.items()}
            if m is None and w2 == q.whole and started:
                break  # the whole purchase is this very plan
            if (w2, cards) in tried_buys or (w2 == q.whole and cards == q.deal):
                continue
            tried_buys.append((w2, cards))
            raw = None
            for d in (cards, q.deal, exact.leaf_deal(w2)):
                g = q.value(w2, d, wide=d is not q.deal)
                if g:
                    if raw is None:
                        raw = g[0]
                    x = (rank(g[0], w2, g[1]), g[0], w2, g[1])
                    if won is None or x[0] > won[0]:
                        won = x
            started = True
            if mode == "first":
                continue
            assert won is not None or raw is None
            if won and won[0] > top[0]:
                break
            if (
                m is None
                and raw is not None
                and won is not None
                and won[0][0] >= top[0][0]
                and won[1] >= top[1] - 0.5
            ):
                break  # a tie: the model is right, there is no other plan
        buy.close()
        won = dealt_again(won)
        up = bool(won and won[0] > top[0])
        small = up and won is not None and won[0][0] == top[0][0] and won[1] - top[1] < CLIMB_GAP * top[1]
        if up:
            assert won is not None
            top = won
            q.best, q.whole, q.deal = won[1:]
        if mode == "all":
            last = around  # if it rose, the new plan is measured again
        if mode in ("all", "team"):
            # what rises is measured again and checked by a team purchase, until it does not rise
            if up and small:
                break
            if not up and (mode == "team" or not won or won[1] >= top[1] - 0.5):
                break  # the same plan, or the check does not rise; if the score contradicts the full purchase, check the team
            mode = "team"
            continue
        quiet = 0 if up and not small else quiet + (mode != "first")
        if quiet >= len(ring):
            break
        mode = ring[at % len(ring)]
        at += 1
    if opening:
        return top
    # at the same score, every card of the account goes back to its socket
    g = q.value(q.whole, q.deal, restore=True)
    if g:
        x = (rank(g[0], q.whole, g[1]), g[0], q.whole, g[1])
        if x[0] > top[0]:
            top = x
            q.best, q.whole, q.deal = x[1:]
    check(q, plan, cap, asked, top[2], top[3])
    return top


class Planner:
    """The joint plan of one team on one chart of `leaf` (the leaf that judges the row, its
    objective's: `materials_plan.objective_leaf`), for `board_plan_solver.solve_team_board`'s
    `joint`: called with the plan's inputs, it returns the whole plan (`{chr: {nodes, slots}}`)
    or None when the start cannot be scored. `value` is the plan's exact score, `deal` its cards.
    `opening`: the climb's opening rounds alone (`climb`). `first`: the team's finished plan (a
    `common_board.payload`), bought from once more."""

    def __init__(
        self,
        leaf,
        by_id,
        tree_for,
        budget_for,
        leader_id,
        member_ids,
        chart,
        account,
        flow: bool = True,
        *,
        by_max: bool,
        opening: bool = False,
        first: Mapping | None = None,
    ) -> None:
        self.opening, self.first = opening, first
        self.leaf, self.by_id, self.tree_for, self.budget_for = leaf, by_id, tree_for, budget_for
        self.ids = (leader_id, *member_ids)
        self.chart, self.account, self.flow, self.by_max = chart, account, flow, by_max
        self.value: float | None = None
        self.deal: dict = {}

    def __call__(self, plan) -> dict | None:
        import board_plan_fast as fast  # noqa: PLC0415

        from hbuilder.domain.team import Team  # noqa: PLC0415

        plan = copy.copy(plan)
        plan.__dict__.pop("_ctx", None)
        static = fast._static(plan)
        start = {c: {"nodes": sorted(set(plan.owned.get(c) or ()) | {ROOT})} for c in plan.graphs}
        by_id = self.by_id
        team = Team(leader=by_id[self.ids[0]], members=tuple(by_id[c] for c in sorted(self.ids[1:])))
        exact = ee.ExactBoards(
            self.leaf,
            team,
            self.chart,
            self.tree_for,
            self.budget_for,
            {
                c: set(v["nodes"]) | set(static.boards[c]["nodes"] if c in static.boards else ())
                for c, v in start.items()
            },
        )
        exact.hold()
        q = JointPolish(plan, exact, self.account, self.chart.singers or (), self.flow, by_max=self.by_max)
        if self.first is None:
            top = climb(q, plan, exact, start, exact.leaf_deal(start), plan.max_resets, opening=self.opening)
        else:
            import materials_plan  # noqa: PLC0415

            from hbuilder.solver import common_board as cb  # noqa: PLC0415

            whole = {**start, **materials_plan.stated_nodes(self.first)}
            deal = dict(cb.from_payload(self.first).deal)
            top = climb(q, plan, exact, whole, deal, plan.max_resets, wider=WIDER)
        if top is None:
            return None
        self.value, self.deal = float(top[1]), dict(top[3])
        return {
            c: {"nodes": list(v["nodes"]), "slots": {s: k for (cc, s), k in top[3].items() if cc == c}}
            for c, v in top[2].items()
        }
