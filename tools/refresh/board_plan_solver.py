"""Exact Full-plan board optimiser via HiGHS: `solve_team_board` -> `{chr: {nodes, slots}}`.

The board plan is a multi-dimensional knapsack over each character's points AND the
account's shared cube/hexa wallet, with per-branch scope (RED pays on the leader, BLUE on a
member, GREEN on any board, YELLOW on a singer in song mode), solved as ONE joint MILP over
the team's boards and the bench:

* one binary per (character, node); the root forced on, level-gated nodes excluded;
* per-character point budget and per-character connectivity (`_connectivity`);
* the shared cube/hexa wallet as 8 account-wide constraints (dropped when materials
  are infinite);
* objective = the per-node values from `tree_optimise._branch_values`, scoped per
  branch as `tree_optimise._move_in_scope` defines it.

Sockets are placed afterwards by `socket_optimise` on the solved board. Server-side only;
the solver library is not imported by `src/hbuilder`.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import numpy as np
import tree_optimise as to

from hbuilder import content_stamp, paths
from hbuilder.solver import objective as _objective


class _AccountKey(NamedTuple):
    pool: int
    song: str | None
    scenario: str
    uptime: str | None
    stamp: tuple
    shares: tuple
    objective: str
    levers: tuple | None

    def basis(self) -> tuple:
        return self.pool, self.scenario, self.uptime, self.stamp, self.objective, self.levers


# What every plan of one account shares, kept per process (rebuilding it every solve costs
# ~15-24 % end to end; the plans are byte-identical): `_ACCOUNT` the Oracle and the account's
# graphs / prices / owned nodes / wallet, `_BLOCKS` each bench board's MILP block (columns +
# rows). Both are keyed on `_account_stamp()` and emptied when it moves (a refresh).
# Each key owns a chart view. Views of the same version, objectives and card assumptions
# share account inputs. Each concurrent plan owns the programs and digests it develops.
_ACCOUNT: dict = {}
_ACCOUNT_HELD = int(os.environ.get("HB_ACCOUNT_HELD", "16"))
_ACCOUNT_LOCK = threading.Lock()
_BLOCKS: dict = {}
# every file the Oracle, `_prices` and `balance_from_disk` read
_STAMPED = (
    "data/cards.json",
    "data/cards_next.json",
    "data/owned.json",
    "state/collection.json",
    "config.json",
    *(
        f"{paths.DUMPS_REL}/{name}"
        for name in (
            "skilltree.json",
            "master_SkillTreeNode.json",
            "card_caps.json",
            "charts.json",
            "charts_all.json",
            "board_state.json",
            "inventory.json",
            "card_level_curve.json",
            "account_snapshot_main.json",
            "skill_ladder.json",
            "skill_ladder_next.json",
            "card_params.json",
            "master_index.json",
            "master_refetched/SkillTreeNode.db",
            # the prices' source where the master cannot be read (`tree_optimise._prices_from_export`)
            "holodori/main_SkillTreeNode.json",
        )
    ),
)


class SolverHung(RuntimeError):
    """A plan's model kept solving past `MILP_HANG` seconds: the plan fails, rather than be
    served as far as the machine's speed let it go."""


class PlanStopped(Exception):
    """`solve_team_board(should_stop=...)` answered True before a MILP: the plan was
    abandoned (a cancelled search), nothing returned."""


def _stamped_path(rel: str) -> Path:
    """Where a file of `_STAMPED` is read: the state's in `paths.STATE`, a private copy in a process
    that plans a changed collection."""
    return paths.STATE / rel.removeprefix("state/") if rel.startswith("state/") else paths.REPO / rel


def _account_files() -> list:
    """The files `_account_stamp` reads."""
    out = [_stamped_path(rel) for rel in _STAMPED]
    try:
        import master_cache as _mc  # noqa: PLC0415

        gp = _mc._game_cache_path("SkillTreeNode")
        if gp:
            out.append(gp)
    except Exception:  # noqa: BLE001
        pass
    return out


def _account_stamp() -> tuple:
    """What the plan's account inputs say: the content of each of `_STAMPED` and of the game's
    own SkillTreeNode copy (`master_cache`'s second candidate), as digests
    (`hbuilder.content_stamp`). Of the wallet and of the account's snapshot, the part a plan reads
    (`tree_optimise.wallet_part`, `board_points_part`). It moves when one of them says something
    else, not when a refresh writes the same account again; any process of this code gets the
    same one from the same files."""
    out = []
    for rel in _STAMPED:
        p = _stamped_path(rel)
        if p.name == "inventory.json":
            out.append(content_stamp.of_part(p, "wallet", to.wallet_part))
        elif p.name == "account_snapshot_main.json":
            out.append(content_stamp.of_part(p, "board_points", to.board_points_part))
        else:
            out.append(content_stamp.of_file(p))
    # the game's own SkillTreeNode copy (master_cache's 2nd candidate)
    try:
        import master_cache as _mc  # noqa: PLC0415

        gp = _mc._game_cache_path("SkillTreeNode")
        out.append(content_stamp.of_file(gp) if gp else "")
    except Exception:  # noqa: BLE001
        out.append("unread")
    return tuple(out)


def _account_inputs(oracle) -> tuple:
    """`(graphs, prices, owned, balance, wallet_ref, points)` of the account, read as the
    plan reads them (outside the Oracle's `try`: a read failure raises)."""
    graphs = to._graphs(oracle.skilltree)
    prices = to._prices()
    owned = to._owned_nodes()
    balance, _src = to.balance_from_disk()
    wallet_ref, points, _start, _levels = to.respec_budget(owned, prices, balance)
    return graphs, prices, owned, balance, wallet_ref, points


# The board's connectivity without a flow. A single-commodity flow with big-M capacity N
# leaves a 6-7 % root gap on a board valuable on all four
# branches (a Nene-led plan: 24-27 s of MILP), since its LP relaxation reaches deep nodes
# through path nodes at x = 1/N. Instead: every node unreachable from the root is 0; a
# 2-edge-connected component hung off a bridge is entered only through its entry node
# (x[entry] <= x[attach], x[w] <= x[entry]); inside a component, every minimal vertex
# separator S between its entry and v gives x[v] <= sum x[S]. A rooted node set is
# connected iff all of these hold (the bridge tree means a path into a component never
# leaves it), so the feasible boards are the flow's (checked on 60,000 pruned sets and
# 198,784 exhaustive subsets, 0 discrepancies) and the root gap is ~0.23 % (3.7-4.0 s).
# The MILP optimum is the same; among exact ties the solver may return another board.
_CONNECTIVITY: dict = {}


def _reach(adj: dict, start: str, banned: frozenset = frozenset()) -> set:
    seen = {start}
    stack = [start]
    while stack:
        a = stack.pop()
        for b in adj[a]:
            if b not in banned and b not in seen:
                seen.add(b)
                stack.append(b)
    return seen


def _min_separators(cadj: dict, e: str, v: str) -> list[list[str]]:
    """Every minimal e-v vertex separator of the component `cadj`: S = N(D) for a
    connected D holding v (and nothing of N[e]) that is v's whole side of G - S, with e
    on the other."""
    out = set()
    forbidden = {e} | set(cadj[e])
    seen = set()
    stack = [frozenset([v])]
    while stack:
        d = stack.pop()
        if d in seen:
            continue
        seen.add(d)
        s = frozenset(b for a in d for b in cadj[a] if b not in d)
        if e not in s:
            rest = {n: [b for b in cadj[n] if b not in s] for n in cadj if n not in s}
            side = _reach(rest, e)
            if (
                v not in side
                and all(any(b in side for b in cadj[t]) for t in s)
                and _reach(rest, v) == set(d)
            ):
                out.add(s)
        for a in d:
            for b in cadj[a]:
                if b not in d and b not in forbidden:
                    stack.append(d | {b})
    return sorted(sorted(s) for s in out)


def _connectivity(g: dict, nodes: list) -> tuple[list, list, list]:
    """`(unreachable, precedences, separators)` of the board graph `g` over `nodes`:
    nodes forced to 0, `(w, u)` pairs for x[w] <= x[u], and `(v, S)` for
    x[v] <= sum x[S] -- in a fixed order (the rows' order). Kept per (graph, node list)."""
    key = (id(g), tuple(nodes))
    held = _CONNECTIVITY.get(key)
    if held is not None and held[0] is g:
        return held[1]
    root = to.ROOT
    keep = set(nodes)
    adj = {n: sorted(b for b in g.get(n, ()) if b in keep) for n in nodes}
    reach = _reach(adj, root)
    radj = {n: [b for b in adj[n] if b in reach] for n in reach}
    # bridges (iterative Tarjan from the root)
    tin, low, bridges = {root: 0}, {root: 0}, set()
    t = 1
    stack = [(root, None, iter(radj[root]))]
    while stack:
        u, p, it = stack[-1]
        for w in it:
            if w == p:
                continue
            if w in tin:
                low[u] = min(low[u], tin[w])
            else:
                tin[w] = low[w] = t
                t += 1
                stack.append((w, u, iter(radj[w])))
                break
        else:
            stack.pop()
            if p is not None:
                low[p] = min(low[p], low[u])
                if low[u] > tin[p]:
                    bridges.add(frozenset((p, u)))
    # 2-edge-connected components, and the bridge tree from the root's
    comp: dict = {}
    for s0 in sorted(reach):
        if s0 in comp:
            continue
        comp[s0] = s0
        todo = [s0]
        while todo:
            a = todo.pop()
            for b in radj[a]:
                if b not in comp and frozenset((a, b)) not in bridges:
                    comp[b] = s0
                    todo.append(b)
    members: dict = {}
    for n, c in comp.items():
        members.setdefault(c, []).append(n)
    entry, attach = {comp[root]: root}, {}
    order, seen_c = [comp[root]], {comp[root]}
    k = 0
    while k < len(order):
        c = order[k]
        k += 1
        for a in sorted(members[c]):
            for b in radj[a]:
                if frozenset((a, b)) in bridges and comp[b] not in seen_c:
                    seen_c.add(comp[b])
                    order.append(comp[b])
                    entry[comp[b]], attach[comp[b]] = b, a
    unreachable = [n for n in nodes if n not in reach]
    precedences, separators = [], []
    for c in order:
        e, mem = entry[c], sorted(members[c])
        if c in attach:
            precedences.append((e, attach[c]))
        if len(mem) < 2:
            continue
        for w in mem:
            if w != e and e != root:
                precedences.append((w, e))
        cn = set(mem)
        cadj = {n: [b for b in radj[n] if b in cn] for n in cn}
        for v in mem:
            if v == e or e in cadj[v]:
                continue
            for s in _min_separators(cadj, e, v):
                separators.append((v, tuple(s)))
    out = (unreachable, precedences, separators)
    _CONNECTIVITY[key] = (g, out)
    return out


def _scope_value(
    node: str, chr_id: str, values: dict, *, leader_chr: str, member_chrs: set, song: bool, singers: frozenset
) -> float:
    """The node's value ON THIS character's board, mirroring `_move_in_scope`:
    RED only on the leader, BLUE only on a member, GREEN on any board (it stacks),
    YELLOW only on a singer in song mode (bench-only in general mode, so 0 on a team
    board). `_branch_values` already dropped scoreless nodes, so a missing key is 0."""
    v = values.get(node)
    if not v:
        return 0.0
    branch = node[0]
    if branch == "R":
        return v if chr_id == leader_chr else 0.0
    if branch == "B":
        return v if chr_id in member_chrs else 0.0
    if branch == "G":
        return v
    if branch == "Y":
        return v if (song and chr_id in singers) else 0.0
    return 0.0


