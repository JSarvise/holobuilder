"""A constructive board planner within the wallet, without a MILP: a research prototype.

It answers the question `board_plan_solver._solve_milp` answers, on the same inputs (the
plan's node values, capped terms, Act tables, point budgets, wallet, reset cap and frozen
nodes) and in the same shape (`{chr: {"nodes", "slots"}}`), so the two can be compared where
the planner calls them. It is a heuristic and is never presented as exact: the MILP is exact on
its objective, this is a greedy construction with local moves on that same objective.

How it plans:

* a board changes only where it can change the objective: every team board, and a bench board
  only through its nodes worth something (a grouping green, a song yellow) or as a reserve of
  refunds;
* each step buys a whole PATH: the cheapest way from what a board holds to one more node, worth
  everything bought on the way, over its cost in the board's points and in the materials that
  are running out (the scarcer a material, the dearer);
* a member board's ACTIVE level is chosen by rebuilding the board at each cooldown node count
  its table holds and keeping the best (its rate nodes follow by their own gain);
* a path the wallet or the points cannot pay is funded by taking off the nodes that lose the
  least, when what it adds is more than what they lose;
* a plan that is not a screening plan is then built a second time from EMPTY boards on shadow
  prices: what the first construction had to leave out says what a unit of each material, and
  a point of each board, that ran out is worth, and the second buys by value over that price.
  The first keeps what the account holds and buys while a material is plentiful as if it were
  free; no exchange of one path undoes that;
* the plan of a solve is then SETTLED: it takes back the nodes of the account it gave up for
  nothing (the account's Act node for a bought one of the same level, a piece of a board for
  more nodes of the account than the piece has), each move kept only when the plan then resets
  fewer nodes at an objective that is not lower, compared exactly; the settled plan is the
  solve's answer only when the judge the plan is served by does not score it lower than the
  plan it was made from (`plan.served`).

`objective_of` is the MILP's objective of any plan and `violations` checks a plan against every
constraint the MILP holds, so a plan of either planner can be scored and checked alike.
"""

from __future__ import annotations

import heapq
import itertools
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

import tree_optimise as to

_EPS = 1e-9

# How far a plan goes (`plan.fast_depth`):
#   "screen"  one construction from the account's boards; a member board is rebuilt only when
#             its Act level is not one its table holds;
#   "quick"   that, then a second construction from every board EMPTY on the SHADOW PRICES the
#             first leaves (`_Model.shadow_prices`): the first buys while a material is still
#             plentiful as if it were free and keeps what the account holds, so what it holds may
#             be worth less per unit than what the material's end leaves out; the second prices
#             every unit of a material, and every point of a board, that ran out;
#   "one"     "quick", every member board also tried at each cooldown count of its table;
#   "plan"    "one", and a construction from the team's boards empty.
DEPTHS = ("screen", "quick", "one", "plan")
# a probe's override of every plan's depth
FORCE_DEPTH: str | None = None
# the depth of a plan that is not a screening plan (`HB_FAST_DEPTH` sets it for a process and
# the workers it starts)
PLAN_DEPTH = os.environ.get("HB_FAST_DEPTH", "quick")
# a probe's switch: without the construction on shadow prices
REPRICE = True
# a probe's switch: without the relocation moves
RELOCATE = True
# The rebuild moves (`_Model.rebuild`): how many pieces a pass tries, those with most to gain
# first, and how many passes (a pass ends early when it keeps nothing). `HB_FAST_REBUILD=0`: none
REBUILD = os.environ.get("HB_FAST_REBUILD", "1") != "0"
REBUILD_TRIES = 8
REBUILD_PASSES = 3
# the wanted paths a pass looks at, the most valuable first, and the pieces tried for each
REBUILD_WANTS = 8
REBUILD_PER_WANT = 2
# The settling moves (`_Model.settle`): how many passes over the boards (the passes end when one
# keeps nothing) and how many pieces a board tries to trade for its points in one.
# `HB_FAST_SETTLE=0`: none
SETTLE = os.environ.get("HB_FAST_SETTLE", "1") != "0"
SETTLE_PASSES = 3
SETTLE_TRIES = 8
# the pieces tried for one node of the account that lacks a material
SETTLE_PIECES = 2
# the plans of `_Model.search`'s tries given beside its best one
SEARCH_NEAR = 12
# The forced paths (`_Model.force`): how many passes over the team's boards, how much of what a path
# adds its funding may lose, how far below the plan, as a share of it, the rest of the boards is
# still bought again, and the pieces of the board tried for a path
FORCE_PASSES = 3
FORCE_LOSS = 1.25
FORCE_WHOLE = 0.1
FORCE_UNITS = 4
# the most points that several nodes of a board are chosen together to cover (`_Model._cover`)
FORCE_POINTS = 16
# The constructions by the compiled core (`kernel/planfast`), the same moves in the same order:
# on by default (the reference answers when the core cannot be loaded or declines a plan); "0"
# is the reference alone; "check" runs both and fails on any difference in the sequence of
# nodes put on and off the boards, in a plan or in its objective. `HB_FAST_NATIVE` sets it for
# a process and the workers it starts.
NATIVE = {"0": ""}.get(os.environ.get("HB_FAST_NATIVE", "1"), os.environ.get("HB_FAST_NATIVE", "1"))


class ActReservationError(ValueError):
    """The supplied purchase does not connect all required nodes."""


def _act_paths(cid: str, root: str, adj: dict, first: set, required: set) -> set:
    """Paths to every required node inside a single affordable purchase. The sorted
    adjacency lists break ties between equally short paths on a cycle."""
    paths = {root}
    if required <= paths:
        return paths
    parent = {root: root}
    queue = [root]
    for node in queue:
        for nxt in adj[node]:
            if nxt in first and nxt not in parent:
                parent[nxt] = node
                queue.append(nxt)
    missing = required - parent.keys()
    if missing:
        raise ActReservationError(f"{cid}: act_start lacks a path to {sorted(missing)}")
    for node in required:
        while node not in paths:
            paths.add(node)
            node = parent[node]
    return paths


def _exchange_act_leaves(b: dict) -> None:
    """Reserve the level, using a cheaper equivalent wherever it dominates.

    Replacing a leaf cannot cut off a later purchase. The replacement must
    already touch the remaining paths and cost no more in *each* currency.
    Blue Act nodes contribute a cooldown count or a rate, never a capped bonus.
    """
    paths, adj, owned = b["paths"], b["adj"], b["owned"]
    pts, mats, coef = b["pts"], b["mats"], b["coef"]
    rates = b["probs"]
    acts = set(b["cds"]) | rates.keys()
    for x in sorted((paths & acts) - b["fix1"]):
        if len(adj[x]) != 1:
            continue
        options = []
        for y in acts - paths - b["fix0"]:
            if rates.get(y) != rates.get(x) or paths.isdisjoint(adj[y]):
                continue
            if (x in owned and y not in owned) or coef[y] < coef[x] or pts[y] > pts[x]:
                continue
            if any(q > mats[x].get(cur, 0) for cur, q in mats[y].items()):
                continue
            if coef[y] > coef[x] or pts[y] < pts[x] or mats[y] != mats[x]:
                options.append((-coef[y], pts[y], y))
        if options:
            paths.remove(x)
            paths.add(min(options)[-1])


