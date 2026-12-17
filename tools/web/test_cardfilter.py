"""The card filters' own code, run in Node: the shared module (`hb-cardfilter.js`: the card type,
the stat mark and its icon probe, the chips, a Connect range's branch reach and the order of
the shapes), the Holomem Board's socket picker and the Collection's Connect shapes and live
chip counts."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

STATIC = Path(__file__).resolve().parent / "static"


def _node(code: str, *, module: bool = False) -> Any:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    args = [node, "--input-type=module", "-e", code] if module else [node, "-e", code]
    out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
    return json.loads(out.stdout)


def _filter_module(icons_load: set[str]) -> str:
    """hb-cardfilter.js as a data: module, under a stand-in `document` and `Image` whose
    loads succeed only for the stat icons named in `icons_load`."""
    src = (STATIC / "hb-cardfilter.js").read_text(encoding="utf-8")
    loads = json.dumps(sorted(icons_load))
    return f"""
const classes = new Set();
globalThis.document = {{ documentElement: {{ classList: {{ add: c => classes.add(c) }} }} }};
const pending = [];
globalThis.Image = class {{
  set src(u) {{ pending.push(() => ({loads}).some(k => u.endsWith(`_${{k}}.png`)) ? this.onload && this.onload() : this.onerror && this.onerror()); }}
}};
const m = await import("data:text/javascript;base64," + Buffer.from({json.dumps(src)}).toString("base64"));
pending.forEach(f => f());
"""


def test_the_card_type_is_the_strongest_stat_and_its_mark_carries_the_initial():
    code = (
        _filter_module(set())
        + """
console.log(JSON.stringify([
  m.mainStat({ stats: { performance: 3000, technique: 8000, sense: 5000 } }),
  m.mainStat({}),
  m.statMark("technique"),
  m.statMark(null),
  [...classes],
]));"""
    )
    kind, none, mark, empty, classes = _node(code, module=True)
    assert kind == "technique" and none is None and empty == ""
    assert 'class="stico st-te"' in mark and ">T</i>" in mark
    assert "url(/ui/stat/ui_999_ico_technique.png)" in mark
    assert classes == [], "no icon loaded: the page must keep the text marks"


def test_the_icons_replace_the_text_only_once_all_three_load():
    some = _filter_module({"performance", "sense"}) + "console.log(JSON.stringify([...classes]));"
    every = (
        _filter_module({"performance", "technique", "sense"}) + "console.log(JSON.stringify([...classes]));"
    )
    assert _node(some, module=True) == []
    assert _node(every, module=True) == ["hb-sticons"]


def test_a_chip_prints_its_count_and_dims_when_nothing_matches():
    code = (
        _filter_module(set())
        + """
const sel = new Set(["a"]);
m.toggle(sel, "b"); m.toggle(sel, "a");
console.log(JSON.stringify([[...sel], m.chipGroup({ key: "k", label: "L", opts: [{ v: "a", html: "A", n: 0 }, { v: "b", html: "B", n: 3 }], sel }),
  m.chipGroup({ key: "k", opts: [] })]));"""
    )
    sel, html, empty = _node(code, module=True)
    assert sel == ["b"] and empty == ""
    assert 'class="hbf-chip zero" data-f="k" data-v="a" aria-pressed="false"' in html
    assert 'data-v="b" aria-pressed="true">B<small>3</small>' in html


def test_a_connect_range_counts_the_nodes_it_reaches_by_branch():
    """From the socket's position, each cell of the range that lands on a node counts for that
    node's branch; a cell off the board, or on a branch outside the four, does not."""
    code = (
        _filter_module(set())
        + """
const at = new Map([["6,5", "R"], ["7,5", "R"], ["5,6", "B"], ["5,4", "Y"], ["4,5", "X"]]);
console.log(JSON.stringify([
  m.reachFrom(at, [5, 5], [[1, 0], [2, 0], [0, 1], [-1, 0], [0, 3]]),
  m.reachFrom(at, [5, 5], [[0, -1]]),
  m.reachFrom(at, null, [[1, 0]]),
  m.REACH.map(r => r[0]),
]));"""
    )
    a, b, missing, order = _node(code, module=True)
    assert a == {"R": 2, "B": 1, "G": 0, "Y": 0, "all": 3}
    assert b == {"R": 0, "B": 0, "G": 0, "Y": 1, "all": 1}
    assert missing == {"R": 0, "B": 0, "G": 0, "Y": 0, "all": 0}
    assert order == ["R", "B", "G", "Y"]