# objective weight of a secondary target: above any node's score value (the whole
# board is worth a few hundred thousand), so a reachable target is always taken
TARGET_BONUS = 1.0e9
# objective weight of keeping an owned node / not buying a new one: far below any
# score a node adds (the smallest priced node is worth tens), so it only decides ties
TIE_BREAK = 1.0
MIP_REL_GAP = 1.0e-7
# A plan's MILP stops on its work, never on the clock: `MILP_NODES` branch-and-bound nodes, the
# same on any machine (a stop there serves the best plan found, flagged as not proven optimal).
# The clock only fails a model still solving after `MILP_HANG` seconds (`SolverHung`), so a slow
# machine never gets a different plan, at most a failed row. HiGHS counts its `time_limit` over
# every `run()` of one `Highs` object: one MILP here, one purchase (`joint_plan._Model`) there.
# A solve stuck inside HiGHS's presolve does not look at the clock at all.
MILP_NODES = 200_000
MILP_HANG = 900.0


# The type-20 limit (`hbuilder.domain.board.GROUPING_ALL_CAP`): the grouping greens
# a card receives, summed over every source board, add at most 900 to each stat.
GROUPING_ALL_CAP = 900


def _grouping_terms(oracle, leader_id: str, member_ids, boards, owned, graphs) -> dict:
    """`{grouping: {"slope", "amounts": {(chr, node): value}}}` for every grouping
    whose generation greens move this team's score.

    `amounts` are the G-008/011/021 values each board of the grouping gives
    (`skilltree.json`'s per-character override); `slope` is the team score per
    point of grouping all-stats, measured on the scorer: the account's boards with
    every chain of that grouping taken off, then one board's whole chain put back
    (below the cap, so the score moves linearly). A grouping no member is in
    measures 0 and is left out. A card in two groupings shares one cap in game;
    here each grouping is capped alone (expected to be rare; the final score is exact)."""
    nodes = oracle.skilltree.get("nodes", {})
    groups: dict = {}
    for cid in boards:
        g = graphs.get(cid) or {}
        for n in sorted(to.PER_CHARACTER_GREEN):
            row = (nodes.get(n, {}).get("chr") or {}).get(cid)
            if not row or n not in g or not row.get("v"):
                continue
            groups.setdefault(row.get("tgt", ""), {})[(cid, n)] = float(row["v"])
    if not groups:
        return {}
    base = {c: set(owned.get(c) or ()) | {to.ROOT} for c in graphs}

    def score(state):
        return oracle.score_team(
            leader_id, member_ids, oracle.state_from({c: sorted(v) for c, v in state.items()})
        )

    out = {}
    for tgt, amounts in sorted(groups.items()):
        stripped = {c: v - {n for (cc, n) in amounts if cc == c} for c, v in base.items()}
        by_board: dict = {}
        for (cid, n), a in amounts.items():
            by_board[cid] = by_board.get(cid, 0.0) + a
        host = max(sorted(by_board), key=lambda c: by_board[c])
        chain = by_board[host]
        trial = dict(stripped)
        trial[host] = stripped[host] | {n for (cc, n) in amounts if cc == host}
        gain = score(trial) - score(stripped)
        if gain > 0 and chain > 0:
            out[tgt] = {"slope": gain / min(chain, GROUPING_ALL_CAP), "amounts": amounts}
    return out


# `hbuilder.domain.board.SONG_ALL_CAP_PERMIL`: a song's yellow score bonus, summed
# over its singers' boards, counts up to 100 permil (`song_score_bonus_for`)
SONG_YELLOW_CAP = 100
_YELLOW_PERMIL = re.compile(r"singer_type-(\d+)-skill_tree_effect_passive")


def _yellow_amounts(oracle, singers, singer_type: str, boards, graphs) -> dict:
    """`{(singer, node): permil}`: what each singer board's Y nodes of `singer_type` give
    a song sung by `singers` (the permil is in the node's effect id)."""
    nodes = oracle.skilltree.get("nodes", {})
    amounts: dict = {}
    for cid in sorted(set(singers) & set(boards)):
        for n in sorted(graphs.get(cid) or ()):
            if n[0] != "Y":
                continue
            eff = (nodes.get(n, {}).get("chr") or {}).get(cid) or nodes.get(n, {}).get("e") or {}
            m = _YELLOW_PERMIL.search(eff.get("t") or "")
            if m and eff.get("tr") == singer_type and int(m.group(1)) > 0:
                amounts[(cid, n)] = float(m.group(1))
    return amounts


def pool_shares(song_pool) -> tuple:
    """`((music id, share), ...)`: the pool songs the plan's Oracle scores on -- the
    `song_pool` entries that name their song (`music_id`) and its share of the draw
    (`share` > 0), in music id order. Empty: the plan is valued on `song` alone."""
    return tuple(
        sorted(
            (str(s["music_id"]), float(s["share"]))
            for s in song_pool or ()
            if s.get("music_id") and float(s.get("share") or 0) > 0
        )
    )


def _pool_yellow_terms(oracle, song_pool, boards, graphs) -> list:
    """A Highlight pool's yellows (how much yellow the pool's event units need before
    returns diminish): one
    `{"slope", "amounts"}` per pool song, each capped at SONG_YELLOW_CAP permil like the
    single song's. `song_pool`: `[{"singers", "singer_type", "slope"}]` from the caller,
    `slope` the team score per permil of that song's bonus already weighted by its share
    of the pool (`pool_board.song_pool`). A singer's yellow counts on every pool song she
    sings (team or bench), and a song past its cap gains nothing more."""
    out = []
    for song in song_pool or ():
        amounts = _yellow_amounts(
            oracle, song.get("singers") or (), song.get("singer_type") or "", boards, graphs
        )
        if amounts and float(song.get("slope") or 0) > 0:
            out.append({"slope": float(song["slope"]), "amounts": amounts})
    return out


def _yellow_terms(oracle, leader_id: str, member_ids, boards, owned, graphs) -> dict | None:
    """`{"slope", "amounts": {(singer, node): permil}}` for the song's yellow score
    bonus, or None off a song / when it does not move the score.

    `amounts` are the permil each singer board's Y nodes of the song's singer type
    give (in the effect id); `slope` is the team score per permil, measured like
    `_grouping_terms`: every singer's yellow taken off, then the largest board's
    put back (below the cap). Linear per node, a group song with 4 singers at 40
    permil a board would read 160 where the game counts 100 (e.g. m0342). A song of the
    whole cast (e.g. m0001) names no singer: every board's `all` yellows pay it
    (`BoardModel.score_bonus_rate`), under the same cap."""
    chart = getattr(oracle, "_chart", None)
    if chart is None:
        return None
    singers, scope = (chart.singers, chart.singer_type) if chart.singers else (boards, "all")
    amounts = _yellow_amounts(oracle, singers, scope, boards, graphs)
    if not amounts:
        return None
    stripped = {
        c: (set(owned.get(c) or ()) | {to.ROOT}) - {n for (cc, n) in amounts if cc == c} for c in graphs
    }
    by_board: dict = {}
    for (cid, _n), a in amounts.items():
        by_board[cid] = by_board.get(cid, 0.0) + a
    host = max(sorted(by_board), key=lambda c: by_board[c])
    chain = min(by_board[host], SONG_YELLOW_CAP)
    trial = dict(stripped)
    trial[host] = stripped[host] | {n for (cc, n) in amounts if cc == host}

    def score(state):
        return oracle.score_team(
            leader_id, member_ids, oracle.state_from({c: sorted(v) for c, v in state.items()})
        )

    gain = score(trial) - score(stripped)
    if gain <= 0:
        return None
    return {"slope": gain / chain, "amounts": amounts}


# Act-level Gauss-Seidel: at most this many one-board rounds (one table pass + one
# MILP each), stopping when no board's best level beats its current by ACT_MIN_GAIN
ACT_ROUNDS = 4
ACT_MIN_GAIN = 1.0
# joint cooldown vectors re-solved in the MILP after the exhaustive staircase
ACT_JOINT_TOP = 2
# cooldown counts per board kept for the joint enumeration off a song (no screen there)
ACT_JOINT_KEEP = 3
# on a song, every joint vector whose screened estimate is within this fraction of the best
# estimate is scored exactly: the screen is within 1.3e-4 of exact on the songs measured, so ~8x that
ACT_SCREEN_MARGIN = 0.001


def _act_tables(score_fn, state: dict, act_chars, graphs, act_kind: dict, act_value: dict) -> dict:
    """`{chr: {(cd count, rate sum permil): team score}}` for each member board, the
    other boards as `state` has them. The scorer sees a board's ACTIVE uptime only
    through those two sums (`board.resolve` adds them per card), so one subset per
    reachable sum stands for all. SEPARABLE around the board's current level
    (k0, p0): the cooldown row at p0 and the rate column at k0 are scored exactly
    (~34 calls a board, not ~120), a cell off both is `V(k,p0) + V(k0,p) - V(k0,p0)`."""
    out = {}
    for cid in act_chars:
        g = graphs.get(cid) or {}
        cds = sorted(n for n in g if act_kind.get(n) == "Act.CD")
        prs = sorted(n for n in g if act_kind.get(n) == "Act.Prob")
        if not cds and not prs:
            continue
        reach = {0: ()}
        for n in prs:
            for s, subset in list(reach.items()):
                reach.setdefault(s + act_value[n], subset + (n,))
        have = set(state[cid])
        k0 = sum(1 for n in have if n in cds)
        p0 = sum(act_value[n] for n in have if n in prs)
        if p0 not in reach:
            reach[p0] = tuple(n for n in prs if n in have)
        bare = have - set(cds) - set(prs)
        cur_prs = tuple(n for n in prs if n in have)

        def score(k, subset):
            trial = dict(state)
            trial[cid] = bare | set(cds[:k]) | set(subset)  # noqa: B023
            return score_fn(trial)

        row = {k: score(k, cur_prs) for k in range(len(cds) + 1)}
        col = {s: (row[k0] if s == p0 else score(k0, subset)) for s, subset in reach.items()}
        out[cid] = {(k, s): row[k] + col[s] - row[k0] for k in row for s in col}
    return out


# The connected purchase that realised the fixed Act levels, before the fill can add
# another Act node. Travels with those levels when candidates run in separate workers.
ACT_START = "act_start"
CANDIDATES = ("modelled", "bare", "in_board")  # tie order: the earliest wins


class Reference:
    """Another team's plan of the same account, song and options, for a SCREENING plan to be
    solved around (`solve_team_board`'s `reference`): the boards it left (`{chr: nodes}`) and
    which of them were its team's. Its text is a digest, so a plan's options stay a short key."""

    def __init__(self, board: dict, team) -> None:
        self.nodes = {cid: tuple(sorted(v["nodes"])) for cid, v in board.items()}
        self.team = frozenset(team)
        text = json.dumps([sorted(self.team), sorted(self.nodes.items())])
        self.digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]

    def __str__(self) -> str:
        return "reference:" + self.digest


