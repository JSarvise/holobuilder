"""The board score batch with a PASSIVE Activation Rate UP tied at its cut: the order that
wins, and so who gets the rate, moves with the board, and the batch must follow it.

Luna 0121 with four Cute on m0342 EXPERT, every board at S-001 and then two boards that
favour different orders (A: a node on one member, B: a long branch on Luna's board). The
batch answers the exact scorer's number on each (`SCORE_BATCH = "check"`), so B ranks above A
as the 120 orders rank them.

    python -m pytest tools/refresh/test_tree_optimise_rider_tie.py
"""

from __future__ import annotations

import sys

import pytest
import tree_optimise as to

from hbuilder import paths

LEADER = "card-00031-5-uniq-0105-00"
MEMBERS = (
    "card-00022-5-uniq-0063-00",
    "card-00026-5-uniq-0021-00",
    "card-00028-5-uniq-0121-00",
    "card-00031-5-uniq-0025-00",
    "card-04010-5-uniq-0049-00",
)
BRANCH = [
    "B-001",
    "B-002",
    "B-005",
    "B-006",
    "B-007",
    "B-008",
    "S-003",
    "B-009",
    "B-010",
    "B-011",
    "B-012",
    "B-013",
]


def _state(extra: dict[str, list[str]]) -> dict:
    return {
        "chr-" + cid[5:10]: {"nodes": ["S-001", *extra.get("chr-" + cid[5:10], ())], "slots": {}}
        for cid in MEMBERS
    }


def test_the_batch_follows_the_rate_to_the_order_each_board_favours(monkeypatch):
    for name in ("charts_all.json", "skilltree.json", "card_caps.json"):
        if not (paths.DUMPS / name).exists():
            pytest.skip(f"needs dumps/{name}")
    kernel = str(paths.WEB_DIR / "kernel")
    if kernel not in sys.path:
        sys.path.insert(0, kernel)
    pytest.importorskip("score_batch")
    oracle = to.Oracle(
        pool_size=1, scenario="full-collection-maxed", song="m0342", uptime_model="finite", quiet=True
    )
    if any(c not in oracle._by_id for c in (LEADER, *MEMBERS)):
        pytest.skip("the catalogue lacks a card of the test team")
    monkeypatch.setattr(to, "SCORE_BATCH", "check")  # raises where the batch and the scorer differ
    answered = []
    plain = oracle._score_team_batch

    def spy(*args):
        got = plain(*args)
        answered.append(got is not None)
        return got

    monkeypatch.setattr(oracle, "_score_team_batch", spy)
    root = oracle.score_team(LEADER, MEMBERS, _state({}))
    a = oracle.score_team(LEADER, MEMBERS, _state({"chr-00022": ["B-001"]}))
    b = oracle.score_team(LEADER, MEMBERS, _state({"chr-00028": BRANCH}))
    assert answered == [True, True, True]  # the batch scored every board, so the check compared it
    assert b > a > root
