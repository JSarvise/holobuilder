"""The searches on the boards as they are (`held_boards.py`): what the tables say of a team against its
exact score, the teams they propose under each filter, and the search that answers without them.

Real dumps (catalogue, skill trees, charts, the account's cards and boards); skips when they are absent."""

from __future__ import annotations

import dataclasses
import json
import random
from pathlib import Path

import numpy as np
import ondemand  # it puts the recon side's modules on the path of the ones below
import pytest
from ondemand import Filters

# isort: split
import held_boards
import joint_search
import team_expected
import team_screen

from hbuilder.domain.team import Team

REPO = Path(__file__).resolve().parents[2]
SONG = "m0001"


def _engine(play=("mobile", False, 0.0), **assumed):
    from leaf_inputs import MissingInput

    if not (REPO / "data" / "owned.json").is_file():
        pytest.skip("needs the account's cards (data/owned.json, gitignored)")
    boards = assumed.pop("fixed_boards", None)
    try:
        return ondemand.Engine(
            "account",
            "EXPERT",
            workers=2,
            assumptions=ondemand.Assumptions(**assumed),
            fixed_boards=boards,
            play=play,
        ).acquire()
    except (OSError, MissingInput, KeyError) as exc:
        pytest.skip(f"the real inputs are not available here: {exc!r}")


@pytest.fixture(scope="module")
def engine(compiled_kernels):
    eng = _engine()
    yield eng
    eng.release()


def _moved() -> str:
    """The account's boards with the sockets of half of them emptied."""
    path = REPO / "tools/recon/proxy/dumps/board_state.json"
    if not path.is_file():
        pytest.skip("needs the account's boards")
    state = json.loads(path.read_text("utf-8"))
    for c in sorted(state)[::2]:
        state[c] = {**state[c], "slots": {}}
    return json.dumps(state)


def _off(eng, *, by_max: bool, charts=(0,), teams: int = 80) -> np.ndarray:
    """How far the tables are from the exact score of drawn teams, as a share of it."""
    reps, rng, some = eng.reps, random.Random(5), []
    while len(some) < teams:
        m = tuple(sorted(rng.sample(range(len(reps)), 5)))
        if len({reps[i].member for i in m}) == 5:
            some.append((rng.randrange(len(reps)), m, (0,) * 5))
    tables = held_boards.HeldTables(eng.pool.ctx, reps)
    each = [team_screen.ChartTables(tables, eng.charts[k], range(len(reps))) for k in charts]
    if (stage := held_boards.formation(eng.pool.ctx, reps)) is not None:
        each[0].world.plus, each[0].world.live = stage[0], each[0]._array(stage[1])
    for k, one in zip(charts, each):
        if not by_max:
            team_expected.chances(one, eng.charts[k])
    got = team_screen.kernel.evaluate(each[0].beside(each[1:]).world, some)[0]
    exact = eng.pool.batch_score(
        [Team(leader=reps[i], members=tuple(reps[j] for j in m)) for i, m, _level in some],
        chart_indices=charts,
        ceiling=by_max,
        max_order=by_max,
    )
    return np.array(got) / np.array(exact, float) - 1


@pytest.mark.parametrize("by_max", [True, False])
@pytest.mark.parametrize("charts", [(0,), (0, 7, 40)])
def test_a_team_is_worth_its_exact_score_but_for_a_little(engine, by_max, charts):
    off = _off(engine, by_max=by_max, charts=charts)
    assert abs(off.mean()) < 5e-4 and off.std() < 1e-3 and abs(off).max() < 6e-3


@pytest.mark.parametrize("assumed", ["bloom", "boards"])
def test_the_tables_read_the_boards_of_the_request(compiled_kernels, assumed):
    eng = _engine(**({"bloom": 5} if assumed == "bloom" else {"fixed_boards": _moved()}))
    try:
        off = _off(eng, by_max=True)
    finally:
        eng.release()
    assert abs(off.mean()) < 5e-4 and off.std() < 1e-3


@pytest.mark.parametrize("by_max", [True, False])
def test_a_stage_pays_each_member_of_its_formation(compiled_kernels, by_max):
    named = [f"chr-{n:05d}" for n in range(1, 20)]
    eng = _engine(ondemand.parse_play({"platform": "mobile", "formation": {"permil": 100, "chr_ids": named}}))
    try:
        off = _off(eng, by_max=by_max)
    finally:
        eng.release()
    assert abs(off.mean()) < 5e-4 and off.std() < 1e-3


@pytest.mark.parametrize("objective", ["expected", "max"])
def test_the_rows_are_the_ones_the_whole_search_serves_or_better(engine, monkeypatch, objective):
    few = Filters(members_five_star=True)

    def rows() -> tuple[list, dict]:
        engine.hints.clear()
        monkeypatch.setattr(engine.served, "beside", lambda *_a: [])
        got = engine.search(SONG, few, objective=objective)
        figure = "song_max" if objective == "max" else "best"
        return [r[figure] for r in got["ranking"][:20]], got

    quick, got = rows()
    monkeypatch.setattr(held_boards, "proposed", lambda *_a, **_k: None)
    whole, before = rows()
    assert all(a >= b * (1 - 1e-9) for a, b in zip(quick, whole, strict=True))
    assert got["exact_evals"] < before["exact_evals"] / 10