class _Static:
    """What every solve of one plan shares: each board's nodes, graph, prices and coefficients."""

    def __init__(self, plan) -> None:
        import board_plan_solver as bps  # noqa: PLC0415

        self.root = root = to.ROOT
        self.currencies = list(to.CURRENCIES)
        prices, owned, charged_free = plan.prices, plan.owned, plan.charged_free
        locked = bps._locked_nodes(plan)
        bonus = {
            (c, n): bps.TARGET_BONUS
            for c, nodes in plan.targets.items()
            for n, mode in nodes.items()
            if mode == "buy" or n in set(owned.get(c) or ())
        }
        keep_bonus = bps.TIE_BREAK + plan.reset_penalty
        act_start = getattr(plan, "act_start", None)
        self.boards: dict[str, dict] = {}
        # `joint_plan._board_rows` of each board: every copy of these inputs with other measures shares it
        self.fixed_rows: dict = {}
        for cid in plan.all_chars:
            g = plan.graphs.get(cid)
            if not g:
                continue
            # the nodes the MILP gives this board a variable for
            nodes = bps._board_nodes(plan, cid, g, locked)
            keep = set(nodes)
            # sorted: the graph gives each node's neighbours as a set, and the order they are
            # walked in decides between equal choices (a plan must not depend on the hash seed)
            adj = {n: sorted(m for m in g.get(n, ()) if m in keep) for n in nodes}
            have = {n for n in (owned.get(cid) or ()) if n in keep}
            fix0: set = set()
            fix1 = {root}
            if plan.constrained:
                for n in nodes:
                    if plan.targets.get(cid, {}).get(n) == "hold":
                        # a socket that holds a pinned Connect card: exactly as owned
                        (fix1 if n in have else fix0).add(n)
                        continue
                    if n == root or n[0] not in "GBRY":
                        continue
                    if n[0] not in plan.branches:
                        (fix1 if n in have else fix0).add(n)
                    elif plan.targets.get(cid, {}).get(n) == "keep" and n not in have:
                        fix0.add(n)
            reach = bps._reach({n: [m for m in adj[n] if m not in fix0] for n in nodes}, root)
            fix0 |= {n for n in nodes if n not in reach}
            coef = {}
            for n in nodes:
                if n == root:
                    continue
                value = (
                    0.0
                    if (cid, n) in plan.yellow_keys
                    else bps._scope_value(
                        n,
                        cid,
                        plan.values,
                        leader_chr=plan.leader_chr,
                        member_chrs=plan.member_chrs,
                        song=plan.song_mode,
                        singers=plan.singers,
                    )
                )
                coef[n] = value + bonus.get((cid, n), 0.0) + (keep_bonus if n in have else -bps.TIE_BREAK)
            self.boards[cid] = {
                "nodes": nodes,
                "adj": adj,
                "owned": have,
                "budget": int(plan.points.get(cid, 0)),
                "pts": {n: (0 if n == root else int(prices.get(n, {}).get("points", 0))) for n in nodes},
                "mats": {
                    n: (
                        {}
                        if charged_free(cid, n)
                        else {cur: q for cur in self.currencies if (q := prices.get(n, {}).get(cur, 0))}
                    )
                    for n in nodes
                },
                "fix0": fix0,
                "fix1": fix1,
                "coef": coef,
                "cds": [n for n in nodes if plan.act_kind.get(n) == "Act.CD"],
                "probs": {n: plan.act_value[n] for n in nodes if plan.act_kind.get(n) == "Act.Prob"},
            }
            if act_start is not None:
                first = set(act_start.get(cid, ())) | {root}
                required = fix1
                if cid in plan.act_chars:
                    required = required | (first & plan.act_kind.keys())
                self.boards[cid]["paths"] = _act_paths(cid, root, adj, first - fix0, required)
                if cid in plan.act_chars:
                    _exchange_act_leaves(self.boards[cid])
        if act_start is not None:
            self._reserve(plan)
        self.caps: list[tuple[float, float]] = []
        self.cap_of: dict = {}
        terms = [(t, bps.GROUPING_ALL_CAP) for t in plan.grouping_terms.values()]
        terms += [(t, bps.SONG_YELLOW_CAP) for t in plan.yellow_list]
        for term, cap in terms:
            amounts = {
                k: a
                for k, a in term["amounts"].items()
                if k[0] in self.boards and k[1] in self.boards[k[0]]["coef"]
            }
            if not amounts:
                continue
            index = len(self.caps)
            self.caps.append((float(term["slope"]), float(cap)))
            for key, a in amounts.items():
                self.cap_of.setdefault(key, []).append((index, float(a)))
        for cid, board in self.boards.items():
            # the board's nodes in capped terms, and the nodes a path may END on: one worth
            # something by itself, in a capped term, or an Act node (any other end only adds
            # to the price of the path that stops one node before it)
            board["capn"] = {n: terms for (c, n), terms in self.cap_of.items() if c == cid}
            coef = board["coef"]
            board["worthy"] = (
                {n for n, v in coef.items() if v > _EPS}
                | set(board["capn"])
                | set(board["cds"])
                | set(board["probs"])
            )

    def _reserve(self, plan) -> None:
        """Pay for every required path together. Only the remainder can go to starting
        non-member boards as owned, in the same board order as the construction."""
        left = None if plan.wallet is None else dict(plan.wallet)
        for b in self.boards.values():
            b["first"] = b["paths"]
            if left is not None:
                for n in b["paths"]:
                    for cur, qty in b["mats"][n].items():
                        left[cur] -= qty
        for cid, b in self.boards.items():
            if cid in plan.act_chars:
                continue
            owned = b["owned"] | {self.root}
            if owned & b["fix0"] or not b["paths"] <= owned or sum(b["pts"][n] for n in owned) > b["budget"]:
                continue
            if left is not None:
                after = left.copy()
                for n in owned - b["paths"]:
                    for cur, qty in b["mats"][n].items():
                        after[cur] -= qty
                if min(after.values(), default=0) < 0:
                    continue
                left = after
            b["first"] = owned


def _static(plan) -> _Static:
    held = getattr(plan, "_fast_static", None)
    if held is None:
        held = plan._fast_static = _Static(plan)
    return held


class _Board:
    """One holomem's board in a construction: its fixed data and the nodes it holds now."""

    __slots__ = (
        "act",
        "adj",
        "budget",
        "capn",
        "cid",
        "coef",
        "fix0",
        "fix1",
        "first",
        "mats",
        "nodes",
        "owed",
        "owned",
        "paths",
        "pts",
        "sel",
        "spent",
        "team",
        "ver",
        "worthy",
    )
    act: Any
    adj: dict
    budget: int
    cid: str
    coef: dict
    fix0: set
    fix1: set
    first: set | None
    mats: dict
    nodes: list
    owned: set
    paths: set | None
    pts: dict
    sel: set
    spent: int
    team: bool
    ver: int
    capn: dict
    worthy: set
    owed: int


