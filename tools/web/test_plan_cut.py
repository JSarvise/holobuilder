"""The figures of each mode's cut (`plan_cut`): how many of a search's teams get their boards planned."""

import plan_cut
import pytest
from plan_cut import Cut


@pytest.mark.parametrize(
    ("cut", "figures"),
    [
        ("SEARCHED", Cut(24, singers=4)),
        ("BESIDE_SCREENED", Cut(24, 0.003, 20)),
        ("BESIDE_SEARCHED", Cut(6)),
        ("SEARCH_HEAD", Cut(20, singers=8)),
        ("GENERAL", Cut(36)),
        ("SCREENED", Cut(0, 0.005, 12)),
        ("SCREENED_MORE", Cut(12)),
        ("PROVISIONAL", Cut(0, 0.02, None)),
        ("SECOND", Cut(5, 0.005, 7)),
        ("COUNTED", Cut(0, 0.015, 32)),
        ("COUNTED_ROWS", Cut(0, 0.03, None)),
    ],
)
def test_a_modes_cut_is_the_measured_one(cut, figures):
    """Another number plans other teams, so it changes answers: it goes with its measure, beside the cut."""
    assert getattr(plan_cut, cut) == figures


def test_in_general_plans_its_best_thirty_six():
    assert plan_cut.GENERAL.pick([float(-k) for k in range(100)]) == list(range(36))
