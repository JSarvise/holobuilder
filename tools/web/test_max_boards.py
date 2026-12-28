"""The boards a row ranked by the Max is served on: its activation nodes are chosen for the Max.

Where a shorter cooldown lands a member's windows matters differently when every ACTIVE fires, so
the frequency nodes the expectation wants are not always the Max's (`parallel_refine.refined_team`).
The row (`RefinePool.batch_board_levels`), its Multi Live split (`batch_split`) and its detail
(`row_detail.leaf_detail`) are one board.

Real dumps (skilltree, master, charts, catalogue); skips when they are absent."""

from __future__ import annotations

import dataclasses

import pytest

# two maxed teams whose Max the refinements by the expectation leave short: 4 of 5 members of the
# first keep every frequency node there and the Max wants fewer
TEAMS = {
    "m0342": (
        "card-00017-5-uniq-0077-00",
        "card-00016-5-uniq-0014-00",
        "card-00028-5-uniq-0121-00",
        "card-03003-5-uniq-0035-00",
        "card-06003-5-uniq-0091-00",
        "card-06005-5-uniq-0097-00",
    ),
    "m0365": (
        "card-00027-5-uniq-0092-00",
        "card-00028-5-uniq-0121-00",
        "card-00030-5-uniq-0089-00",
        "card-00031-5-uniq-0105-00",
        "card-06003-5-uniq-0091-00",
        "card-06005-5-uniq-0097-00",
    ),
}

# the team and songs of a rating on one setup
RATING_TEAM = (
    "card-00017-5-uniq-0077-00",
    "card-00028-5-uniq-0121-00",
    "card-00030-5-uniq-0089-00",
    "card-03003-5-uniq-0035-00",
    "card-06003-5-uniq-0091-00",
    "card-06005-5-uniq-0097-00",
)
RATING_SONGS = ("m0342", "m0365", "m0161", "m0020")


def _maxed(song: str, fever_weight: float = 0.0):
    import leaf_inputs
    from leaf_inputs import MissingInput

    from hbuilder.domain.team import Team

    try:
        built = leaf_inputs.leaf_inputs("maxed", "EXPERT", song)
    except (OSError, MissingInput, KeyError) as exc:
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    by_id, ids = built["by_id"], TEAMS[song]
    if any(c not in by_id for c in ids):
        pytest.skip("the catalogue lacks a test team's card")
    cfg = dataclasses.replace(built["ctx"].cfg, fever_weight=fever_weight)
    ctx = dataclasses.replace(built["ctx"], cfg=cfg, charts=(built["chart"],))
    team = Team(leader=by_id[ids[0]], members=tuple(by_id[m] for m in ids[1:]))
    return dict(built, ctx=ctx), team


@pytest.mark.parametrize("song", sorted(TEAMS))
@pytest.mark.parametrize("fever_weight", [0.0, 1.5])
def test_a_row_ranked_by_the_max_has_its_activation_nodes_chosen_for_it(compiled_kernels, song, fever_weight):
    """Each refined level is never below the Max of the board the expectation's refinement leaves,
    and the best of the three boards is above the best of those; the detail of the level and the
    Multi Live split are the same board."""
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    built, team = _maxed(song, fever_weight)
    with RefinePool(built["ctx"], workers=1) as pool:
        (levels,) = pool.batch_board_levels([team], 0, max_order=True)
        # the boards refined by the expectation, as a row ranked by it is served
        for_expected = pool.batch_both([team] * 2, [(0,)] * 2, [1, 2], [None] * 2)
        split = pool.batch_split([team] * 2, (0,), [1, 2], [None] * 2, max_order=True)
        separate = [pool.batch_score_and_ceiling([team], (0,), lv, True)[0] for lv in (False, True, 2)]
    assert list(levels) == separate
    for level, (e, top), (s_e, s_top, _solo) in zip((1, 2), levels[1:], split):
        assert (s_e, s_top) == (e, top)
        row = row_detail.leaf_detail(built, team, refine=level, panel=False, max_order=True)
        assert (row["song_est"], row["song_max"]) == (e, top)
        held = row_detail.leaf_detail(built, team, refine=level, panel=False)
        assert (held["song_est"], held["song_max"]) == for_expected[level - 1]
        assert top >= _max_of(built, team, held["board_state"], held["bench_slots"])
    best_before = max(
        levels[0][1],
        *(
            _max_of(built, team, d["board_state"], d["bench_slots"])
            for d in (row_detail.leaf_detail(built, team, refine=lv, panel=False) for lv in (1, 2))
        ),
    )
    assert max(top for _e, top in levels) > best_before


