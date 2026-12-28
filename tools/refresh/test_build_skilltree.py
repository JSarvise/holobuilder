"""`skilltree.json` is the game's master and nothing else: the desktop app syncs it from the
publisher, so an account's boards in it would reach every user. Boards are `board_state.json`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_skilltree as bs  # noqa: E402


def test_the_tree_carries_no_account_board(tmp_path, monkeypatch):
    (tmp_path / "board_state.json").write_text(
        json.dumps({"chr-00014": {"nodes": ["S-001", "B-001"], "slots": {"S-001": "card-x"}}}),
        encoding="utf-8",
    )
    out = tmp_path / "skilltree.json"
    monkeypatch.setattr(bs, "DUMPS", str(tmp_path))
    monkeypatch.setattr(bs, "OUT", str(out))
    # a build that still read the capture would find this one
    monkeypatch.setattr(bs, "BOARD", str(tmp_path / "board_state.json"), raising=False)
    monkeypatch.setattr(bs.mc, "rows", lambda table, sql=None, index=None: [])

    bs.main()

    document = json.loads(out.read_text(encoding="utf-8"))
    assert set(document) == {
        "branches",
        "nodes",
        "models",
        "members",
        "extents",
        "connect",
        "card_connect",
    }
    assert "chr-00014" not in out.read_text(encoding="utf-8")
