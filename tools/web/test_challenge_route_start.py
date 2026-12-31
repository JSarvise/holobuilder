"""A Challenge Live route's boards are drawn from the boards it was planned from (`start`,
TOWER-API.md), whatever the account's boards read elsewhere say (`static/cl-steps.js`)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
MODULE = HERE / "static" / "cl-steps.js"
RUN = """
import { readFileSync } from 'node:fs';
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
const { account, route, doc } = JSON.parse(process.argv[2]);
const docs = route.steps.map((s, k) => m.againstStep(doc, m.stepBoards(route, k, account), s, id => ({ title: id, member: '' })));
const bare = { ...route, start: undefined };
console.log(JSON.stringify({ docs, bare: m.stepBoards(bare, 1, account) }));
"""
# the boards the route was planned from: a bench holomem with its blue branch bought
START = {
    "mio": {"nodes": ["Y-1", "Y-2", "G-1", "B-1", "B-2", "B-3", "B-8", "B-9"], "slots": {}},
    "x": {"nodes": ["Y-1"], "slots": {}},
}
# the same account read from an older copy, before the blue nodes were bought
ACCOUNT = {"mio": {"nodes": ["Y-1", "Y-2", "G-1"], "slots": {}}, "x": {"nodes": ["Y-1"], "slots": {}}}
ROUTE = {
    "start": START,
    "steps": [
        {"stage": 97, "change": {"buy": {"x": ["Y-2"]}}},
        {"stage": 100, "change": {"reset": {"mio": ["B-8", "B-9"]}}},
    ],
}
IDS = sorted({n for b in START.values() for n in b["nodes"]})
DOC = {
    "characters": [
        {
            "chr": chr_id,
            "nodes": [{"id": n, "state": "locked"} for n in IDS],
            "sockets": [],
            "plan": {"to_buy": [], "to_sell": [], "optimised_nodes": []},
        }
        for chr_id in START
    ]
}


@pytest.fixture(scope="module")
def got() -> dict[str, Any]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own arithmetic cannot be run here")
    out = subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            RUN,
            str(MODULE),
            json.dumps({"account": ACCOUNT, "route": ROUTE, "doc": DOC}),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_a_board_is_drawn_against_the_boards_the_route_was_planned_from(got):
    (mio,) = [c for c in got["docs"][1]["characters"] if c["chr"] == "mio"]
    held = [n["id"] for n in mio["nodes"] if n["state"] == "owned"]
    assert sorted(held) == sorted(START["mio"]["nodes"])
    assert mio["owned_count"] == 8
    # the blue nodes it keeps are painted; the two it resets are among those it holds
    assert sorted(mio["plan"]["optimised_nodes"]) == ["B-1", "B-2", "B-3", "G-1", "Y-1", "Y-2"]
    assert mio["plan"]["to_sell"] == ["B-8", "B-9"]
    assert set(mio["plan"]["to_sell"]) <= set(held)


def test_every_reset_is_of_a_node_the_board_holds_and_the_counts_add_up(got):
    for doc in got["docs"]:
        for ch in doc["characters"]:
            held = {n["id"] for n in ch["nodes"] if n["state"] == "owned"}
            p = ch["plan"]
            assert set(p["to_sell"]) <= held and not set(p["to_buy"]) & held
            assert len(p["optimised_nodes"]) == ch["owned_count"] - len(p["to_sell"]) + len(p["to_buy"])


def test_a_route_that_does_not_say_its_boards_falls_back_on_the_account(got):
    assert got["bare"]["before"]["mio"] == ACCOUNT["mio"]


def test_the_route_page_draws_a_step_from_the_route_s_own_boards():
    page = (HERE / "static" / "cl-route.js").read_text(encoding="utf-8")
    assert "stepBoards(r, k, accounts.get(a.account) || null)" in page


CHAIN = """
import { readFileSync } from 'node:fs';
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
const route = JSON.parse(process.argv[2]);
console.log(JSON.stringify(route.steps.map((s, k) => m.stepBoards(route, k, {}))));
"""


def test_the_page_follows_the_server_s_changes_to_the_boards_it_installs_at_every_step():
    """The server's own `change` (`tower_paid.change`) between the boards it installs at each step,
    followed by the page from `start`, gives those boards back: a node bought at one step and reset
    at a later one, a card moved between holomems, a holomem touched only late."""
    import tower_options
    import tower_paid

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own arithmetic cannot be run here")
    account = {
        "mio": {"nodes": ["Y-1", "B-1", "B-2", "B-8"], "slots": {"S-001": "card-m"}},
        "x": {"nodes": ["Y-1"], "slots": {}},
        "late": {"nodes": ["G-1", "B-5"], "slots": {}},
    }
    installed = [
        {
            **account,
            "x": {"nodes": ["Y-1", "Y-2"], "slots": {"S-001": "card-m"}},
            "mio": {"nodes": ["Y-1", "B-1", "B-2", "B-8", "B-9"], "slots": {}},
        },
        {
            **account,
            "x": {"nodes": ["Y-1", "Y-2"], "slots": {"S-001": "card-m"}},
            "mio": {"nodes": ["Y-1", "B-1", "B-2", "B-8", "B-9"], "slots": {}},
        },
        {
            **account,
            "x": {"nodes": ["Y-2"], "slots": {}},
            "mio": {"nodes": ["Y-1", "B-1", "B-2"], "slots": {"S-001": "card-m"}},
            "late": {"nodes": ["G-1"], "slots": {}},
        },
    ]
    frozen = [tower_options.freeze(account), *map(tower_options.freeze, installed)]
    steps = [
        {"stage": 90 + k, "change": tower_paid.change(frozen[k], frozen[k + 1])}
        for k in range(len(installed))
    ]
    touched = {c for s in steps for part in ("buy", "reset") for c in s["change"].get(part, {})}
    touched |= {m["chr_id"] for s in steps for m in s["change"].get("connect", ())}
    start = tower_options.thaw(frozen[0])
    route = {"start": {c: start[c] for c in touched}, "steps": steps}
    out = subprocess.run(
        [node, "--input-type=module", "-e", CHAIN, str(MODULE), json.dumps(route)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    along = json.loads(out.stdout)
    for k, boards in enumerate(installed):
        want = tower_options.thaw(tower_options.freeze(boards))
        for chr_id, got in along[k]["after"].items():
            assert sorted(got["nodes"]) == want[chr_id]["nodes"], (k, chr_id)
            assert got["slots"] == want[chr_id]["slots"], (k, chr_id)
    # the step that changes nothing keeps the boards of the one before; `late` enters at the last one
    assert along[1]["before"] == along[1]["after"] == along[0]["after"]
    assert "late" not in along[1]["after"] and "late" in along[2]["after"]


KEYS = """
import { readFileSync } from 'node:fs';
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
const route = JSON.parse(process.argv[2]);
const other = { ...route, start: { ...route.start, mio: { nodes: ['Y-1'], slots: {} } } };
console.log(JSON.stringify([m.stepKey('req', route, 1), m.stepKey('req', JSON.parse(process.argv[2]), 1),
  m.stepKey('req', other, 1), m.stepKey('req', { ...route, start: undefined }, 1), m.stepKey('req', route, 0)]));
"""


def test_a_step_s_drawing_is_kept_by_the_boards_the_route_started_from():
    """One request, the same changes, another `start` (the account refreshed between two answers):
    another key, so the page does not show the boards drawn for the first."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed: the page's own arithmetic cannot be run here")
    out = subprocess.run(
        [node, "--input-type=module", "-e", KEYS, str(MODULE), json.dumps(ROUTE)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    same, again, other, bare, first = json.loads(out.stdout)
    assert same == again
    assert len({same, other, bare, first}) == 4
    page = (HERE / "static" / "cl-route.js").read_text(encoding="utf-8")
    assert "stepKey(a.key, r, k)" in page
