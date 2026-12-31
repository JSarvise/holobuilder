"""The board-plan engine: choose the nodes to buy that maximise a team's board
value, within the character's point budget and the tree's connectivity
(`skilltree.py` supplies the rules: per-node cost, the 4-neighbour grid, the root
the bought set must connect to, per-node level gates).

The problem is a **prize-collecting connected subgraph under a budget**: a node
is only worth buying with a path back to the root, and a valuable node can sit
behind cheap zero-value connectors, which a plain value/cost greedy would never
buy. So each step scores every reachable node by the value of *everything newly
bought to reach it* over the cost of that path (a cost-weighted shortest path
over unbought nodes), buys the best bundle, and repeats until nothing affordable
adds value. Approximate, but connectivity- and budget-exact by construction:
`tree.reachable(plan.selected)` always returns the whole selection.

The search over the tree has a compiled form (`NODES_KERNEL`, `PATHS_KERNEL`) that gives the
same nodes, points, value and steps; the Python here is what it is held to, and what runs in a
process started without the kernels.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Any

from hbuilder.domain.skilltree import ROOT_NODE, SkillTree

# The seams for the COMPILED choice of nodes (`tools/web/kernel/connect.py`'s `choose_nodes` and
# `cheapest_paths`), injected as `board_plan.CONNECT_KERNEL` is: called with the arguments of the
# function of their name here, they return its answer or `None` to decline. Spawned processes
# find them by the environment (`board_plan._env_kernel`).
NODES_KERNEL: Callable | None = None
NODES_KERNEL_ENV = "HBUILDER_NODES_KERNEL"
PATHS_KERNEL: Callable | None = None
PATHS_KERNEL_ENV = "HBUILDER_PATHS_KERNEL"


def _kernel(injected: Callable | None, env: str) -> Callable | None:
    if injected is not None:
        return injected
    from hbuilder.domain.board_plan import _env_kernel  # noqa: PLC0415 - it imports this module

    return _env_kernel(env)


@dataclass(frozen=True, slots=True)
class BoardPlan:
    """The bought node set, its point cost, and the team value it realises."""

    selected: frozenset[str]
    spent: int
    value: float
    # The order paths were bought, for an explainable "unlock these next" list.
    steps: tuple[frozenset[str], ...] = field(default_factory=tuple)


def _available(tree: SkillTree, player_level: int | None) -> set[str]:
    """Node ids the account may buy — every node, minus those gated above the
    player level (when a level is supplied; unknown level gates nothing)."""
    out = set()
    for node_id, node in tree.nodes.items():
        need = node.player_level
        if player_level is None or need is None or player_level >= need:
            out.add(node_id)
    return out


def _cheapest_bundles(
    tree: SkillTree,
    selected: frozenset[str],
    buyable: set[str],
    costs: dict[str, int],
) -> dict[str, tuple[int, frozenset[str]]]:
    """For every buyable node not yet selected, the minimum unbought-cost path
    from the current selection to it, as `(added_cost, added_nodes)`. A
    Dijkstra whose edge weight is the *destination* node's cost, seeded with the
    whole selected frontier at cost 0 — so a node already bought is free to pass
    through and reaching an owned node is a no-op."""
    best: dict[str, tuple[int, frozenset[str]]] = {}
    # (cost_so_far, node, path_added_nodes)
    heap: list[tuple[int, str, tuple[str, ...]]] = []
    for node in selected:
        heapq.heappush(heap, (0, node, ()))
    settled: dict[str, int] = {}
    while heap:
        cost, node, added = heapq.heappop(heap)
        if node in settled and settled[node] <= cost:
            continue
        settled[node] = cost
        if node not in selected and node in buyable:
            best[node] = (cost, frozenset(added))
        for nxt in tree.adjacency.get(node, ()):
            if nxt not in buyable and nxt not in selected:
                continue  # cannot route through a level-locked node
            step = costs.get(nxt, 0) if nxt not in selected else 0
            new_cost = cost + step
            if nxt not in settled or new_cost < settled[nxt]:
                new_added = added if nxt in selected else (*added, nxt)
                heapq.heappush(heap, (new_cost, nxt, new_added))
    return best


def cheapest_paths(
    tree: SkillTree, selected: AbstractSet[str], buyable: AbstractSet[str], wanted: Iterable[str]
) -> dict[str, tuple[int, frozenset[str]]]:
    """`_cheapest_bundles` for the nodes of `wanted`: `{node: (its points, its nodes)}`, without
    the ones already selected or out of reach."""
    wanted = tuple(wanted)
    kernel = _kernel(PATHS_KERNEL, PATHS_KERNEL_ENV)
    if kernel is not None:
        answer = kernel(tree, selected, buyable, wanted)
        if answer is not None:
            return answer
    costs = {nid: node.cost for nid, node in tree.nodes.items()}
    bundles = _cheapest_bundles(tree, frozenset(selected), set(buyable), costs)
    return {node: bundles[node] for node in wanted if node in bundles}


def choose_nodes(
    tree: SkillTree,
    selected: AbstractSet[str],
    spent: int,
    value: float,
    budget: int,
    node_value: Mapping[str, float],
    *,
    player_level: int | None = None,
    prefer: AbstractSet[str] = frozenset(),
    forbid: AbstractSet[str] = frozenset(),
    buy: bool = True,
) -> tuple[list[frozenset[str]], list[frozenset[str]], int, float]:
    """What `selected` (worth `value`, with `spent` points in it) grows with on `budget`: the
    bundles bought for their value (`buy`, `optimize_board`), the ones of `prefer` kept with the
    points left (`keep_preferred`), and the points and the value it ends with."""
    buyable = _available(tree, player_level) - forbid
    costs = {nid: node.cost for nid, node in tree.nodes.items()}
    chosen = set(selected)
    bought: list[frozenset[str]] = []
    while buy:
        bundles = _cheapest_bundles(tree, frozenset(chosen), buyable, costs)
        best_node = None
        best_ratio = 0.0
        best_bundle: tuple[int, frozenset[str]] = (0, frozenset())
        # SORTED, the candidates and each sum: in set order a tie (or the last bit of
        # a float sum) would follow the per-process string hash seed, so two
        # processes could plan different boards for the same team
        for node in sorted(bundles):
            added_cost, added_nodes = bundles[node]
            if spent + added_cost > budget:
                continue
            gained = sum(node_value.get(n, 0.0) for n in sorted(added_nodes))
            if gained <= 0.0:
                continue
            ratio = gained / added_cost if added_cost > 0 else float("inf")
            if ratio > best_ratio or (
                ratio == best_ratio
                and best_node is not None
                and len(added_nodes & prefer) > len(best_bundle[1] & prefer)
            ):
                best_ratio, best_node, best_bundle = ratio, node, (added_cost, added_nodes)
        if best_node is None:
            break
        added_cost, added_nodes = best_bundle
        chosen |= added_nodes
        spent += added_cost
        value += sum(node_value.get(n, 0.0) for n in sorted(added_nodes))
        bought.append(added_nodes)
    kept: list[frozenset[str]] = []
    keepable = buyable & prefer
    while prefer:
        bundles = _cheapest_bundles(tree, frozenset(chosen), keepable, costs)
        fits = [
            (cost, -sum(node_value.get(n, 0.0) for n in sorted(nodes)), node, nodes)
            for node, (cost, nodes) in sorted(bundles.items())
            if spent + cost <= budget
        ]
        if not fits:
            break
        cost, worth, _node, nodes = min(fits, key=lambda f: f[:3])
        chosen |= nodes
        spent += cost
        value -= worth
        kept.append(nodes)
    return bought, kept, spent, value


def _grown(
    tree: SkillTree, selected: AbstractSet[str], *args: Any, **kwargs: Any
) -> tuple[list[frozenset[str]], list[frozenset[str]], int, float]:
    """`choose_nodes`, compiled where the kernel is injected."""
    kernel = _kernel(NODES_KERNEL, NODES_KERNEL_ENV)
    answer = kernel(tree, selected, *args, **kwargs) if kernel is not None else None
    return answer if answer is not None else choose_nodes(tree, selected, *args, **kwargs)


def keep_preferred(
    tree: SkillTree,
    selected: AbstractSet[str],
    spent: int,
    budget: int,
    prefer: AbstractSet[str],
    *,
    player_level: int | None = None,
    node_value: Mapping[str, float] | None = None,
) -> tuple[frozenset[str], int, tuple[frozenset[str], ...]]:
    """`selected` grown with the `prefer` nodes (the account's own) that the unspent points
    still pay for: each step adds the cheapest bundle made only of preferred nodes (then the
    one worth most by `node_value`, then by id), until none fits. A plan then never leaves
    points idle where it could keep a node the account already has, so it never proposes
    taking one off for nothing. Returns `(selected, spent, the bundles added)`."""
    _bought, kept, spent, _value = _grown(
        tree,
        selected,
        spent,
        0.0,
        budget,
        node_value or {},
        player_level=player_level,
        prefer=frozenset(prefer),
        buy=False,
    )
    return frozenset(set(selected).union(*kept)), spent, tuple(kept)


def optimize_board(
    tree: SkillTree,
    budget: int,
    node_value: Mapping[str, float],
    *,
    player_level: int | None = None,
    owned: frozenset[str] = frozenset(),
    prefer: AbstractSet[str] = frozenset(),
    forbid: AbstractSet[str] = frozenset(),
) -> BoardPlan:
    """Greedy path-bundling knapsack. Starts from the root (and any `owned`
    nodes, free), and buys the best value/cost bundle each step until the budget
    can afford no further value-adding path.

    `prefer`: nodes the account already has, on a plan made from scratch. Between two
    bundles of the same value per point the one holding more of them is bought, and the
    points left at the end keep as many of them as they pay for (`keep_preferred`).
    `forbid`: nodes never bought, neither for their value nor as a path to another."""
    selected: set[str] = {ROOT_NODE} | {n for n in owned if n in tree.nodes}
    bought, kept, spent, value = _grown(
        tree,
        selected,
        tree.cost_of(selected - {ROOT_NODE}),
        sum(node_value.get(n, 0.0) for n in selected),
        budget,
        node_value,
        player_level=player_level,
        prefer=frozenset(prefer) - frozenset(forbid),
        forbid=frozenset(forbid),
    )
    steps = (*bought, *kept)
    return BoardPlan(selected=frozenset(selected.union(*steps)), spent=spent, value=value, steps=steps)