class _Model:
    """The plan's objective and constraints over node sets, kept incrementally."""

    def __init__(self, plan, act_tables: dict | None) -> None:
        st = _static(plan)
        self.plan = plan
        self.root = st.root
        self.currencies = st.currencies
        self.wallet = plan.wallet
        self.max_resets = plan.max_resets
        self.cap_of = st.cap_of
        self.caps = [[slope, cap, 0.0] for slope, cap in st.caps]
        self.boards: dict[str, _Board] = {}
        team = set(plan.team_chars)
        for cid, s in st.boards.items():
            b = _Board()
            b.cid, b.team = cid, cid in team
            b.nodes, b.adj, b.owned, b.budget = s["nodes"], s["adj"], s["owned"], s["budget"]
            b.pts, b.mats, b.fix0, b.fix1, b.coef = s["pts"], s["mats"], s["fix0"], s["fix1"], s["coef"]
            b.capn, b.worthy = s["capn"], s["worthy"]
            b.first, b.paths = s.get("first"), s.get("paths")
            # the points of the account's nodes the board does not hold now: what keeping them
            # all would still take of its budget
            b.owed = sum(b.pts[n] for n in b.owned if n != st.root)
            b.sel, b.spent, b.act, b.ver = set(), 0, None, 0
            table = (act_tables or {}).get(cid)
            if table:
                # each member board's Act level table: (cooldown count, rate sum) -> team score
                b.act = {
                    "cds": s["cds"],
                    "cd_set": set(s["cds"]),
                    "act_set": set(s["cds"]) | set(s["probs"]),
                    "probs": s["probs"],
                    "table": table,
                    "ref": min(table.values()),
                }
            self.boards[cid] = b
        self.used = dict.fromkeys(self.currencies, 0)
        self._free: dict = {}
        self._refund: dict = {}
        self._rates: tuple = (-1, {})
        self.ver = 0
        # shadow prices of a second construction: `{currency: value per unit}`, `{chr: value per point}`
        self.lam: dict | None = None
        self.mu: dict = {}
        # bumped when a capped term's total moves: what a capped node loses then changes on every board
        self.cap_ver = 0
        self.evals = 0
        # a list receives `(chr, sign, nodes)` of every `put`, in order (the check of the core)
        self.trace: list | None = None

    # ---------------------------------------------------------------- the objective
    @staticmethod
    def level(b: _Board) -> tuple:
        act = b.act
        return (
            sum(1 for n in act["cds"] if n in b.sel),
            sum(v for n, v in act["probs"].items() if n in b.sel),
        )

    def act_value(self, b: _Board) -> float:
        if b.act is None:
            return 0.0
        value = b.act["table"].get(self.level(b))
        return float("-inf") if value is None else value - b.act["ref"]

    def objective(self, standing: bool = False) -> float:
        """The plan's objective; minus infinity while a member board's Act level is not one its
        table holds -- unless `standing`, which counts only the boards that stand on theirs (what
        one board's rebuild is compared by while others are still to be rebuilt)."""
        terms = [self.linear()]
        terms.extend(slope * min(cap, total) for slope, cap, total in self.caps)
        for b in self.boards.values():
            if b.act is not None:
                value = self.act_value(b)
                if value == float("-inf") and standing:
                    continue
                terms.append(value)
        return math.fsum(terms)

    def linear(self) -> float:
        """The node coefficients the boards hold, summed exactly: the same float whatever order
        the nodes came on in (two plans are compared by it, and a running total's last bits
        would decide between equal ones)."""
        return math.fsum(b.coef[n] for b in self.boards.values() for n in b.sel if n in b.coef)

    def gain(self, b: _Board, nodes, sign: float = 1.0) -> float:
        """The objective's change when `nodes` (none of them an Act node) come on or off `b`."""
        self.evals += 1
        total = 0.0
        moved: dict | None = None
        capn, coef = b.capn, b.coef
        for n in nodes:
            total += coef[n]
            terms = capn.get(n) if capn else None
            if terms:
                if moved is None:
                    moved = {}
                for index, a in terms:
                    moved[index] = moved.get(index, 0.0) + sign * a
        total *= sign
        if moved:
            for index, amount in moved.items():
                slope, cap, now = self.caps[index]
                total += slope * (min(cap, now + amount) - min(cap, now))
        return total

    def put(self, b: _Board, nodes, sign: int = 1) -> None:
        """`nodes` on (+1) or off (-1) board `b`, every running total with them. Callers pass
        the nodes in a set order (never a set's own): the totals are floats added in that order,
        and a plan must not depend on the process's hash seed."""
        b.ver += 1
        self.ver += 1
        if self.trace is not None:
            self.trace.append((b.cid, 1 if sign > 0 else -1, tuple(nodes)))
        for n in nodes:
            if sign > 0:
                b.sel.add(n)
            else:
                b.sel.discard(n)
            if n == self.root:
                continue
            b.spent += sign * b.pts[n]
            if n in b.owned:
                b.owed -= sign * b.pts[n]
            for cur, q in b.mats[n].items():
                self.used[cur] += sign * q
            terms = b.capn.get(n)
            if terms:
                for index, a in terms:
                    self.caps[index][2] += sign * a
                self.cap_ver += 1

    def resets(self) -> int:
        return sum(1 for b in self.boards.values() for n in b.owned if n != self.root and n not in b.sel)

    def short(self, b: _Board, nodes) -> tuple[int, dict]:
        """`(points short on the board, {currency: short in the wallet})` for buying `nodes`."""
        short_points = max(0, b.spent + sum(b.pts[n] for n in nodes) - b.budget)
        short: dict = {}
        if self.wallet is not None:
            need: dict = {}
            for n in nodes:
                for cur, q in b.mats[n].items():
                    need[cur] = need.get(cur, 0) + q
            for cur, q in need.items():
                over = self.used[cur] + q - self.wallet[cur]
                if over > 0:
                    short[cur] = over
        return short_points, short

    def cost(self, b: _Board, nodes) -> float:
        """A path's price: its share of the board's points and of what is left of each material;
        on shadow prices, what its points and materials are worth elsewhere."""
        pts, mats, wallet, used = b.pts, b.mats, self.wallet, self.used
        lam = self.lam
        if lam is not None:
            points = 0
            priced = 0.0
            for n in nodes:
                points += pts[n]
                for cur, q in mats[n].items():
                    rate = lam.get(cur)
                    if rate:
                        priced += q * rate
            # between paths of one price, the board with points to spare once it holds again
            # every node of the account: a path bought on a board without them leaves a node of
            # the account out (a reset) for points another board had free
            room = b.budget - b.spent - b.owed
            for n in nodes:
                if n in b.owned:
                    room += pts[n]
            crowd = points / (room if room > points else points) if room > 0 else 2.0
            return priced + points * self.mu.get(b.cid, 0.0) + 1e-3 * crowd + 1e-6
        if len(nodes) == 1:
            n = nodes[0]
            cost = pts[n] / max(b.budget, 1)
            if wallet is not None:
                for cur, q in mats[n].items():
                    left = wallet[cur] - used[cur]
                    cost += q / (left if left > q else q)
            return cost if cost > 1e-3 else 1e-3
        points = 0
        need: dict = {}
        for n in nodes:
            points += pts[n]
            for cur, q in mats[n].items():
                need[cur] = need.get(cur, 0) + q
        cost = points / max(b.budget, 1)
        if wallet is not None:
            for cur, q in need.items():
                left = wallet[cur] - used[cur]
                cost += q / (left if left > q else q)
        return cost if cost > 1e-3 else 1e-3

    def shadow_prices(self) -> tuple[dict, dict]:
        """`({currency: value per unit}, {chr: value per point})` of what ran out: for each
        material and each board's points, the most a path that cannot be paid now would add per
        unit of it. Empty where nothing worth buying is left out."""
        lam: dict = {}
        mu: dict = {}
        for b in self.boards.values():
            pts, mats = b.pts, b.mats
            for path in self.paths(b).values():
                g = self.value_of(b, path)
                if g is None or g <= _EPS:
                    continue
                short_points, short = self.short(b, path)
                if short_points:
                    rate = g / sum(pts[n] for n in path)
                    if rate > mu.get(b.cid, 0.0):
                        mu[b.cid] = rate
                for cur in short:
                    rate = g / sum(mats[n].get(cur, 0) for n in path)
                    if rate > lam.get(cur, 0.0):
                        lam[cur] = rate
        return lam, mu

    # ---------------------------------------------------------------- paths
    def paths(self, b: _Board, banned=()) -> dict:
        """`{node: its path}`: the cheapest way (points, then steps) from what `b` holds to every
        node it does not that is worth ending a path on (`worthy`), over nodes it may buy; the
        path lists the nodes to buy, target last."""
        dist: dict = {}
        prev: dict = {}
        heap: list = []
        sel, adj, pts, fix0 = b.sel, b.adj, b.pts, b.fix0
        for n in sel:
            dist[n] = (0, 0)
            heap.append((0, 0, n))
        heapq.heapify(heap)
        while heap:
            points, steps, n = heapq.heappop(heap)
            if dist[n] != (points, steps):
                continue
            for m in adj[n]:
                if m in sel or m in fix0 or m in banned:
                    continue
                d = (points + pts[m], steps + 1)
                if m not in dist or d < dist[m]:
                    dist[m] = d
                    prev[m] = n
                    heapq.heappush(heap, (d[0], d[1], m))
        out = {}
        worthy = b.worthy
        for n in prev:
            if n not in worthy:
                continue
            path = [n]
            while prev[path[-1]] not in sel:
                path.append(prev[path[-1]])
            path.reverse()
            out[n] = path
        return out

    def value_of(self, b: _Board, path) -> float | None:
        """What buying `path` adds now, None when it may not be bought. Act nodes on it move the
        board's level: the path is worth its nodes plus what the new level adds over the present
        one, and may not be bought when the table holds no such level -- or, while the board's
        cooldown count is held (`build_level`), when it would add a cooldown node."""
        act = b.act
        if act is None:
            return self.gain(b, path)
        cd_set, probs = act["cd_set"], act["probs"]
        dk = ds = 0
        for m in path:
            if m in cd_set:
                dk += 1
            elif m in probs:
                ds += probs[m]
        if not dk and not ds:
            return self.gain(b, path)
        if dk and act.get("held"):
            return None
        table = act["table"]
        k, s = self.level(b)
        here, there = table.get((k, s)), table.get((k + dk, s + ds))
        if here is None or there is None:
            return None
        return self.gain(b, path) + there - here

    # ---------------------------------------------------------------- growing
    def grow(self, boards=None, fund: bool = True) -> None:
        """Buy the best path (gain over cost) while one adds to the objective and can be paid;
        a path the points or the wallet stop is funded by `_fund` when that still gains."""
        boards = list(self.boards.values()) if boards is None else list(boards)
        allowed = {b.cid for b in boards}
        heap: list = []
        stamp: dict = {}
        held: dict = {}
        blocked: dict = {}

        def scan(b: _Board) -> None:
            stamp[b.cid] = stamp.get(b.cid, 0) + 1
            blocked.pop(b.cid, None)
            version = stamp[b.cid]
            mine = held[b.cid] = self.paths(b)
            for n, path in mine.items():
                g = self.value_of(b, path)
                if g is not None and g > _EPS:
                    heapq.heappush(heap, (-g / self.cost(b, path), b.cid, n, version))

        for b in boards:
            scan(b)
        while heap:
            neg, cid, n, version = heapq.heappop(heap)
            b = self.boards[cid]
            if version != stamp[cid] or n in b.sel or (cid in blocked and n in blocked[cid]):
                continue
            path = held[cid][n]
            g = self.value_of(b, path)
            if g is None or g <= _EPS:
                continue
            ratio = g / self.cost(b, path)
            if heap and ratio < -heap[0][0] - 1e-12 and ratio < -neg - 1e-12:
                heapq.heappush(heap, (-ratio, cid, n, version))
                continue
            short_points, short = self.short(b, path)
            touched: list = []
            if short_points or short:
                got = self._fund(b, path, g, short_points, short) if fund else None
                if got is None:
                    blocked.setdefault(cid, set()).add(n)
                    continue
                touched = got
            self.put(b, path)
            scan(b)
            for other in touched:
                if other is not b and other.cid in allowed:
                    scan(other)

    # ---------------------------------------------------------------- funding
    def _leaves(self, b: _Board, keep) -> list:
        """The nodes `b` can give up alone: held, free to go, not an Act node, and not a cut node
        of what the board holds (everything else it holds stays joined to the root without it;
        the boards have cycles, so a node with several held neighbours may still go)."""
        cached = self._free.get(b.cid)
        if cached is None or cached[0] != b.ver:
            held = b.act
            sel, adj, root = b.sel, b.adj, self.root
            disc = {root: 0}
            low = {root: 0}
            cut: set = set()
            stack: list = [(root, None, iter(adj[root]))]
            while stack:
                n, parent, it = stack[-1]
                for m in it:
                    if m not in sel:
                        continue
                    if m not in disc:
                        disc[m] = low[m] = len(disc)
                        stack.append((m, n, iter(adj[m])))
                        break
                    if m != parent and disc[m] < low[n]:
                        low[n] = disc[m]
                else:
                    stack.pop()
                    if stack:
                        up = stack[-1][0]
                        if low[n] < low[up]:
                            low[up] = low[n]
                        if low[n] >= disc[up]:
                            cut.add(up)
            fix1 = b.fix1
            acts = () if held is None else held["act_set"]
            free = [n for n in disc if n not in cut and n not in fix1 and n not in acts]
            self._free[b.cid] = (b.ver, free)
            cached = self._free[b.cid]
        free = cached[1]
        return [n for n in free if n not in keep] if keep else free

    def _refunds(self, b: _Board) -> dict:
        """`{currency: (loss per unit, node)}`: the node `b` can give up alone that loses the
        least for each unit of that material it returns. Held until the board changes -- or,
        when a node it could give up is in a capped term, until a capped term's total moves."""
        cached = self._refund.get(b.cid)
        if cached is not None and cached[0] == b.ver and (cached[1] is None or cached[1] == self.cap_ver):
            return cached[2]
        best: dict = {}
        mats, capn = b.mats, b.capn
        capped = False
        for n in self._leaves(b, ()):
            prices = mats[n]
            if not prices:
                continue
            if capn and n in capn:
                capped = True
            loss = -self.gain(b, (n,), -1.0)
            for cur, q in prices.items():
                rate = loss / q
                if cur not in best or rate < best[cur][0]:
                    best[cur] = (rate, n)
        self._refund[b.cid] = (b.ver, self.cap_ver if capped else None, best)
        return best

    def _fund(self, b: _Board, path, gain: float, short_points: int, short: dict) -> list | None:
        """Take off the nodes that lose the least until `path` can be paid, when the path still adds
        more than they lose and no reset cap is passed: the boards it took from. None (and all
        taken back) otherwise. Points come from `b` alone (the node that loses the least per
        point); a material from any board (the node that loses the least per unit of it)."""
        boards = self.boards
        if short and not short_points:
            # what the cheapest refunds of each missing material would lose, at the least
            if self._rates[0] != self.ver:
                rates: dict = {}
                held, cap_ver = self._refund, self.cap_ver
                for other in boards.values():
                    cached = held.get(other.cid)
                    if (
                        cached is not None
                        and cached[0] == other.ver
                        and (cached[1] is None or cached[1] == cap_ver)
                    ):
                        best = cached[2]
                    else:
                        best = self._refunds(other)
                    for cur, found in best.items():
                        if cur not in rates or found[0] < rates[cur]:
                            rates[cur] = found[0]
                self._rates = (self.ver, rates)
            rates = self._rates[1]
            for cur, over in short.items():
                rate = rates.get(cur)
                if rate is None or rate * over >= gain:
                    return None
        taken: list = []
        lost = 0.0
        keep = set(path) | {m for n in path for m in b.adj[n] if m in b.sel}
        for _round in range(200):
            if not (short_points > 0 or short):
                break
            best = None
            if short_points > 0:
                pts = b.pts
                for n in self._leaves(b, keep):
                    if pts[n]:
                        loss = -self.gain(b, (n,), -1.0)
                        rate = loss / pts[n]
                        if best is None or rate < best[0]:
                            best = (rate, b, n, loss)
            else:
                cur = max(short, key=lambda c: short[c])
                for other in boards.values():
                    found = self._refunds(other).get(cur)
                    if found is None or (best is not None and found[0] >= best[0]):
                        continue
                    n = found[1]
                    if other is b and n in keep:
                        mats = b.mats
                        found = min(
                            (
                                (-self.gain(b, (m,), -1.0) / mats[m][cur], m)
                                for m in self._leaves(b, keep)
                                if cur in mats[m]
                            ),
                            default=None,
                        )
                        if found is None or (best is not None and found[0] >= best[0]):
                            continue
                        n = found[1]
                    best = (found[0], other, n, -self.gain(other, (n,), -1.0))
            if best is None:
                break
            _rate, other, n, loss = best
            if lost + loss >= gain - _EPS:
                break
            self.put(other, (n,), -1)
            taken.append((other, n))
            lost += loss
            short_points, short = self.short(b, path)
        ok = short_points == 0 and not short
        if ok and self.max_resets is not None and self.resets() > self.max_resets:
            ok = False
        if not ok:
            for other, n in reversed(taken):
                self.put(other, (n,))
            return None
        return list({id(o): o for o, _n in taken}.values())

    # ---------------------------------------------------------------- relocation
    def _hanging(self, b: _Board, n: str) -> set | None:
        """`n` and the nodes `b` holds only through it; None when one of them is the account's,
        an Act node or one the board must keep."""
        sel, adj, root = b.sel, b.adj, self.root
        seen, stack = {root}, [root]
        while stack:
            for m in adj[stack.pop()]:
                if m != n and m in sel and m not in seen:
                    seen.add(m)
                    stack.append(m)
        gone = sel - seen
        acts = b.act["act_set"] if b.act is not None else ()
        if any(m in b.owned or m in b.fix1 or m in acts for m in gone):
            return None
        return gone

    def relocate(self) -> int:
        """Move to another board what a team board holds that another board could hold as well:
        a bought node in a capped term, or one another board has free at no less worth, taken
        off with what hangs from it; everything is then bought again wherever it pays best, and
        the move is kept when the objective is higher. A construction buys a capped term's
        amount, or a green worth the same on every board, on the first board that reaches it --
        often a team board, whose points are the scarce ones -- and no exchange of one path moves
        it afterwards. The team board's points go to nodes only it can hold, or back to the
        nodes of the account it had given up. How many moves were kept."""
        kept = 0
        others = list(self.boards.values())
        for b in others:
            if not b.team:
                continue
            acts = b.act["act_set"] if b.act is not None else ()
            sets: list = []
            for n in sorted(b.sel):
                if n == self.root or n in b.owned or n in b.fix1 or n in acts:
                    continue
                worth = b.coef[n]
                movable = n in b.capn or any(
                    o is not b
                    and n in o.coef
                    and n not in o.sel
                    and n not in o.fix0
                    and o.coef[n] >= worth - 1e-9
                    for o in others
                )
                if not movable:
                    continue
                gone = self._hanging(b, n)
                if gone:
                    sets.append(gone)
            sets.sort(key=lambda g: (-len(g), sorted(g)))
            tried: list = []
            for gone in sets:
                if any(gone <= t for t in tried) or not gone <= b.sel:
                    continue
                tried.append(gone)
                snap, before = self._snap(), self.objective()
                self.put(b, sorted(gone), -1)
                self.grow()
                capped = self.max_resets is not None and self.resets() > self.max_resets
                if not capped and self.objective() > before + _EPS:
                    kept += 1
                else:
                    self._restore(snap)
        return kept

    def _arm(self, b: _Board, n: str) -> set | None:
        """`_hanging` with the account's nodes allowed: `n` and what `b` holds only through it,
        None when one of them is an Act node or one the board must keep."""
        sel, adj, root = b.sel, b.adj, self.root
        seen, stack = {root}, [root]
        while stack:
            for m in adj[stack.pop()]:
                if m != n and m in sel and m not in seen:
                    seen.add(m)
                    stack.append(m)
        gone = sel - seen
        acts = b.act["act_set"] if b.act is not None else ()
        if any(m in b.fix1 or m in acts for m in gone):
            return None
        return gone

    def _units(self, b: _Board) -> list:
        """`(nodes, points, {currency: quantity}, loss)` of everything `b` can give up in one
        piece: a node alone (`_leaves`) or a node with all that hangs from it (`_arm`), the
        account's nodes too; the loss is the objective's, a reset's penalty in it."""
        acts = b.act["act_set"] if b.act is not None else ()
        units: dict = {(n,): None for n in sorted(self._leaves(b, ())) if n != self.root}
        for n in sorted(b.sel):
            if n == self.root or n in b.fix1 or n in acts:
                continue
            gone = self._arm(b, n)
            if gone and len(gone) > 1:
                units[tuple(sorted(gone))] = None
        out = []
        pts, mats = b.pts, b.mats
        for unit in units:
            back: dict = {}
            for n in unit:
                for cur, q in mats[n].items():
                    back[cur] = back.get(cur, 0) + q
            out.append((unit, sum(pts[n] for n in unit), back, -self.gain(b, unit, -1.0)))
        return out

    def rebuild(self, tries: int | None = None, passes: int | None = None, log: list | None = None) -> int:
        """Give up one piece of a board for a path the plan wants and cannot pay.

        The WANTS are the paths that would add to the objective and lack one thing: points on
        their board, or one material. For each of the best, the pieces that alone cover what it
        lacks -- a node a board can give up, or a node with all that hangs from it, the
        account's nodes too (`_units`) -- are candidates when the objective loses less by them
        than the path adds (a reset's penalty counted, as the objective counts it). The
        candidates with most to gain are tried first: the piece comes off, the boards grow
        again (the piece's own board for points, every board for a material), and the move is
        kept when the objective is higher. `log` receives `[board, piece, kept]` of each try.

        A construction keeps what the account holds and buys in the order the paths rank at
        the time, and its funding gives up one node at a time, never the nodes a path hangs
        from. So it cannot trade SEVERAL nodes for something better -- an arm of the account's
        for another arm of the same board -- because each node alone is worth keeping. The same
        move takes back a reset made for nothing: a bought node comes off for the account's
        node of the same worth. How many moves were kept."""
        tries = REBUILD_TRIES if tries is None else tries
        passes = REBUILD_PASSES if passes is None else passes
        kept = 0
        boards = self.boards
        for _pass in range(passes):
            self.lam, self.mu = self.shadow_prices()
            wants: list = []
            for b in boards.values():
                for n, path in sorted(self.paths(b).items()):
                    g = self.value_of(b, path)
                    if g is None or g <= _EPS:
                        continue
                    short_points, short = self.short(b, path)
                    if short_points and not short:
                        wants.append((-g, b.cid, n, short_points, None, 0))
                    elif not short_points and len(short) == 1:
                        ((cur, over),) = short.items()
                        wants.append((-g, b.cid, n, 0, cur, over))
            wants.sort()
            units: dict = {}
            found: dict = {}
            for neg, cid, _n, short_points, cur, over in wants[:REBUILD_WANTS]:
                g = -neg
                pool = [cid] if cur is None else sorted(boards)
                options = []
                for other in pool:
                    if other not in units:
                        units[other] = self._units(boards[other])
                    for unit, points, back, loss in units[other]:
                        if loss >= g - _EPS:
                            continue
                        if (points >= short_points) if cur is None else (back.get(cur, 0) >= over):
                            options.append((loss - g, other, unit))
                options.sort()
                for score, other, unit in options[:REBUILD_PER_WANT]:
                    key = (other, unit)
                    if key not in found or score < found[key][0]:
                        found[key] = (score, cur is None)
            moved = False
            ranked = sorted((score, other, unit, local) for (other, unit), (score, local) in found.items())
            for _score, cid, unit, local in ranked[:tries]:
                b = boards[cid]
                if not set(unit) <= b.sel:
                    continue
                snap, before = self._snap(), self.objective()
                self.put(b, list(unit), -1)
                # points go back to the board they came from; a material, to any board
                self.grow([b] if local else None)
                capped = self.max_resets is not None and self.resets() > self.max_resets
                better = not capped and self.objective() > before + _EPS
                if log is not None:
                    log.append([cid, list(unit), better])
                if better:
                    kept += 1
                    moved = True
                else:
                    self._restore(snap)
            if not moved:
                break
        if kept:
            # what the moves on one board left for the others
            self.grow()
        return kept

    # ---------------------------------------------------------------- searching
    def _cover(self, b: _Board, path, points: int, limit: float) -> bool:
        """Take off `b` the nodes it can give up alone that together cover `points` and lose the
        least, when that is less than `limit`: whether `path` can then be paid. (`_fund` takes them
        one at a time by what each loses per point, and the last one may be a large node where a
        small one was enough.) What it took stays off when the answer is no."""
        if points > FORCE_POINTS:
            return False
        keep = set(path) | {m for n in path for m in b.adj[n] if m in b.sel}
        pts = b.pts
        nodes = [n for n in self._leaves(b, keep) if pts[n]]
        best = [0.0, *[math.inf] * points]
        took = []
        for n in nodes:
            loss = -self.gain(b, (n,), -1.0)
            row = [False] * (points + 1)
            for j in range(points, 0, -1):
                total = best[max(0, j - pts[n])] + loss
                if total < best[j]:
                    best[j] = total
                    row[j] = True
            took.append(row)
        if not best[points] < limit:
            return False
        j = points
        for n, row in zip(reversed(nodes), reversed(took)):
            if row[j]:
                j = max(0, j - pts[n])
                # two nodes that may go alone may hold the board together between them
                if n not in self._leaves(b, keep):
                    return False
                self.put(b, (n,), -1)
        return self.short(b, path) == (0, {})

    def force(self) -> int:
        """Every path a team board wants and cannot pay bought all the same, its funding allowed to
        lose a little more than the path adds (`FORCE_LOSS`), and what is left over spent on that
        board, then on every one.

        `_fund` turns a path down when what pays for it loses more than the path adds. But what it
        gives up is whole nodes, and the points left over buy something too: two nodes of a board
        for two others, none of which pays for another alone. A path is paid by the nodes `_fund`
        gives up, then by the nodes that cover its points losing the least (`_cover`), then by one
        piece of the board that covers them (`_units`), the pieces that lose the least first; what the board gave up for it is out of reach while the rest is spent
        (to buy it back is often the best use of that). How many were kept."""
        kept = 0

        def forced(b: _Board, path, g: float, snap: list, before: float) -> bool:
            self.put(b, path)
            held = b.fix0
            b.fix0 = held | (next(sel for board, sel in snap if board is b) - b.sel)
            self.grow([b])
            if self.objective() > before - FORCE_WHOLE * g:
                self.grow()
            b.fix0 = held
            capped = self.max_resets is not None and self.resets() > self.max_resets
            if not capped and self.objective() > before + _EPS:
                return True
            self._restore(snap)
            return False

        for _pass in range(FORCE_PASSES):
            moved = False
            self.lam, self.mu = self.shadow_prices()
            for b in self.boards.values():
                if not b.team:
                    continue
                tried: set = set()
                again = True
                while again:
                    again = False
                    units: list | None = None
                    for n, path in self.paths(b).items():
                        if n in tried:
                            continue
                        tried.add(n)
                        g = self.value_of(b, path)
                        if g is None or g <= _EPS:
                            continue
                        short_points, short = self.short(b, path)
                        if not short_points and not short:
                            continue
                        snap, before = self._snap(), self.objective()
                        better = False
                        if self._fund(b, path, FORCE_LOSS * g, short_points, short) is not None:
                            better = forced(b, path, g, snap, before)
                        if not better and short_points and not short:
                            if self._cover(b, path, short_points, FORCE_LOSS * g):
                                better = forced(b, path, g, snap, before)
                            else:
                                self._restore(snap)
                        if not better and short_points and not short:
                            if units is None:
                                units = sorted(
                                    (loss, unit, points) for unit, points, _back, loss in self._units(b)
                                )
                            fit = [u for loss, u, p in units if p >= short_points and loss < FORCE_LOSS * g]
                            for unit in fit[:FORCE_UNITS]:
                                self.put(b, unit, -1)
                                # the way may have hung from the piece, or shared a node with it
                                joined = any(m in b.sel for m in b.adj[path[0]])
                                if joined and self.short(b, path) == (0, {}):
                                    better = forced(b, path, g, snap, before)
                                    if better:
                                        break
                                else:
                                    self._restore(snap)
                        if better:
                            kept += 1
                            moved = again = True
                            break
            if not moved:
                break
        self.lam, self.mu = None, {}
        return kept

    def search(self, tries: int, like: dict | None = None, seed: int = 1) -> int:
        """The boards cleared in part and bought again, `tries` times from the best plan so far, after
        the paths a team board cannot pay are forced (`force`), and before they are again.

        A construction commits to the order its prices gave, and the moves after it trade one piece
        at a time; several pieces on several boards that pay only together are out of their reach.
        Here a share of the boards (every fourth time, all of them) is emptied -- a member board's
        only every other time, its Act level being dear to build again -- or, every third time, one
        capped term's nodes come off every board (a full cap makes every other way to cover it worth
        nothing, however much cheaper); and the boards are grown
        on the shadow prices of the best plan, each moved a little up or down. A try stands when
        the objective is higher. The numbers that choose the boards and move the prices are one
        fixed sequence: the same plan whatever runs beside it. `near` receives the best distinct
        plans of the tries, kept or not, `SEARCH_NEAR` of them: for a caller whose own score tells
        apart plans this objective has nearly equal. How many tries were kept."""
        state = seed
        self.near: list = []

        def dice() -> float:
            nonlocal state
            state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
            return (state >> 8) / 16777216.0

        kept, fresh = self.force(), True
        best, value = self._snap(), self.objective()
        lam: dict = {}
        mu: dict = {}
        for t in range(tries):
            if fresh:
                lam, mu = self.shadow_prices()
                fresh = False
            wide = 0.6 if t % 3 == 2 else 0.25
            self.lam = {c: lam.get(c, 0.0) * (1.0 - wide + 2.0 * wide * dice()) for c in self.currencies}
            self.mu = {c: mu.get(c, 0.0) * (1.0 - wide + 2.0 * wide * dice()) for c in self.boards}
            if t % 3 == 1 and self.caps:
                term = int(dice() * len(self.caps))
                for b in self.boards.values():
                    for n in sorted(
                        n for n in b.capn if n in b.sel and any(i == term for i, _a in b.capn[n])
                    ):
                        unit = self._arm(b, n) if n in b.sel else None
                        if unit:
                            self.put(b, sorted(unit), -1)
                share = 0.0
            else:
                share = 1.0 if t % 4 == 3 else 0.1 + 0.4 * dice()
            for b in self.boards.values():
                if dice() >= share:
                    continue
                if b.act is not None and t % 2:
                    gone = []
                else:
                    gone = sorted(n for n in b.sel if n not in b.fix1 and n != self.root)
                self.put(b, gone, -1)
            self.grow()
            if any(b.act is not None and self.level(b) not in b.act["table"] for b in self.boards.values()):
                self.choose_levels(like, repair=True)
                self.grow()
            now = self.objective()
            capped = self.max_resets is not None and self.resets() > self.max_resets
            if not capped and now > float("-inf"):
                at = sum(1 for v, _b in self.near if v >= now)
                if at < SEARCH_NEAR:
                    board = self.board()
                    if (now, board) not in self.near:
                        self.near.insert(at, (now, board))
                        del self.near[SEARCH_NEAR:]
            if not capped and now > value + _EPS:
                best, value = self._snap(), now
                kept += 1
                fresh = True
            else:
                self._restore(best)
        self.lam, self.mu = None, {}
        if kept:
            kept += self.force()
        return kept

    # ---------------------------------------------------------------- settling
    def _alone(self, b: _Board, n: str) -> bool:
        """Whether everything else `b` holds stays joined to the root without `n`."""
        sel, adj, root = b.sel, b.adj, self.root
        seen, stack = {root}, [root]
        while stack:
            for m in adj[stack.pop()]:
                if m != n and m in sel and m not in seen:
                    seen.add(m)
                    stack.append(m)
        return len(seen) == len(sel) - 1

    def _swap_acts(self, b: _Board) -> int:
        """A bought Act node of `b` for one of the account's it gave up that makes the same
        level: a cooldown node for a cooldown node, a rate node for one of the same rate. The
        bought one must hold nothing else to the root, the way to the account's must cross no
        other Act node and be paid as the board then stands. How many swaps were kept."""
        act = b.act
        if act is None:
            return 0
        acts, cd_set, probs = act["act_set"], act["cd_set"], act["probs"]
        kept = 0
        for y in sorted(n for n in acts if n in b.owned and n not in b.sel and n not in b.fix0):
            for x in sorted(n for n in acts if n in b.sel and n not in b.owned and n not in b.fix1):
                if (x in cd_set) != (y in cd_set) or (x not in cd_set and probs[x] != probs[y]):
                    continue
                if not self._alone(b, x):
                    continue
                level, before, resets = self.level(b), self.objective(), self.resets()
                self.put(b, (x,), -1)
                path = self.paths(b).get(y)
                ok = path is not None and not any(m in acts for m in path[:-1])
                if ok:
                    short_points, short = self.short(b, path)
                    ok = not short_points and not short
                if ok:
                    self.put(b, path)
                    ok = self.level(b) == level and self.resets() < resets and self.objective() >= before
                    if not ok:
                        self.put(b, path, -1)
                if ok:
                    kept += 1
                    break
                self.put(b, (x,))
        return kept

    def _take_back(self, b: _Board, banned=()) -> int:
        """Buy back the nodes of the account `b` gave up, the cheapest way in points first: one
        whose way (no Act node on it, none of `banned`) can be paid as the board stands, kept
        when the objective is not lower with it. How many came back."""
        acts = b.act["act_set"] if b.act is not None else ()
        skip = set(banned)
        count = 0
        while True:
            lost = sorted(
                n for n in b.owned if n not in b.sel and n not in b.fix0 and n not in acts and n not in skip
            )
            if not lost:
                return count
            paths = self.paths(b, banned)
            best = None
            for n in lost:
                path = paths.get(n)
                if path is None or any(m in acts for m in path):
                    continue
                short_points, short = self.short(b, path)
                if short_points or short or self.gain(b, path) < 0.0:
                    continue
                points = sum(b.pts[m] for m in path)
                if best is None or points < best[0]:
                    best = (points, n, path)
            if best is None:
                return count
            _points, n, path = best
            before = self.objective()
            self.put(b, path)
            if self.objective() >= before:
                count += 1
            else:
                self.put(b, path, -1)
                skip.add(n)

    def _trade(self, b: _Board) -> int:
        """One piece of `b` for more nodes of the account than it holds: the board gave up nodes
        of the account for want of points alone, and a piece it can give up in one (`_units`)
        frees the points of more of them than the piece has. The pieces that lose the least are
        tried first, the smaller first among them: the piece comes off, the account's nodes come
        back the cheapest first (`_take_back`), and the trade is kept when the plan resets fewer
        nodes at an objective that is not lower. The pieces are those of the board as it
        stands: once a trade is kept they are found again, since a node the board could give up
        alone may by then be what joins another to the root. `SETTLE_TRIES` pieces are tried
        in all. How many trades were kept."""
        acts = b.act["act_set"] if b.act is not None else ()
        kept = 0
        tries = SETTLE_TRIES
        while tries > 0:
            lost = sorted(n for n in b.owned if n not in b.sel and n not in b.fix0 and n not in acts)
            if not lost:
                break
            paths = self.paths(b)
            wants = []
            for n in lost:
                path = paths.get(n)
                if path is None or any(m in acts for m in path):
                    continue
                short_points, short = self.short(b, path)
                if short_points and not short:
                    wants.append(sum(b.pts[m] for m in path))
            if not wants:
                break
            wants.sort()
            free = b.budget - b.spent
            options = []
            for unit, points, _back, loss in self._units(b):
                room, could = free + points, 0
                for cost in wants:
                    if cost > room:
                        break
                    room -= cost
                    could += 1
                if could > sum(1 for n in unit if n in b.owned):
                    options.append((loss, points, unit))
            options.sort()
            traded = False
            for _loss, _points, unit in options[:tries]:
                tries -= 1
                snap, before, resets = self._snap(), self.objective(), self.resets()
                self.put(b, list(unit), -1)
                self._take_back(b, unit)
                if self.resets() < resets and self.objective() >= before:
                    kept += 1
                    traded = True
                    break
                self._restore(snap)
            if not traded:
                break
        return kept

    def _pay_back(self, units: dict) -> int:
        """A bought piece of any board for a node of the account that lacks one material: the
        node's way (no Act node on it) has the points and lacks that material alone, and a piece
        with none of the account's nodes (`_units`) returns enough of it and loses no more than
        the node adds. The pieces that lose the least are tried first, by board and name among
        them: the piece comes off, the node comes back, and the trade is kept when the plan
        resets fewer nodes at an objective that is not lower. `units` holds each board's pieces
        between calls, while the board and the capped terms stand. How many trades were kept."""
        kept = 0
        for b in self.boards.values():
            acts = b.act["act_set"] if b.act is not None else ()
            for n in sorted(m for m in b.owned if m not in b.sel and m not in b.fix0 and m not in acts):
                path = self.paths(b).get(n)
                if path is None or any(m in acts for m in path):
                    continue
                short_points, short = self.short(b, path)
                if short_points or len(short) != 1:
                    continue
                ((cur, over),) = short.items()
                g = self.gain(b, path)
                options = []
                for cid in sorted(self.boards):
                    o = self.boards[cid]
                    held = units.get(cid)
                    if held is None or held[0] != (o.ver, self.cap_ver):
                        held = units[cid] = ((o.ver, self.cap_ver), self._units(o))
                    for unit, _points, back, loss in held[1]:
                        if back.get(cur, 0) >= over and loss <= g and not any(m in o.owned for m in unit):
                            options.append((loss, cid, unit))
                options.sort()
                for _loss, cid, unit in options[:SETTLE_PIECES]:
                    o = self.boards[cid]
                    snap, before, resets = self._snap(), self.objective(), self.resets()
                    self.put(o, list(unit), -1)
                    # the way again: the piece may have been on it, or next to it
                    path = self.paths(b).get(n)
                    ok = path is not None and not any(m in acts for m in path)
                    if ok:
                        short_points, short = self.short(b, path)
                        ok = not short_points and not short
                    if ok:
                        self.put(b, path)
                        ok = self.resets() < resets and self.objective() >= before
                    if ok:
                        kept += 1
                        break
                    self._restore(snap)
        return kept

    def settle(self, log: dict | None = None) -> int:
        """Take back the nodes of the account the plan gave up for nothing.

        A construction buys in the order the paths rank at the time and never looks at which of
        two equal nodes the account already holds: a member board's cooldown level is built on
        the cheapest cooldown nodes by name, the account's or not, and a board keeps one node of
        the account where the same points would keep two. The objective tells these plans apart
        only by its tie-break, and no path that adds to it is left to buy, so `grow` cannot undo
        them, and `rebuild` looks only at the few paths worth most. Four moves do, none of them
        touching an Act level:

        * a bought Act node for the account's node that makes the same level (`_swap_acts`);
        * a node of the account bought back where it can be paid as the board stands
          (`_take_back`);
        * one piece of a board for more nodes of the account than it holds, on its points
          (`_trade`);
        * a bought piece of any board for a node of the account that lacks one material
          (`_pay_back`).

        A move is kept only when the plan then resets FEWER nodes and its objective is NOT LOWER,
        both compared exactly (the objective is an exact sum: no tolerance), so a pass can only
        end on the same plan or on one with more of the account's nodes at no less worth. `log`
        counts the moves kept by kind. How many moves were kept."""
        kept = 0
        log = {} if log is None else log
        units: dict = {}
        for _pass in range(SETTLE_PASSES):
            moved = 0
            for b in self.boards.values():
                for kind, move in (
                    ("acts", self._swap_acts),
                    ("back", self._take_back),
                    ("trade", self._trade),
                ):
                    got = move(b)
                    if got:
                        moved += got
                        log[kind] = log.get(kind, 0) + got
            got = self._pay_back(units)
            if got:
                moved += got
                log["pay"] = log.get("pay", 0) + got
            if not moved:
                break
            kept += moved
        return kept

    # ---------------------------------------------------------------- Act levels
    def clear(self, b: _Board) -> None:
        self.put(b, sorted(n for n in b.sel if n not in b.fix1), -1)

    def _buy(self, b: _Board, path) -> bool:
        short_points, short = self.short(b, path)
        if short_points or short:
            return False
        self.put(b, path)
        return True

    def build_level(self, b: _Board, count: int, like: set | None) -> bool:
        """`b` emptied and given exactly `count` cooldown nodes -- those of `like` when they are
        that many, else the cheapest to reach, the nodes on the way (rate nodes too) bought with
        them -- and, when the table holds no level at that count with the rate nodes it then has,
        the fewest more that make one. False when that cannot be done or paid."""
        act = b.act
        cd_set, probs, table = act["cd_set"], act["probs"], act["table"]
        self.clear(b)
        mine = {n for n in act["cds"] if like is not None and n in like}
        want = mine if len(mine) == count else None
        while sum(1 for n in act["cds"] if n in b.sel) < count:
            held = sum(1 for n in act["cds"] if n in b.sel)
            options = {}
            for n, path in self.paths(b).items():
                if n not in cd_set or (want is not None and n not in want):
                    continue
                crossed = sum(1 for m in path if m in cd_set)
                if held + crossed > count or (
                    want is not None and any(m in cd_set and m not in want for m in path)
                ):
                    continue
                options[n] = path
            if not options:
                return False
            n = min(options, key=lambda k: (sum(b.pts[m] for m in options[k]), k))
            if not self._buy(b, options[n]):
                return False
        if sum(1 for n in act["cds"] if n in b.sel) != count:
            return False
        if self.level(b) in table:
            return True
        # the rate nodes that make a level of the table, the cheapest set first
        have = self.level(b)[1]
        sums = sorted({s for k, s in table if k == count and s > have})
        names = sorted(n for n in probs if n not in b.sel)
        snap = set(b.sel)
        for s in sums:
            subsets = [
                c
                for r in range(1, len(names) + 1)
                for c in itertools.combinations(names, r)
                if have + sum(probs[n] for n in c) == s
            ]
            if like is not None:
                subsets.sort(key=lambda c: (-sum(1 for n in c if n in like), len(c), c))
            for subset in subsets[:8]:
                ok = True
                for n in subset:
                    if n in b.sel:
                        continue
                    path = self.paths(b).get(n)
                    if path is None or any(m in cd_set for m in path) or not self._buy(b, path):
                        ok = False
                        break
                if ok and self.level(b) in table:
                    return True
                self.put(b, sorted(n for n in b.sel if n not in snap), -1)
        return False

    def choose_levels(self, like: dict | None = None, repair: bool = False) -> None:
        """Each member board at its best cooldown count, one board after another: the board rebuilt
        at every count its table holds (`build_level`, then `grow` on it), the others as they are.
        `repair`: only the boards whose level is not one their table holds."""
        for b in self.boards.values():
            act = b.act
            if act is None:
                continue
            counts = sorted({k for k, _s in act["table"]})
            now = self.level(b)
            if now in act["table"] and (repair or len(counts) == 1):
                continue
            best = None
            if now in act["table"]:
                best = (self.objective(True), self._snap())
            for count in counts:
                if best is not None and count == now[0]:
                    continue
                snap = self._snap()
                if self.build_level(b, count, (like or {}).get(b.cid)):
                    # the count is held while the rest of the board is bought again
                    act["held"] = True
                    try:
                        self.grow([b])
                    finally:
                        act["held"] = False
                    value = self.objective(True)
                    capped = self.max_resets is not None and self.resets() > self.max_resets
                    if (
                        self.level(b) in act["table"]
                        and not capped
                        and (best is None or value > best[0] + _EPS)
                    ):
                        best = (value, self._snap())
                self._restore(snap)
            if best is not None:
                self._restore(best[1])

    def _snap(self) -> list:
        return [(b, set(b.sel)) for b in self.boards.values()]

    def _restore(self, snap: list) -> None:
        for board, sel in snap:
            if board.sel != sel:
                self.put(board, sorted(n for n in board.sel if n not in sel), -1)
                self.put(board, sorted(n for n in sel if n not in board.sel))

    # ---------------------------------------------------------------- starts and the answer
    def start(self, kind: str, warm: dict | None) -> bool:
        """The boards a construction begins from: `"owned"` every board as the account has it;
        `"bare"` the team's boards empty (their refunds free) and the bench as owned; `"warm"`
        another plan's boards. False when the reset cap rules the start out."""
        for b in self.boards.values():
            self.clear(b)
            if kind == "warm" and warm is not None and b.cid in warm:
                nodes = {n for n in warm[b.cid]["nodes"] if n in b.coef and n not in b.fix0}
            elif b.first is not None:
                # Even an empty start pays for the paths before any board can grow.
                nodes = b.paths if kind == "empty" or (kind == "bare" and b.team) else b.first
            elif kind == "empty" or (kind == "bare" and b.team):
                nodes = set()
            else:
                nodes = {n for n in b.owned if n not in b.fix0}
            self.put(b, sorted(n for n in nodes if n not in b.sel and n != self.root))
            self.put(b, sorted(n for n in b.fix1 if n not in b.sel))
        return self.max_resets is None or self.resets() <= self.max_resets

    def load(self, board: dict) -> None:
        for cid, b in self.boards.items():
            self.clear(b)
            nodes = set((board.get(cid) or {}).get("nodes", ()))
            self.put(b, [n for n in b.nodes if n in nodes and n not in b.sel])

    def board(self) -> dict:
        return {cid: {"nodes": sorted(b.sel), "slots": {}} for cid, b in self.boards.items()}