def _max_of(built, team, state, bench_slots) -> float:
    """The team's Max on a detail's board, as stated."""
    import row_detail

    from hbuilder.solver import common_board as cb
    from hbuilder.solver.parallel_refine import RefinePool

    members = tuple(m.id for m in team.members)
    board = row_detail.common_of(
        built["ctx"], {"team": state, "bench_slots": bench_slots or {}}, members, team.leader.id
    )
    with RefinePool(built["ctx"], workers=1) as pool:
        side = (pool._by_id, pool._tree_for, pool._budget_for)
        return cb.judge(built["ctx"], *side, (team.leader.id, members), board, "max")[0]


def test_the_compiled_refinement_scores_the_max_as_the_reference_does(compiled_kernels, monkeypatch):
    """`HB_NATIVE_REFINE` / `HB_REFINE_PREFIX` "check" raise when a trial board's compiled score is
    not the reference's, on the all-fire leaf too."""
    from hbuilder.solver.parallel_refine import RefinePool

    built, team = _maxed("m0365")
    got = []
    for mode in ("0", "check"):
        monkeypatch.setenv("HB_NATIVE_REFINE", mode)
        monkeypatch.setenv("HB_REFINE_PREFIX", mode)
        with RefinePool(built["ctx"], workers=1) as pool:
            got.append(pool.batch_board_levels([team], 0, max_order=True))
    assert got[0] == got[1]


def test_boards_as_they_are_have_one_level(compiled_kernels):
    """A stated board has nothing to refine: its three levels are the one score."""
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    built, team = _maxed("m0342")
    state = row_detail.leaf_detail(built, team, panel=False)["board_state"]
    ctx = dataclasses.replace(built["ctx"], board_state=state, board_state_slots=True, joint_connect=False)
    with RefinePool(ctx, workers=1) as pool:
        for max_order in (False, True):
            (levels,) = pool.batch_board_levels([team], 0, max_order=max_order)
            want = [pool.batch_score_and_ceiling([team], (0,), lv, max_order)[0] for lv in (False, True, 2)]
            assert list(levels) == want


def test_one_setup_for_a_rating_screens_its_counts_on_the_objective_asked(compiled_kernels, monkeypatch):
    """`RefinePool.batch_rating`: rated by the Max, the counts are screened on the Max (`common_counts`),
    whichever leaf the caller holds: said or left unsaid, the setup is one, and it is
    worth more than the one rated by the expectation. The screen itself is watched: the setup's worth
    alone does not tell which objective its counts were screened on."""
    import leaf_inputs

    from hbuilder.domain import song
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import objective as obj
    from hbuilder.solver.parallel_refine import RefinePool, new_plan_cache

    built, _team = _maxed("m0342")
    by_id, ids = built["by_id"], RATING_TEAM
    if any(c not in by_id for c in ids):
        pytest.skip("the catalogue lacks a test team's card")
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT"))
    charts = tuple(library.get(m, "EXPERT") for m in RATING_SONGS)
    if any(c is None for c in charts):
        pytest.skip("a test song has no chart here")
    ctx = dataclasses.replace(built["ctx"], charts=charts, board_per_chart=False)
    team = type(_team)(leader=by_id[ids[0]], members=tuple(by_id[m] for m in ids[1:]))
    screened: list[bool] = []
    screen_of = song.score_song_and_screen

    def watched(members, leader, chart, cfg, *rest, **kw):
        screened.append(bool(cfg.active_all_fire))
        return screen_of(members, leader, chart, cfg, *rest, **kw)

    # `common_counts` takes the screen from its module at each call
    monkeypatch.setattr(song, "score_song_and_screen", watched)

    def screens(solve, all_fire: bool):
        screened.clear()
        setup = solve()
        assert screened and set(screened) == {all_fire}
        return setup

    with RefinePool(ctx, workers=1) as pool:
        side = (by_id, pool._tree_for, pool._budget_for, team, new_plan_cache(ctx, by_id), {})
        plain = screens(lambda: cb.solve_rating(ctx, *side, True), True)
        (unsaid,) = screens(lambda: pool.batch_rating([team], {}, True), True)
        (by_max,) = screens(lambda: pool.batch_rating([team], {}, True, screen=obj.Objective.MAX), True)
        expected = screens(lambda: cb.solve_rating(ctx, *side, False), False)
    for said in (unsaid, by_max):
        assert (said.value, said.board, said.counts) == (plain.value, plain.board, plain.counts)
    assert sum(by_max.maxima) > sum(expected.maxima)
    # its figures are the Max and the expectation at the Max's order, as every setup's
    with RefinePool(ctx, workers=1) as pool:
        side = (pool._by_id, pool._tree_for, pool._budget_for)
        both = cb.judge(ctx, *side, (ids[0], ids[1:]), by_max.board, "max", both=True)
    assert both == list(zip(by_max.expected, by_max.maxima))


