"""An In general row song by song (`song_table`), on the four kinds of boards it is served on --
every card maxed, the account with unlimited materials, planned within its own, its boards as they
are -- by the expectation and by the Max:

* a row's table is what its own `/api/row-detail` gives for each song, asked as the page asks it,
  float by float, so the averages are the means of the details;
* the same table comes back from the row's charts (`average`: what a `.hbteam` states and a replay
  compares), and the two averages are read at one slot order, the objective's;
* on one team the setup made for the Max has an average Max at least as high as the setup made for
  the expectation, and that one an average expectation at least as high.

Six real songs of every kind of cast; SKIPS without the gitignored dumps. Read-only
(test_no_writes.py)."""

from __future__ import annotations

import dataclasses
import itertools

import pytest
from hbweb import search as routes  # first: it puts the web's modules on the path

TEAM = (
    "card-00002-5-uniq-0104-00",
    (
        "card-00002-5-uniq-0104-00",
        "card-00019-5-uniq-0108-00",
        "card-00031-5-uniq-0105-00",
        "card-00034-5-uniq-0027-00",
        "card-03006-5-uniq-0038-00",
    ),
)
LEVERS = {"level": "account", "bloom": "account", "sp_training": "account", "branches": "GBRY"}
BASES = {
    "maxed": None,
    "infinite": {**LEVERS, "boards": "plan", "infinite": True},
    "wallet": {**LEVERS, "boards": "plan"},
    "as_is": {**LEVERS, "boards": "as_is"},
}
OBJECTIVES = ("expected", "max")


def _wallet_row(helper, assumptions, ctx, objective: str) -> dict:
    """The team's row on planned boards, as `Engine._general_within_materials` makes it: one purchase
    and one setup for every song (`pool_and_score`'s `common_board.payload`)."""
    import materials_plan as mp

    opts = mp.judged_opts(assumptions.plan_opts(objective), assumptions, "EXPERT", ctx)
    side = (helper._by_id, helper._tree_for, helper._budget_for)
    _k, mean, common, why, _none = mp.pool_and_score((0, *TEAM, opts, None), (ctx, *side, None))
    if why and "cannot fund" in why:
        pytest.skip("the wallet funds no plan for the test team")
    assert mean is not None, why
    return common


def _charts(library):
    """Six songs: of the whole cast, a group and a solo one a holomem of the team sings, the first
    group and solo ones without her, and the next song of the list."""
    team = {"chr-" + c.split("-")[1] for c in (TEAM[0], *TEAM[1])}
    kinds = [
        lambda c: not c.singers,
        lambda c: c.singer_type == "group" and bool(team & set(c.singers)),
        lambda c: c.singer_type == "solo" and bool(team & set(c.singers)),
        lambda c: c.singer_type == "group" and not team & set(c.singers),
        lambda c: c.singer_type == "solo" and not team & set(c.singers),
        lambda c: True,
    ]
    out: list = []
    for kind in kinds:
        found = next((c for c in library if kind(c) and c not in out), None)
        if found is not None:
            out.append(found)
    return tuple(out)


@pytest.fixture(scope="module", params=sorted(BASES))
def served(request, compiled_kernels):
    """`{objective: (the row as In general serves it, its table)}` of one team on six songs."""
    import leaf_inputs
    import ondemand
    import song_table

    from hbuilder.domain.team import Team
    from hbuilder.solver import common_board as cb
    from hbuilder.solver import parallel_refine as pr

    raw = BASES[request.param]
    try:
        assumptions = ondemand.parse_assumptions(raw) if raw is not None else None
        built = (
            ondemand.build_inputs(assumptions, "EXPERT")
            if assumptions is not None
            else leaf_inputs.leaf_inputs("maxed", "EXPERT")
        )
        library = leaf_inputs.chart_library(leaf_inputs.charts_path("EXPERT")).at("EXPERT")
    except Exception as exc:  # noqa: BLE001 - no account files / charts on this install
        pytest.skip(f"the real inputs are not available here: {exc!r}")
    if any(c not in built["by_id"] for c in (TEAM[0], *TEAM[1])):
        pytest.skip("this basis lacks the test team's card")
    ctx = dataclasses.replace(
        built["ctx"], charts=_charts(library), board_per_chart=True, refine_activation=False
    )
    out = {}
    with pr.RefinePool(ctx, workers=1) as helper:
        side = (helper._by_id, helper._tree_for, helper._budget_for)
        team = Team(leader=helper._by_id[TEAM[0]], members=tuple(helper._by_id[m] for m in TEAM[1]))
        for objective in OBJECTIVES:
            common = None
            if request.param in ("wallet", "infinite"):
                common = _wallet_row(helper, assumptions, ctx, objective)
            elif request.param != "as_is":
                ((_mean, board, counts),) = helper.batch_common([team], objective)
                assert cb.problems(ctx, team, board, *side[1:]) == []
                common = cb.payload(board, counts)
            table = song_table.figures(ctx, *side, *TEAM, objective, common)
            own = None
            if common is not None:
                # each song on a setup of its own where that is worth more, as the search works it out
                item = (0, *TEAM, common, objective, song_table.moves(assumptions), table, None, {})
                _k, own, why = song_table.songs_task(item, (ctx, *side, None))
                assert own is not None, why
            out[objective] = (common, table, own)
    return request.param, ctx.charts, out


