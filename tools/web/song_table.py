"""An In general row song by song: the expectation and the Max of its team on every chart its
average is taken over, on the setup the row is served on, at the slot order of the objective the
search ranks by.

The row's figures are the means of that table (`means`), so the average a row reads is the one of
the songs it lists, and each song's pair is what the row's detail gives for that song
(`row_detail.two_stage_detail` with the row's `common_board` and `objective`). Nothing is developed
or planned here: the setup is scored as it is stated, or the account's boards as they are."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from hbuilder.solver import objective as obj

if TYPE_CHECKING:
    from ondemand import Assumptions

    from hbuilder.domain.song_chart import SongChart


def chart_key(chart: SongChart) -> str:
    """`"<music>/<DIFFICULTY>"`, the chart's key in `charts_all.json`."""
    return f"{chart.music_id}/{chart.difficulty}"


def figures(
    ctx: Any,
    by_id: Mapping,
    tree_for: Any,
    budget_for: Any,
    leader_id: str,
    member_ids: Sequence[str],
    objective: obj.Objective | str,
    common: Mapping | None,
    charts: Sequence[int] | None = None,
) -> list[tuple[float, float]]:
    """`(expectation, Max)` of the team on each chart of `ctx` (or each one at `charts`), both at the
    slot order best for `objective`: on its common setup (`common`, a `common_board.payload`), or with None on the
    account's boards as they are (`ctx.board_state`)."""
    import row_detail  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import BOTH_MAX, evaluate  # noqa: PLC0415

    if common is not None:
        ctx = row_detail.common_context(ctx, common, member_ids, leader_id)
    elif ctx.board_state is None:
        raise ValueError("an In general row without a common setup is scored on the boards as they are only")
    objective = obj.received(obj.ORDER, objective)
    return evaluate(
        ctx,
        by_id,
        tree_for,
        budget_for,
        (
            leader_id,
            tuple(member_ids),
            None if charts is None else tuple(charts),
            False,
            BOTH_MAX if objective.by_max else "both",
        ),
        plan_cache=None,
        per_chart=True,
    )