def _reference_start(plan: _Plan, reference: Reference) -> dict:
    """`_warm_start`'s plan for the first solve of a screening plan: each bench board as the
    reference left it where it was on the reference's bench too, else as the account has it;
    the team's boards (a starting point only) as the reference or the account has them."""
    start = {}
    for cid in plan.all_chars:
        held = reference.nodes.get(cid)
        if held is None or (cid in plan.bench_set and cid in reference.team):
            start[cid] = {"nodes": sorted(set(plan.owned.get(cid) or ()) | {to.ROOT})}
        else:
            start[cid] = {"nodes": list(held)}
    return start


def _plan_score(kw: dict, board: dict) -> float | None:
    """The scorer's figure for a candidate plan: the Oracle (the reported per-song score) on
    the plan's boards, every other character on its own (`full_state` in the plan). The
    plan's own Oracle, held again if another plan evicted it meanwhile."""
    if board is None:
        return None
    got = _held_account(
        kw["pool"],
        kw["song"],
        kw["scenario"],
        kw["uptime_model"],
        pool_shares(kw.get("song_pool")),
        kw["objective"],
        kw.get("levers"),
    )
    if got is None:
        return None
    held = got[1]
    oracle, graphs, owned = held[0], held[1], held[3]
    state = {
        cid: sorted(board[cid]["nodes"])
        if cid in board
        else sorted(set(owned.get(cid) or [to.ROOT]) | {to.ROOT})
        for cid in graphs
    }
    return oracle.score_team(kw["for_team"][0], tuple(kw["for_team"][1:]), oracle.state_from(state))


def whole_pool(song, song_pool, branches: str = "GBRY", no_refund: bool = False) -> bool:
    """Whether a plan is one purchase for a pool of songs valued on them (`pool_shares`) with nothing
    held back: the plans the fast planner answers for the expectation too (it buys what the pool's
    yellows are worth on every board, in a fraction of HiGHS's time)."""
    return not song and bool(pool_shares(song_pool)) and set(branches) == set("GBRY") and not no_refund


def _fast_answers(objective: str, max_resets: int | None, pooled: bool = False, joint: bool = False) -> bool:
    """Whether the fast planner (`board_plan_fast`, a constructive heuristic on the plan's
    objective) answers a plan's solves; HiGHS, exact on that objective, does otherwise. Only a
    plan with no reset cap: under a cap its constructions fall up to 2 % short of the MILP's
    plan (it spends the resets on the first paths it funds). A plan for the expectation is
    HiGHS's but for a pool's (`pooled`: `whole_pool`) and the joint planner's (`joint`, which
    buys with the fast planner's core)."""
    return max_resets is None and (objective == "max" or pooled or joint)


def other_candidates(song) -> tuple[str, ...]:
    """Candidates (2) and (3) of `solve_team_board`: off a song there is no deck screen to
    score on, so the bare valuation IS the modelled one and its plan would be plan (1)."""
    return ("bare", "in_board") if song else ("in_board",)


def _candidate_args(name: str, plan: dict, levels: dict, song) -> dict:
    """`solve_team_board`'s own arguments for candidate `name` around plan (1) and its Act
    levels. Off a song the in-board values move the cooldown counts too: there (3) runs its
    own Act search (the staircase finds them; the one-board rounds do not)."""
    if name == "bare":
        return {"_levels": levels}
    return {"_levels": levels if song else None, "_context": {cid: v["nodes"] for cid, v in plan.items()}}


def solve_candidate(name: str, plan: dict, levels: dict, **kw) -> dict | None:
    """Candidate `name` (`other_candidates`) of `solve_team_board(**kw)` around plan (1) and its
    Act levels (`solve_team_board(candidates="first", levels_out=...)`): the same plan the
    whole call would make, unjudged and without sockets. A search plans its rows with (1)
    alone and these for the rows it shows (`materials_plan.refine_rows`)."""
    kw = dict(kw, include_sockets=False)
    return solve_team_board(**kw, _valuation=name, **_candidate_args(name, plan, levels, kw["song"]))


def change_cost(board: Mapping, owned: Mapping, prices: Mapping, account: Mapping, deal=None) -> tuple:
    """Cost after the served objective. Count resets, materials and points of purchases,
    changed nodes and sockets, removals and total slot operations, in that order."""
    resets = materials = points = nodes = 0
    before: dict = {}
    after: dict = {}
    for c, entry in board.items():
        if not isinstance(entry, Mapping) or "nodes" not in entry:
            continue
        now = set(owned.get(c) or ()) - {to.ROOT}
        want = set(entry.get("nodes") or ()) - {to.ROOT}
        resets += len(now - want)
        nodes += len(now ^ want)
        for n in want - now:
            for item, amount in prices.get(n, {}).items():
                if item == "points":
                    points += amount
                else:
                    materials += amount
        if deal is not None or "slots" in entry:
            before.update({(c, k): v for k, v in (account.get(c, {}).get("slots") or {}).items() if v})
            if deal is None:
                after.update({(c, k): v for k, v in (entry.get("slots") or {}).items() if v})
    if deal is not None:
        after = deal
    changed = [s for s in set(before) | set(after) if before.get(s) != after.get(s)]
    removed = sum(s in before for s in changed)
    return resets, materials, points, nodes, len(changed), removed, removed + sum(s in after for s in changed)


def cheapest(tied: list, boards: dict) -> str:
    """Stable candidate order breaks a remaining tie. Read costs only for distinct tied plans."""
    if len(tied) == 1 or all(boards[n] == boards[tied[0]] for n in tied):
        return tied[0]
    path = to.DUMPS / "board_state.json"
    account = to._load(path) if path.is_file() else {}
    owned = {c: v.get("nodes") for c, v in account.items()}
    prices = to._prices() if account else {}
    return min(tied, key=lambda n: change_cost(boards[n], owned, prices, account))


def _best_of_candidates(
    kw: dict,
    judge=None,
    parallel: bool = False,
    first_only: bool = False,
    levels_out: dict | None = None,
    joint=None,
) -> dict | None:
    """`solve_team_board`'s candidates (see its docstring), scored, the best returned.
    `parallel`: candidates (2) and (3) solve in two threads (HiGHS releases the GIL while it
    solves, most of their time); the same plans, judged in the same order. Candidates the fast
    planner answers for a caller with a judge solve one after the other all the same. `first_only`:
    plan (1) alone, its Act levels into `levels_out`.
    `joint`: `solve_team_board`'s; its plan is the answer, scored by the joint planner itself."""
    sockets = kw["include_sockets"]
    sub = dict(kw, include_sockets=False)
    stages: dict = {}
    boards: dict = {}

    def run(name, **extra):
        t0 = time.perf_counter()
        st = stages[name] = {}
        # each candidate asks the judge too: a settled plan of the fast planner must not score
        # lower by it
        extra = dict(extra, judge=judge, joint=joint)
        if name == "modelled":
            with to.modelled_song_power():
                boards[name] = solve_team_board(**sub, _valuation=name, _stages=st, **extra)
        else:
            boards[name] = solve_team_board(**sub, _valuation=name, _stages=st, **extra)
        st["total"] = time.perf_counter() - t0

    levels: dict = {} if levels_out is None else levels_out
    run("modelled", _levels_out=levels)
    if joint is not None:
        return boards["modelled"]
    if boards["modelled"] is not None and not first_only:
        others = [
            (name, _candidate_args(name, boards["modelled"], levels, kw["song"]))
            for name in other_candidates(kw["song"])
        ]
        # the fast planner asks the caller's judge WHILE it solves, and that judge is not
        # known to bear a second plan being solved beside it: those candidates one at a time
        asks = judge is not None and _fast_answers(
            kw["objective"],
            kw.get("max_resets"),
            whole_pool(
                kw["song"], kw.get("song_pool"), kw.get("branches", "GBRY"), bool(kw.get("no_refund"))
            ),
        )
        if parallel and len(others) > 1 and not asks:
            with ThreadPoolExecutor(max_workers=len(others)) as threads:
                for done in [threads.submit(run, name, **extra) for name, extra in others]:
                    done.result()
        else:
            for name, extra in others:
                run(name, **extra)
    rate = judge if judge is not None else (lambda b: _plan_score(kw, b))
    scored: dict = {}
    for name in CANDIDATES:
        b = boards.get(name)
        if b is None:
            continue
        t0 = time.perf_counter()
        # a candidate that came out as an earlier one's plan has that plan's score
        twin = next((n for n in scored if boards[n] == b), None)
        v = scored[twin] if twin is not None else rate(b)
        stages[name]["judge"] = time.perf_counter() - t0
        if v is not None:
            scored[name] = v
    if not scored:
        # None means the wallet funds no plan; a plan that exists but could not be scored is
        # another failure, and saying "the wallet" there would send the player to the wrong cause
        if any(boards.get(name) is not None for name in CANDIDATES):
            raise RuntimeError("the board plan was solved but could not be scored (its scorer did not load)")
        return None
    # what the request asks to buy or keep comes before the score, as inside each solve
    ranks = {n: (targets_met(kw["targets"], boards[n]), v) for n, v in scored.items()}
    top = max(ranks.values())
    pick = cheapest([n for n in scored if ranks[n] == top], boards)
    board = boards[pick]
    log = os.environ.get("HB_PLAN_TIMING")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "team": kw["for_team"],
                        "song": kw["song"],
                        "pick": pick,
                        "judge": "reported" if judge is not None else "oracle",
                        "scores": scored,
                        "stages": stages,
                    }
                )
                + "\n"
            )
    if sockets:
        board = _place_sockets(board, kw)
    return board


def _place_sockets(board: dict, kw: dict) -> dict:
    """The best Connect cards on the solved board (best effort)."""
    leader_id, member_ids = kw["for_team"][0], tuple(kw["for_team"][1:])
    try:
        import socket_optimise as so  # noqa: PLC0415

        tmp = Path(tempfile.gettempdir()) / f"hbsolve_sock_{leader_id}.json"
        tmp.write_text(json.dumps(board), encoding="utf-8")
        try:
            res = so.optimise(
                pool=kw["pool"],
                board_state_path=tmp,
                scenario=kw["scenario"],
                song=kw["song"],
                leader_id=leader_id,
                member_ids=member_ids,
            )
            for p in res.get("placements", []):
                cid = p.get("chr")
                if cid in board:
                    board[cid]["slots"][p["socket"]] = p["card"]
        finally:
            tmp.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — sockets are a best-effort add-on
        pass
    return board