def _body(basis: str, chart, objective: str, common) -> dict:
    """A row's detail on one song, as `opt-score.js` `perSongDetail` asks it."""
    return {
        "song": chart.music_id,
        "difficulty": chart.difficulty,
        "basis": "maxed" if basis == "maxed" else "account",
        "cards": [TEAM[0], *TEAM[1]],
        "platform": "mobile",
        "auto": False,
        "multi": False,
        "refine": "common" if common is not None else False,
        "as_is": False,
        **({"assumptions": BASES[basis]} if BASES[basis] is not None else {}),
        **({"common_board": common} if common is not None else {}),
        **({"objective": "max"} if objective == "max" else {}),
    }


@pytest.mark.parametrize("objective", OBJECTIVES)
def test_a_rows_table_is_its_details_and_its_averages_their_means(served, objective):
    import song_table

    from hbuilder.solver.parallel_refine import chart_mean

    basis, charts, rows = served
    common, table, _own = rows[objective]
    details = []
    for chart in charts:
        body = _body(basis, chart, objective, common)
        got = routes.row_figures(routes.row_request(body), body)
        details.append((got["song_est"], got["song_max"]))
    assert details == table
    assert song_table.means(table) == (
        chart_mean([e for e, _m in details]),
        chart_mean([m for _e, m in details]),
    )
    # the row's charts give it again: the average a `.hbteam` states
    keys = [song_table.chart_key(c) for c in charts]
    body = {**_body(basis, charts[0], objective, common), "charts": keys}
    average = routes.row_figures(routes.row_request(body), body)["average"]
    assert average["charts"] == keys and average["objective"] == objective
    assert average["per_chart"] == song_table.per_chart(table)
    assert (average["expected"], average["max"]) == song_table.means(table)


def test_each_objectives_setup_wins_its_own_average(served):
    import song_table

    basis, _charts_played, rows = served
    (e_exp, m_exp), (e_max, m_max) = (song_table.means(rows[o][1]) for o in OBJECTIVES)
    assert m_max >= m_exp, basis
    assert e_exp >= e_max, basis
    assert all(top >= e for _common, table, _own in rows.values() for e, top in table)
    if basis == "as_is":
        assert all(common is None and own is None for common, _table, own in rows.values())
    else:
        # the same setup read at either objective's slot order: each order is the best for its own
        team = [set(v["nodes"]) for v in rows["max"][0]["team"].values()]
        assert all(team) and len(list(itertools.chain(*team))) > 100


@pytest.mark.parametrize("objective", OBJECTIVES)
def test_a_song_on_its_own_setup_is_never_below_the_common_one_and_is_its_detail(served, objective):
    """With a setup per song, each song is worth at least what it is on the common one, by the
    objective; the detail asked for that song, with the members in another order too, works out the
    very setup its figures were taken on. On planned boards the detail is the team planned for the song, or
    the list's where it is better (the next test)."""
    import song_table

    basis, charts, rows = served
    common, table, own = rows[objective]
    if own is None:
        pytest.skip("boards as they are have one setup")
    figure = OBJECTIVES.index(objective)
    assert own, "no song of the six is worth more on a setup of its own: the test proves nothing"
    assert all(pair[figure] > table[k][figure] for k, pair in own.items())
    want = [own.get(k, pair) for k, pair in enumerate(table)]
    if basis in ("wallet", "infinite"):
        keys = [song_table.chart_key(c) for c in charts]
        body = {**_body(basis, charts[0], objective, common), "setup": "song", "charts": keys}
        average = routes.row_figures(routes.row_request(body), body)["average"]
        assert average["setup"] == "song" and average["per_chart"] == song_table.per_chart(want)
        return
    for k, chart in enumerate(charts):
        body = {**_body(basis, chart, objective, common), "setup": "song"}
        got = routes.row_figures(routes.row_request(body), body)
        assert (got["song_est"], got["song_max"]) == want[k]
        assert got["song_setup"]["own"] is (k in own)
        assert got["song_setup"]["planned"] is False
        state = {c: sorted(v["nodes"]) for c, v in got["board_state"].items()}
        same = state == {c: sorted(v["nodes"]) for c, v in common["team"].items()}
        assert same or got["song_setup"]["nodes"]
    k = next(iter(own))
    body = {**_body(basis, charts[k], objective, common), "setup": "song"}
    turned = {**body, "cards": [TEAM[0], *reversed(TEAM[1])]}
    a, b = (routes.row_figures(routes.row_request(x), x) for x in (body, turned))
    assert a[("song_est", "song_max")[figure]] == b[("song_est", "song_max")[figure]]
    assert a["song_setup"] == b["song_setup"] and a["bench_slots"] == b["bench_slots"]
    keys = [song_table.chart_key(c) for c in charts]
    body = {**_body(basis, charts[0], objective, common), "setup": "song", "charts": keys}
    average = routes.row_figures(routes.row_request(body), body)["average"]
    assert average["setup"] == "song" and average["per_chart"] == song_table.per_chart(want)