def _constructions(
    plan,
    act_tables: dict | None,
    warm: dict | None,
    depth: str,
    trace: list | None = None,
    tries: int = 0,
    seed: int = 1,
):
    """`(the constructions of one solve as (objective, kind, boards), best first; the gains
    evaluated)`: the reference the compiled core follows move for move. `tries`: how many times
    the best of them is bought again in part (`_Model.search`)."""
    model = _Model(plan, act_tables)
    model.trace = trace
    like = None
    if warm is not None:
        like = {
            cid: {n for n in warm[cid]["nodes"] if n in b.act["cd_set"] or n in b.act["probs"]}
            for cid, b in model.boards.items()
            if b.act is not None and cid in warm
        }
    found: list = []
    levels = depth in ("one", "plan")
    parts = plan.clock.setdefault("fast_parts", {})

    def construct(tag: str, repair: bool) -> None:
        t1 = time.perf_counter()
        # A member rebids for its optional nodes after the other boards have grown,
        # as it would when building its level. Its connected path is already paid.
        held = []
        if tag == "owned" and repair:
            for b in model.boards.values():
                if b.act and b.paths and b.paths - b.fix1:
                    held.append((b, b.fix1))
                    b.fix1 = b.paths
        model.grow()
        t2 = time.perf_counter()
        for b, fixed in held:
            model.clear(b)
            model.grow([b])
            b.fix1 = fixed
            b.ver += 1  # the refundable leaves can change when paths are released
        model.choose_levels(like, repair=repair)
        t3 = time.perf_counter()
        model.grow()
        for name, spent in (("grow", t2 - t1), ("levels", t3 - t2), ("regrow", time.perf_counter() - t3)):
            parts[f"{tag}_{name}"] = round(parts.get(f"{tag}_{name}", 0.0) + spent, 3)

    def keep(tag: str) -> None:
        value = model.objective()
        if value > float("-inf"):
            found.append((value, tag, model.board()))

    if warm is not None:
        if model.start("warm", warm):
            construct("warm", not levels)
            keep("warm")
    elif model.start("owned", None):
        # the account's boards grown; its member boards' cooldown counts are tried here only
        # when no priced construction follows
        construct("owned", True)
        keep("owned")
        snap = model._snap()
        lam, mu = model.shadow_prices() if depth != "screen" and REPRICE else ({}, {})
        # from every board empty; under a reset cap, which an empty start would break before
        # anything is bought back, from the account's boards
        if (lam or mu) and model.start("empty" if model.max_resets is None else "owned", None):
            model.lam, model.mu = lam, mu
            construct("priced", not levels)
            keep("priced")
            model.lam, model.mu = None, {}
        elif levels:
            model._restore(snap)
            construct("owned", False)
            keep("owned")
    if depth == "plan" and warm is None and model.start("bare", None):
        construct("bare", False)
        keep("bare")
    found.sort(key=lambda f: -f[0])
    if depth != "screen" and warm is None and found and RELOCATE:
        t_move = time.perf_counter()
        model.load(found[0][2])
        # bought again on what the plan's own leftovers are worth: a team board's points, which
        # ran out, cost what another node there would add; a bench board's cost nothing
        model.lam, model.mu = model.shadow_prices()
        if model.relocate():
            keep("moved")
            found.sort(key=lambda f: -f[0])
        parts["relocate"] = round(parts.get("relocate", 0.0) + time.perf_counter() - t_move, 3)
        if REBUILD:
            t_move = time.perf_counter()
            model.load(found[0][2])
            if model.rebuild(log=plan.clock.setdefault("fast_rebuilds", [])):
                keep("rebuilt")
                found.sort(key=lambda f: -f[0])
            parts["rebuild"] = round(parts.get("rebuild", 0.0) + time.perf_counter() - t_move, 3)
        model.lam, model.mu = None, {}
    if tries > 0 and found:
        t_move = time.perf_counter()
        model.load(found[0][2])
        if model.search(tries, like, seed):
            keep("searched")
        found.extend((value, "near", board) for value, board in model.near)
        found.sort(key=lambda f: -f[0])
        parts["search"] = round(parts.get("search", 0.0) + time.perf_counter() - t_move, 3)
    if depth != "screen" and found and SETTLE:
        t_move = time.perf_counter()
        model.load(found[0][2])
        if model.settle(plan.clock.setdefault("fast_settled", {})):
            # ahead of the plan it was made from: at an equal objective, the fewer resets
            found.insert(0, (model.objective(), "settled", model.board()))
        parts["settle"] = round(parts.get("settle", 0.0) + time.perf_counter() - t_move, 3)
    return found, model.evals