def solve_team_board(
    *,
    scenario: str,
    song: str | None,
    pool: int,
    for_team: list[str],
    char_level: str = "current",
    resources: str = "inventory",
    develop_bench: bool = True,
    include_sockets: bool = False,
    uptime_model: str | None = "finite",
    max_resets: int | None = None,
    branches: str = "GBRY",
    targets: dict | None = None,
    no_refund: bool = False,
    all_invited: bool = False,
    reset_min_gain: float = 0.0,
    act_search: bool = True,
    song_pool: list | None = None,
    objective: str,
    levers: tuple | None = None,
    reference: Reference | None = None,
    should_stop=None,
    statuses: list | None = None,
    judge=None,
    parallel_candidates: bool = False,
    candidates: str = "all",
    levels_out: dict | None = None,
    joint=None,
    _valuation: str | None = None,
    _context: dict | None = None,
    _stages: dict | None = None,
    _levels: dict | None = None,
    _levels_out: dict | None = None,
) -> dict | None:
    """The `{chr: {nodes, slots}}` optimal board for one team, solved exactly.

    `slots` is left empty by default; pass `include_sockets=True` to place the
    Connect cards here too. Returns None on any failure (unloadable oracle,
    infeasible).

    `max_resets`: how many currently-owned nodes the plan may take off the planned
    boards. Each costs 1,000 Hologold in game (`board_reset`); 0 means the plan
    only adds nodes. None allows a free rebuild.

    Board options matching the community tool holodori.best:
    `branches` -- only nodes of these branches (G/B/R/Y; sockets always) are bought or
    reset; every other node stays exactly as owned. `targets` -- `{chr: {node: "buy" |
    "keep" | "hold"}}`: a "buy" target is bought if the budget allows (a dominant bonus in the
    objective); a "keep" target is never bought, only kept when owned; a "hold" target (a
    socket whose Connect card is pinned) stays exactly as owned, a constraint no sum of other
    targets outweighs. `no_refund` -- a
    reset returns nothing: the wallet is the inventory alone. `all_invited` -- a
    character with no board points (not invited) plans at the max-level grant
    (`hbuilder.inputs.max_level_board_points`).

    `reset_min_gain` -- what a reset must EARN, as a fraction of the team's score on
    the account's own boards (0.0002 = 0.02 %): each owned node the plan takes off
    costs that much in the objective, so a reset happens only when what it frees
    buys more (a count cap alone lets through resets that gain next to nothing).

    `act_search` -- False stops after the first MILP (Act levels priced on the
    account's own boards): no cooldown staircase, no one-board rounds. One solve
    instead of up to ~7 plus ~250 scorings, for a screen over many teams.

    `should_stop` -- called before each MILP; True raises `PlanStopped` (a cancelled
    search stops its plans within one solve instead of finishing them).

    `song_pool` -- a Highlight pool's songs `[{"singers", "singer_type", "slope"}]`
    (`_pool_yellow_terms`): the yellows are valued on EVERY pool song, one capped term
    each, in place of `song`'s own; `song` still sets every other singer term. Entries
    that also name their song and its share of the draw (`"music_id"`, `"share"`,
    `pool_shares`) make the plan's whole valuation the pool's: every node, grouping chain
    and Act level is worth what it adds to the shares' sum of the team's score on those
    songs, not what it adds on `song`.

    `objective` (required; `hbuilder.solver.objective`) -- "max": every node value, Act table and
    candidate score is measured on the run score if every ACTIVE fires (the Oracle's
    `active_all_fire`), so the plan is the best board for the Max; a node that only raises an
    activation chance is then worth nothing. "expected": on the expected score.
    `levers` -- the request's card levers `(level, bloom, SP training, keep higher)`: the
    Oracle values the nodes on the cards as the request restates them.

    `reference` -- a SCREENING plan, an approximation for ranking teams and never a served
    plan: the first MILP is solved with the bench held as that other plan left it (a bench red
    or blue free to come off, as in the later rounds) and that plan as the starting incumbent.
    The bench is most of a cold MILP's size, so with `act_search=False` such a plan costs a
    third of a first plan; it scores a few percent lower and orders the teams nearly alike.

    `statuses` -- a list the HiGHS model status of every MILP of this call is appended to
    (`"kOptimal"`, or `"kSolutionLimit"` when a solve stopped on `MILP_NODES` and its best
    incumbent was used: the same on any machine, but not proven optimal).

    THREE CANDIDATES, the scorer picks. The MILP values each node by what it adds alone to a
    bare board, and inside a built board a node is worth more, by a factor that differs per
    node (a flat-stat red x1.2, an Act.Power red x1.8): close plans can come out in the
    wrong order. So (1) the plan is solved with the whole Act search on the modelled stat
    pool's song valuation (`tree_optimise.modelled_song_power`); then, each member board held at plan (1)'s Act
    level (cooldown count, rate sum), (2) on the bare values and (3) on values measured
    INSIDE plan (1)'s boards (`_branch_values(context=...)`). Holding the levels makes each
    of those one MILP instead of ~4 plus ~250 scorings, and on a song they score as well as
    with their own Act search; off a song the in-board values move the cooldown counts, so
    there (3) runs its own Act search. The one the scorer rates highest is returned, and on a tie
    the cheapest, then the earliest, so no plan scores below the ones before it.
    `judge(board) -> score` rates the candidates when given: the caller's REPORTED score of a
    whole plan (`materials_plan`: the leaf that ranks the row, sockets developed). Without
    it, the Oracle's score of the plan's boards (`_plan_score`). The fast planner asks it too,
    of a solve's settled plan and of the plan it was made from (`board_plan_fast.solve`); for
    one candidate (`solve_candidate`) it is that and nothing else. `parallel_candidates`: (2)
    and (3) solve in two threads (for a caller that plans one team and waits on it).
    `candidates="first"`: plan (1) alone (still judged, when a judge is given), its Act levels
    into `levels_out` -- for `solve_candidate` to make (2) and (3) later.
    `HB_PLAN_TIMING=<file>` appends each plan's stage times to that file (one JSON line).
    `joint(plan) -> boards`: the plan is the joint planner's (`joint_plan.Planner`), bought from the
    account's own boards on inputs it measures itself: no node values, no Act tables, no candidate.
    `_valuation` / `_context` / `_stages` / `_levels` / `_levels_out` are this function's
    own recursion: `_stages` collects one candidate's wall-clock seconds per stage, `_levels`
    holds each member board at a `{chr: (cooldown count, rate sum)}`, `_levels_out` receives
    the plan's levels."""
    clock = _stages if _stages is not None else {}
    objective = _objective.parse(objective)
    if _valuation is None:
        return _best_of_candidates(
            dict(
                scenario=scenario,
                song=song,
                pool=pool,
                for_team=for_team,
                char_level=char_level,
                resources=resources,
                develop_bench=develop_bench,
                include_sockets=include_sockets,
                uptime_model=uptime_model,
                max_resets=max_resets,
                branches=branches,
                targets=targets,
                no_refund=no_refund,
                all_invited=all_invited,
                reset_min_gain=reset_min_gain,
                act_search=act_search,
                song_pool=song_pool,
                objective=objective,
                levers=levers,
                reference=reference,
                should_stop=should_stop,
                statuses=statuses,
            ),
            judge,
            parallel_candidates,
            first_only=candidates == "first" or joint is not None,
            levels_out=levels_out,
            joint=joint,
        )
    if len(for_team or ()) != to.MEMBER_COUNT + 1:
        raise ValueError(f"for_team is the team's leader and {to.MEMBER_COUNT} members: {for_team!r}")
    by_fast = _fast_answers(
        objective,
        max_resets,
        whole_pool(song, song_pool, branches, no_refund),
        joint=joint is not None,
    )
    if not by_fast:
        # a plan that needs the MILP says so before anything else can fail: without HiGHS and
        # with the account unreadable, the missing solver is the error to report
        import highspy  # noqa: F401, PLC0415 — server-side solver

    char_level = char_level if char_level in ("current", "max") else "current"
    resources = resources if resources in ("inventory", "infinite") else "inventory"
    if scenario == "full-collection-maxed":
        char_level = "max"

    # the setup: the account, the node values, the budgets, the team and its bench
    t_stage = time.perf_counter()
    plan = _load_plan(
        pool,
        song,
        scenario,
        uptime_model,
        for_team,
        clock,
        pool_shares(song_pool),
        objective,
        levers,
    )
    if plan is None:
        return None
    plan.statuses = [] if statuses is None else statuses
    plan.should_stop = should_stop
    plan.max_resets = max_resets
    t_stage = _lap(clock, "load", t_stage)
    scored0 = plan.oracle.scorings
    # a pool's climb starts from round 0's plan on the pool's values (`pool_climb.PoolClimb.seeded`);
    # under a reset cap round 0 is a MILP, a third of the plan's time, and the climb from the account's
    # boards ends as high
    seeded = joint is not None and max_resets is None and getattr(joint, "seeded", False)
    if joint is None or seeded:
        _value_nodes(plan, _context)
    else:
        plan.values = {}
    t_stage = _lap(clock, "values", t_stage)
    _set_act_nodes(plan)
    _set_budgets(plan, char_level, resources, all_invited, no_refund)
    _set_buy_filters(plan, branches, targets, no_refund)
    _set_team(plan, song, develop_bench)
    _set_capped_supplies(plan, song_pool)
    _set_reset_penalty(plan, reset_min_gain)
    t_stage = _lap(clock, "setup", t_stage)

    # the MILPs: round 0, the cooldown staircase, then one board at a time
    tables = _initial_act_tables(plan, _levels) if joint is None or seeded else {}
    if _levels is not None:
        act_search = False
    t_stage = _lap(clock, "act_tables", t_stage)
    milp_before = plan.in_milp()
    # a screening plan's reference is the MILP's device (it holds the bench to shrink the model);
    # the fast planner needs none
    plan.fast = by_fast
    # the judge the fast planner's settled plans answer to: the caller's, that rates the plan
    # where it is reported, or the Oracle's score that every step of this plan is measured by
    plan.served = judge if judge is not None else (lambda b: plan.team_score(plan.full_state(b)))
    held = reference is not None and not plan.fast
    if plan.fast:
        import board_plan_fast  # noqa: PLC0415

        plan.fast_depth = "screen" if reference is not None else board_plan_fast.PLAN_DEPTH
        plan.act_start = (_levels or {}).get(ACT_START)
    if joint is not None:
        if seeded:
            plan.seed = _solve_milp(plan, tables)
        return joint(plan)
    board = _solve_milp(plan, tables, _reference_start(plan, reference) if held else None)
    best = plan.team_score(plan.full_state(board)) if board is not None else None
    if board is not None and act_search:
        board, best = _staircase(plan, board, best, tables)
    if board is not None and act_search:
        board, best = _one_board_rounds(plan, board, best)
    if _levels_out is not None and board is not None:
        _levels_out.update(plan.levels(plan.full_state(board)))
        if plan.fast and song and plan.act_chars:
            _levels_out[ACT_START] = {cid: tuple(entry["nodes"]) for cid, entry in board.items()}
    # the staircase and the one-board rounds outside their MILPs: scorings and tables
    t_now = time.perf_counter()
    clock["act_search"] = clock.get("act_search", 0.0) + (t_now - t_stage) - (plan.in_milp() - milp_before)
    t_stage = t_now
    if board is None:
        return None

    _fill_leftovers(plan, board)
    t_stage = _lap(clock, "fill", t_stage)
    clock["scorings"] = clock.get("scorings", 0) + plan.oracle.scorings - scored0

    if include_sockets:
        board = _place_sockets(
            board, {"for_team": for_team, "pool": pool, "scenario": scenario, "song": song}
        )
    return board


def log_line(path: str, record: dict) -> None:
    """Append `record` as one JSON line to the diagnostics file `path` (`HB_PLAN_TIMING`,
    `HB_PLAN_FUNNEL`)."""
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + chr(10))


def _lap(clock: dict, stage: str, t0: float) -> float:
    """Add the seconds since `t0` to `clock[stage]`; the time now."""
    now = time.perf_counter()
    clock[stage] = clock.get(stage, 0.0) + now - t0
    return now


