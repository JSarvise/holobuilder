"""The native refinement (`HB_NATIVE_REFINE`, the board score batch per refined board) with a
PASSIVE Activation Rate UP tied at its cut: each refined board is scored as the exact scorer
scores it, whichever order wins on it, so two Luna 0121 teams rank on m0342 EXPERT as the
Python refinement ranks them.

    python -m pytest tools/web/test_rider_tie_refine.py
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DUMPS = REPO / "tools/recon/proxy/dumps"

# the first ranks above the second by the Python refinement; a batch that kept the rates of
# the template's best order scored it below
TEAMS = (
    (
        "card-03006-5-uniq-0038-00",
        (
            "card-00012-5-uniq-0012-00",
            "card-00019-5-uniq-0016-00",
            "card-00028-5-uniq-0121-00",
            "card-00031-5-uniq-0025-00",
            "card-06003-5-uniq-0091-00",
        ),
    ),
    (
        "card-04002-5-uniq-0043-00",
        (
            "card-00028-5-uniq-0121-00",
            "card-03003-5-uniq-0115-00",
            "card-03005-5-uniq-0037-00",
            "card-04003-5-uniq-0122-00",
            "card-06003-5-uniq-0091-00",
        ),
    ),
)


@pytest.mark.skipif(not (DUMPS / "charts_all.json").exists(), reason="dumps/ is gitignored")
def test_two_tied_luna_teams_rank_alike_natively_and_in_python(monkeypatch):
    import leaf_inputs
    from hbweb import router

    from hbuilder.solver import parallel_refine as pr

    router._enable_kernels()
    built = leaf_inputs.leaf_inputs("maxed", "EXPERT", song="m0342")
    by_id = {c.id: c for c in built["ctx"].cards}
    if any(c not in by_id for leader, members in TEAMS for c in (leader, *members)):
        pytest.skip("the catalogue lacks a card of the test teams")
    import refine_batch

    answered = []
    plain = refine_batch.RefineScores.score

    def spy(self, model):
        got = plain(self, model)
        answered.append(got is not None)
        return got

    monkeypatch.setattr(refine_batch.RefineScores, "score", spy)
    pr._init_worker(built["ctx"])
    values: dict = {}
    for mode in ("check", "0"):
        monkeypatch.setenv("HB_NATIVE_REFINE", mode)  # "check" raises where native and Python differ
        values[mode] = []
        for leader, members in TEAMS:
            answered.clear()
            values[mode].append(pr._task((0, (leader, members, (0,), 2, "both")))[1])
            if mode == "check":
                # the native refinement scored boards (the rest leave the template), so the check compared it
                assert any(answered)
    assert values["check"] == values["0"]
    (first, _), (second, _) = values["0"]
    assert first > second