# whether this process has said that it plans without the compiled core
_core_said = False


def _core():
    """The compiled core's binding (`planfast`, its library loaded), or None when this process
    cannot have it (`planfast.load` tries once): the Python constructions then plan, the same
    plans move for move, and the reason is printed once."""
    global _core_said
    try:
        # the core's binding lives with the web's kernels
        kernel = str(Path(__file__).resolve().parents[1] / "web" / "kernel")
        if kernel not in sys.path:
            sys.path.insert(0, kernel)
        import planfast  # noqa: PLC0415

        planfast.load()
    except (ImportError, OSError, RuntimeError, AttributeError) as exc:
        if not _core_said:
            _core_said = True
            print(
                f"board planner: the compiled core is not available ({type(exc).__name__}: {exc}); "
                "planning with the Python constructions (the same plans, slower)",
                file=sys.stderr,
                flush=True,
            )
        return None
    return planfast


def _packed(plan):
    """The plan's inputs packed for the compiled core (`planfast.Packed`), once a plan; None
    when the core cannot be loaded or does not hold this plan."""
    st = _static(plan)
    held = getattr(st, "_packed", None)
    if held is None:
        planfast = _core()
        try:
            held = (
                planfast.Packed(st, plan.wallet, plan.max_resets, set(plan.team_chars))
                if planfast is not None
                else False
            )
        except ValueError:
            held = False  # a plan beyond the core's limits
        st._packed = held
    return held or None


