"""The compiled choice of a board's nodes (`connect.choose_nodes`, `connect.cheapest_paths`,
injected as `board_optimizer.NODES_KERNEL` and `PATHS_KERNEL`) against the Python it stands for:
the same bundles in the same order, the same points and the same value to the last bit.

The random trees are made to tie: few distinct costs (0 among them) and values, so most steps
have to choose between bundles, and between paths of one bundle, by the order of the names."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

import hbuilder.domain.board_optimizer as bo
from hbuilder.domain.skilltree import ROOT_NODE, SkillTree, TreeNode, neighbours

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
import connect  # noqa: E402

COSTS = ((1,), (0, 1), (1, 2, 3), (0, 0, 2), (1, 3, 5, 6))
VALUES = (
    lambda rng: rng.choice((0.0, 0.0, 1.0, 2.0)),
    lambda rng: rng.choice((0.0, 0.1, 0.2, 0.3, -1e-6)),
    lambda rng: rng.uniform(0.0, 3000.0),
    lambda rng: rng.choice((-1.0, 1.0)) * rng.uniform(0.0, 1.0) * 10 ** rng.randrange(-8, 12),
)


@pytest.fixture(autouse=True)
def _no_injected_kernels(monkeypatch):
    for attr, env in (("NODES_KERNEL", bo.NODES_KERNEL_ENV), ("PATHS_KERNEL", bo.PATHS_KERNEL_ENV)):
        monkeypatch.setattr(bo, attr, None)
        monkeypatch.setenv(env, "")


def _random_tree(rng: random.Random) -> SkillTree:
    """A piece of the grid, or any graph, under names in no order of the place they have."""
    count = rng.randrange(1, 45)
    names = [ROOT_NODE, *rng.sample([f"{b}-{k:03d}" for b in "BGRS" for k in range(2, 40)], count)]
    rng.shuffle(names)
    side = rng.randrange(3, 9)
    cells = [(x, y) for x in range(side) for y in range(side)]
    rng.shuffle(cells)
    if rng.random() < 0.7:
        positions = dict(zip(names, sorted(cells[: len(names)]) if rng.random() < 0.5 else cells))
        adjacency = neighbours(positions)
    else:
        links: dict[str, set[str]] = {name: set() for name in names}
        for _ in range(rng.randrange(len(names), 3 * len(names))):
            a, b = rng.choice(names), rng.choice(names)
            if a != b:
                links[a].add(b)
                links[b].add(a)
        adjacency = {name: frozenset(near) for name, near in links.items()}
    prices = rng.choice(COSTS)
    nodes = {
        name: TreeNode(
            node_id=name,
            branch=name[0],
            cost=0 if name == ROOT_NODE else rng.choice(prices),
            player_level=rng.choice((None, None, None, 10, 20)),
        )
        for name in names
    }
    return SkillTree(nodes=nodes, positions={}, adjacency=adjacency)


def _some(rng: random.Random, names: list[str], share: float) -> frozenset[str]:
    return frozenset(name for name in names if rng.random() < share)


def _bits(plan: bo.BoardPlan) -> tuple:
    return plan.selected, plan.spent, float(plan.value).hex(), plan.steps


def _both(monkeypatch, function, *args, **kwargs):
    """The function's answer by the Python and by the kernel, which has to give one."""
    want = function(*args, **kwargs)
    answered = []

    def counted(kernel):
        def call(*args, **kwargs):
            answer = kernel(*args, **kwargs)
            answered.append(answer is not None)
            return answer

        return call

    with monkeypatch.context() as on:
        on.setattr(bo, "NODES_KERNEL", counted(connect.choose_nodes))
        on.setattr(bo, "PATHS_KERNEL", counted(connect.cheapest_paths))
        got = function(*args, **kwargs)
    assert answered and all(answered)
    return want, got


def test_random_trees_full_of_ties_give_the_same_plan_on_every_budget(monkeypatch):
    rng = random.Random(20261229)
    several = kept = 0
    for _ in range(400):
        tree = _random_tree(rng)
        names = sorted(tree.nodes)
        draw = rng.choice(VALUES)
        values = {name: draw(rng) for name in names if rng.random() < 0.9}
        asked = {
            "player_level": rng.choice((None, 5, 10, 25)),
            "owned": _some(rng, names, rng.choice((0.0, 0.0, 0.2))),
            "prefer": _some(rng, names, rng.choice((0.0, 0.3, 0.8))),
            "forbid": _some(rng, names, rng.choice((0.0, 0.0, 0.15))),
        }
        total = sum(node.cost for node in tree.nodes.values())
        for budget in {0, total, *rng.sample(range(total + 2), min(6, total + 2))}:
            want, got = _both(monkeypatch, bo.optimize_board, tree, budget, values, **asked)
            assert _bits(got) == _bits(want), (tree, budget, values, asked)
            several += len(want.steps) > 1
            chosen = tree.reachable(_some(rng, names, 0.6) | {ROOT_NODE})
            worth = rng.choice((None, values))
            want, got = _both(
                monkeypatch,
                bo.keep_preferred,
                tree,
                chosen,
                tree.cost_of(chosen),
                budget,
                asked["prefer"],
                player_level=asked["player_level"],
                node_value=worth,
            )
            assert got == want, (tree, chosen, budget, worth, asked)
            kept += bool(want[2])
    assert several > 500 and kept > 100, (several, kept)


