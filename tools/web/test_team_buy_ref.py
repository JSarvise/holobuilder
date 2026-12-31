"""The arms of a real team, as a purchase from tables reads them, against the reference of
`tests/support/teambuy_ref.py`: every board's green list and tables under the plan's cards, and what each board
is worth at one set of prices.

Real data (the account's cards, boards and wallet, the charts); skipped without it. Read-only."""

from __future__ import annotations

import math

import numpy as np
import pytest
from test_joint_plan_account import SOLO, planned  # noqa: F401 - a fixture

from tests.support import teambuy_ref as ref


@pytest.fixture
def made(monkeypatch):
    """What each arm of the kernel was made from, by its handle."""
    import team_buy
    import teambuy as tb

    monkeypatch.setattr(team_buy, "_KEPT", [None, None])  # arms made before are not known here
    found: dict = {}
    start = tb.Sweep.__init__

    def sweep(self, first, prev, last):
        start(self, first, prev, last)
        self.before = [list(map(int, prev[first[i] : first[i + 1]])) for i in range(len(last))]

    monkeypatch.setattr(tb.Sweep, "__init__", sweep)
    for kind in (tb.Arm, tb.Green):
        make = kind.__init__

        def init(self, *given, make=make):
            make(self, *given)
            found[self.handle] = self, [x if isinstance(x, int | tb.Sweep) else np.array(x) for x in given]

        monkeypatch.setattr(kind, "__init__", init)
    more = tb.Arm.more

    def second(self, *rows):
        more(self, *rows)
        self.second = [np.array(x) for x in rows]

    monkeypatch.setattr(tb.Arm, "more", second)
    return found


def _bare(row: np.ndarray) -> np.ndarray:
    """An amount per node without the root's, which nobody reads."""
    return np.concatenate([[0], np.asarray(row)[1:]])


def test_the_arms_of_a_real_team(planned, made, monkeypatch):  # noqa: F811
    import teambuy as tb

    from tests.support import teambuy_pieces as pieces

    buy, seen = tb.buy, []

    def watched(team, power, counts):
        plan = buy(team, power, counts)
        if plan is None or seen:
            return plan
        prices = pieces.Prices(60.0, 1.0, plan.power, team.cap / 2)
        weight, singers = ref.UNIT / prices.power, sum(bool(team.b[b].arm[1]) for b in range(team.nb))
        for b in range(team.nb):
            board, root = team.b[b], plan.cls[b][0]
            green, (sweep, top, points, units, base, rows, mark, must) = made[board.green]
            given = [_bare(x) for x in (points, units)]
            worth = ref.node_worth(_bare(base), _bare(rows[root]), 0 * base)
            want = ref.green_list(ref.green_best(sweep.before, top, *given, worth, _bare(mark), must))
            got = pieces.green_list(green, root)
            assert [(x.mark, x.points, x.units, x.value) for x in want] == list(
                zip(
                    got.held.tolist(),
                    got.points.tolist(),
                    got.units.tolist(),
                    got.value.tolist(),
                    strict=True,
                )
            ), b
            curves = []
            for j in range(3):
                if not board.arm[j]:
                    continue
                arm, (sweep, top, socket, points, counts, base, rows, own, must) = made[board.arm[j]]
                c = plan.cls[b][j + 1]
                worth = ref.node_worth(_bare(base), _bare(rows[root]), _bare(own[c]))
                adds = np.abs(own[c])
                if (more := getattr(arm, "second", None)) is not None:
                    pieces.arm_table(arm, root, c, 0, 0.0)  # its power alone
                    adds = adds + np.abs(more[2][c])
                asked = ref.must_with_socket(must, socket, adds)
                table = ref.arm_table(sweep.before, top, _bare(points), _bare(counts), worth, asked)
                for k, want_row in enumerate(table):
                    row, _second = pieces.arm_table(arm, root, c, k)
                    assert (np.where(row < ref.NO / 2, ref.NO, row) == want_row).all(), (b, j, k)
                curve = table[plan.k[b] if j == 0 else 0].astype(float)
                there = curve > float(ref.NO) / 2
                if j != 1:
                    curve = curve * weight
                elif singers == 1:
                    curve = ref.UNIT * np.log1p(np.minimum(curve, team.cap), where=there, out=0 * curve)
                else:
                    curve = curve * ref.UNIT / (1 + prices.bonus)
                curve = np.concatenate([curve, np.full(max(0, board.budget - top), curve[-1])])
                there = np.concatenate([there, np.full(max(0, board.budget - top), there[-1])])
                curves.append(np.where(there, curve, -math.inf))
            best = ref.worth_from_tables(want, curves, board.budget, weight, prices.unit)
            worth_at = pieces.board_worth(team, b, plan.cls[b], plan.k[: team.nb], prices)
            assert worth_at == pytest.approx(best, rel=2e-6, abs=0.05), b
            seen.append(b)
        return plan

    monkeypatch.setattr(tb, "buy", watched)
    got = planned(SOLO, "tables", objective="max")
    assert got.again == got.score and len(seen) > 30