class _Plan:
    """What the steps of one `solve_team_board` call share: the account, the team, the
    budgets, the node values and the clock."""

    # set by the steps that follow, in `solve_team_board`'s order
    statuses: list
    should_stop: Callable[[], bool] | None
    max_resets: int | None
    values: dict
    act_kind: dict
    act_value: dict
    points: dict
    wallet: dict | None
    branches: str
    targets: dict
    constrained: bool
    node_ok: Callable[[str, str], bool]
    charged_free: Callable[[str, str], bool]
    leader_chr: str
    member_chrs: set
    team_chars: list
    song_mode: bool
    develop_bench: bool
    bench_chars: list
    bench_set: set
    all_chars: list
    act_chars: list
    grouping_terms: dict
    yellow_list: list
    yellow_keys: set
    reset_penalty: float = 0.0
    # how far the fast planner goes for this plan (`board_plan_fast.DEPTHS`)
    fast_depth: str = "plan"
    act_start: dict | None = None
    # whether the fast planner answers this plan's solves (`_fast_answers`)
    fast: bool = False
    # `boards -> score`: the judge a settled plan of the fast planner must not score lower by
    served: Callable[[dict], float | None] | None = None

    def __init__(self, clock: dict, akey: tuple, held: tuple, for_team: list[str]) -> None:
        self.clock = clock
        self._hs = None
        self.stamp = akey[4]
        oracle, graphs, prices, owned, balance, wallet_ref, points = held
        self.oracle = oracle
        self.graphs: dict = graphs
        self.prices: dict = prices
        self.owned: dict = owned
        self.balance = balance
        self.account_wallet: dict = wallet_ref
        self.account_points: dict = points
        self.leader_id: str = for_team[0]
        self.member_ids: tuple = tuple(for_team[1:])
        # who sings: `song`'s cast, or of a pool valued on its own songs everyone who sings one of them
        sung = (
            (oracle._chart,)
            if oracle._chart
            else tuple(chart for chart, _share in getattr(oracle, "_pool", ()))
        )
        self.singers: frozenset = frozenset(s for chart in sung for s in chart.singers)
        self.team_score = _team_scorer(oracle, self.leader_id, self.member_ids)

    @property
    def hs(self):
        """HiGHS's module, imported when the plan first builds a MILP: a plan the fast planner
        answers alone never needs it, and runs where the solver is not installed."""
        if self._hs is None:
            import highspy  # noqa: PLC0415 — server-side solver

            self._hs = highspy
        return self._hs

    def in_milp(self) -> float:
        """The seconds this call has spent building and solving MILPs."""
        return self.clock.get("milp_build", 0.0) + self.clock.get("milp_solve", 0.0)

    def full_state(self, board_: dict) -> dict:
        """Every character's nodes: the plan's boards, every other board as owned."""
        owned = self.owned
        return {
            cid: set(board_[cid]["nodes"]) if cid in board_ else set(owned.get(cid) or [to.ROOT]) | {to.ROOT}
            for cid in self.graphs
        }

    def levels(self, state_: dict) -> dict:
        """Each member board's Act level in `state_`: (cooldown count, rate sum)."""
        act_kind, act_value = self.act_kind, self.act_value
        return {
            cid: (
                sum(1 for n in state_[cid] if act_kind.get(n) == "Act.CD"),
                sum(act_value[n] for n in state_[cid] if act_kind.get(n) == "Act.Prob"),
            )
            for cid in self.act_chars
        }


def _team_scorer(oracle, leader_id: str, member_ids: tuple):
    """`{chr: nodes} -> score`: the Oracle's team score on those boards."""

    def team_score(node_dict):
        return oracle.score_team(
            leader_id, member_ids, oracle.state_from({c: sorted(n) for c, n in node_dict.items()})
        )

    return team_score


def _load_plan(
    pool: int,
    song: str | None,
    scenario: str,
    uptime_model: str | None,
    for_team: list[str],
    clock,
    shares: tuple,
    objective: str,
    levers: tuple | None = None,
) -> _Plan | None:
    """The account's Oracle and inputs, kept per process (`_held_account`); None when the
    Oracle cannot load (an input read failure afterwards raises). `shares` (`pool_shares`):
    the pool of songs the Oracle scores on instead of `song` alone."""
    got = _held_account(pool, song, scenario, uptime_model, shares, objective, levers)
    if got is None:
        return None
    akey, held = got
    return _Plan(clock, akey, held, for_team)


def _held_account(
    pool: int,
    song: str | None,
    scenario: str,
    uptime_model: str | None,
    shares: tuple,
    objective: str,
    levers: tuple | None = None,
):
    """`(key, (Oracle, *account inputs))` for these options from `_ACCOUNT`, built and held
    when it is not there (the oldest held one goes past `_ACCOUNT_HELD`); None when the
    Oracle cannot load. Thread-safe: the server plans several row details at once. An unknown
    or missing `objective` raises."""
    objective = _objective.parse(objective)
    try:
        # `uptime_model`: the in-run model the search and the page score with, not
        # `config.json`'s deck-screen `steady` (see `tree_optimise.Oracle`).
        stamp = _account_stamp()
        levers = tuple(levers) if levers else None
        akey = _AccountKey(pool, song, scenario, uptime_model, stamp, shares, objective, levers)
    except Exception:  # noqa: BLE001
        return None
    with _ACCOUNT_LOCK:
        stale = [k for k in _ACCOUNT if k.stamp != stamp]
        if stale:
            _BLOCKS.clear()
            for key in stale:
                del _ACCOUNT[key]
        held = _ACCOUNT.pop(akey, None)
        if held is None:
            # Song, difficulty and shares select charts. Every other dimension belongs to
            # the physical account, including its version and card assumptions.
            basis = akey.basis()
            base = next((v for k, v in _ACCOUNT.items() if k.basis() == basis), None)
            try:
                if base is None:
                    oracle = to.Oracle(
                        pool_size=pool,
                        song=song,
                        scenario=scenario,
                        uptime_model=uptime_model,
                        pool_songs=shares,
                        objective=objective,
                        levers=levers,
                    )
                else:
                    oracle = base[0].for_song(song, shares)
            except Exception:  # noqa: BLE001
                return None
            inputs = _account_inputs(oracle) if base is None else base[1:]
            held = (oracle, *inputs)
            while len(_ACCOUNT) >= _ACCOUNT_HELD:
                del _ACCOUNT[next(iter(_ACCOUNT))]
        _ACCOUNT[akey] = held
        return akey, (held[0].for_plan(), *held[1:])


def _value_nodes(plan: _Plan, context: dict | None) -> None:
    """Each node's isolated value to the team (`_branch_values`), in `context` when given."""
    plan.values = to._branch_values(
        plan.oracle,
        plan.graphs,
        plan.prices,
        plan.leader_id,
        plan.member_ids,
        singer_chars=plan.singers,
        context=context,
    )


def _set_act_nodes(plan: _Plan) -> None:
    """The Act.CD / Act.Prob nodes, priced by the per-board level tables, never per node.

    Only the blue (own card) ones: a leader-scoped Act.Prob (R-064, red) raises every
    member while its holomem leads, so it keeps the real-score marginal `_branch_values`
    gives it on the leader's board, like any other red node (Act.Prob never lowers a score,
    and the candidate plans are scored exactly afterwards)."""
    act_kind = {
        n: (m.get("e") or {}).get("t")
        for n, m in plan.oracle.skilltree.get("nodes", {}).items()
        if (m.get("e") or {}).get("t") in ("Act.CD", "Act.Prob") and m.get("br", "B") == "B"
    }
    plan.act_kind = act_kind
    plan.act_value = {
        n: int((plan.oracle.skilltree["nodes"][n].get("e") or {}).get("v") or 0) for n in act_kind
    }
    plan.values = {n: v for n, v in plan.values.items() if n not in act_kind}


def _set_budgets(plan: _Plan, char_level: str, resources: str, all_invited: bool, no_refund: bool) -> None:
    """Each character's points and the material wallet (None when infinite)."""
    # Budgets: a --respec bare rebuild. Points per character follow char_level; the
    # material wallet is the refund-inclusive balance (inventory) or unbounded (infinite).
    wallet_ref, points = dict(plan.account_wallet), dict(plan.account_points)
    if char_level == "max" or all_invited:
        from hbuilder.inputs import max_level_board_points  # noqa: PLC0415

        top = max_level_board_points()
    if char_level == "max":
        points = {c: top for c in points}  # the max-level grant
    if all_invited:
        points = {**{c: top for c in plan.graphs}, **{c: p for c, p in points.items() if int(p) > 0}}
    if no_refund:
        wallet_ref = {cur: int((plan.balance or {}).get(cur, 0)) for cur in to.CURRENCIES}
    plan.points = points
    plan.wallet = (
        None
        if resources == "infinite"
        else {cur: int((wallet_ref or {}).get(cur, 0)) for cur in to.CURRENCIES}
    )


def _set_buy_filters(plan: _Plan, branches: str, targets: dict | None, no_refund: bool) -> None:
    """The branch filter and the targets, and what a node may be bought or kept for free."""
    branches = "".join(sorted(set(str(branches or "GBRY").upper()) & set("GBRY"))) or "GBRY"
    targets = {c: dict(v) for c, v in (targets or {}).items()}
    plan.branches, plan.targets = branches, targets
    plan.node_ok = _node_filter(branches, targets)
    # `branches` is normalised SORTED ("BGRY" = all four); comparing it with "GBRY"
    # would make every plan "constrained"
    plan.constrained = branches != "BGRY" or bool(targets)
    owned_sets = {c: set(v or ()) for c, v in plan.owned.items()}
    plan.charged_free = _free_keep(no_refund, owned_sets)


def _node_filter(branches: str, targets: dict):
    """`(chr, node) -> bool`: may the plan BUY that node (branch filter, keep-only targets)?"""

    def node_ok(cid: str, node: str) -> bool:
        """May the plan BUY `node` on `cid`'s board? (branch filter, keep-only targets)"""
        if node[0] not in "GBRY":
            return True
        if node[0] not in branches:
            return False
        return targets.get(cid, {}).get(node) not in ("keep", "hold")

    return node_ok


def _free_keep(no_refund: bool, owned_sets: dict):
    """`(chr, node) -> bool`: is that node kept at no material cost?"""

    def charged_free(cid: str, node: str) -> bool:
        """Kept at no material cost: with `no_refund` an owned node is already paid
        for (the wallet then holds the inventory only, nothing refunded)."""
        return no_refund and node in owned_sets.get(cid, ())

    return charged_free


def _set_team(plan: _Plan, song: str | None, develop_bench: bool) -> None:
    """The team's boards, the bench's and the member boards with an Act level."""
    plan.leader_chr = "chr-" + plan.leader_id.split("-")[1]
    plan.member_chrs = {"chr-" + m.split("-")[1] for m in plan.member_ids}
    # sorted: the MILP's variable order (and so which of several optimal plans
    # HiGHS returns) must not follow the per-process string hash seed
    plan.team_chars = [plan.leader_chr] + sorted(c for c in plan.member_chrs if c != plan.leader_chr)
    plan.song_mode = bool(song) or bool(getattr(plan.oracle, "_pool", ()))
    plan.develop_bench = develop_bench
    # Bench boards: every OTHER holomem with board points. Their GREEN is account-global
    # (it stacks onto the team score from any board), so developing it with idle points is
    # free score (about +8.3k on a typical team). RED/BLUE pay 0 off
    # the team (`_scope_value`), so a bench board only ever buys green (and, in song mode,
    # a singer's yellow). Skipped when develop_bench is off (team-only, faster).
    bench_chars: list = []
    if develop_bench:
        bench_chars = [c for c in plan.graphs if c not in plan.team_chars and int(plan.points.get(c, 0)) > 0]
    plan.bench_chars = bench_chars
    plan.bench_set = set(bench_chars)
    plan.all_chars = plan.team_chars + bench_chars
    plan.act_chars = sorted(c for c in plan.member_chrs if c in plan.graphs)


