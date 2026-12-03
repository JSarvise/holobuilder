import itertools
from dataclasses import dataclass

from hbuilder.domain.board_node_values import _grouping_chain
from hbuilder.domain.grouping_preparation import active
from hbuilder.solver.search_preparation import for_context, grouping_table


def test_grouping_switches_reproduce_the_original_floating_sum_and_return_independent_results():
    nodes = ("G-008", "G-011", "G-021")
    tree = {
        "nodes": {
            n: {"chr": {"A": {"tgt": "All", "v": v}, "B": {"tgt": n, "v": v}}}
            for n, v in zip(nodes, (1e16, -1e16, 1.0), strict=True)
        }
    }
    prepared = tree["nodes"], grouping_table(tree)
    for name, bits in itertools.product(("A", "B", "missing"), itertools.product((0, 1), repeat=3)):
        selected = [n for n, on in zip(nodes, bits, strict=True) if on]
        reference = _grouping_chain(selected, name, tree)
        token = active.set(prepared)
        try:
            result = _grouping_chain(iter(selected), name, tree)
            assert list(result.items()) == list(reference.items())
            result["changed"] = 123.0
            assert _grouping_chain(selected, name, tree) == reference
        finally:
            active.reset(token)


def test_preparation_requires_matching_card_tree_and_configuration_snapshots():
    @dataclass
    class Context:
        cards: tuple
        skilltree: dict
        cfg: dict

    first = Context(("card",), {}, {"all_fire": False})
    same = Context(first.cards, first.skilltree, dict(first.cfg))
    changed = Context(first.cards, first.skilltree, {"all_fire": True})
    new_cards = Context(tuple(["card"]), first.skilltree, first.cfg)
    new_tree = Context(first.cards, {}, first.cfg)
    prep = for_context(first)
    assert for_context(same) is prep
    assert all(for_context(ctx) is not prep for ctx in (changed, new_cards, new_tree))
    off = prep.team("leader", ("a", "b"), first.cfg)
    off[:] = [first.cfg, 1.0, 2.0, 3.0]
    assert prep.team("leader", ("a", "b"), same.cfg)[0] is same.cfg
    assert prep.team("leader", ("b", "a"), same.cfg) == []