def _native(plan, act_tables: dict | None, warm: dict | None, depth: str, trace: list | None = None):
    """`_constructions`' list from the compiled core, or None when it does not answer."""
    packed = _packed(plan)
    if packed is None:
        return None
    import planfast  # noqa: PLC0415

    return planfast.found(
        packed,
        act_tables,
        depth,
        warm,
        reprice=REPRICE,
        relocate=RELOCATE,
        rebuild=REBUILD,
        settle=SETTLE,
        trace=trace,
    )


def improved(plan, act_tables: dict, warm: dict | None, tries: int, seed: int, packed) -> list:
    """`_constructions`' list for `plan`'s inputs (a plan's, measured again: `exact_exchange`) with
    the best of them bought again in part `tries` times on the sequence `seed`; `packed` the same inputs for the compiled
    core (`planfast.Packed.revalued`), None for the reference alone."""
    found = None
    if NATIVE and packed is not None:
        import planfast  # noqa: PLC0415

        theirs: list | None = [] if NATIVE == "check" else None
        found = planfast.found(
            packed,
            act_tables,
            "quick",
            warm,
            reprice=REPRICE,
            relocate=RELOCATE,
            rebuild=REBUILD,
            settle=SETTLE,
            tries=tries,
            seed=seed,
            trace=theirs,
        )
        if theirs is not None:
            ours: list = []
            reference, _evals = _constructions(plan, act_tables, warm, "quick", ours, tries, seed)
            if found is None or theirs != ours or found != reference:
                raise AssertionError(
                    "the compiled planner differs from the reference: "
                    + ("no answer" if found is None else _first_difference(ours, theirs, reference, found))
                )
    if found is None:
        found, _evals = _constructions(plan, act_tables, warm, "quick", None, tries, seed)
    return found


