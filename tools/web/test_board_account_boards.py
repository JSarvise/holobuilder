"""`GET /api/board` gives the account's boards as every search and route reads them
(`board_state.json`), never boards an older `skilltree.json` still carries."""

from __future__ import annotations

import json
from typing import Any

from hbweb import board, config

TREE = {
    "members": [{"chr": "chr-mio"}, {"chr": "chr-new"}, {"chr": "chr-none"}],
    # a skilltree.json that still carries boards (an older build, or another account's): the
    # server reads none of them
    "unlocked": {"chr-mio": ["Y-001"], "chr-new": []},
    "placed": {"chr-mio": {"S-001": "card-old"}},
}
BOARDS = {
    "chr-mio": {"nodes": ["Y-001", "B-001", "B-002"], "slots": {"S-001": "card-mio"}},
    "chr-new": {"nodes": ["G-001"], "slots": {}},
}
COSTS = {"Y-001": 1, "B-001": 2, "B-002": 3, "G-001": 5}


def test_a_captured_board_is_the_account_s_board_state():
    got = board._characters(TREE, {}, COSTS, {"chr-mio": 10}, BOARDS)
    assert got["chr-mio"] == {
        "nodes": ["Y-001", "B-001", "B-002"],
        "slots": {"S-001": "card-mio"},
        "source": "captured",
        "budget": 1 + 2 + 3 + 10,
    }
    assert (got["chr-new"]["nodes"], got["chr-new"]["source"]) == (["G-001"], "captured")
    assert (got["chr-none"]["nodes"], got["chr-none"]["source"], got["chr-none"]["budget"]) == (
        [],
        "empty",
        None,
    )


def test_a_board_edited_in_the_collection_still_comes_first():
    doc = {"characters": {"chr-mio": {"nodes": ["Y-001"], "slots": {}}}}
    got = board._characters(TREE, doc, COSTS, {}, BOARDS)
    assert (got["chr-mio"]["nodes"], got["chr-mio"]["source"]) == (["Y-001"], "edited")
    # the budget is still what the captured board spent
    assert got["chr-mio"]["budget"] == 6


def test_the_endpoint_reads_board_state(monkeypatch, tmp_path):
    state = tmp_path / "board_state.json"
    state.write_text(json.dumps(BOARDS), encoding="utf-8")
    monkeypatch.setattr(config, "BOARD_STATE_PATH", state)
    files = {
        config.SKILLTREE_PATH: TREE,
        config.COLLECTION_PATH: {},
        config.TREE_POINTS_PATH: {},
    }
    monkeypatch.setattr(config, "read_json", lambda path: files.get(path))
    monkeypatch.setattr(board, "node_costs", lambda: COSTS)
    monkeypatch.setattr(board, "_node_glyphs", lambda tree, costs: ({}, set(), 0))
    monkeypatch.setattr(board, "socket_catalogue", lambda tree, document: {})
    monkeypatch.setattr(board, "total_board_points", lambda: 0)
    replies: list[tuple[int, Any]] = []

    class Handler:
        def reply_json(self, status, body):
            replies.append((status, body))

    board.serve_board(Handler())  # type: ignore[arg-type]
    ((status, body),) = replies
    assert status == 200 and body["available"]
    assert body["characters"]["chr-mio"]["nodes"] == ["Y-001", "B-001", "B-002"]
    assert body["characters"]["chr-mio"]["slots"] == {"S-001": "card-mio"}


def test_a_holowork_node_names_the_reward_it_raises(monkeypatch, tmp_path):
    """The Optimizer's targets dialog marks the Holowork nodes and picks them in one click."""
    monkeypatch.setattr(config, "ICONS_DIR", tmp_path)
    tree = {
        "nodes": {
            "Y-010": {"br": "Y", "e": {"t": "Work", "v": 40, "tgt": "x-work-item-item-skill_tree_card-1"}},
            "Y-008": {"br": "Y", "e": {"t": "Work", "v": 60, "tgt": "x-work-item-item-card_level_up"}},
            "Y-001": {"br": "Y", "e": {"t": "Score", "v": 10}},
        }
    }
    nodes, _missing, _available = board._node_glyphs(tree, {})
    assert nodes["Y-010"]["work"] == "cube" and nodes["Y-008"]["work"] == "lesson"
    assert "work" not in nodes["Y-001"]