def _set_capped_supplies(plan: _Plan, song_pool: list | None) -> None:
    """The capped terms' supplies: one per grouping, and the song's (or pool's) yellow."""
    oracle, all_chars, owned, graphs = plan.oracle, plan.all_chars, plan.owned, plan.graphs
    plan.grouping_terms = (
        _grouping_terms(oracle, plan.leader_id, plan.member_ids, all_chars, owned, graphs)
        if all_chars
        else {}
    )
    # the song's yellow, one capped variable over its singers' boards (team or bench)
    if song_pool:
        yellow_list = _pool_yellow_terms(oracle, song_pool, all_chars, graphs) if all_chars else []
    else:
        one = (
            _yellow_terms(oracle, plan.leader_id, plan.member_ids, all_chars, owned, graphs)
            if (plan.song_mode and all_chars)
            else None
        )
        yellow_list = [one] if one else []
    plan.yellow_list = yellow_list
    plan.yellow_keys = {k for term in yellow_list for k in term["amounts"]}


def _set_reset_penalty(plan: _Plan, reset_min_gain: float) -> None:
    """What each reset costs in the objective: `reset_min_gain` of the account's own score."""
    if reset_min_gain and reset_min_gain > 0:
        oracle, owned = plan.oracle, plan.owned
        plan.reset_penalty = float(reset_min_gain) * oracle.score_team(
            plan.leader_id,
            plan.member_ids,
            oracle.state_from({c: sorted(set(owned.get(c) or ()) | {to.ROOT}) for c in plan.graphs}),
        )


def _qsum(terms):
    """The sum of HiGHS expressions, accumulated in place."""
    # the same idxs / vals / constant as `e = e + t` (which copies the whole
    # expression on each term: O(n^2)), accumulated in place
    e = None
    for t in terms:
        if e is None:
            e = 0 + t  # the original first step: a fresh expression
        else:
            e += t
    return 0 if e is None else e


def _set_integer(highspy, h, idx: list) -> None:
    """Make the columns `idx` integer in one call."""
    # binaries are added as [0, 1] columns and made integer in ONE changeColsIntegrality
    # call before the solve (highspy's addBinary calls changeColIntegrality per
    # column: ~33 us each)
    if idx:
        h.changeColsIntegrality(
            len(idx),
            np.array(idx, dtype=np.int32),
            np.full(len(idx), highspy.HighsVarType.kInteger, dtype=np.uint8),
        )


def _solve_milp(plan: _Plan, act_tables: dict | None = None, warm: dict | None = None) -> dict | None:
    """One MILP over the boards: `values` scoped per branch, the capped terms and each
    member board's Act level from `act_tables`; the plan, or None when not solved."""
    if plan.should_stop is not None and plan.should_stop():
        raise PlanStopped("the search was cancelled")
    if plan.fast:
        # the research planner without a MILP, on this very question (`board_plan_fast`)
        import board_plan_fast  # noqa: PLC0415

        return board_plan_fast.solve(plan, act_tables, warm)
    t_build = time.perf_counter()
    h = _new_highs(plan.hs)
    int_cols: list = []
    x: dict = {}
    per_char_nodes: dict = {}
    _add_board_blocks(plan, h, x, per_char_nodes, int_cols)
    _add_reset_budget(plan, h, x, per_char_nodes)
    _add_wallet(plan, h, x, per_char_nodes)
    capped_terms = _capped_supply_terms(plan, h, x)
    capped_terms.extend(_act_level_terms(plan, h, x, per_char_nodes, act_tables, int_cols))
    _set_objective(plan, h, x, per_char_nodes, capped_terms)
    _set_integer(plan.hs, h, int_cols)
    if warm:
        _warm_start(plan, h, x, warm)
    t_run = _lap(plan.clock, "milp_build", t_build)
    return _run_milp(plan, h, x, per_char_nodes, t_run)


def _new_highs(highspy):
    """An empty HiGHS model with the plan's solver options."""
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    # one thread: these MILPs gain nothing from HiGHS's pool (e.g. a plan's 8 solves:
    # 25.5 s default, 25.6 s on one thread) and up to 16 plans
    # run at once in the engine's workers, each with its own pool of half the cores
    h.setOptionValue("threads", 1)
    h.setOptionValue("time_limit", MILP_HANG)
    h.setOptionValue("mip_max_nodes", MILP_NODES)
    # the default 0.01 % gap is ~180 score units on a ~1.8M objective: far above
    # TIE_BREAK, so the tie-break needs a gap below it (1e-7 = ~0.2 units). A
    # zero gap costs 15-18 s a solve on some teams (e.g. m0198) for nothing
    h.setOptionValue("mip_rel_gap", MIP_REL_GAP)
    return h


def _add_board_blocks(plan: _Plan, h, x: dict, per_char_nodes: dict, int_cols: list) -> None:
    """Every board's block (columns + rows), appended to `h` in one addCols / addRows each;
    its binaries into `x[(chr, node)]` and `per_char_nodes[chr]`."""
    # each board's block is built by `_board_rows` into a scratch model, read back and
    # appended in one addCols / addRows; a BENCH board's block is the same in every solve
    # of every plan of this account, so it is kept per process (`_BLOCKS`). Same columns,
    # rows and order as building in place: the LP and the solution are byte-identical
    # (checked on 30 MILPs and 56 full plans)
    highs_var = plan.hs.highs_var
    graphs = plan.graphs
    for cid in plan.all_chars:
        g = graphs.get(cid)
        if not g:
            continue
        nodes_b, xloc, cl, cu, integ, rl, ru, st, ix, va = _board_block(plan, cid, g)
        per_char_nodes[cid] = list(nodes_b)
        base = h.getNumCol()
        nc = len(cl)
        h.addCols(
            nc,
            np.zeros(nc),
            cl,
            cu,
            0,
            np.zeros(nc + 1, dtype=np.int32),
            np.empty(0, dtype=np.int32),
            np.empty(0),
        )
        ints = np.nonzero(integ)[0]
        int_cols.extend((ints + base).tolist())
        for n, li in xloc.items():
            x[(cid, n)] = highs_var(base + li, h)
        nr = len(rl)
        h.addRows(nr, rl, ru, len(va), st[:nr], ix + base, va)


def _board_block(plan: _Plan, cid: str, g: dict) -> tuple:
    """One board's block, built (`_build_board_block`) or, for a bench board, kept in `_BLOCKS`."""
    if cid not in plan.bench_set:
        return _build_board_block(plan, cid, g)
    bkey = (
        cid,
        plan.song_mode,
        True,
        int(plan.points.get(cid, 0)),
        plan.constrained,
        plan.branches,
        tuple(sorted(plan.targets.get(cid, {}).items())),
        tuple(plan.owned.get(cid) or ()),
        plan.stamp,
    )
    blk = _BLOCKS.get(bkey)
    if blk is None:
        blk = _BLOCKS[bkey] = _build_board_block(plan, cid, g)
    return blk


def _build_board_block(plan: _Plan, cid: str, g: dict) -> tuple:
    """One board's block read back from a scratch model: its nodes, each node's column and
    the columns' and rows' arrays."""
    hs = plan.hs
    sh = hs.Highs()
    sh.setOptionValue("output_flag", False)
    nodes_b = _board_nodes(plan, cid, g)
    ints: list = []
    xs = _board_rows(plan, sh, cid, g, nodes_b, ints)
    _set_integer(hs, sh, ints)
    lp = sh.getLp()
    m = lp.a_matrix_
    assert "Rowwise" in str(m.format_), m.format_
    return (
        list(nodes_b),
        {k[1]: v.index for k, v in xs.items()},
        np.array(lp.col_lower_),
        np.array(lp.col_upper_),
        np.array([int(t) for t in lp.integrality_], dtype=np.uint8),
        np.array(lp.row_lower_),
        np.array(lp.row_upper_),
        np.array(m.start_, dtype=np.int32),
        np.array(m.index_, dtype=np.int32),
        np.array(m.value_),
    )


def _locked_nodes(plan: _Plan) -> frozenset:
    """The nodes whose `cd-player_level-N` unlock is above the account's player level
    (`state/collection.json`'s `player.level`); none when the level is unknown or the
    scenario is a maxed one (every holomem, and so the player, at the top)."""
    oracle = plan.oracle
    if getattr(oracle, "scenario", "account") != "account":
        return frozenset()
    level = ((oracle.collection or {}).get("player") or {}).get("level")
    if not isinstance(level, int):
        return frozenset()
    from hbuilder.domain.skilltree import player_level_requirement  # noqa: PLC0415

    return frozenset(
        node
        for node, raw in (oracle.skilltree.get("nodes") or {}).items()
        if (player_level_requirement((raw or {}).get("req")) or 0) > level
    )


def _board_nodes(plan: _Plan, cid: str, g: dict, locked: frozenset | None = None) -> list:
    """The nodes a board's block has a binary for, and `board_plan_fast` a place for; `locked`:
    `_locked_nodes`, when the caller has them."""
    if locked is None:
        locked = _locked_nodes(plan)
    # A bench board only ever buys GREEN (account-global; red/blue pay 0 there) and,
    # in SONG mode, a bench SINGER's YELLOW. Restrict it to those branches + the
    # structural/socket spine, so the joint MILP over ~54 boards stays small (a few
    # dozen relevant nodes per bench board, not all ~150). Pruning in BOTH modes is
    # what keeps the song plan fast — an unpruned bench is ~40 boards × 150 nodes.
    if cid in plan.bench_set:
        keep_branches = {"G", "S", "Y"} if plan.song_mode else {"G", "S"}
        if plan.constrained:
            # a node the request asks to buy brings its whole branch: the path to it, whichever
            # way it is cheapest, runs through that branch and the sockets alone. The branches of
            # the targets the board holds come with it: a cheaper way to one of them may be what
            # leaves the points for the other
            have = set(plan.owned.get(cid) or ())
            asked = [n for n in plan.targets.get(cid, {}) if n in g]
            to_buy = [n for n in asked if n not in have and n not in locked and plan.node_ok(cid, n)]
            if to_buy:
                keep_branches |= {n[0] for n in to_buy} | {n[0] for n in asked if n in have}
        nodes = [n for n in g if n[0] in keep_branches]
    else:
        nodes = list(g.keys())
    # a node the account's player level has not unlocked cannot be bought (one it owns stays
    # below: it is kept, not bought); the path beyond it goes with it (`_connectivity`)
    nodes = [n for n in nodes if n not in locked]
    if to.ROOT not in nodes:  # green frame must keep the root to connect
        nodes.append(to.ROOT)
    # a pruned bench board must still be able to KEEP what it owns: its reds and
    # blues pay nothing for this team, but taking them off is a reset (1,000
    # Hologold, the node lost for every other team) that only the tie-break /
    # `reset_min_gain` may decide -- and a reset budget or a frozen branch would
    # be infeasible without them
    nodes.extend(n for n in (plan.owned.get(cid) or ()) if n in g and n not in nodes)
    if plan.constrained:
        # buy targets are candidates on any board of the team; a locked one is no candidate:
        # a target is a wish, the player level is the game's rule
        nodes.extend(n for n in plan.targets.get(cid, {}) if n in g and n not in nodes and n not in locked)
    return nodes