def solve(plan, act_tables: dict | None = None, warm: dict | None = None) -> dict | None:
    """The plan `_solve_milp(plan, act_tables, warm)` is asked for, built without a MILP: from
    `warm` when given (another plan of this call, its Act nodes kept where the tables allow),
    else the best, by the MILP's own objective, of the constructions its depth asks for
    (`DEPTHS`). None when no construction is feasible."""
    t0 = time.perf_counter()
    depth = str(FORCE_DEPTH or getattr(plan, "fast_depth", PLAN_DEPTH))
    found = None
    evals = 0
    if NATIVE == "check":
        ours: list = []
        theirs: list = []
        found, evals = _constructions(plan, act_tables, warm, depth, ours)
        got = _native(plan, act_tables, warm, depth, theirs)
        if got is None:
            raise AssertionError("the compiled planner did not answer")
        if theirs != ours or got != found:
            raise AssertionError(
                "the compiled planner differs from the reference: "
                + _first_difference(ours, theirs, found, got)
            )
        plan.clock["fast_native"] = plan.clock.get("fast_native", 0) + 1
    elif NATIVE:
        found = _native(plan, act_tables, warm, depth)
        if found is not None:
            plan.clock["fast_native"] = plan.clock.get("fast_native", 0) + 1
    if found is None:
        found, evals = _constructions(plan, act_tables, warm, depth)
    answer = None
    for at, (_value, kind, board) in enumerate(found):
        if not violations(plan, act_tables, board):
            if kind == "settled":
                kind, board = _no_lower_served(plan, act_tables, found, at)
            answer = board
            plan.clock.setdefault("fast_starts", []).append(kind)
            break
    clock = plan.clock
    spent = time.perf_counter() - t0
    clock["milp_solve"] = clock.get("milp_solve", 0.0) + spent
    clock.setdefault("solves", []).append(round(spent, 3))
    clock["milps"] = clock.get("milps", 0) + 1
    clock["fast_evals"] = clock.get("fast_evals", 0) + evals
    plan.statuses.append("kFast")
    return answer


