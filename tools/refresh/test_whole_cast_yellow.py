"""A song of the whole cast (no credited singer) is paid by every board's `all` yellows, up to the
song's 100 permil: the plan within the materials buys them, whichever planner answers it, for the
expectation and for the Max.

The terms and both planners are checked on made-up boards; the whole plan of a real song on the
account, which SKIPS when it is absent. Read-only."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for _p in (HERE, REPO / "src", REPO / "tools" / "web" / "kernel"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import board_plan_fast as fast  # noqa: E402
import board_plan_solver as bps  # noqa: E402
import tree_optimise as to  # noqa: E402
from test_board_plan_fast import _plan  # noqa: E402

ROOT = to.ROOT


def _yellow(permil: int, scope: str) -> dict:
    return {
        "e": {"t": f"x_by_music_singer_type-{permil}-skill_tree_effect_passive_trigger-{scope}", "tr": scope}
    }


NODES = {
    "Y-1": _yellow(1, "all"),
    "Y-2": _yellow(5, "all"),
    "Y-3": _yellow(5, "solo"),
    "Y-4": _yellow(10, "group"),
}
BOARDS = [f"chr-{k:02d}" for k in range(1, 31)]
GRAPHS = {c: {ROOT: ["Y-1", "Y-3", "Y-4"], "Y-1": ["Y-2"], "Y-2": [], "Y-3": [], "Y-4": []} for c in BOARDS}


class _Oracle:
    """A team whose score is 1,000,000 x (1 + the song bonus of `singers` at `singer_type`)."""

    scenario = "full-collection-maxed"
    skilltree = {"nodes": NODES}

    def __init__(self, singers=(), singer_type=""):
        self._chart = SimpleNamespace(singers=tuple(singers), singer_type=singer_type)

    def state_from(self, nodes):
        return nodes

    def score_team(self, _leader, _members, state):
        scope = self._chart.singer_type or "all"
        permil = sum(
            {"Y-1": 1, "Y-2": 5, "Y-3": 5, "Y-4": 10}[n]
            for c, held in state.items()
            if not self._chart.singers or c in self._chart.singers
            for n in held
            if n != ROOT and NODES[n]["e"]["tr"] == scope
        )
        return 1_000_000.0 * (1 + min(permil, bps.SONG_YELLOW_CAP) / 1000)


def _terms(oracle):
    return bps._yellow_terms(oracle, "card-00001", ["card-00002"], BOARDS, {}, GRAPHS)


def test_every_board_pays_a_song_of_the_whole_cast():
    term = _terms(_Oracle())
    assert term["amounts"] == {(c, n): v for c in BOARDS for n, v in (("Y-1", 1.0), ("Y-2", 5.0))}
    assert term["slope"] == pytest.approx(1000.0)


def test_a_song_with_a_cast_is_paid_by_its_singers_at_its_type_only():
    solo = _terms(_Oracle(["chr-03"], "solo"))
    assert solo["amounts"] == {("chr-03", "Y-3"): 5.0}
    group = _terms(_Oracle(["chr-03", "chr-04"], "group"))
    assert group["amounts"] == {("chr-03", "Y-4"): 10.0, ("chr-04", "Y-4"): 10.0}
    # singers unknown on a solo or group song: nobody's yellow is counted, and no board's `all`
    assert bps._yellow_amounts(_Oracle(), (), "solo", BOARDS, GRAPHS) == {}


@pytest.mark.parametrize("planner", ["milp", "python", "core"])
def test_both_planners_fill_the_song_s_bonus_and_stop_at_its_cap(planner, monkeypatch):
    """30 boards of 6 permil: 17 fill the 100, and the other 13 buy nothing. A board pays with two
    points, off the team or on it."""
    plan = _plan(
        GRAPHS, {}, dict.fromkeys(BOARDS, 2), {n: {"points": 1} for n in NODES}, {c: [] for c in BOARDS}
    )
    plan.song_mode = True
    plan.yellow_list = [_terms(_Oracle())]
    plan.yellow_keys = set(plan.yellow_list[0]["amounts"])
    plan.should_stop, plan.fast, plan.clock = None, planner != "milp", {}
    if planner == "milp":
        plan.hs = pytest.importorskip("highspy")
        monkeypatch.setattr(bps, "_BLOCKS", {})
        plan.stamp = ("whole-cast",)
    elif planner == "core":
        planfast = pytest.importorskip("planfast")
        try:
            planfast.load()
        except RuntimeError:
            pytest.skip("the compiled core is not on this machine")
        monkeypatch.setattr(fast, "NATIVE", "check")
    else:
        monkeypatch.setattr(fast, "NATIVE", "")
    board = bps._solve_milp(plan)
    permil = sum({"Y-1": 1, "Y-2": 5}.get(n, 0) for b in board.values() for n in b["nodes"])
    assert bps.SONG_YELLOW_CAP <= permil <= bps.SONG_YELLOW_CAP + 5
    assert not {n for b in board.values() for n in b["nodes"]} & {"Y-3", "Y-4"}
    assert planner != "core" or plan.clock.get("fast_native") == 1


TEAM = (
    "card-00019-5-uniq-0108-00",
    "card-00002-5-uniq-0104-00",
    "card-00019-5-uniq-0108-00",
    "card-00031-5-uniq-0105-00",
    "card-03005-5-uniq-0037-00",
    "card-03006-5-uniq-0038-00",
)


@pytest.mark.parametrize("objective", ["expected", "max"])
@pytest.mark.parametrize("song", ["m0001", "m0136", "m0300"])
def test_the_account_s_plan_of_a_whole_cast_song_fills_its_bonus(song, objective, monkeypatch):
    """The plan against the one made with no term for the song bonus, both scored exactly (the
    planner's first candidate without its search of the cooldown counts: every candidate has
    the term)."""
    pytest.importorskip("highspy")
    for name in ("board_state.json", "charts.json"):
        if not (to.DUMPS / name).exists():
            pytest.skip("dumps/ not on this checkout")

    def solve():
        return bps.solve_team_board(
            scenario="account",
            song=song,
            pool=1,
            for_team=list(TEAM),
            develop_bench=True,
            objective=objective,
            act_search=False,
            candidates="first",
        )

    with_term = solve()
    monkeypatch.setattr(bps, "_yellow_terms", lambda *a: None)
    without = solve()
    assert with_term and without
    oracle = to.Oracle(pool_size=1, song=song, scenario="account", quiet=True, objective=objective)
    owned = {c: {"nodes": sorted(v)} for c, v in to._owned_nodes().items()}

    def judge(plan):
        state = oracle.state_from({c: v["nodes"] for c, v in {**owned, **plan}.items()})
        return oracle.score_team(TEAM[0], TEAM[1:], state)

    permil = sum(
        {"Y-004": 1, "Y-018": 1, "Y-022": 5}.get(n, 0)
        for v in {**owned, **with_term}.values()
        for n in v["nodes"]
    )
    assert permil >= 90
    assert judge(with_term) > 1.04 * judge(without)