def test_a_path_is_summed_in_the_order_of_its_names(monkeypatch):
    """On a line whose names run backwards, with values whose compensated sum depends on the order."""
    rng = random.Random(1)
    walked = [f"R-{k:03d}" for k in range(9, 1, -1)]
    line = [ROOT_NODE, *walked]
    tree = SkillTree(
        nodes={name: TreeNode(name, "R", int(name != ROOT_NODE), None) for name in line},
        positions={},
        adjacency=neighbours({name: (k, 0) for k, name in enumerate(line)}),
    )
    apart = 0
    for _ in range(300):
        # the ends cancel, so only the whole line is worth buying and the rest decides the last bit
        path = [-1e16, *(rng.uniform(0.0, 1.0) for _ in walked[2:]), 1e16]
        values = dict(zip(walked, path))
        want, got = _both(monkeypatch, bo.optimize_board, tree, 8, values)
        assert _bits(got) == _bits(want)
        apart += len(want.steps) == 1 and sum(path) != sum(reversed(path))
    assert apart > 30, apart


@pytest.mark.parametrize("budget", (6.0, 5.5, 2**63, 2**80))
def test_a_budget_that_is_no_64_bit_integer_is_the_python_s(budget):
    tree = _random_tree(random.Random(4))
    values = dict.fromkeys(tree.nodes, 1.0)
    args = tree, frozenset({ROOT_NODE}), 0, 0.0
    assert connect.choose_nodes(*args, 6, values) is not None
    assert connect.choose_nodes(*args, budget, values) is None
    want = bo.optimize_board(tree, budget, values)
    bo.NODES_KERNEL = connect.choose_nodes
    assert _bits(bo.optimize_board(tree, budget, values)) == _bits(want)


def test_random_trees_give_the_same_cheapest_paths(monkeypatch):
    rng = random.Random(7)
    reached = 0
    for _ in range(600):
        tree = _random_tree(rng)
        names = sorted(tree.nodes)
        selected = tree.reachable(_some(rng, names, 0.4) | {ROOT_NODE})
        buyable = _some(rng, names, 0.9)
        wanted = [*_some(rng, names, 0.5), "X-999"]
        want, got = _both(monkeypatch, bo.cheapest_paths, tree, selected, buyable, wanted)
        assert got == want
        reached += len(want)
    assert reached > 1000


def test_the_boards_of_the_account_give_the_same_plan(monkeypatch):
    """The real trees and the values the plan cache gives a card of each character."""
    sys.path.insert(0, str(HERE.parent))
    import ondemand

    from hbuilder.solver import parallel_refine as pr

    try:
        built = ondemand.build_inputs(ondemand.parse_assumptions({}), "EXPERT")
    except Exception as exc:  # noqa: BLE001 - the account's files are not on this checkout
        pytest.skip(f"the account inputs are not available here: {exc!r}")
    ctx = built["ctx"]
    pool = pr.RefinePool(ctx, workers=1)
    cache = pr.new_plan_cache(ctx, pool._by_id)
    rng = random.Random(3)
    by_chr = {card.id.split("-")[1]: card for card in ctx.cards}
    for card in by_chr.values():
        tree = pool._tree_for(card)
        role = rng.choice(("member", "leader", "leader+member", "bench"))
        key = (f"chr-{card.id.split('-')[1]}", role, 0, rng.random() < 0.5)
        values = cache.node_values_for_key(
            key, card, node_effect_ids=ctx.node_effect_ids, skilltree=ctx.skilltree
        )
        total = sum(node.cost for node in tree.nodes.values())
        prefer = _some(rng, sorted(tree.nodes), rng.choice((0.0, 0.5)))
        for budget in rng.sample(range(total + 1), 3):
            level = rng.choice((None, 12, 30))
            want, got = _both(
                monkeypatch, bo.optimize_board, tree, budget, values, player_level=level, prefer=prefer
            )
            assert _bits(got) == _bits(want), (card.id, key, budget)


def test_a_spawned_process_finds_the_kernels_by_the_environment():
    code = (
        "import hbuilder.domain.board_optimizer as bo\n"
        "from hbuilder.domain.skilltree import SkillTree, TreeNode\n"
        "tree = SkillTree({'S-001': TreeNode('S-001', 'S', 0, None)}, {}, {'S-001': frozenset()})\n"
        "k = bo._kernel(bo.NODES_KERNEL, bo.NODES_KERNEL_ENV), bo._kernel(bo.PATHS_KERNEL, bo.PATHS_KERNEL_ENV)\n"
        "print([f and f.__name__ for f in k], bo.optimize_board(tree, 5, {}).spent)"
    )
    env = dict(os.environ, PYTHONPATH=str(REPO / "src"))
    env[bo.NODES_KERNEL_ENV] = f"{HERE / 'connect.py'}:choose_nodes"
    env[bo.PATHS_KERNEL_ENV] = f"{HERE / 'connect.py'}:cheapest_paths"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert "['choose_nodes', 'cheapest_paths'] 0" in out.stdout, (out.stdout, out.stderr)


def test_enable_injects_the_two():
    from support import kernels

    with kernels.put_back():
        assert connect.enable()
        assert bo.NODES_KERNEL is connect.choose_nodes and bo.PATHS_KERNEL is connect.cheapest_paths
        assert os.environ[bo.NODES_KERNEL_ENV].endswith("connect.py:choose_nodes")