def _no_lower_served(plan, act_tables: dict | None, found: list, at: int) -> tuple[str, dict]:
    """`(kind, boards)` of the settled plan `found[at]`, or of the plan it was made from (the
    next of `found`) when the plan's own judge scores the settled one LOWER.

    The settling moves are kept on the planner's objective, an additive stand-in for the score a
    plan is served with; two plans it cannot tell apart may score differently there. `plan.served`
    (`boards -> score`, the judge that rates the plan where it is reported) decides: the settled
    plan stands only when its score is not lower, compared exactly. A plan without a judge, or a
    settled plan with no valid plan behind it, stands as it is."""
    kind, board = found[at][1], found[at][2]
    served = getattr(plan, "served", None)
    if served is None or at + 1 >= len(found) or violations(plan, act_tables, found[at + 1][2]):
        return kind, board
    import board_plan_solver as bps  # noqa: PLC0415

    wanted = getattr(plan, "targets", None)
    if bps.targets_met(wanted, found[at + 1][2]) < bps.targets_met(wanted, board):
        return kind, board  # what the request asks for is not given up for score
    t0 = time.perf_counter()
    before, after = served(found[at + 1][2]), served(board)
    clock = plan.clock
    clock["settle_judge"] = clock.get("settle_judge", 0.0) + time.perf_counter() - t0
    clock["settle_judged"] = clock.get("settle_judged", 0) + 1
    if after is None or (before is not None and after < before):
        clock["settle_turned_down"] = clock.get("settle_turned_down", 0) + 1
        return found[at + 1][1], found[at + 1][2]
    return kind, board


def _first_difference(ours: list, theirs: list, found: list, got: list) -> str:
    """Where the core's puts or plans leave the reference's, for the check's message."""
    for k, (a, b) in enumerate(zip(ours, theirs)):
        if a != b:
            return f"put {k} of {len(ours)}/{len(theirs)}: reference {a!r:.200}, core {b!r:.200}"
    if len(ours) != len(theirs):
        return f"{len(ours)} puts in the reference, {len(theirs)} in the core"
    for (va, ka, ba), (vb, kb, bb) in zip(found, got):
        if (va, ka) != (vb, kb):
            return f"construction {ka} at {va!r} in the reference, {kb} at {vb!r} in the core"
        for cid in ba:
            if ba[cid] != bb.get(cid):
                return f"construction {ka}, board {cid}: the nodes differ"
    return f"{len(found)} constructions in the reference, {len(got)} in the core"


def objective_of(plan, act_tables: dict | None, board: dict) -> float:
    """The MILP's objective of `board` (any planner's plan): node values, targets, tie-break, the
    capped terms and each member board's Act level."""
    model = _Model(plan, act_tables)
    model.load(board)
    return model.objective()


def violations(plan, act_tables: dict | None, board: dict) -> list[str]:
    """Every constraint of the MILP that `board` breaks (none: a valid plan): the root, frozen
    nodes, connectivity to the root, each board's points, the wallet, the reset cap and each
    member board's Act level being one its table holds."""
    model = _Model(plan, act_tables)
    out: list[str] = []
    for cid, b in model.boards.items():
        nodes = set((board.get(cid) or {}).get("nodes", ()))
        unknown = nodes - set(b.nodes)
        if unknown:
            out.append(f"{cid}: nodes outside the board's model {sorted(unknown)[:3]}")
        nodes &= set(b.nodes)
        if model.root not in nodes:
            out.append(f"{cid}: no root")
        if nodes & b.fix0:
            out.append(f"{cid}: holds nodes it may not {sorted(nodes & b.fix0)[:3]}")
        if b.fix1 - nodes:
            out.append(f"{cid}: lacks nodes it must keep {sorted(b.fix1 - nodes)[:3]}")
        seen, stack = {model.root}, [model.root]
        while stack:
            for m in b.adj[stack.pop()]:
                if m in nodes and m not in seen:
                    seen.add(m)
                    stack.append(m)
        if nodes - seen:
            out.append(f"{cid}: not connected to the root {sorted(nodes - seen)[:3]}")
        model.put(b, [n for n in nodes if n not in b.sel])
        if b.spent > b.budget:
            out.append(f"{cid}: {b.spent} points over a budget of {b.budget}")
        if b.act is not None and model.level(b) not in b.act["table"]:
            out.append(f"{cid}: Act level {model.level(b)} is not in its table")
    if model.wallet is not None:
        for cur in model.currencies:
            if model.used[cur] > model.wallet[cur]:
                out.append(f"{cur}: {model.used[cur]} over a wallet of {model.wallet[cur]}")
    if model.max_resets is not None and model.resets() > model.max_resets:
        out.append(f"{model.resets()} resets over a cap of {model.max_resets}")
    return out


def describe(plan, act_tables: dict | None, board: dict) -> dict[str, Any]:
    """A plan's objective and its parts, for comparing two planners' plans."""
    model = _Model(plan, act_tables)
    model.load(board)
    return {
        "objective": model.objective(),
        "linear": model.linear(),
        "capped": sum(slope * min(cap, total) for slope, cap, total in model.caps),
        "act": sum(model.act_value(b) for b in model.boards.values()),
        "resets": model.resets(),
        "points": {cid: b.spent for cid, b in model.boards.items() if b.team},
        "used": {cur: v for cur, v in model.used.items() if v},
    }