def _board_rows(plan: _Plan, h, cid: str, g: dict, nodes: list, ints: list) -> dict:
    """One board's binaries and rows (root, frozen branches, point budget, connectivity),
    built into the scratch model `h`; the binaries' indices appended to `ints`."""
    x = {}
    for n in nodes:
        v = h.addVariable(0, 1)
        ints.append(v.index)
        x[(cid, n)] = v
    root = to.ROOT
    h.addConstr(x[(cid, root)] == 1)
    if plan.constrained:
        have = set(plan.owned.get(cid) or ())
        branches, targets = plan.branches, plan.targets
        for n in nodes:
            if targets.get(cid, {}).get(n) == "hold":
                # a socket that holds a pinned Connect card: exactly as owned
                h.addConstr(x[(cid, n)] == (1 if n in have else 0))
                continue
            if n == root or n[0] not in "GBRY":
                continue
            if n[0] not in branches:
                # a frozen branch: exactly as owned
                h.addConstr(x[(cid, n)] == (1 if n in have else 0))
            elif targets.get(cid, {}).get(n) == "keep" and n not in have:
                h.addConstr(x[(cid, n)] == 0)
    # per-character point budget (root free)
    budget = int(plan.points.get(cid, 0))
    prices = plan.prices
    h.addConstr(_qsum(prices.get(n, {}).get("points", 0) * x[(cid, n)] for n in nodes if n != root) <= budget)
    # per-character connectivity over the edges among the KEPT nodes (a pruned
    # bench board keeps only its green frame): `_connectivity`'s bridge precedences
    # and minimal vertex separators -- no flow variables
    unreachable, precedences, separators = _connectivity(g, nodes)
    for n in unreachable:
        h.addConstr(x[(cid, n)] == 0)
    for w, u in precedences:
        h.addConstr(x[(cid, w)] - x[(cid, u)] <= 0)
    for v, sep in separators:
        h.addConstr(x[(cid, v)] - _qsum(x[(cid, t)] for t in sep) <= 0)
    return x


def _add_reset_budget(plan: _Plan, h, x: dict, per_char_nodes: dict) -> None:
    """At most `max_resets` owned nodes left out of the plan."""
    # reset budget: a node owned now and left out of the plan is one reset
    if plan.max_resets is not None:
        owned = plan.owned
        dropped = [
            1 - x[(cid, n)]
            for cid in per_char_nodes
            for n in (owned.get(cid) or ())
            if n != to.ROOT and (cid, n) in x
        ]
        if dropped:
            h.addConstr(_qsum(dropped) <= int(plan.max_resets))


def _add_wallet(plan: _Plan, h, x: dict, per_char_nodes: dict) -> None:
    """The shared cube/hexa wallet: one account-wide row per currency (none when infinite)."""
    # With `no_refund` the wallet is the inventory alone, so only a NEW buy draws on it:
    # an owned node kept costs nothing again
    wallet = plan.wallet
    if wallet is not None:
        prices, charged_free = plan.prices, plan.charged_free
        for cur in to.CURRENCIES:
            spent = [
                prices.get(n, {}).get(cur, 0) * x[(cid, n)]
                for cid in per_char_nodes
                for n in per_char_nodes[cid]
                if prices.get(n, {}).get(cur, 0) and not charged_free(cid, n)
            ]
            # a material no node here costs (e.g. the Red Star Cube below player level 25) has no
            # row: nothing is spent of it, and an empty sum is a plain 0, not an expression
            if spent:
                h.addConstr(_qsum(spent) <= wallet[cur])


def _capped_supply_terms(plan: _Plan, h, x: dict) -> list:
    """One capped variable per grouping and per song yellow; their objective terms."""
    # GENERATION GREENS (G-008/011/021): what a grouping's members receive is the
    # sum over every board of that grouping -- team or bench -- capped at
    # GROUPING_ALL_CAP, so they are one capped variable per grouping, worth the
    # grouping's measured slope, not a value per node (a 3rd ID chain is worth 0)
    capped_terms = []
    for gterm in plan.grouping_terms.values():
        supply = [(a, x[key]) for key, a in gterm["amounts"].items() if key in x]
        if not supply:
            continue
        c = h.addVariable(0, GROUPING_ALL_CAP)
        h.addConstr(c - _qsum(a * xv for a, xv in supply) <= 0)
        capped_terms.append(gterm["slope"] * c)
    # the song's YELLOW the same way: the singers' boards add up, the game counts
    # SONG_YELLOW_CAP permil of it (a 4th GAMERS board's 40 permil is worth 0)
    # (a Highlight pool: one such term per pool song, `_pool_yellow_terms`)
    for yterm in plan.yellow_list:
        supply = [(a, x[key]) for key, a in yterm["amounts"].items() if key in x]
        if supply:
            c = h.addVariable(0, SONG_YELLOW_CAP)
            h.addConstr(c - _qsum(a * xv for a, xv in supply) <= 0)
            capped_terms.append(yterm["slope"] * c)
    return capped_terms


def _act_level_terms(
    plan: _Plan, h, x: dict, per_char_nodes: dict, act_tables: dict | None, int_cols: list
) -> list:
    """Each member board's ONE Act level, tied to its nodes; the levels' objective terms."""
    # ACTIVE UPTIME (Act.CD / Act.Prob): a card's score depends on its board's
    # cooldown COUNT and activation-rate SUM only, and not monotonically (a
    # shorter cooldown can add overlap), so each member board chooses ONE level
    # (k, p) from its exactly-scored table (`_act_tables`), tied to the nodes
    # bought -- points, cubes and paths traded against every other node exactly.
    act_kind, act_value = plan.act_kind, plan.act_value

    def addBinary():
        v = h.addVariable(0, 1)
        int_cols.append(v.index)
        return v

    terms = []
    for cid, table in (act_tables or {}).items():
        if cid not in per_char_nodes:
            continue
        cd_x = [x[(cid, n)] for n in per_char_nodes[cid] if act_kind.get(n) == "Act.CD"]
        pr_x = [(act_value[n], x[(cid, n)]) for n in per_char_nodes[cid] if act_kind.get(n) == "Act.Prob"]
        z = {lv: addBinary() for lv in table}
        h.addConstr(_qsum(z.values()) == 1)
        h.addConstr(_qsum(cd_x) - _qsum(lv[0] * zv for lv, zv in z.items()) == 0)
        h.addConstr(_qsum(v * xv for v, xv in pr_x) - _qsum(lv[1] * zv for lv, zv in z.items()) == 0)
        ref = min(table.values())
        terms.append(_qsum((table[lv] - ref) * zv for lv, zv in z.items()))
    return terms


def _set_objective(plan: _Plan, h, x: dict, per_char_nodes: dict, capped_terms: list) -> None:
    """Maximise the scoped per-node values, the targets, the tie-break and the capped terms."""
    # a target (buy, or keep when owned) outweighs any score a node can add, so
    # it is taken whenever the points / wallet / connectivity allow it
    owned = plan.owned
    bonus = {
        (c, n): TARGET_BONUS
        for c, nodes in plan.targets.items()
        for n, mode in nodes.items()
        if mode == "buy" or n in set(owned.get(c) or ())
    }
    # TIE-BREAK: keep what is owned, buy nothing that adds nothing. Without it a
    # zero-value node is a free coin-flip: owned nodes that score 0 on this song
    # could be reset while freeing nothing the plan needs, yet each reset costs
    # 1,000 Hologold and the node's value on every other song.
    owned_set = {(c, n) for c, ns in owned.items() for n in ns}
    keep_bonus = TIE_BREAK + plan.reset_penalty
    yellow_keys, values = plan.yellow_keys, plan.values
    leader_chr, member_chrs, song_mode, singers = (
        plan.leader_chr,
        plan.member_chrs,
        plan.song_mode,
        plan.singers,
    )
    # setObjective, not maximize(): highspy's maximize() SOLVES, and the run()
    # would then solve the whole MILP a second time
    h.setObjective(
        _qsum(
            (
                (
                    0.0
                    if (cid, n) in yellow_keys
                    else _scope_value(
                        n,
                        cid,
                        values,
                        leader_chr=leader_chr,
                        member_chrs=member_chrs,
                        song=song_mode,
                        singers=singers,
                    )
                )
                + bonus.get((cid, n), 0.0)
                + (keep_bonus if (cid, n) in owned_set else -TIE_BREAK)
            )
            * x[(cid, n)]
            for cid in per_char_nodes
            for n in per_char_nodes[cid]
            if n != to.ROOT
        )
        + _qsum(capped_terms),
        plan.hs.ObjSense.kMaximize,
    )


def _warm_start(plan: _Plan, h, x: dict, warm: dict) -> None:
    """Hold the bench as the previous plan left it and start from that plan."""
    # the bench as the previous plan left it: a later solve only re-trades the
    # team's boards around one Act level, and the ~50 bench boards' flow
    # variables are most of its time (e.g. m0198: 8 s -> 1.3 s a solve)
    # -- except a bench red or blue it holds, free to come OFF: worth nothing to
    # the team, it is the bench's material reserve, and frozen it can leave a
    # member's Act level unfundable while a bench board sits on a whole blue
    # branch (the plan then resets team nodes instead and scores lower)
    bench_set = plan.bench_set
    for (cid, n), var in x.items():
        if cid in bench_set:
            v = 1.0 if n in (warm.get(cid) or {}).get("nodes", ()) else 0.0
            h.changeColBounds(var.index, 0.0 if (v and n[0] in "RB") else v, v)
    # the previous plan as a starting incumbent: most solves here differ from
    # the last one by one board's Act level (HiGHS drops it if infeasible)
    idx = [x[key].index for key in x]
    val = [1.0 if key[1] in (warm.get(key[0]) or {}).get("nodes", ()) else 0.0 for key in x]
    h.setSolution(len(idx), np.array(idx, dtype=np.int32), np.array(val, dtype=np.float64))


def _run_milp(plan: _Plan, h, x: dict, per_char_nodes: dict, t_run: float) -> dict | None:
    """Solve the built model; its boards, or None unless optimal or stopped on the node limit with
    a feasible integer solution (a stop before one leaves columns that are no plan). A solve past
    `MILP_HANG` raises `SolverHung`."""
    clock = plan.clock
    h.run()
    _lap(clock, "milp_solve", t_run)
    clock.setdefault("solves", []).append(round(time.perf_counter() - t_run, 3))
    clock.setdefault("nodes", []).append(int(h.getInfo().mip_node_count))
    clock["milps"] = clock.get("milps", 0) + 1
    status = h.getModelStatus().name
    plan.statuses.append(status)
    if "kTimeLimit" in status:
        raise SolverHung(f"a board plan's MILP did not finish in {MILP_HANG:.0f} s")
    if "kOptimal" not in status and "kSolutionLimit" not in status:
        return None
    got = h.getSolution()
    if h.getInfo().primal_solution_status != 2 or not got.value_valid:
        return None
    sol = got.col_value
    board = {
        cid: {
            "nodes": sorted(n for n in per_char_nodes[cid] if sol[x[(cid, n)].index] > 0.5),
            "slots": {},
        }
        for cid in per_char_nodes
    }
    return board