@pytest.mark.parametrize("objective", OBJECTIVES)
def test_a_song_opened_on_the_account_is_the_team_planned_for_it(served, objective):
    """Opening a song of a row with a setup per song serves what a search of that song serves the same
    team (the detail of a one-song row: figures, order, boards, cards and cost), never below the figure
    the list has for it; with one setup for every song the detail stays that setup."""
    basis, charts, rows = served
    if basis not in ("wallet", "infinite"):
        pytest.skip("only a row on the account's planned boards plans the song it opens")
    common, table, own = rows[objective]
    figure = ("song_est", "song_max")[OBJECTIVES.index(objective)]
    planned = 0
    for k, chart in enumerate(charts):
        body = {**_body(basis, chart, objective, common), "as_is": True}
        listed = own.get(k, table[k])
        got = routes.row_figures(routes.row_request({**body, "setup": "song"}), {**body, "setup": "song"})
        alone = {x: v for x, v in body.items() if x != "common_board"} | {"refine": False}
        score = routes.row_figures(routes.row_request(alone), alone)
        at = OBJECTIVES.index(objective)
        assert got[figure] == max(listed[at], score[figure])
        assert got["song_setup"]["planned"] is (score[figure] > listed[at])
        if got["song_setup"]["planned"]:
            planned += 1
            for field in (
                "song_est",
                "song_max",
                "member_order",
                "board_state",
                "bench_slots",
                "bench_nodes",
            ):
                assert got.get(field) == score.get(field), field
            cost = got["plan_cost"]
            assert cost == score["plan_cost"] and (basis == "infinite" or not cost["shortfall"])
        one = routes.row_figures(routes.row_request(body), body)
        assert (one["song_est"], one["song_max"]) == table[k] and "song_setup" not in one
    assert planned >= 4, "hardly any song is better planned: it proves little"


def test_a_song_the_wallet_funds_no_plan_for_stays_on_the_lists_setup(served, monkeypatch):
    import row_detail

    basis, charts, rows = served
    if basis != "wallet":
        pytest.skip("only a row within the wallet plans the song it opens")
    common, table, own = rows["expected"]

    def refused(*_args, **_kw):
        raise ValueError("the wallet cannot fund a plan for this team")

    monkeypatch.setattr(row_detail, "_wallet_plan", refused)
    body = {**_body(basis, charts[1], "expected", common), "setup": "song"}
    got = routes.row_figures(routes.row_request(body), body)
    assert (got["song_est"], got["song_max"]) == own.get(1, table[1])
    assert got["song_setup"]["planned"] is False


def test_a_detail_names_its_charts_as_a_list():
    from hbweb import basis

    body = {"song": "m0099", "difficulty": "EXPERT", "cards": [TEAM[0], *TEAM[1]]}
    assert routes.row_request(body)["charts"] is None
    assert routes.row_request({**body, "charts": ["m0099/EXPERT"]})["charts"] == ["m0099/EXPERT"]
    for bad in ([], "m0099/EXPERT"):
        with pytest.raises(basis.HttpError) as refused:
            routes.row_request({**body, "charts": bad})
        assert refused.value.code == 400


@pytest.mark.parametrize(
    ("levers", "may_change"),
    [
        (None, "nodes"),
        ({"boards": "plan"}, "cards"),
        ({"boards": "plan", "infinite": True}, "either"),
        # a limit of its own: the purchases are the row's
        ({"boards": "plan", "infinite": True, "max_resets": 3}, "cards"),
        ({"boards": "plan", "infinite": True, "branches": "GB"}, "cards"),
    ],
)
def test_a_song_changes_its_nodes_only_where_the_boards_cost_nothing(levers, may_change):
    import ondemand
    import song_table

    assert song_table.moves(levers and ondemand.parse_assumptions(levers)) == may_change