def test_a_rating_row_is_served_on_the_better_of_its_two_setups_after_both_are_dealt(monkeypatch):
    """`Engine._rating_deals` with the setups screened on the Max (`own`): the deal can lift the usual
    setup above the other one, so they are compared once both are dealt, and a row is never worth less
    than without them."""
    import materials_plan
    import ondemand

    from hbuilder.solver.common_board import CommonBoard, RatingSetup

    def setup(value, tag):
        return RatingSetup(CommonBoard.of({}, {}), (), value, (), (), {}, 1, 1, 0), tag

    def dispatch(_pool, tasks, _cancel, task):
        lifted = {"usual a": 14.0, "own c": 9.5}
        for index, _leader, _members, tag, *_rest in tasks:
            payload = {"team": {}, "bench_slots": {}, "counts": {}, "of": tag}
            yield index, (lifted[tag], (), (), {}, payload) if tag in lifted else None, None

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    cards = [type("Card", (), {"id": f"c{i}"})() for i in range(4)]
    a, b, c = (0, (1,)), (0, (2,)), (0, (3,))
    setups = {a: setup(10.0, "usual a"), b: setup(9.0, "usual b"), c: setup(8.0, "usual c")}
    own = {a: setup(11.0, "own a"), b: setup(12.0, "own b"), c: setup(8.0, "own c")}
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.pool = None
    engine._rating_deals(setups, [a, b, c], cards, cards, {}, True, 3, None, own)
    assert [setups[k][0].value for k in (a, b, c)] == [14.0, 12.0, 9.5]
    assert setups[b][1] == "own b" and setups[a][1]["of"] == "usual a" and setups[c][1]["of"] == "own c"


def test_a_cancel_while_the_connect_cards_are_dealt_ends_the_search(monkeypatch):
    """`Engine._rating_deals`: a cancelled `dispatch` just ends, so what was dealt until then is no
    answer: the search raises, and neither a result nor the next search's first teams come of it."""
    import threading

    import materials_plan
    import ondemand

    from hbuilder.solver.common_board import CommonBoard, RatingSetup

    cancel = threading.Event()

    def dispatch(_pool, _tasks, _cancel, task):
        cancel.set()
        yield from ()

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    card = type("Card", (), {"id": "c0", "member": "m0"})()
    setups = {(0, (0,)): (RatingSetup(CommonBoard.of({}, {}), (), 9.0, (), (), {}, 1, 1, 0), "own")}
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.pool = None
    with pytest.raises(ondemand.Cancelled):
        engine._rating_deals(setups, list(setups), [card], [card], {}, True, 1, cancel, {})


def test_a_deal_that_fails_leaves_the_row_and_is_named(monkeypatch):
    """`Engine._rating_deals`: the row keeps the deal it has, and the answer can say a better one was
    never looked at; a deal that only gains nothing says nothing."""
    import materials_plan
    import ondemand

    from hbuilder.solver.common_board import CommonBoard, RatingSetup

    def dispatch(_pool, tasks, _cancel, task):
        for index, *_rest in tasks:
            yield index, None, None if index else "RuntimeError: broken"

    monkeypatch.setattr(materials_plan, "dispatch", dispatch)
    cards = [type("Card", (), {"id": f"c{i}", "member": f"m{i}"})() for i in range(3)]
    a, b = (0, (1,)), (1, (2,))
    board = CommonBoard.of({}, {})
    setups = {k: (RatingSetup(board, (), v, (), (), {}, 1, 1, 0), "own") for k, v in ((a, 9.0), (b, 8.0))}
    engine = ondemand.Engine.__new__(ondemand.Engine)
    engine.pool = None
    failed: list = []
    engine._rating_deals(setups, [a, b], cards, cards, {}, True, 2, None, {}, None, failed)
    assert failed == ["m0: RuntimeError: broken"] and [setups[k][1] for k in (a, b)] == ["own", "own"]


@pytest.mark.parametrize("song", sorted(TEAMS))
def test_a_low_level_player_is_not_given_nodes_the_level_locks(compiled_kernels, song):
    """The frequency nodes ask for player level 15: below it, the list's refinement buys none of
    them, as its detail does not, and both are one score."""
    import row_detail

    from hbuilder.solver.parallel_refine import RefinePool

    built, team = _maxed(song)
    ctx = built["ctx"]
    account = dataclasses.replace(ctx.cfg.account, level=14)
    built = dict(built, ctx=dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, account=account)))
    with RefinePool(built["ctx"], workers=1) as pool:
        for by_max in (False, True):
            for level in (1, 2):
                ((e, top),) = pool.batch_score_and_ceiling([team], (0,), level, by_max)
                row = row_detail.leaf_detail(built, team, refine=level, panel=False, max_order=by_max)
                assert (row["song_est"], row["song_max"]) == (e, top)
                assert not any(
                    {"B-013", "B-020", "B-031"} & set(b["nodes"]) for b in row["board_state"].values()
                )