def test_every_filter_reaches_the_teams_proposed(engine):
    pool, usable = ondemand.candidates(engine.reps, Filters())

    def teams(leaders=usable, **kw):
        got = held_boards.proposed(engine.pool.ctx, (0,), pool, leaders, by_max=True, **kw)
        for li, s in got or ():
            assert len({pool[i].member for i in s}) == 5 and s == tuple(sorted(s)) and 0 <= li < len(leaders)
        return got

    free = teams()
    assert len(set(free)) == len(free) >= held_boards.HeldTables.room
    seen = {i for _li, s in free for i in s}
    need = next(i for i in range(len(pool)) if i not in seen)
    assert all(need in s for _li, s in teams(require=(need,)))
    lead = [usable[free[0][0]]]
    assert {li for li, _s in teams(lead)} == {0}
    assert all(lead[0].member != pool[i].member for _li, s in teams(lead, apart=True) for i in s)
    assert teams(require=free[0][1]) is None  # the whole team named: nothing to propose


def _passed(eng, *, by_max: bool, charts=(0,), draw=None) -> float:
    """How far a team proposed is above one proposed before it by the exact score, as a share of it, at
    the most. `draw`: the chance of the first chart in the leaf's draw, the others sharing the rest."""
    ctx, shares = eng.pool.ctx, [1.0 / len(charts)] * len(charts)
    if draw is not None:
        ctx = dataclasses.replace(ctx, chart_draw=(draw, (True, *[False] * (len(ctx.charts) - 1))))
        shares = [draw, *[(1 - draw) / (len(charts) - 1)] * (len(charts) - 1)]
    pool, leaders = ondemand.candidates(eng.reps, Filters())
    found = held_boards.proposed(ctx, charts, pool, leaders, by_max=by_max, threads=2)
    teams = [Team(leader=leaders[li], members=tuple(pool[i] for i in s)) for li, s in found]
    each = [eng.pool.batch_score(teams, chart_indices=[k], ceiling=by_max, max_order=by_max) for k in charts]
    exact = np.array(shares) @ np.array(each, float)
    return float((exact[1:] / np.minimum.accumulate(exact)[:-1]).max() - 1)


# the tables are within 0.6 % of the exact score at the worst team: two teams they misplace, within twice that
MISPLACED = 0.012


@pytest.mark.parametrize("by_max", [True, False])
def test_the_teams_proposed_come_by_the_score_asked_for(engine, by_max):
    assert _passed(engine, by_max=by_max) < MISPLACED


@pytest.mark.parametrize("draw", [0.95, 0.05])
def test_the_teams_proposed_for_a_draw_come_by_its_own_mean(engine, draw):
    """Each chart counts by its chance in the draw, not all the same."""
    assert _passed(engine, by_max=True, charts=(0, 7, 40), draw=draw) < MISPLACED


def test_the_teams_proposed_for_a_stage_count_its_formation(compiled_kernels):
    named = [f"chr-{n:05d}" for n in range(1, 20)]
    eng = _engine(ondemand.parse_play({"platform": "mobile", "formation": {"permil": 100, "chr_ids": named}}))
    try:
        assert _passed(eng, by_max=True) < MISPLACED
    finally:
        eng.release()


def test_every_team_handed_over_is_valued_whatever_the_blocks(monkeypatch):
    """The last block of teams too, which is not a whole one."""
    monkeypatch.setattr(team_screen.kernel, "evaluate", lambda _world, rows: (list(rows), None))
    for many in (1, team_screen.VALUED, 2 * team_screen.VALUED + 3):
        with team_screen._Threads(2, None) as at_once:
            assert at_once.values(None, range(many)) == list(range(many))


def test_what_the_tables_do_not_read_is_left_to_the_search(engine, monkeypatch, capsys):
    ctx, reps = engine.pool.ctx, engine.reps
    assert held_boards.reads(ctx, reps)
    stage = dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, formation=(100, ("chr-00001",))))
    points = 1.0, [0.0] * len(reps)
    assert held_boards.proposed(stage, (0,), reps, reps, by_max=True, points=points) is None
    for other in (
        dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, fever_weight=0.25)),
        dataclasses.replace(ctx, board_state=None),
    ):
        assert not held_boards.reads(other, reps)
        assert held_boards.proposed(other, (0,), reps, reps, by_max=True) is None

    def broken(*_a, **_k):
        raise RuntimeError("no kernel")

    monkeypatch.setattr(team_screen, "propose_led", broken)
    assert held_boards.proposed(ctx, (0,), reps, reps, by_max=True) is None
    assert "no kernel" in capsys.readouterr().err


def test_a_search_scores_the_teams_proposed_and_its_seeds():
    asked = []

    def score(pairs):
        asked.append(pairs)
        return [float(li + sum(s)) for li, s in pairs]

    a, b, c = (1, (0, 1, 2, 3, 4)), (0, (1, 2, 3, 4, 5)), (0, (0, 1, 2, 3, 5))
    got = joint_search.search([], [], score, seeds=[c], given=lambda: [a, b, a])
    assert asked == [[c, b, a]]
    assert got["ranking"] == [(15.0, *b), (11.0, *c), (11.0, *a)]
    assert got["stats"]["exact_evals"] == 3