# ACTIVE UPTIME, block-coordinate: each member board's level table is scored
# with the other boards as the current plan leaves them, the MILP re-solved on
# those tables, until no board changes level (the cards interact through the
# per-instant max). Replaces the per-node context pass, which priced each Act
# node alone, on top of its isolated value (counted twice), and could not see
# that a level is reached by several nodes together.
def _initial_act_tables(plan: _Plan, held_levels: dict | None) -> dict:
    """Round 0's level tables: every board free, scored on the account's own boards; with
    `held_levels`, each member board held at its given level (one entry, no scoring)."""
    if held_levels is not None:
        # each member board held at the given (cooldown count, rate sum): one level, a
        # constant in the objective, so no table to score
        return {c: {lv: 0.0} for c, lv in held_levels.items() if c in plan.act_chars}
    return _act_tables(
        plan.team_score,
        {c: set(plan.owned.get(c) or [to.ROOT]) | {to.ROOT} for c in plan.graphs},
        plan.act_chars,
        plan.graphs,
        plan.act_kind,
        plan.act_value,
    )


def targets_met(targets: dict | None, board: dict) -> int:
    """How many of the request's secondary targets `board` holds (a "buy" one bought, a "keep" one kept):
    no step of a plan's search gives one up for score (`TARGET_WEIGHT` holds inside one solve)."""
    return sum(
        n in set((board.get(c) or {}).get("nodes") or ())
        for c, nodes in (targets or {}).items()
        for n in nodes
    )


def _staircase(plan: _Plan, board: dict, best: float, tables: dict) -> tuple[dict, float]:
    """The best joint cooldown counts on the round-0 plan, pinned and re-solved; the best plan."""
    # THE STAIRCASE: the joint cooldown counts of the member boards (4^5 = 1,024 on a full
    # team) on the round-0 plan, rate sums as planned; the best ACT_JOINT_TOP vectors are
    # then pinned in the MILP (each board free on its rate sum only) so points and cubes are
    # re-traded around them. Unlike trying subsets of a few frontier nodes on the points
    # LEFT OVER, this sees every count, paths and point trades included.
    act_chars, act_kind, team_score = plan.act_chars, plan.act_kind, plan.team_score
    state0 = plan.full_state(board)
    now0 = plan.levels(state0)
    ranked = []
    cds_of = {c: sorted(n for n in plan.graphs[c] if act_kind.get(n) == "Act.CD") for c in act_chars}
    # On a song, every vector is screened (one set-up, ~30 ms for 1,024) and those near the
    # best estimate are scored exactly. Ranking each board's counts ALONE misses the vectors
    # that win only jointly: one member giving up its frequency nodes while another takes more
    # (the instant's strongest ACTIVE is what pays), each of them its board's worst count alone.
    # a count below the frequency nodes a target asks for on that board is no candidate
    asked = {c: len(set(cds_of[c]) & set(plan.targets.get(c, {})) & state0[c]) for c in act_chars}
    vectors = list(itertools.product(*(range(asked[c], len(cds_of[c]) + 1) for c in act_chars)))
    estimates = plan.oracle.screen_cooldown_counts(
        plan.leader_id, plan.member_ids, state0, {c: cds_of[c] for c in act_chars}, vectors
    )
    if estimates:
        top = max(estimates)
        vectors = [kv for v, kv in zip(estimates, vectors) if v >= top - abs(top) * ACT_SCREEN_MARGIN]
    else:
        # off a song (no screen): each board's ACT_JOINT_KEEP best counts on its own
        # (round-0 table, others as planned), 3^5 = 243 joint vectors instead of 4^5
        options = []
        for c in act_chars:
            tb = tables.get(c) or {}
            by_k = {}
            for (k, s), v in tb.items():
                if s == now0[c][1]:
                    by_k[k] = v
            ks = sorted(by_k, key=lambda k: -by_k[k])[:ACT_JOINT_KEEP] or [now0[c][0]]
            options.append(sorted({k for k in ks if k >= asked[c]} | {now0[c][0]}))
        vectors = list(itertools.product(*options))
    for kvec in vectors:
        trial = dict(state0)
        for c, k in zip(act_chars, kvec):
            trial[c] = (state0[c] - set(cds_of[c])) | set(cds_of[c][:k])
        ranked.append((team_score(trial), kvec))
    ranked.sort(reverse=True)
    for _v, kvec in ranked[:ACT_JOINT_TOP]:
        if all(now0[c][0] == k for c, k in zip(act_chars, kvec)):
            continue  # the plan already has it
        pinned = {
            c: {lv: v for lv, v in tables[c].items() if lv[0] == k}
            for c, k in zip(act_chars, kvec)
            if c in tables
        }
        if any(not tb for tb in pinned.values()):
            continue
        solved_ = _solve_milp(plan, pinned, warm=board)
        if solved_ is None:
            continue
        value = team_score(plan.full_state(solved_))
        if value > best and targets_met(plan.targets, solved_) >= targets_met(plan.targets, board):
            board, best = solved_, value
    return board, best


def _one_board_rounds(plan: _Plan, board: dict, best: float) -> tuple[dict, float]:
    """One member board at a time freed on tables measured in the current plan, while a
    step pays (Gauss-Seidel); the best plan."""
    # Freeing them all at once on tables measured in the previous plan oscillates (e.g.
    # m0342: one board flipped 3 -> 0 cooldown nodes, -26k), because the cards share the
    # per-instant max. A board whose step does not pay is set aside and the next best one
    # tried on the same tables, so one board the tables over-rate cannot stop every other one
    act_chars, team_score = plan.act_chars, plan.team_score
    tabu: set = set()
    tables = None
    improved = attempts = 0
    while improved < ACT_ROUNDS and attempts < ACT_ROUNDS + len(act_chars):
        attempts += 1
        if tables is None:
            state_ = plan.full_state(board)
            now = plan.levels(state_)
            tables = _act_tables(team_score, state_, act_chars, plan.graphs, plan.act_kind, plan.act_value)
            all_gains = {c: max(tb.values()) - tb[now[c]] for c, tb in tables.items() if now[c] in tb}
        gains = {c: g for c, g in all_gains.items() if c not in tabu}
        if not gains:
            break
        free = max(sorted(gains), key=lambda c: gains[c])
        if gains[free] <= ACT_MIN_GAIN:
            break
        step = {
            c: (tb if c == free else {now[c]: tb[now[c]]})
            for c, tb in tables.items()
            if c == free or now[c] in tb
        }
        solved_ = _solve_milp(plan, step, warm=board)
        value = None if solved_ is None else team_score(plan.full_state(solved_))
        if (
            value is None
            or value <= best
            or targets_met(plan.targets, solved_) < targets_met(plan.targets, board)
        ):
            tabu.add(free)
            continue
        board, best = solved_, value
        improved += 1
        tabu.clear()
        tables = None
    return board, best


def _fill_leftovers(plan: _Plan, board: dict) -> None:
    """The in-context fill (`tree_optimise.fill_boards`) on the leftover points and
    materials, written into `board`."""
    # `_branch_values` leaves out the nodes whose value is not additive (the ACTIVE-uptime
    # family Act.CD / Act.Prob, and the generation greens G-008/011/021), since an isolated
    # marginal misprices them; they are bought here with the LEFTOVER points, each re-scored
    # on the board being built. Without this pass the plan scores several % below a greedy one.
    graphs, prices, oracle = plan.graphs, plan.prices, plan.oracle
    left_points, left_wallet = _leftover_budgets(plan, board)
    state = {cid: set(board.get(cid, {}).get("nodes") or [to.ROOT]) for cid in graphs}
    scope = to._payable_sockets(
        oracle.skilltree,
        plan.leader_chr,
        list(plan.member_chrs),
        song_mode=plan.song_mode,
        singer_chars=plan.singers,
    )
    node_ok = _fill_filter(plan)
    # The contextual nodes FIRST, on the leftover points: `fill_boards` runs its
    # additive phase before its contextual one, and with the MILP having already
    # bought every additive node worth its points, the additive phase would spend the
    # leftovers on low-value greens and leave the Act.CD nodes nothing (e.g. m0198:
    # one board kept 1 point and stayed 4.7 % below the greedy plan). An empty
    # `values` makes the first call contextual-only; the second spends what is left
    # on the additive values, with no contextual pass.
    state, left_wallet, left_points, _n = to.fill_boards(
        graphs,
        prices,
        state,
        left_wallet,
        left_points,
        {},
        plan.leader_chr,
        list(plan.member_chrs),
        song_mode=plan.song_mode,
        singer_chars=plan.singers,
        interactive_nodes=to._interactive_node_ids(oracle.skilltree),
        score_fn=plan.team_score,
        socket_scope=scope,
        node_ok=node_ok,
    )
    # the capped yellow is the MILP's: a per-node value here would re-buy past the cap
    fill_values = {n: v for n, v in plan.values.items() if n not in {k[1] for k in plan.yellow_keys}}
    filled, _w, _p, _n = to.fill_boards(
        graphs,
        prices,
        state,
        left_wallet,
        left_points,
        fill_values,
        plan.leader_chr,
        list(plan.member_chrs),
        song_mode=plan.song_mode,
        singer_chars=plan.singers,
        socket_scope=scope,
        node_ok=node_ok,
    )
    for cid, nodes in filled.items():
        if cid in board or set(nodes) != {to.ROOT}:
            board.setdefault(cid, {"nodes": [], "slots": {}})["nodes"] = sorted(nodes)


def _fill_filter(plan: _Plan):
    """`(chr, node) -> bool` for the fill: may it buy that node? The plan's own filter (branches,
    keep-only targets) and the player level: a node the account has not unlocked is never bought,
    nor walked through to reach another. None when nothing is refused."""
    allowed = plan.node_ok if plan.constrained else None
    locked = _locked_nodes(plan)
    if not locked:
        return allowed

    def node_ok(cid: str, node: str) -> bool:
        return node not in locked and (allowed is None or allowed(cid, node))

    return node_ok


def _leftover_budgets(plan: _Plan, board: dict) -> tuple[dict, dict]:
    """`(points, wallet)` the solved plan leaves (team boards only unless `develop_bench`)."""
    prices, wallet, charged_free = plan.prices, plan.wallet, plan.charged_free
    spent_points = {
        cid: sum(prices.get(n, {}).get("points", 0) for n in board[cid]["nodes"] if n != to.ROOT)
        for cid in board
    }
    left_points = {
        cid: int(plan.points.get(cid, 0)) - spent_points.get(cid, 0)
        for cid in plan.points
        if plan.develop_bench or cid in plan.team_chars
    }
    if wallet is None:
        left_wallet = {cur: 10**12 for cur in to.CURRENCIES}
    else:
        left_wallet = {
            cur: wallet[cur]
            - sum(
                prices.get(n, {}).get(cur, 0)
                for cid in board
                for n in board[cid]["nodes"]
                if not charged_free(cid, n)
            )
            for cur in to.CURRENCIES
        }
    return left_points, left_wallet
