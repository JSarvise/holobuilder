"""Check exact chart selection, LRU eviction and physical board ownership."""

from __future__ import annotations

import json
import pickle
import sys
from pathlib import Path

from hbuilder.domain.board import BoardDigest, BoardEffect, BoardNode, CharacterBoard
from hbuilder.domain.board_plan import AssembledPlan, PlanCache
from hbuilder.domain.chart_storage import ChartRows, WorkerCharts
from hbuilder.domain.song_chart import charts_from_mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oracle_storage import BoardMemo  # noqa: E402


def test_chart_index_uses_the_reference_parser_for_both_difficulties(tmp_path):
    rows = {
        f"m/{d}": {
            "music_id": "m",
            "difficulty": d,
            "difficulty_level": 10,
            "live_score_coefficient_permil": 1000,
            "special_cues": [1, 2, 3, 4, 5],
            "notes": [[0, 1000], [2, 1300, 1]],
        }
        for d in ("HARD", "EXPERT")
    }
    data = {"other": [{"quotes": ' "} [ '}, 2], "charts": rows}
    path = tmp_path / "charts.json"
    path.write_text(json.dumps(data, indent=2))
    index = ChartRows(path)
    charts = list(charts_from_mapping(data).charts.values())
    wire = pickle.loads(pickle.dumps(WorkerCharts(charts)))
    assert wire[::-1] == tuple(reversed(charts))
    assert wire[0].notes == charts[0].notes
    for difficulty in ("HARD", "expert", "EASY"):
        assert index.get("m", difficulty) == charts_from_mapping(data).get("m", difficulty)


def test_memo_eviction_leaves_live_boards_valid_and_complete_keys_distinct():
    rows = [{"node": "R-001", "effects": [], "connect_multiplier": 1.0}]
    key = ("character", ("R-001", "S-001"), (("S-001", "card-a"),))
    memo = BoardMemo()
    packed = memo.encode(key, rows)
    board, digest = memo.assemble("A", packed)
    memo.budget = memo.used
    other = (key[0], tuple(reversed(key[1])), (("S-001", "card-b"),))
    assert memo.get(other) is None
    memo.encode(other, rows)
    assert memo.used <= memo.budget
    assert memo.get(key) is None and memo.get(other) == packed
    assert board == CharacterBoard("A", (BoardNode("R-001", (), 1.0),))
    assert digest.board is board
    assert memo.encode(key, []) == b""


def test_two_plans_share_the_same_physical_board():
    eff = BoardEffect(family="f", kind="stat", scope="account", stat="all", value=4.0)
    cache = PlanCache((), 1, 1)
    asm = AssembledPlan((("R-001", eff),), "", (), ())
    _, digest = cache.team_board(("first",), "A", asm, {})
    assert isinstance(digest, BoardDigest)
    assert cache.team_board(("second",), "A", asm, {"unused": 1.8, "R-001": 1.0})[1] is digest
    assert cache.team_board(("second",), "A", asm, {"R-001": 1.8})[1] is not digest
    other = PlanCache((), 2, 2)
    other.share_mounts(cache)
    board, local = other.team_board((), "A", asm, {})
    assert board is digest.board and local is not digest