def figures_task(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, common_board.payload or None, objective, chart indices or
    None[, generation])` -> `(index, figures or None, reason)`. Worker and one-worker pool as
    `materials_plan.plan_and_score`."""
    import materials_plan  # noqa: PLC0415

    index, leader_id, member_ids, common, objective, charts, *rest = item
    try:
        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        if should_stop is not None and should_stop():
            return index, None, "the search was cancelled"
        got = figures(leaf, by_id, tree_for, budget_for, leader_id, member_ids, objective, common, charts)
        return index, got, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - the search says which row failed
        return index, None, f"{type(exc).__name__}: {exc}"


def moves(assumptions: Assumptions | None) -> str:
    """What a song's own setup may change of the common one (`common_board.song_setups`). Its nodes too
    where the boards cost nothing to change: on boards the search develops (every card maxed), those alone (the cards moved on the
    common nodes besides give a song at most 0.09 % there, and take a third of the search more), and
    with unlimited materials and no other limit (`Assumptions.free`) either. Else the purchases are the
    row's, the same for every song, and only the Connect cards move."""
    if assumptions is None or not assumptions.replan:
        return "nodes"
    return "either" if assumptions.free else "cards"


def songs_task(item: Sequence[Any], local: tuple | None = None) -> tuple:
    """`(index, leader_id, member_ids, common_board.payload, objective, what may change (`moves`), the
    common setup's figures, chart indices or None, the pinned sockets (`{chr: {socket: card}}`,
    `Assumptions.pinned`)[, generation])` -> `(index, {position: that song's own figures} where its
    own setup is worth more than the common one, reason)` (`common_board.song_setups`): every
    song's deal keeps the pinned cards where they are."""
    import materials_plan  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver.common_board import song_setups  # noqa: PLC0415

    index, leader_id, member_ids, common, objective, how, known, charts, pins, *rest = item
    try:
        leaf, by_id, tree_for, budget_for, should_stop = materials_plan._leaf_side(
            local, rest[0] if rest else None
        )
        leaf = materials_plan.pinned_leaf(leaf, {"sockets": pins})
        if should_stop is not None and should_stop():
            return index, None, "the search was cancelled"
        got = song_setups(
            leaf,
            by_id,
            tree_for,
            budget_for,
            Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids)),
            row_detail.common_of(leaf, common, member_ids, leader_id),
            objective,
            materials_plan._plan_cache_of(leaf, by_id, local),
            moves=how,
            common_figures=known,
            chart_indices=charts,
        )
        return index, {k: own.figures for k, own in enumerate(got) if own is not None}, None
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - the search says which row failed
        return index, None, f"{type(exc).__name__}: {exc}"


def song_board(
    built: Mapping,
    chart: SongChart,
    leader_id: str,
    member_ids: Sequence[str],
    objective: obj.Objective | str,
    common: Mapping,
    assumptions: Assumptions | None,
) -> tuple[Mapping, dict]:
    """`(the setup `chart` is played on, as a `common_board.payload`, {"own": whether it is another than
    the common one, "moved": the sockets that hold another card there, "nodes": whether the team's nodes
    change})` of a row with a setup per song: the one its search took that song's figures on, its
    deal keeping the cards the sockets of `assumptions` pin (`materials_plan.pinned_leaf`), the
    common one's too (`row_detail.pinned_common`)."""
    import connect_exact  # noqa: PLC0415
    import materials_plan  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    from hbuilder.domain.team import Team  # noqa: PLC0415
    from hbuilder.solver import common_board as cb  # noqa: PLC0415
    from hbuilder.solver.parallel_refine import RefinePool, new_plan_cache  # noqa: PLC0415

    ctx = dataclasses.replace(
        materials_plan.pinned_leaf(
            built["ctx"], {"sockets": assumptions.pinned() if assumptions is not None else {}}
        ),
        charts=(chart,),
        board_per_chart=True,
        board_cast=None,
    )
    # the common setup as the pins keep it, the one served where the song keeps it
    common = row_detail.pinned_common(ctx, common, member_ids, leader_id)
    with RefinePool(ctx, workers=1) as helper:
        by_id = helper._by_id
        stated = row_detail.common_of(ctx, common, member_ids, leader_id)
        (own,) = cb.song_setups(
            ctx,
            by_id,
            helper._tree_for,
            helper._budget_for,
            Team(leader=by_id[leader_id], members=tuple(by_id[m] for m in member_ids)),
            stated,
            objective,
            new_plan_cache(ctx, by_id) if ctx.use_plan_cache else None,
            moves=moves(assumptions),
            boards=True,
        )
    if own is None:
        return common, {"own": False, "moved": [], "nodes": False}
    assert own.board is not None
    data = cb.payload(own.board, own.counts or tuple((common.get("counts") or {}).items()))
    data.update({k: common[k] for k in ("bench_nodes", "plan_optimal") if k in common})
    if connect_exact.pinned_setup(ctx, data, leader_id, member_ids)[1]:
        raise ValueError("the song's Connect deal moved a pinned card")
    before, after = dict(stated.deal), dict(own.board.deal)
    moved = [
        {"chr": c, "socket": socket, "from": before.get((c, socket)), "to": after.get((c, socket))}
        for c, socket in sorted({*before, *after})
        if before.get((c, socket)) != after.get((c, socket))
    ]
    return data, {"own": True, "moved": moved, "nodes": dict(own.board.nodes) != dict(stated.nodes)}


def means(table: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """`(average expectation, average Max)` of `figures`, one song one vote."""
    from hbuilder.solver.parallel_refine import chart_mean  # noqa: PLC0415

    return chart_mean([e for e, _top in table]), chart_mean([top for _e, top in table])


def per_chart(table: Sequence[tuple[float, float]]) -> dict[str, list[float]]:
    """`figures` as a row carries it: each chart's expectation and its Max, in chart order."""
    return {"expected": [float(e) for e, _top in table], "max": [float(top) for _e, top in table]}


def average(
    basis: str,
    charts: Sequence[str],
    difficulty: str,
    leader_id: str,
    member_ids: Sequence[str],
    objective: obj.Objective | str,
    *,
    common: Mapping | None = None,
    assumptions: Assumptions | None = None,
    play: tuple | None = None,
    per_song: bool = False,
) -> dict:
    """The row's average worked out again for the charts of `charts` (`chart_key`s): `{"charts",
    "objective", "expected", "max", "per_chart"}`, the numbers the search served (a `.hbteam` states
    them and its replay compares them). `per_song`: each song on its own setup (`song_setups`)."""
    import leaf_inputs  # noqa: PLC0415
    import row_detail  # noqa: PLC0415

    from hbuilder.solver.parallel_refine import RefinePool  # noqa: PLC0415

    objective = obj.parse(objective)
    library = leaf_inputs.chart_library(leaf_inputs.charts_path("HARD")).charts  # charts_all.json
    missing = [k for k in charts if k not in library]
    if missing:
        raise KeyError(f"no chart on disk for {', '.join(missing)}")
    built = row_detail._leaf_inputs(basis, None, difficulty, assumptions, play)
    ctx = dataclasses.replace(
        built["ctx"], charts=tuple(library[k] for k in charts), board_per_chart=True, board_cast=None
    )
    absent = [c for c in (leader_id, *member_ids) if c not in built["by_id"]]
    if absent:
        raise KeyError(f"not in this basis' pool: {absent}")
    with RefinePool(ctx, workers=1) as helper:
        table = figures(
            ctx,
            helper._by_id,
            helper._tree_for,
            helper._budget_for,
            leader_id,
            member_ids,
            objective,
            common,
        )
        if per_song and common is not None:
            local = (ctx, helper._by_id, helper._tree_for, helper._budget_for, None)
            item = (
                0,
                leader_id,
                tuple(member_ids),
                common,
                objective,
                moves(assumptions),
                table,
                None,
                assumptions.pinned() if assumptions is not None else {},
            )
            _k, own, why = songs_task(item, local)
            if own is None:
                raise ValueError(why)
            for k, pair in own.items():
                table[k] = pair
    expected, top = means(table)
    return {
        "charts": list(charts),
        "objective": str(objective),
        "setup": "song" if per_song and common is not None else "common",
        "expected": expected,
        "max": top,
        "per_chart": per_chart(table),
    }
