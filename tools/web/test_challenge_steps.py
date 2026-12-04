"""The boards along a Challenge Live route (`static/cl-steps.js`): each step's changes are against
the step before it, not against the account of today."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

MODULE = Path(__file__).resolve().parent / "static" / "cl-steps.js"
RUN = """
import { readFileSync } from 'node:fs';
const m = await import('data:text/javascript,' + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
const { account, steps, doc, teams } = JSON.parse(process.argv[2]);
const kept = JSON.stringify(account), along = m.boardsAlong(account, steps);
console.log(JSON.stringify({
  along, untouched: JSON.stringify(account) === kept, counts: steps.map(s => m.changeCount(s)),
  split: m.changeSplit(steps[2], ['b']), teams: teams.map(([a, b]) => m.teamChange(a, b)),
  docs: along.map((b, k) => m.againstStep(doc, b, steps[k], id => ({ title: id.toUpperCase(), member: 'M' }))),
}));
"""
ACCOUNT = {
    "a": {"nodes": ["1", "2"], "slots": {"S1": "x"}},
    "b": {"nodes": ["1"], "slots": {}},
}
STEPS = [
    {"change": {"buy": {"a": ["3"]}, "reset": {"a": ["2"]}}},
    {"change": {}},
    {
        "change": {
            "buy": {"a": ["2"]},
            "connect": [
                {"chr_id": "a", "node_id": "S1", "from": "x", "to": None},
                {"chr_id": "b", "node_id": "S1", "from": None, "to": "x"},
            ],
        }
    },
]
TEAM = {"leader": "L", "members": ["a", "b"]}
TEAMS = [
    [TEAM, {"leader": "L", "members": ["c", "a"]}],
    [TEAM, {"leader": "M", "members": ["a", "b"]}],
    [TEAM, {"leader": "L", "members": ["b", "a"]}],
    [None, TEAM],
]
DOC = {
    "characters": [
        {
            "chr": chr_id,
            "nodes": [{"id": n, "state": "owned" if n in held else "locked"} for n in "123"],
            "sockets": [{"socket": "S1", "change": "swap", "placed_card": "old", "recommended_card": "new"}],
            "plan": {"to_buy": ["9"], "to_sell": ["9"], "optimised_nodes": ["9"], "point_budget": 7},
        }
        for chr_id, held in (("a", "12"), ("b", "1"))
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
            json.dumps({"account": ACCOUNT, "steps": STEPS, "doc": DOC, "teams": TEAMS}),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


def test_each_step_starts_from_the_boards_the_one_before_left(got):
    first, idle, last = got["along"]
    assert first["before"] == {"a": ACCOUNT["a"]}
    assert first["after"] == {"a": {"nodes": ["1", "3"], "slots": {"S1": "x"}}}
    assert idle["before"] == idle["after"] == first["after"]
    assert last["before"] == {"a": first["after"]["a"], "b": ACCOUNT["b"]}
    assert last["after"] == {
        "a": {"nodes": ["1", "3", "2"], "slots": {}},
        "b": {"nodes": ["1"], "slots": {"S1": "x"}},
    }
    assert got["untouched"]


def test_a_steps_changes_are_counted_by_board(got):
    assert got["counts"] == [
        {"chrs": ["a"], "buy": 1, "reset": 1, "connect": 0},
        {"chrs": [], "buy": 0, "reset": 0, "connect": 0},
        {"chrs": ["a", "b"], "buy": 1, "reset": 0, "connect": 2},
    ]


def test_the_boards_of_the_team_are_counted_apart_from_the_bench(got):
    assert got["split"] == {
        "team": {"chrs": ["b"], "buy": 0, "reset": 0, "connect": 1},
        "bench": {"chrs": ["a"], "buy": 1, "reset": 0, "connect": 1},
    }


def test_the_document_is_told_against_the_step_before(got):
    a, b = got["docs"][2]["characters"]
    # node 2 was reset by the first step: at the third it is to unlock again, though the account has it
    assert [n["id"] for n in a["nodes"] if n["state"] == "owned"] == ["1", "3"]
    assert (a["plan"]["to_buy"], a["plan"]["to_sell"], a["owned_count"]) == (["2"], [], 2)
    assert a["plan"]["point_budget"] == 7
    assert (a["sockets"][0]["placed_card"], a["sockets"][0]["change"]) == ("x", "remove")
    assert (b["sockets"][0]["recommended_card_name"], b["sockets"][0]["change"]) == ("X", "add")
    # nothing of the server's own comparison with the account is left
    assert "change" not in got["docs"][0]["characters"][0]["sockets"][0]


def test_a_change_of_team_names_who_comes_and_who_leaves(got):
    assert got["teams"] == [
        {"come": ["c"], "go": ["b"], "leader": None},
        {"come": [], "go": [], "leader": "M"},
        None,
        None,
    ]