def test_the_socket_picker_counts_the_reach_from_the_board_it_draws():
    """The Holomem Board picker maps its holomem's nodes (a Special node and a node without a
    position left out) and asks the shared count from the picked socket."""
    page = (STATIC / "hbd-app.js").read_text(encoding="utf-8")
    assert "reachFrom" in page[: page.index("\n\n", page.index('from "/hb-cardfilter.js"'))]
    code = page[page.index("function reachOf(") : page.index("function openConPick(")]
    chars = {
        "sockets": [{"socket": "S-001", "pos": [5, 5]}],
        "nodes": [
            {"pos": [5, 5], "branch": "S"},
            {"pos": [6, 5], "branch": "R"},
            {"pos": [7, 5], "branch": "R"},
            {"pos": [5, 6], "branch": "B"},
            {"pos": [4, 5], "branch": "S"},
            {"pos": [5, 4], "branch": "Y"},
            {"branch": "G"},
        ],
    }
    ask = (
        _filter_module(set())
        + f"""
const {{ reachFrom }} = m;
const D = {{ chars: new Map([["chr-1", {json.dumps(chars)}]]) }}, V = {{ chr: "chr-1" }}, CP = {{ sock: "S-001" }};
{code}
console.log(JSON.stringify([
  reachOf({{ cells: [[1, 0], [2, 0], [0, 1], [-1, 0], [0, 3]] }}),
  (CP.sock = "S-404", reachOf({{ cells: [[1, 0]] }})),
]));"""
    )
    a, missing = _node(ask, module=True)
    assert a == {"R": 2, "B": 1, "G": 0, "Y": 0, "all": 3}
    assert missing == {"R": 0, "B": 0, "G": 0, "Y": 0, "all": 0}


def test_the_connect_shapes_are_listed_fewest_cells_first_then_by_name():
    code = (
        _filter_module(set())
        + """
const cells = { "leader_area-002": [[0, 1], [0, 2], [0, 3]], "card_area-003": [[1, 0], [2, 0], [3, 0]],
  "general_purpose_area-001": Array(12).fill([0, 1]), "center_area-004": [[0, 1], [0, 2], [1, 1], [-1, 1]] };
console.log(JSON.stringify(Object.keys(cells).sort(m.byShape(a => cells[a]))));"""
    )
    assert _node(code, module=True) == [
        "card_area-003",
        "leader_area-002",
        "center_area-004",
        "general_purpose_area-001",
    ]


def test_the_collection_and_the_socket_picker_share_the_shape_order_and_drawing():
    for page in ("hbd-app.js", "cards-app.js"):
        src = (STATIC / page).read_text(encoding="utf-8")
        head = src[: src.index("\n\n", src.index('from "/hb-cardfilter.js"'))]
        assert "byShape" in head and "shapeSVG" in head, page
        assert ".sort(byShape(" in src or "byShape(cellsOf)" in src, page
    cards = (STATIC / "cards-app.js").read_text(encoding="utf-8")
    assert "reachFrom" not in cards and "cdrboard" not in cards and "data-sock" not in cards


def test_a_collection_chip_counts_with_every_other_filter_but_its_own_group():
    """With a holomem and a shape picked, the shape chips count that holomem's cards of each
    shape (their own group left out, so they stay additive) and the holomem chips count the
    picked shape's cards."""
    page = (STATIC / "cards-app.js").read_text(encoding="utf-8")
    passes = page[page.index("// `skip`: a facet left out") : page.index("// The stats the stat sorts read")]
    live = page[page.index("function liveCount(") : page.index("function updateCounts(")]
    cards = [
        {"id": "c1", "member": "Ao", "area": "a"},
        {"id": "c2", "member": "Ao", "area": "b"},
        {"id": "c3", "member": "Ao", "area": "b"},
        {"id": "c4", "member": "Ki", "area": "a"},
        {"id": "c5", "member": "Ki"},
    ]
    ask = f"""
const S = {{ cards: {json.dumps(cards)}, own: "", rar: "", el: new Set(), stat: new Set(), q: "",
  sel: {{ member: new Set(["Ao"]), shape: new Set(["a"]) }} }};
const FACETS = [{{ key: "member", pick: c => [c.member] }}, {{ key: "shape", pick: c => (c.area ? [c.area] : []) }}];
{passes}
{live}
console.log(JSON.stringify([liveCount(FACETS[1]), liveCount(FACETS[0]), S.cards.filter(c => passes(c)).map(c => c.id)]));"""
    shapes, members, shown = _node(ask)
    assert shapes == {"a": 1, "b": 2}
    assert members == {"Ao": 1, "Ki": 1}
    assert shown == ["c1"]


@pytest.mark.parametrize("page", ["hb-cardfilter.js", "cards-app.js", "cards-skills.js", "hbd-app.js"])
def test_the_filter_pages_parse_as_modules(page: str) -> None:
    """The tests above run slices of these files; this parses each one whole."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's code cannot be run here")
    src = (STATIC / page).read_text(encoding="utf-8")
    out = subprocess.run(
        [node, "--check", "--input-type=module"],
        input=src,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
